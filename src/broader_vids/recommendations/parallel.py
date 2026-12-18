from concurrent.futures import ThreadPoolExecutor, wait, FIRST_COMPLETED
from contextlib import contextmanager
import threading
import time
import uuid
import subprocess
import json

from broader_vids.evidence.assessment import assess_evidence
from broader_vids.evidence.browser import bilibili_browser, browser_cookie_jar
from broader_vids.evidence.media import EvidencePending, public_error, MAX_VIDEO_RETRIES
from broader_vids.evidence.failures import (
    failure_details,
    save_failure,
    terminal_media_failure,
)
from broader_vids.evidence.retention import discard_failed_media
from broader_vids.evidence.service import create_evidence, prepare_evidence
from broader_vids.evidence.preparation_worker import (
    prepare_bounded,
    interrupted_usage,
    record_preparation_receipt,
)
from broader_vids.http import BudgetExhausted, youtube_session_options
from broader_vids.recommendations.budgets import assessment_call_limit, model_call_count
from broader_vids.recommendations.originality import provenance, assessment_context
from broader_vids.recommendations.quality import (
    cached_quality,
    unscored_quality,
    evidence_candidates,
)
from broader_vids.recommendations.retries import (
    retry_candidate,
    begin_candidate_attempt,
    record_interruption,
)
from broader_vids.processes import WorkerCancellation
from broader_vids.storage import Store
from broader_vids.time_budget import effective_limit, report_limit
from broader_vids.creators import excluded as excluded_creator
from broader_vids.worker_context import host_options


def visitor_cookies(session, platform):
    jar = youtube_session_options(session, platform).get("cookie_jar")
    if not jar:
        return None
    return tuple(
        c
        for c in jar
        if c.name in {"VISITOR_INFO1_LIVE", "VISITOR_PRIVACY_METADATA", "YSC"}
        and c.domain.lstrip(".").lower() in {"youtube.com", "www.youtube.com"}
        and not c.is_expired()
    )


_RECOVERED_STAGES = {
    "metadata": {"captions", "download", "verification", "frames", "prepared"},
    "captions": {"download", "verification", "frames", "prepared"},
    "download": {"verification", "frames", "prepared"},
}


class Runtime:
    def __init__(self, preparations=4, models=4):
        if (
            type(preparations) is not int
            or type(models) is not int
            or preparations < 1
            or models < 1
        ):
            raise ValueError("Shared worker limits must be positive integers.")
        self.preparations = threading.BoundedSemaphore(preparations)
        self.models = threading.BoundedSemaphore(models)
        self.learning = threading.BoundedSemaphore(1)
        self.platform_preparations = {
            platform: threading.BoundedSemaphore(min(2, preparations))
            for platform in ("youtube", "bilibili")
        }
        self.cancelled = threading.Event()
        self.hard_stop = threading.Event()
        self.invocation = uuid.uuid4().hex
        self.youtube_ready = threading.Event()
        self.youtube_ready.set()
        self.draining = False
        self.stop_cause = None
        self._stop_lock = threading.Lock()
        self.topic_indexes = {}
        self.topic_lock = threading.Lock()

    def stop(self, platform, phase, reason, *, drain=False):
        with self._stop_lock:
            if self.stop_cause is None:
                self.draining = drain
                self.stop_cause = {
                    "platform": platform,
                    "phase": phase,
                    "reason": reason,
                }
            self.cancelled.set()

    @contextmanager
    def preparation_slot(self, platform, remaining, cancelled):
        with self.slot(self.platform_preparations[platform], remaining, cancelled):
            with self.slot(self.preparations, remaining, cancelled):
                yield

    @contextmanager
    def slot(self, semaphore, remaining, cancelled):
        def check():
            if cancelled.is_set() or self.cancelled.is_set():
                raise EvidencePending(
                    "Parallel work was cancelled before entering its slot.",
                    retryable=True,
                    category="cancelled",
                )
            if remaining() <= 0:
                raise EvidencePending(
                    "Parallel work reached its selected deadline.",
                    retryable=True,
                    scope="platform",
                    category="budget",
                )

        acquired = False
        try:
            while not acquired:
                check()
                acquired = semaphore.acquire(timeout=min(0.25, remaining()))
            check()
            yield
        finally:
            if acquired:
                semaphore.release()


def process_candidate(root, work, settings, runtime, cookie_jar, cancelled):
    deadline = effective_limit(
        {
            "max_seconds": work.get(
                "parent_deadline",
                work.get("deadline", time.monotonic() + work["seconds"]),
            )
        }
    )
    store = Store(root)

    def remaining():
        return max(0, deadline - time.monotonic())

    identifier = work["evidence_run"]

    def stopped():
        return cancelled.is_set() or runtime.cancelled.is_set()

    def stop_submitted():
        return (
            runtime.hard_stop.is_set()
            or remaining() <= 0
            or (not runtime.draining and stopped())
        )

    cancellation = WorkerCancellation(stopped, stop_submitted)
    try:
        with store.lease(identifier) as owner:
            return _process_owned(
                store,
                identifier,
                work,
                settings,
                runtime,
                cookie_jar,
                cancelled,
                cancellation,
                remaining,
                owner,
            )
    except (ValueError, OSError, EvidencePending, subprocess.TimeoutExpired) as error:
        return {
            "status": "pending",
            "evidence_run": identifier,
            "reason": public_error(error),
            "failure": failure_details(error, "worker"),
        }
    finally:
        store.close()


def _process_owned(
    store,
    identifier,
    work,
    settings,
    runtime,
    cookie_jar,
    cancelled,
    cancellation,
    remaining,
    owner,
):
    def timing(name, started):
        saved = store.get(identifier)
        timings = saved["state"].setdefault("timings", {})
        timings[name] = timings.get(name, 0) + time.monotonic() - started
        store.save(saved)

    def stage(name):
        saved = store.get(identifier)
        saved["state"]["stage"] = name
        store.save(saved)

    try:
        current_bytes = store.get(identifier)["state"]["resources"][
            "media_download_bytes"
        ]
        record_preparation_receipt(
            store, identifier, work["preparation_token"], current_bytes
        )
        saved = store.get(identifier)
        if saved["state"]["phase"] in {"prepared", "completed"}:
            prepared = prepare_evidence(
                store,
                identifier,
                max_seconds=max(0.01, min(300, remaining())),
                lease_owner=owner,
            )
        else:
            platform = saved["platform"]

            queued = time.monotonic()
            stage("queued_preparation")
            with runtime.preparation_slot(platform, remaining, cancellation):
                timing("preparation_queue_seconds", queued)
                path = "$.preparation_usage." + json.dumps(work["preparation_token"])
                with store.db:
                    store.db.execute(
                        "UPDATE runs SET state=json_set(json_remove(state,?), '$.preparation_progress', "
                        "json_object('token',?,'stage','starting','new_bytes',0,'unreported_byte_bound',0)) WHERE id=?",
                        (path, work["preparation_token"], identifier),
                    )
                prepare_bounded(
                    store.root,
                    identifier,
                    settings["asr_model"],
                    max(0.01, min(work["seconds"], remaining())),
                    work["bytes"],
                    cookie_jar,
                    cancellation,
                    attempt_token=work["preparation_token"],
                    youtube_pacing=(work["youtube_interval"], runtime.invocation)
                    if "youtube_interval" in work
                    else None,
                    lease_owner=owner,
                )
                prepared = store.get(identifier)
        if (
            prepared["state"]["phase"] in {"prepared", "completed"}
            and "augmented" not in prepared["state"]["assessments"]
        ):
            queued = time.monotonic()
            stage("queued_model")
            with runtime.slot(runtime.models, remaining, cancelled):
                timing("model_queue_seconds", queued)
                assess_evidence(
                    store,
                    identifier,
                    "augmented",
                    max_seconds=max(0.01, min(180, remaining())),
                    cancel_event=cancellation,
                    lease_owner=owner,
                    work_token=work["preparation_token"],
                    usage_owner=work.get("recommendation_run"),
                )
        observation = cached_quality(store, identifier)
        if observation:
            return observation
        failed = store.get(identifier)
        unscored = unscored_quality(failed)
        if unscored:
            return unscored
        failure = failed["state"].get("failure") or failure_details(
            EvidencePending(
                failed["reason"],
                retryable=failed["state"].get("retryable_failure", False),
            ),
            failed["state"].get("stage", "assessment"),
        )
        return {
            "status": "pending"
            if not terminal_media_failure(failure)
            and (
                failed["state"].get("retryable_failure")
                or failure["scope"] != "candidate"
            )
            else "unavailable",
            "evidence_run": identifier,
            "reason": failed["reason"]
            or "Evidence did not support a defensible quality score.",
            "failure": failure,
        }
    except (ValueError, OSError, EvidencePending, subprocess.TimeoutExpired) as error:
        failed = store.get(identifier)
        failure = failed["state"].get("failure")
        if not failure or failure.get("reason") != public_error(error):
            failure = save_failure(
                failed, error, failed["state"].get("stage", "worker")
            )
        failed["state"]["retryable_failure"] = failure.get(
            "category"
        ) != "attempt_limit" and failure.get("retryable", True)
        failed.update(status="pending", reason=failure["reason"])
        store.save(failed)
        discard_failed_media(store, identifier, lease_owner=owner)
        return {
            "status": "unavailable" if terminal_media_failure(failure) else "pending",
            "evidence_run": identifier,
            "reason": failure["reason"],
            "failure": failure,
        }


def assess_parallel(
    store,
    run,
    save,
    remaining,
    runtime=None,
    worker=process_candidate,
    quality_lookup=cached_quality,
    visitor_session=None,
):
    state, settings = run["state"], run["settings"]
    runtime = runtime or Runtime(models=settings.get("workers", 4))
    cancelled = threading.Event()
    inflight = state.setdefault("inflight", {})
    assessment_jobs = state.setdefault("assessment_jobs", {})

    def reconcile(key, work):
        assessment_jobs[key] = work["evidence_run"]
        child = store.get(work["evidence_run"])
        if work.get("accounting_version") == 2:
            state["model_calls"] += sum(
                a.get("work_token") == work["preparation_token"]
                for a in child["state"]["attempts"]
            )
        else:
            state["model_calls"] += max(
                0, child["state"]["model_calls"] - work["base_calls"]
            )
        evidence = child["state"]
        observed = max(
            0, evidence["resources"]["media_download_bytes"] - work["base_bytes"]
        )
        token = work.get("preparation_token")
        charged, upper_bound = observed, False
        if work.get("accounting_version") == 2:
            receipt = evidence.get("preparation_usage", {}).get(token)
            if receipt is not None:
                charged = receipt
                upper_bound = (
                    evidence.get("preparation_usage_details", {})
                    .get(token, {})
                    .get("upper_bound")
                )
            elif work.get("preparation_needed"):
                charged, upper_bound = interrupted_usage(
                    evidence.get("preparation_progress", {}),
                    token,
                    observed,
                    work["bytes"],
                )
            else:
                charged = 0
        elif (
            work.get("preparation_needed")
            and evidence.get("preparation_receipt") != token
        ):
            charged, upper_bound = max(observed, work["bytes"]), True
        if upper_bound:
            state["download_bytes_is_upper_bound"] = True
        state["download_bytes"] += charged
        state["observed_download_bytes"] = (
            state.get("observed_download_bytes", 0) + observed
        )
        metrics = state.setdefault("runtime_metrics", {})
        for name, value in child["state"].get("timings", {}).items():
            metrics[name] = metrics.get(name, 0) + max(
                0, value - work.get("base_timings", {}).get(name, 0)
            )
        metrics["assessment_seconds"] = metrics.get("assessment_seconds", 0) + sum(
            a.get("seconds", 0)
            for a in child["state"]["attempts"]
            if a.get("work_token") == work.get("preparation_token")
        )
        for name, status in (
            ("successful_assessment_seconds", "completed"),
            ("failed_assessment_seconds", "failed"),
        ):
            metrics[name] = metrics.get(name, 0) + sum(
                a.get("seconds", 0)
                for a in child["state"]["attempts"]
                if a.get("work_token") == work.get("preparation_token")
                and a.get("status") == status
            )
        metrics["preparation_seconds"] = metrics.get("preparation_seconds", 0) + max(
            0,
            child["state"]["resources"]["preparation_seconds"]
            - work.get("base_preparation_seconds", 0),
        )
        captions = child["state"].get("captions")
        if captions:
            state.setdefault("caption_sources", {})[key] = captions.get(
                "source", "unknown"
            )
        inflight.pop(key, None)

    for key, work in list(inflight.items()):
        reconcile(key, work)
    save()
    cache = evidence_candidates(store, run, state["shortlist"])
    queue = []
    for item in state["shortlist"]:
        key = item["canonical_id"]
        if excluded_creator(item, state.get("creator_rules")):
            state["evidence"][key] = {
                "status": "unavailable",
                "reason": "excluded_creator",
            }
            continue
        original = provenance(item, settings["profile"])
        if original["excluded"]:
            state["evidence"][key] = {
                "status": "unavailable",
                "reason": original["reason"],
                "originality_evidence": original,
            }
            continue
        if state["evidence"].get(key, {}).get("status") == "unavailable":
            continue
        context = assessment_context(item)
        observation = None
        for child_id, saved_context in cache.get(key, ()):
            if context != saved_context:
                continue
            observation = quality_lookup(store, child_id)
            if observation:
                break
        if observation:
            previous = state["evidence"].get(key, {})
            state["evidence"][key] = observation
            hits = state.setdefault("cache_hit_ids", [])
            owned = assessment_jobs.get(key) == observation["evidence_run"]
            if owned and key in hits:
                hits.remove(key)
            elif (
                not owned
                and key not in hits
                and not (
                    previous.get("quality") is not None
                    and previous.get("evidence_run") == observation["evidence_run"]
                )
            ):
                hits.append(key)
        else:
            if state["evidence"].get(key, {}).get("quality") is not None:
                state["evidence"][key] = {
                    "status": "pending",
                    "reason": "Cached quality needs fresh verification.",
                }
            queue.append((item, context))

    def progress():
        state["assessment_index"] = next(
            (
                i
                for i, item in enumerate(state["shortlist"])
                if not (
                    state["evidence"].get(item["canonical_id"], {}).get("quality")
                    is not None
                    or state["evidence"].get(item["canonical_id"], {}).get("status")
                    == "unavailable"
                )
            ),
            len(state["shortlist"]),
        )
        save()

    blocked = state.get("youtube_blocked", {})
    recovery_key = blocked.get("video")

    def finish_recovery():
        nonlocal recovery_key
        recovery_key = None
        state.pop("youtube_blocked", None)
        runtime.youtube_ready.set()

    if recovery_key:
        queue.sort(key=lambda pair: pair[0]["canonical_id"] != recovery_key)
        if not queue or queue[0][0]["canonical_id"] != recovery_key:
            finish_recovery()
    progress()
    if not queue:
        return
    if remaining() <= 20:
        raise BudgetExhausted(
            "Insufficient time for another bounded worker; progress is checkpointed."
        )
    jar = visitor_cookies(visitor_session, run["platform"])
    futures, stop_reason = {}, None
    assessment_limit = assessment_call_limit(settings)
    jobs = {}
    last_heartbeat = time.monotonic()
    with ThreadPoolExecutor(
        max_workers=settings.get("workers", 4),
        thread_name_prefix="broader-vids-evidence",
    ) as executor:
        try:
            while queue or futures:
                while (
                    queue
                    and len(futures) < settings.get("workers", 4)
                    and not (recovery_key and futures)
                    and not stop_reason
                ):
                    if runtime.cancelled.is_set() or cancelled.is_set():
                        stop_reason = "The parent cancelled parallel work."
                        cancelled.set()
                        break
                    calls_left = (
                        assessment_limit
                        - model_call_count(state)
                        - sum(w["model_reservation"] for w in futures.values())
                    )
                    bytes_left = (
                        settings["max_bytes"]
                        - state["download_bytes"]
                        - sum(w["bytes"] for w in futures.values())
                    )
                    if remaining() <= 20:
                        if not futures:
                            stop_reason = "Parallel evidence reached its requested time allowance."
                        break
                    item, context = queue[0]
                    key = item["canonical_id"]
                    if recovery_key and key != recovery_key:
                        finish_recovery()
                    if (
                        state.get("candidate_attempt_counts", {}).get(key, 0)
                        >= 1 + MAX_VIDEO_RETRIES
                    ):
                        queue.pop(0)
                        begin_candidate_attempt(state, key)
                        progress()
                        continue
                    allowance = min(128 * 1024 * 1024, max(0, bytes_left))
                    identifier = jobs.get(key)
                    if identifier is None and calls_left <= 0:
                        if not futures:
                            stop_reason = "Recommendation model-call budget exhausted."
                        break
                    if identifier is None:
                        identifier = create_evidence(
                            store,
                            item["url"],
                            use_browser=settings["use_browser"],
                            max_mib=128,
                            max_seconds=min(480, remaining() - 20),
                            originality_context=context,
                            reasoning_effort=settings.get("reasoning_effort"),
                            assessment_model=settings.get("assessment_model"),
                            input_version=settings.get("input_version", 1),
                            **host_options(settings.get("worker_host", "codex")),
                        )
                        jobs[key] = identifier
                    child = store.get(identifier)
                    if (
                        child["state"]["model_calls"]
                        >= child["settings"]["max_model_calls"]
                        or child["state"]["submitted_images"]
                        + len(child["state"].get("frames", []))
                        > child["settings"]["max_images"]
                        or child["state"].get("failure", {}).get("category")
                        == "attempt_limit"
                    ) and "augmented" not in child["state"]["assessments"]:
                        queue.pop(0)
                        state["evidence"][key] = {
                            "status": "unavailable",
                            "evidence_run": identifier,
                            "reason": "The per-video assessment allowance is exhausted.",
                        }
                        progress()
                        continue
                    needs_download = child["state"].get("media") is None and child[
                        "state"
                    ]["phase"] not in {"prepared", "completed"}
                    model_reservation = int(
                        "augmented" not in child["state"]["assessments"]
                    )
                    if needs_download and futures and bytes_left < 128 * 1024 * 1024:
                        break
                    if calls_left < model_reservation or (
                        needs_download and bytes_left < 1024 * 1024
                    ):
                        if not futures:
                            stop_reason = (
                                "Recommendation model-call budget exhausted."
                                if calls_left < model_reservation
                                else "Recommendation media-byte budget exhausted."
                            )
                        break
                    if (
                        needs_download
                        and jar is None
                        and settings["use_browser"]
                        and run["platform"] == "bilibili"
                    ):
                        with bilibili_browser(store.root) as browser:
                            jar = browser_cookie_jar(browser)
                        if not {"SESSDATA", "DedeUserID"}.issubset(
                            {c.name for c in jar}
                        ):
                            raise EvidencePending(
                                "The isolated Bilibili profile needs sign-in."
                            )
                    if not needs_download:
                        allowance = 0
                    queue.pop(0)
                    if not begin_candidate_attempt(state, key):
                        progress()
                        continue
                    work = {
                        "accounting_version": 2,
                        "recommendation_run": run["id"],
                        "model_reservation": model_reservation,
                        "canonical_id": key,
                        "evidence_run": identifier,
                        "bytes": allowance,
                        "seconds": min(300, remaining() - 20),
                        "deadline": time.monotonic() + min(300, remaining() - 20),
                        "parent_deadline": report_limit(
                            {"max_seconds": time.monotonic() + remaining() - 15}
                        ),
                        "base_calls": child["state"]["model_calls"],
                        "base_bytes": child["state"]["resources"][
                            "media_download_bytes"
                        ],
                        "preparation_needed": child["state"]["phase"]
                        not in {"prepared", "completed"},
                        "preparation_token": uuid.uuid4().hex,
                        "base_timings": child["state"].get("timings", {}),
                        "base_preparation_seconds": child["state"]["resources"][
                            "preparation_seconds"
                        ],
                    }
                    if run["platform"] == "youtube":
                        work["youtube_interval"] = (
                            10 if state.get("youtube_challenges") else 5
                        )
                    inflight[key] = work
                    assessment_jobs[key] = identifier
                    save()
                    futures[
                        executor.submit(
                            worker, store.root, work, settings, runtime, jar, cancelled
                        )
                    ] = work
                if not futures:
                    break
                done, _ = wait(futures, timeout=0.25, return_when=FIRST_COMPLETED)
                if remaining() <= 15:
                    stop_reason = stop_reason or (
                        "Shared work was cancelled; unfinished work is checkpointed."
                        if runtime.cancelled.is_set() or cancelled.is_set()
                        else "The shared deadline was reached; unfinished work is checkpointed."
                    )
                    cancelled.set()
                for future in done:
                    work = futures.pop(future)
                    key = work["canonical_id"]
                    try:
                        observation = future.result()
                    except Exception as error:
                        observation = {
                            "status": "pending",
                            "evidence_run": work["evidence_run"],
                            "reason": public_error(error),
                            "failure": failure_details(error, "worker"),
                        }
                    reconcile(key, work)
                    state["evidence"][key] = observation
                    if observation.get("status") in {"pending", "unavailable"}:
                        failure = observation.get("failure") or failure_details(
                            EvidencePending(observation["reason"], retryable=True),
                            "worker",
                        )
                        observation["failure"] = failure
                        challenged = record_interruption(run, key, failure)
                        issue = {
                            "canonical_id": key,
                            "evidence_run": work["evidence_run"],
                            "work_token": work["preparation_token"],
                            **failure,
                        }
                        state.setdefault("issues", []).append(issue)
                        if failure["category"] not in {
                            "cancelled",
                            "insufficient_evidence",
                        }:
                            state.setdefault("first_failure", issue)
                        if observation.get("status") == "pending":
                            if failure["scope"] != "candidate":
                                stop_reason = stop_reason or failure["reason"]
                                runtime.stop(
                                    run["platform"],
                                    failure["stage"],
                                    failure["reason"],
                                    drain=challenged,
                                )
                                cancelled.set()
                            elif retry_candidate(state, key, observation):
                                item = next(
                                    i
                                    for i in state["shortlist"]
                                    if i["canonical_id"] == key
                                )
                                if recovery_key == key:
                                    queue.insert(0, (item, assessment_context(item)))
                                else:
                                    queue.append((item, assessment_context(item)))
                    if (
                        recovery_key == key
                        and not stop_reason
                        and observation.get("status") != "pending"
                    ):
                        finish_recovery()
                    progress()
                if time.monotonic() - last_heartbeat >= 1:
                    active = state["active_workers"] = {}
                    for work in futures.values():
                        key = work["canonical_id"]
                        stage, token, checkpoint = store.db.execute(
                            "SELECT json_extract(state,'$.stage'),json_extract(state,'$.preparation_progress.token'),"
                            "json_extract(state,'$.preparation_progress.stage') FROM runs WHERE id=?",
                            (work["evidence_run"],),
                        ).fetchone()
                        active[key] = stage or "queued"
                        if (
                            recovery_key == key
                            and not stop_reason
                            and token == work["preparation_token"]
                            and checkpoint in _RECOVERED_STAGES[blocked["stage"]]
                        ):
                            finish_recovery()
                    save()
                    last_heartbeat = time.monotonic()
                if stop_reason and not futures:
                    break
        except BaseException:
            runtime.hard_stop.set()
            cancelled.set()
            raise
    progress()
    state["active_workers"] = {}
    if stop_reason or queue or state["assessment_index"] != len(state["shortlist"]):
        pending_reason = next(
            (
                v["reason"]
                for v in state["evidence"].values()
                if v.get("status") == "pending"
            ),
            None,
        )
        raise EvidencePending(
            stop_reason
            or pending_reason
            or "Parallel evidence remains incomplete; continue the saved run."
        )
