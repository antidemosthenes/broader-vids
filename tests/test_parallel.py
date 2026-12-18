from contextlib import contextmanager
import tempfile
import threading
import unittest
from unittest.mock import Mock, patch

from broader_vids.evidence.media import EvidencePending
from broader_vids.evidence.service import create_evidence
from broader_vids.preferences import set_profile
from broader_vids.recommendations.parallel import (
    assess_parallel,
    Runtime,
    process_candidate,
)
from broader_vids.recommendations.batch import create_batch, execute_batch
from broader_vids.recommendations.service import create_recommendation
from broader_vids.storage import Store
from broader_vids.recommendations.reports import candidate_failures
from test_recommendations import candidate, quality


class ParallelTests(unittest.TestCase):
    def test_challenge_recovery_prioritizes_current_video_and_preserves_attempts(self):
        run, save = self.run_fixture(count=2)
        state = run["state"]
        first, second = [v["canonical_id"] for v in state["shortlist"]]
        state["youtube_blocked"] = {"video": second, "stage": "metadata"}
        state["youtube_challenges"] = 1
        seen = []

        def worker(root, work, *args):
            seen.append((work["canonical_id"], work["youtube_interval"]))
            return {
                "status": "pending",
                "reason": "verification",
                "evidence_run": work["evidence_run"],
                "failure": {
                    "scope": "platform",
                    "category": "access",
                    "stage": "metadata",
                    "reason": "verification",
                },
            }

        runtime = Runtime()
        runtime.youtube_ready.clear()
        with self.assertRaises(EvidencePending):
            assess_parallel(self.store, run, save, lambda: 100, runtime, worker)
        self.assertEqual(seen, [(second, 10)])
        self.assertEqual(state["candidate_attempt_counts"][second], 0)
        self.assertEqual(state["recovery"]["challenges"], 2)
        self.assertTrue(state["recovery"]["url"].endswith(second.split(":")[1]))
        self.assertTrue(runtime.draining)
        self.assertFalse(runtime.youtube_ready.is_set())
        self.assertNotIn(first, state["assessment_jobs"])

    def test_prelaunch_cancellation_has_zero_download_charge(self):
        run, save = self.run_fixture(count=1)

        def interrupted(*args, **kwargs):
            raise InterruptedError("cancelled before startup")

        with (
            patch(
                "broader_vids.evidence.preparation_worker._prepare_bounded_owned",
                side_effect=interrupted,
            ),
            self.assertRaises(EvidencePending),
        ):
            assess_parallel(self.store, run, save, lambda: 100)
        self.assertEqual(run["state"]["download_bytes"], 0)
        self.assertEqual(run["state"]["observed_download_bytes"], 0)

    def test_validation_repair_can_use_the_saved_total_call_allowance(self):
        run, save = self.run_fixture(count=35, calls=37)
        first = run["state"]["shortlist"][0]["canonical_id"]

        def worker(root, work, *args):
            local = Store(root)
            try:
                child = local.get(work["evidence_run"])
                child["state"]["model_calls"] += 1
                child["state"]["attempts"].append(
                    {"work_token": work["preparation_token"]}
                )
                child["state"].setdefault("preparation_usage", {})[
                    work["preparation_token"]
                ] = 0
                calls = child["state"]["model_calls"]
                local.save(child)
            finally:
                local.close()
            if work["canonical_id"] == first and calls == 1:
                return {
                    "status": "pending",
                    "reason": "topics.specific[0] exceeds its bound",
                    "failure": {
                        "category": "validation",
                        "stage": "assessment",
                        "scope": "candidate",
                        "reason": "topics.specific[0] exceeds its bound",
                    },
                    "evidence_run": work["evidence_run"],
                }
            return quality(work["evidence_run"])

        assess_parallel(
            self.store,
            run,
            save,
            lambda: 100,
            worker=worker,
            quality_lookup=lambda *args: None,
        )
        self.assertEqual(run["state"]["model_calls"], 36)
        self.assertEqual(run["state"]["assessment_index"], 35)

    def test_exhausted_candidate_media_is_unavailable_without_pausing_other_assessments(
        self,
    ):
        for category in (
            "media_size",
            "media_transfer",
            "media_timeout",
            "access",
            "storage",
        ):
            with self.subTest(category=category):
                run, save = self.run_fixture(count=2)
                first = run["state"]["shortlist"][0]["canonical_id"]

                def prepare(root, identifier, *args, **kwargs):
                    local = Store(root)
                    try:
                        child = local.get(identifier)
                        if child["settings"]["identity"]["canonical_id"] == first:
                            child["state"]["failure"] = {
                                "stage": "download",
                                "scope": "run"
                                if category == "storage"
                                else "platform"
                                if category == "access"
                                else "candidate",
                                "category": category,
                                "reason": "Fixture download failure",
                                "retryable": False,
                            }
                            child["state"]["retryable_failure"] = category in {
                                "access",
                                "storage",
                            }
                            child["reason"] = "Fixture download failure"
                            local.save(child)
                    finally:
                        local.close()

                def lookup(store, identifier):
                    child = store.get(identifier)
                    return (
                        None
                        if child["settings"]["identity"]["canonical_id"] == first
                        else quality(identifier)
                    )

                with patch(
                    "broader_vids.recommendations.parallel.prepare_bounded",
                    side_effect=prepare,
                ):
                    if category in {"access", "storage"}:
                        with self.assertRaises(EvidencePending):
                            assess_parallel(
                                self.store,
                                run,
                                save,
                                lambda: 100,
                                quality_lookup=lambda *a: None,
                                worker=lambda *a: process_candidate(*a),
                            )
                    else:
                        with patch(
                            "broader_vids.recommendations.parallel.cached_quality",
                            side_effect=lookup,
                        ):
                            assess_parallel(
                                self.store,
                                run,
                                save,
                                lambda: 100,
                                quality_lookup=lambda *a: None,
                            )
                        self.assertEqual(
                            run["state"]["evidence"][first]["status"], "unavailable"
                        )
                        self.assertEqual(run["state"]["assessment_index"], 2)

    def test_cancel_winning_a_semaphore_race_never_starts_work(self):
        runtime, cancelled = Runtime(), threading.Event()

        class Semaphore:
            released = False

            def acquire(self, timeout):
                cancelled.set()
                return True

            def release(self):
                self.released = True

        semaphore = Semaphore()
        with self.assertRaises(EvidencePending):
            with runtime.slot(semaphore, lambda: 10, cancelled):
                self.fail("A cancelled task was admitted")
        self.assertTrue(semaphore.released)

    def test_failed_batch_creation_does_not_leave_partial_children(self):
        real_create = self.store.create
        calls = []

        def interrupted(*args, **kwargs):
            calls.append(None)
            if len(calls) == 3:
                raise OSError("Fixture disk failure")
            return real_create(*args, **kwargs)

        with (
            patch.object(self.store, "create", side_effect=interrupted),
            self.assertRaises(OSError),
        ):
            create_batch(
                self.store, assessment_model="fixture-model", reasoning_effort="low"
            )
        self.assertEqual(self.store.list_runs(), [])

    def test_warm_review_does_not_need_another_download_reservation(self):
        run, save = self.run_fixture(count=1)
        child_id = create_evidence(
            self.store,
            run["state"]["shortlist"][0]["url"],
            assessment_model="fixture-model",
            reasoning_effort="low",
        )
        child = self.store.get(child_id)
        child["state"]["phase"] = "prepared"
        self.store.save(child)
        run["state"]["download_bytes"] = run["settings"]["max_bytes"]
        invoked = []

        def worker(root, work, *args):
            invoked.append(work)
            self.assertEqual(work["bytes"], 0)
            return quality(work["evidence_run"])

        assess_parallel(
            self.store,
            run,
            save,
            lambda: 100,
            worker=worker,
            quality_lookup=lambda *args: None,
        )
        self.assertEqual(len(invoked), 1)
        self.assertEqual(run["state"]["assessment_index"], 1)

    def test_only_owned_model_attempts_are_charged_on_recovery(self):
        run, save = self.run_fixture(count=1)
        item = run["state"]["shortlist"][0]
        identifier = create_evidence(
            self.store,
            item["url"],
            assessment_model="fixture-model",
            reasoning_effort="low",
        )
        child = self.store.get(identifier)
        child["state"].update(
            model_calls=2,
            attempts=[{"work_token": "mine"}, {"work_token": "another-client"}],
        )
        self.store.save(child)
        run["state"]["inflight"] = {
            item["canonical_id"]: {
                "evidence_run": identifier,
                "base_calls": 0,
                "base_bytes": 0,
                "preparation_token": "mine",
                "accounting_version": 2,
            }
        }
        assess_parallel(
            self.store,
            run,
            save,
            lambda: 100,
            quality_lookup=lambda store, key: quality(key),
        )
        self.assertEqual(run["state"]["model_calls"], 1)

    def test_an_evidence_lease_spans_preparation_and_assessment(self):
        item = candidate(1)
        identifier = create_evidence(
            self.store,
            item["url"],
            assessment_model="fixture-model",
            reasoning_effort="low",
        )
        child = self.store.get(identifier)
        child["state"]["phase"] = "prepared"
        self.store.save(child)
        checked = []
        runtime = Runtime()

        def assert_owned(local, key, *args, **kwargs):
            other = Store(local.root)
            try:
                with self.assertRaises(ValueError):
                    with other.lease(key):
                        pass
                if "cancel_event" in kwargs:
                    event = kwargs["cancel_event"]
                    runtime.stop("youtube", "metadata", "challenge", drain=True)
                    self.assertTrue(event.is_set())
                    event.submitted = True
                    self.assertFalse(event.is_set())
                    runtime.hard_stop.set()
                    self.assertTrue(event.is_set())
                checked.append(None)
                return local.get(key)
            finally:
                other.close()

        work = {
            "evidence_run": identifier,
            "canonical_id": item["canonical_id"],
            "seconds": 30,
            "bytes": 0,
            "preparation_token": "mine",
        }
        with (
            patch(
                "broader_vids.recommendations.parallel.prepare_evidence",
                side_effect=assert_owned,
            ),
            patch(
                "broader_vids.recommendations.parallel.assess_evidence",
                side_effect=assert_owned,
            ),
            patch(
                "broader_vids.recommendations.parallel.cached_quality",
                return_value=quality(identifier),
            ),
        ):
            result = process_candidate(
                self.store.root,
                work,
                {"asr_model": None},
                runtime,
                None,
                threading.Event(),
            )
        self.assertIsNotNone(result.get("quality"))
        self.assertEqual(len(checked), 2)

    def test_unacknowledged_preparation_charges_its_reserved_upper_bound(self):
        run, save = self.run_fixture(count=1)

        def interrupted(root, work, *args):
            return {
                "status": "pending",
                "reason": "Preparation was interrupted before its receipt",
                "evidence_run": work["evidence_run"],
            }

        assess_parallel(
            self.store,
            run,
            save,
            lambda: 100,
            worker=interrupted,
            quality_lookup=lambda *args: None,
        )
        self.assertTrue(run["state"]["download_bytes_is_upper_bound"])
        self.assertEqual(run["state"]["download_bytes"], 4 * 128 * 1024 * 1024)
        self.assertEqual(run["state"]["assessment_index"], 1)
        self.assertEqual(
            next(iter(run["state"]["evidence"].values()))["status"], "unavailable"
        )
        self.assertLessEqual(
            run["state"]["download_bytes"], run["settings"]["max_bytes"]
        )

    def test_interrupted_reservations_are_reconciled_once_on_resume(self):
        from broader_vids.recommendations.reports import recommendation_report

        run, save = self.run_fixture(count=1)
        item = run["state"]["shortlist"][0]
        identifier = create_evidence(
            self.store,
            item["url"],
            assessment_model="fixture-model",
            reasoning_effort="low",
        )
        child = self.store.get(identifier)
        child["state"]["model_calls"] = 1
        child["state"]["resources"]["media_download_bytes"] = 123
        child["state"]["download_attempts"] = [
            {"number": 1, "status": "failed", "error": "read timed out"},
            {"number": 2, "status": "completed"},
        ]
        self.store.save(child)
        run["state"]["inflight"] = {
            item["canonical_id"]: {
                "evidence_run": identifier,
                "base_calls": 0,
                "base_bytes": 0,
                "model_reservation": 1,
                "bytes": 123,
            }
        }
        save()
        remaining = recommendation_report(self.store, run["id"])["remaining_allowances"]
        self.assertEqual(
            remaining["model_calls"], run["settings"]["max_assessments"] - 1
        )
        self.assertEqual(remaining["media_bytes"], run["settings"]["max_bytes"] - 123)
        for _ in range(2):
            assess_parallel(
                self.store,
                run,
                save,
                lambda: 100,
                quality_lookup=lambda store, key: quality(key),
            )
            self.assertEqual(run["state"]["model_calls"], 1)
            self.assertEqual(run["state"]["download_bytes"], 123)
            self.assertEqual(run["state"]["inflight"], {})
            self.assertNotIn(
                item["canonical_id"], run["state"].get("cache_hit_ids", [])
            )
            self.assertEqual(
                candidate_failures(self.store, run)[0]["status"], "recovered"
            )

    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.store = Store(self.directory.name)
        set_profile(self.store, ["math"])

    def tearDown(self):
        self.store.close()
        self.directory.cleanup()

    def run_fixture(self, count=6, calls=37, platform="youtube"):
        identifier = create_recommendation(
            self.store,
            platform,
            max_assessments=calls,
            assessment_model="fixture-model",
            reasoning_effort="low",
        )
        run = self.store.get(identifier)
        run["state"].update(
            phase="assess",
            shortlist=[candidate(i, platform) for i in range(1, count + 1)],
        )
        self.store.save(run)
        return run, lambda: self.store.save(run)

    def test_local_and_model_work_overlap_with_global_bounds_and_exact_costs(self):
        run, save = self.run_fixture()
        runtime = Runtime(preparations=2, models=2)
        lock = threading.Lock()
        active = {"prepare": 0, "model": 0}
        peak = dict(active)
        preparations_overlap = threading.Barrier(2)
        models_overlap = threading.Barrier(2)

        def worker(root, work, settings, runtime, jar, cancelled):
            with runtime.slot(runtime.preparations, lambda: 10, cancelled):
                with lock:
                    active["prepare"] += 1
                    peak["prepare"] = max(peak["prepare"], active["prepare"])
                preparations_overlap.wait(timeout=10)
                with lock:
                    active["prepare"] -= 1
            with runtime.slot(runtime.models, lambda: 10, cancelled):
                with lock:
                    active["model"] += 1
                    peak["model"] = max(peak["model"], active["model"])
                models_overlap.wait(timeout=10)
                local = Store(root)
                try:
                    child = local.get(work["evidence_run"])
                    child["state"]["model_calls"] += 1
                    child["state"]["attempts"].append(
                        {"work_token": work["preparation_token"]}
                    )
                    child["state"]["resources"]["media_download_bytes"] += 123
                    child["state"]["preparation_receipt"] = work["preparation_token"]
                    child["state"].setdefault("preparation_usage", {})[
                        work["preparation_token"]
                    ] = 123
                    local.save(child)
                finally:
                    local.close()
                with lock:
                    active["model"] -= 1
            return quality(work["evidence_run"])

        assess_parallel(
            self.store,
            run,
            save,
            lambda: 100,
            runtime,
            worker,
            quality_lookup=lambda *a: None,
        )
        self.assertEqual(peak, {"prepare": 2, "model": 2})
        self.assertEqual(run["state"]["model_calls"], 6)
        self.assertEqual(run["state"]["download_bytes"], 6 * 123)
        self.assertEqual(run["state"]["assessment_index"], 6)
        self.assertEqual(run["state"]["inflight"], {})

    def test_media_reservations_settle_before_reducing_the_next_candidate_allowance(
        self,
    ):
        run, save = self.run_fixture(count=3)
        run["settings"]["max_bytes"] = 256 * 1024 * 1024
        self.store.db.execute(
            "UPDATE runs SET settings=json_set(settings,'$.max_bytes',?) WHERE id=?",
            (run["settings"]["max_bytes"], run["id"]),
        )
        self.store.db.commit()
        first = run["state"]["shortlist"][0]["canonical_id"]
        from concurrent.futures import wait as wait_for_futures

        settled = threading.Event()
        second = run["state"]["shortlist"][1]["canonical_id"]
        allowances = []

        def wait(*args, **kwargs):
            if second in run["state"]["evidence"]:
                settled.set()
            return wait_for_futures(*args, **kwargs)

        def worker(root, work, *args):
            allowances.append(work["bytes"])
            if work["canonical_id"] == first:
                self.assertTrue(settled.wait(2))
            local = Store(root)
            try:
                child = local.get(work["evidence_run"])
                child["state"].setdefault("preparation_usage", {})[
                    work["preparation_token"]
                ] = 64 * 1024 * 1024
                local.save(child)
            finally:
                local.close()
            return quality(work["evidence_run"])

        with (
            patch("broader_vids.recommendations.parallel.wait", side_effect=wait),
            patch(
                "broader_vids.recommendations.parallel.create_evidence",
                wraps=create_evidence,
            ) as create,
        ):
            assess_parallel(
                self.store,
                run,
                save,
                lambda: 100,
                worker=worker,
                quality_lookup=lambda *a: None,
            )
        self.assertEqual(allowances, [128 * 1024 * 1024] * 3)
        self.assertEqual(create.call_count, 3)
        self.assertEqual(run["state"]["download_bytes"], 192 * 1024 * 1024)

    def test_model_reservations_prevent_parallel_overspending(self):
        run, save = self.run_fixture(count=4, calls=2)
        invoked = []

        def worker(root, work, *args):
            invoked.append(work["canonical_id"])
            local = Store(root)
            child = local.get(work["evidence_run"])
            child["state"]["model_calls"] += 1
            child["state"]["attempts"].append({"work_token": work["preparation_token"]})
            local.save(child)
            local.close()
            return quality(work["evidence_run"])

        with self.assertRaises(EvidencePending):
            assess_parallel(
                self.store,
                run,
                save,
                lambda: 100,
                worker=worker,
                quality_lookup=lambda *a: None,
            )
        self.assertEqual(len(invoked), 1)
        self.assertEqual(run["state"]["model_calls"], 1)
        self.assertEqual(run["state"]["assessment_index"], 1)
        self.assertEqual(len(list(self.store.iter_runs(kind="evidence"))), 1)

    def test_published_short_batch_reports_partial_and_skips_resume_work(self):
        from broader_vids.recommendations.batch import batch_report

        batch = create_batch(
            self.store, assessment_model="fixture-model", reasoning_effort="low"
        )

        def finish(local, identifier, **kwargs):
            run = local.get(identifier)
            status = "completed" if run["platform"] == "youtube" else "partial"
            run.update(status=status, reason="Published fixture.")
            run["state"]["phase"] = "published"
            local.save(run)
            return run

        actual = execute_batch(self.store, batch, runner=finish)
        self.assertEqual(actual["status"], "partial")
        self.assertNotIn("stop_cause", actual["state"])

        actual.update(status="paused", reason="Legacy partial batch status.")
        self.store.save(actual)
        report, path = batch_report(self.store, batch)
        self.assertEqual(report["status"], "partial")
        digest = path.with_name("digest.md").read_text(encoding="utf-8")
        self.assertIn("This platform published a partial result.", digest)
        self.assertNotIn("Work remains", digest)
        self.assertIsNone(report["stop_cause"])
        resumed = Mock(side_effect=AssertionError("Published children cannot resume."))
        self.assertEqual(
            execute_batch(self.store, batch, runner=resumed)["status"], "partial"
        )
        resumed.assert_not_called()

    def test_cold_batch_waits_for_and_reuses_one_preference_model_fit(self):
        from broader_vids.learning.service import LEARNING_LOCK, train
        from broader_vids.recommendations.batch import batch_report

        identifier = create_batch(
            self.store, assessment_model="fixture-model", reasoning_effort="low"
        )
        contention = threading.Event()
        discovery_barrier = threading.Barrier(2)
        lock = self.store.root / f"{LEARNING_LOCK}.lock"
        original_slot = Runtime.slot
        arrivals_lock = threading.Lock()
        arrivals = 0

        @contextmanager
        def observe_contention(runtime, semaphore, *args):
            nonlocal arrivals
            if semaphore is runtime.learning:
                with arrivals_lock:
                    arrivals += 1
                    if arrivals == 2:
                        contention.set()
            with original_slot(runtime, semaphore, *args):
                yield

        def fit(data):
            self.assertTrue(contention.wait(5))
            return train(data)

        def stop_at_discovery(*args, **kwargs):
            discovery_barrier.wait(5)
            raise EvidencePending("Fixture paused before external discovery.")

        with (
            patch.object(Runtime, "slot", observe_contention),
            patch("broader_vids.learning.service.train", side_effect=fit) as training,
            patch(
                "broader_vids.recommendations.service.create_discovery",
                side_effect=stop_at_discovery,
            ) as discovery,
        ):
            batch = execute_batch(self.store, identifier)

        training.assert_called_once()
        self.assertEqual(discovery.call_count, 2)
        self.assertFalse(lock.exists())
        children = [
            self.store.get(child) for child in batch["state"]["children"].values()
        ]
        self.assertEqual(
            children[0]["state"]["learning_snapshot"],
            children[1]["state"]["learning_snapshot"],
        )
        self.assertTrue(children[0]["state"]["learning_snapshot"]["id"])
        report, path = batch_report(self.store, identifier)
        self.assertEqual(report["status"], "paused")
        for platform in report["platforms"].values():
            self.assertEqual(
                platform["remaining_allowances"],
                {
                    "requests": 320,
                    "model_calls": 52,
                    "media_bytes": 2**30,
                    "time_seconds": None,
                },
            )
        self.assertIn(
            "320 metadata requests",
            path.with_name("digest.md").read_text(encoding="utf-8"),
        )

    def test_cancel_before_discovery_keeps_checkpoint_unstarted(self):
        from broader_vids.recommendations.learning_snapshot import freeze_learning
        from broader_vids.recommendations.service import execute_recommendation

        for platform in ("bilibili", "youtube"):
            with self.subTest(platform=platform):
                identifier = create_recommendation(
                    self.store,
                    platform,
                    assessment_model="fixture-model",
                    reasoning_effort="low",
                )
                runtime = Runtime()

                def finish_fit(store, run):
                    freeze_learning(store, run)
                    runtime.cancelled.set()

                with (
                    patch(
                        "broader_vids.recommendations.service.freeze_learning",
                        side_effect=finish_fit,
                    ),
                    patch("broader_vids.blacklist.sync_blacklist") as sync,
                    patch(
                        "broader_vids.recommendations.service.create_discovery"
                    ) as discovery,
                ):
                    result = execute_recommendation(
                        self.store, identifier, runtime=runtime
                    )
                sync.assert_not_called()
                discovery.assert_not_called()
                self.assertEqual(result["status"], "paused")
                self.assertEqual(
                    result["state"]["first_failure"]["category"], "cancelled"
                )
                self.assertEqual(result["state"]["first_failure"]["scope"], "run")
                self.assertIsNone(result["state"]["discovery_run"])

    def test_metadata_cancellation_reports_the_platform_that_reached_its_cap(self):
        from broader_vids.http import BudgetExhausted

        identifier = create_batch(
            self.store,
            max_requests=1,
            assessment_model="fixture-model",
            reasoning_effort="low",
        )
        batch = self.store.get(identifier)
        for child_id in batch["state"]["children"].values():
            child = self.store.get(child_id)
            child["state"]["phase"] = "enrich"
            self.store.save(child)

        bilibili_screening = threading.Event()

        def screen(store, run, http, remaining, save, runtime):
            if run["platform"] == "youtube":
                self.assertTrue(bilibili_screening.wait(5))
                request = store.begin_request(run["id"], "fixture")
                store.end_request(request, "ok")
                raise BudgetExhausted(
                    "Request limit reached.", resource="http_requests"
                )
            bilibili_screening.set()
            self.assertTrue(runtime.cancelled.wait(5))
            self.assertEqual(remaining(), 0)
            raise BudgetExhausted("The metadata deadline was reached.")

        with patch(
            "broader_vids.recommendations.service.enrich_buffer", side_effect=screen
        ):
            result = execute_batch(self.store, identifier)
        self.assertEqual(result["status"], "paused")
        self.assertEqual(result["state"]["stop_cause"]["platform"], "youtube")
        youtube, bilibili = (
            self.store.get(result["state"]["children"][platform])
            for platform in ("youtube", "bilibili")
        )
        self.assertEqual(youtube["state"]["first_failure"]["category"], "budget")
        self.assertEqual(bilibili["state"]["first_failure"]["category"], "cancelled")
        self.assertEqual(bilibili["state"]["first_failure"]["scope"], "run")
        self.assertIn("cancellation of the combined round", bilibili["reason"])

    def test_elapsed_metadata_deadline_keeps_its_reason_when_the_batch_cancels(self):
        from broader_vids.http import BudgetExhausted
        from broader_vids.recommendations.service import execute_recommendation

        identifier = create_recommendation(
            self.store,
            "bilibili",
            max_seconds=60,
            assessment_model="fixture-model",
            reasoning_effort="low",
        )
        child = self.store.get(identifier)
        child["state"]["phase"] = "enrich"
        self.store.save(child)
        runtime = Runtime()

        def screen(*args):
            clock.monotonic.return_value = 60
            runtime.stop("youtube", "enrich", "YouTube reached its request cap.")
            raise BudgetExhausted("The metadata deadline was reached.")

        with (
            patch("broader_vids.recommendations.service.time") as clock,
            patch(
                "broader_vids.recommendations.service.enrich_buffer", side_effect=screen
            ),
        ):
            clock.monotonic.return_value = 0
            result = execute_recommendation(self.store, identifier, runtime=runtime)
        self.assertEqual(result["status"], "paused")
        self.assertEqual(result["reason"], "The metadata deadline was reached.")
        self.assertEqual(result["state"]["first_failure"]["category"], "budget")

    def test_allowance_counts_discovery_attempts_before_parent_checkpoint(self):
        from broader_vids.discovery.service import create_discovery
        from broader_vids.recommendations.reports import recommendation_report

        options = {"assessment_model": "fixture-model", "reasoning_effort": "low"}
        source = self.store.get(create_discovery(self.store, "youtube", **options))
        attempts = source["state"]["exploration"]["attempts"]
        attempts.append({"status": "completed"})
        self.store.save(source)
        identifier = create_recommendation(
            self.store, "youtube", discovery_run=source["id"], **options
        )
        run = self.store.get(identifier)
        attempts.append({"status": "started"})
        self.store.save(source)
        for persisted, expected in ((0, 1), (1, 1), (2, 2)):
            run["state"]["planning_model_calls"] = persisted
            self.store.save(run)
            report = recommendation_report(self.store, identifier)
            self.assertEqual(report["planning_model_calls"], expected)
            self.assertEqual(report["total_model_calls"], expected)
            self.assertEqual(
                report["remaining_allowances"]["model_calls"], 52 - expected
            )

    def test_paused_batch_reports_allowances_before_platform_workers_start(self):
        from broader_vids.preflight import charge_elapsed
        from broader_vids.recommendations.batch import batch_report

        identifier = create_batch(
            self.store,
            max_seconds=90,
            assessment_model="fixture-model",
            reasoning_effort="low",
        )
        charge_elapsed(self.store, identifier, 90)
        runner = Mock(side_effect=AssertionError("The batch deadline has passed."))
        self.assertEqual(
            execute_batch(self.store, identifier, runner=runner)["status"], "paused"
        )
        runner.assert_not_called()
        report, path = batch_report(self.store, identifier)
        self.assertEqual(report["shared_remaining_seconds"], 0)
        digest = path.with_name("digest.md").read_text(encoding="utf-8")
        self.assertIn("0.0 seconds remain in the shared time allowance", digest)
        self.assertEqual(digest.count("320 metadata requests"), 2)

    def test_batch_does_not_launch_sibling_on_repeated_challenge(self):
        identifier = create_batch(
            self.store,
            max_seconds=100,
            assessment_model="fixture-model",
            reasoning_effort="low",
        )
        children = self.store.get(identifier)["state"]["children"]
        youtube = self.store.get(children["youtube"])
        youtube["state"].update(
            phase="assess",
            youtube_blocked={"video": "youtube:0000000001A", "stage": "metadata"},
        )
        self.store.save(youtube)
        launched = []

        def runner(local, child, **kwargs):
            launched.append(child)
            run = local.get(child)
            run.update(status="paused", reason="challenge")
            local.save(run)
            return run

        self.assertEqual(
            execute_batch(self.store, identifier, runner)["status"], "paused"
        )
        self.assertEqual(launched, [children["youtube"]])

    def test_both_platforms_run_concurrently_under_one_deadline(self):
        identifier = create_batch(
            self.store,
            max_seconds=100,
            assessment_model="fixture-model",
            reasoning_effort="low",
        )
        barrier = threading.Barrier(2)
        bounds, runtimes = [], []

        def runner(local, child, *, max_seconds, runtime, batch_id):
            self.assertEqual(local.get(child)["settings"]["batch_id"], batch_id)
            bounds.append(max_seconds)
            runtimes.append(runtime)
            barrier.wait(2)
            run = local.get(child)
            run.update(status="completed", reason="Fixture")
            local.save(run)
            return run

        result = execute_batch(self.store, identifier, runner)
        self.assertEqual(result["status"], "completed")
        self.assertTrue(all(0 < value < 100 for value in bounds))
        self.assertIs(runtimes[0], runtimes[1])
        self.assertLess(result["elapsed"], 100)
        result["elapsed"] = 100
        result["status"] = "paused"
        self.store.save(result)
        execute_batch(self.store, identifier, lambda *a, **k: self.fail("Budget reset"))

    def test_manual_cancellation_preserves_the_candidate_retry_allowance(self):
        run, save = self.run_fixture(count=1)
        first = run["state"]["shortlist"][0]["canonical_id"]
        calls = []

        def worker(root, work, *args):
            calls.append(work["evidence_run"])
            local = Store(root)
            try:
                child = local.get(work["evidence_run"])
                child["state"].setdefault("preparation_usage", {})[
                    work["preparation_token"]
                ] = 0
                local.save(child)
            finally:
                local.close()
            if len(calls) <= 3:
                return {
                    "status": "pending",
                    "evidence_run": work["evidence_run"],
                    "reason": "User cancelled",
                    "failure": {
                        "scope": "candidate",
                        "category": "cancelled",
                        "stage": "worker",
                        "reason": "User cancelled",
                        "retryable": True,
                    },
                }
            return quality(work["evidence_run"])

        for _ in range(3):
            with self.assertRaises(EvidencePending):
                assess_parallel(
                    self.store,
                    run,
                    save,
                    lambda: 100,
                    worker=worker,
                    quality_lookup=lambda *a: None,
                )
            self.assertEqual(run["state"]["candidate_attempt_counts"][first], 0)
        assess_parallel(
            self.store,
            run,
            save,
            lambda: 100,
            worker=worker,
            quality_lookup=lambda *a: None,
        )
        self.assertEqual(len(calls), 4)
        self.assertEqual(run["state"]["candidate_attempt_counts"][first], 1)
        self.assertEqual(run["state"]["candidate_retry_counts"][first], 0)
        self.assertEqual(candidate_failures(self.store, run), [])

    def test_both_platforms_retry_candidate_exceptions_three_times_then_continue(self):
        for platform, recover in (
            (platform, recover)
            for platform in ("youtube", "bilibili")
            for recover in (False, True)
        ):
            with self.subTest(platform=platform, recover=recover):
                run, save = self.run_fixture(count=7, platform=platform)
                first = run["state"]["shortlist"][0]["canonical_id"]
                barrier = threading.Barrier(4)
                initial = {
                    item["canonical_id"] for item in run["state"]["shortlist"][:4]
                }
                counts = {}
                identifiers = []

                def worker(root, work, *args):
                    key = work["canonical_id"]
                    counts[key] = counts.get(key, 0) + 1
                    self.assertFalse(args[-1].is_set())
                    local = Store(root)
                    try:
                        child = local.get(work["evidence_run"])
                        child["state"].setdefault("preparation_usage", {})[
                            work["preparation_token"]
                        ] = 0
                        local.save(child)
                    finally:
                        local.close()
                    if counts[key] == 1 and key in initial:
                        barrier.wait(2)
                    if key == first:
                        identifiers.append(work["evidence_run"])
                        if not recover or counts[key] < 4:
                            if recover:
                                raise RuntimeError("Fixture candidate exception")
                            raise PermissionError(
                                "Fixture candidate exception: [WinError 32] file is in use"
                            )
                    return quality(work["evidence_run"])

                assess_parallel(
                    self.store,
                    run,
                    save,
                    lambda: 100,
                    worker=worker,
                    quality_lookup=lambda *a: None,
                )
                self.assertEqual(counts[first], 4)
                self.assertEqual(len(set(identifiers)), 1)
                self.assertEqual(run["state"]["candidate_retry_counts"][first], 3)
                self.assertEqual(run["state"]["assessment_index"], 7)
                self.assertEqual(
                    run["state"]["evidence"][first].get("quality") is not None, recover
                )
                self.assertEqual(
                    sum(
                        value.get("quality") is not None
                        for value in run["state"]["evidence"].values()
                    ),
                    7 if recover else 6,
                )
                failure = candidate_failures(self.store, run)[0]
                self.assertEqual(
                    (failure["status"], failure["candidate_retries"]),
                    ("recovered" if recover else "skipped", 3),
                )
                self.assertEqual(failure["stage"], "worker")
                self.assertIn(
                    "Fixture candidate exception",
                    run["state"]["first_failure"]["reason"],
                )
                saved_counts = dict(counts)
                if not recover:
                    run["state"]["evidence"][first]["status"] = "pending"
                    save()
                assess_parallel(
                    self.store,
                    run,
                    save,
                    lambda: 100,
                    worker=worker,
                    quality_lookup=lambda local, key: None
                    if key in identifiers and not recover
                    else quality(key),
                )
                self.assertEqual(counts.get(first), saved_counts[first])
