from collections import Counter
import copy
import json
import tempfile
import unittest
from unittest.mock import Mock, patch

from broader_vids.evidence.media import EvidencePending
from broader_vids.http import AccessPaused, BudgetExhausted, PublicHttp
from broader_vids.preferences import set_profile
from broader_vids.recommendations.budgets import (
    collection_budget_message,
    increase_request_limit,
    screening_call_limit,
)
from broader_vids.recommendations.collection import (
    collect_eligible_buffer,
    refill_candidates,
)
from broader_vids.recommendations.collection_policy import collection_lane
from broader_vids.recommendations.ranking import rank_slate, screen
from broader_vids.recommendations.relevance import (
    EXECUTED_QUERY_POLICY,
    SCREENING_RELEVANCE_POLICY,
)
from broader_vids.recommendations.engagement import BilibiliVideoUnavailable
from broader_vids.recommendations.reports import candidate_failures
from broader_vids.recommendations.service import create_recommendation
from broader_vids.storage import Store, utc_now
from broader_vids.token_usage import report as token_report
from test_recommendations import candidate, quality


def item(index, lane, likes=100, platform="youtube"):
    result = candidate(index, platform)
    result["origins"] = [
        {
            "family_id": lane,
            "domains": ["mathematics" if lane == "familiar" else "ecology"],
            "new_topic": lane == "exploratory",
        }
    ]
    result["engagement"] = {"views": 1000, "likes": likes}
    return result


class CollectionBatchTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(
            patch("broader_vids.youtube_api.provider_settings", return_value={})
        )
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.store = Store(self.directory.name)
        self.addCleanup(self.store.close)
        self.profile = set_profile(self.store, ["math"])
        self.fetched = []

    def run_data(
        self, candidates, max_requests=320, platform="youtube", *, ranking_policy=None
    ):
        identifier = create_recommendation(
            self.store,
            platform,
            max_requests=max_requests,
            assessment_model="fixture-model",
            reasoning_effort="low",
        )
        run = self.store.get(identifier)
        if ranking_policy is not None:
            run["settings"]["ranking_policy_version"] = ranking_policy
            with self.store.db:
                self.store.db.execute(
                    "UPDATE runs SET settings=? WHERE id=?",
                    (json.dumps(run["settings"]), identifier),
                )
        run["state"].update(phase="enrich", candidate_pool=candidates)
        self.store.save(run)
        return run

    def snapshot(self, http, value):
        if http is not None:
            http.check()
            request = self.store.begin_request(
                http.run["id"], "https://www.youtube.com/watch"
            )
            self.store.end_request(request, "ok")
        self.fetched.append(value["canonical_id"])
        return {
            **value["engagement"],
            "duration_seconds": 300,
            "observed_at": utc_now(),
        }

    def collect(self, run, refill=lambda *args, **kwargs: False, http=None):
        collect_eligible_buffer(
            self.store,
            run,
            http,
            lambda: 100,
            lambda: self.store.save(run),
            refill=refill,
            snapshot_collector=self.snapshot,
        )

    def test_cached_batch_fetches_only_missing_and_expired_snapshots(self):
        values = [item(i, "familiar" if i < 71 else "exploratory") for i in range(100)]
        run = self.run_data(values)
        snapshots = []
        for i, value in enumerate(values[:-1]):
            data = {
                **value["engagement"],
                "duration_seconds": 300,
                "observed_at": utc_now() if i else "2020-01-01T00:00:00Z",
            }
            snapshots.append((value["canonical_id"], json.dumps(data)))
        with self.store.db:
            self.store.db.executemany(
                "INSERT INTO engagement_snapshots VALUES(?,?)", snapshots
            )
        queries = []
        self.store.db.set_trace_callback(
            lambda sql: queries.append(sql)
            if "FROM engagement_snapshots" in sql
            else None
        )
        try:
            collect_eligible_buffer(
                self.store,
                run,
                None,
                lambda: 100,
                lambda: None,
                snapshot_collector=self.snapshot,
            )
        finally:
            self.store.db.set_trace_callback(None)
        self.assertEqual(len(queries), 1)
        self.assertCountEqual(
            self.fetched, [values[i]["canonical_id"] for i in (0, -1)]
        )
        self.assertEqual(len(run["state"]["buffer"]), 100)

    def test_repeated_batches_fill_deficient_lanes_with_their_best_survivors(self):
        familiar = [
            item(i + 1, "familiar", 0 if i < 20 else 100 + i) for i in range(200)
        ]
        exploratory = [
            item(1000 + i, "exploratory", 0 if i < 25 or 29 <= i < 69 else 200 + i)
            for i in range(250)
        ]
        run = self.run_data(
            familiar + exploratory, ranking_policy=EXECUTED_QUERY_POLICY
        )
        self.collect(run)
        state = run["state"]
        self.assertEqual(len(state["buffer"]), 100)
        self.assertEqual(
            state["collection"]["counts"], {"familiar": 71, "exploratory": 29}
        )
        self.assertEqual(
            [h["scanned"] for h in state["collection"]["history"]], [100, 100, 100]
        )
        self.assertEqual(len(self.fetched), 300)
        self.assertEqual(len(set(self.fetched)), 300)
        self.assertNotIn("active", state["collection"])
        selected = {value["canonical_id"] for value in state["buffer"]}
        self.assertTrue(
            all(value["canonical_id"] in selected for value in exploratory[176:185])
        )
        self.assertTrue(
            all(value["canonical_id"] not in selected for value in exploratory[85:176])
        )
        shortlisted, _ = screen(state["buffer"], [], {}, self.profile)
        self.assertEqual(len(shortlisted), 35)
        self.assertEqual(len({v["canonical_id"] for v in shortlisted}), 35)

    def test_relevance_refills_before_inspection_and_preserves_earlier_decisions(self):
        familiar = [item(i + 1, "familiar") for i in range(71)]
        exploratory = [item(200 + i, "exploratory") for i in range(29)]
        scoped = [
            (
                "Showing off the UI of my self-made game",
                "game design",
                "indie game design choices",
            ),
            (
                "Tbilisi walking tour",
                "solo travel",
                "Tbilisi solo travel local markets",
            ),
            (
                "Violent Crimes song cover",
                "violent crime",
                "homicide investigation forensic evidence",
            ),
            (
                "I rebuilt the stealth system after playtesting",
                "game design",
                "game design choices",
            ),
        ]
        for candidate_item, (title, topic, query) in zip(familiar, scoped):
            candidate_item.update(title=title, description="Fixture metadata")
            candidate_item["origins"][0].update(
                source="search", query=query, topic_label=topic, initial_query=None
            )
        exploratory[0]["origins"][0]["source"] = "home"
        home_id = exploratory[0]["canonical_id"]
        ad_id, song_id = (familiar[i]["canonical_id"] for i in (0, 2))
        run = self.run_data(
            familiar + exploratory, ranking_policy=EXECUTED_QUERY_POLICY
        )
        attempts, refill_lanes = [], []

        def worker(prompt, schema, output, images, timeout):
            instructions, raw = prompt.split("\n", 1)
            self.assertIn(
                "That alone does not make it about game design.", instructions
            )
            self.assertIn("even if it does not visit a market", instructions)
            payload = json.loads(raw)
            videos = payload["videos"]
            attempts.append([v["title"] for v in videos])
            if len(attempts) == 1:
                videos = [v for v in videos if v["title"] != scoped[3][0]]
            elif len(attempts) == 2:
                raise EvidencePending(
                    "Worker sign-in expired.", scope="run", category="authentication"
                )
            elif len(attempts) == 4:
                self.assertEqual(
                    list(payload["intents"].values()), [["Song covers", "music covers"]]
                )
            return {
                "videos": [
                    {
                        "index": video["index"],
                        "matches": video["intent_ids"]
                        if len(attempts) == 4
                        or video["title"] in (scoped[1][0], scoped[3][0])
                        else [],
                    }
                    for video in videos
                ]
            }, {"input_tokens": 25, "output_tokens": 10, "cached_input_tokens": 0}

        def refill(store, saved, remaining, save, *, lane):
            refill_lanes.append(lane)
            if refill_lanes.count(lane) > 1:
                return False
            pool = saved["state"]["candidate_pool"]
            by_id = {value["canonical_id"]: value for value in pool}
            promo = by_id[ad_id]["origins"][0]
            by_id[ad_id]["origins"].append({**promo, "rank": 44})
            by_id[home_id]["origins"].append(promo)
            by_id[song_id]["origins"].append(
                {
                    **by_id[song_id]["origins"][0],
                    "topic_label": "Song covers",
                    "query": "music covers",
                }
            )
            pool.append(item(400, "familiar"))
            save()
            return True

        with patch(
            "broader_vids.recommendations.relevance_screening.worker_runner",
            return_value=worker,
        ):
            with self.assertRaisesRegex(EvidencePending, "Worker sign-in expired"):
                self.collect(run, refill)
            saved = self.store.get(run["id"])
            self.assertFalse(saved["state"]["shortlist"])
            self.assertEqual(
                saved["state"]["collection"]["active"]["search_attempts"], 1
            )
            self.assertEqual(saved["state"]["screening_rejections"], {})
            self.assertEqual(
                len(saved["state"]["collection"]["active"]["search_decisions"]), 3
            )
            self.collect(saved, refill)

        self.assertEqual(attempts[1:], [[scoped[3][0]]] * 2 + [[scoped[2][0]]])
        state = saved["state"]
        screened = {value["canonical_id"] for value in state["buffer"]}
        self.assertEqual(len(screened), 100)
        self.assertEqual(
            state["collection"]["counts"], {"familiar": 71, "exploratory": 29}
        )
        self.assertNotIn(ad_id, screened)
        self.assertIn(song_id, screened)
        self.assertNotIn(song_id, state["screening_rejections"])
        by_id = {value["canonical_id"]: value for value in state["buffer"]}
        self.assertEqual([o["source"] for o in by_id[home_id]["origins"]], ["home"])
        self.assertEqual(
            [o["query"] for o in by_id[song_id]["origins"]], ["music covers"]
        )
        self.assertTrue(
            {familiar[1]["canonical_id"], familiar[3]["canonical_id"]} <= screened
        )
        self.assertEqual(state["screening_model_calls"], 4)
        self.assertEqual(len(set(self.fetched)), len(self.fetched))
        shortlist, _ = screen(state["buffer"], [], {}, self.profile)
        self.assertEqual(len(shortlist), 35)
        self.assertTrue(all(entry["search_screened"] for entry in shortlist))
        self.assertEqual(
            len(
                rank_slate(
                    shortlist,
                    {entry["canonical_id"]: quality("fixture") for entry in shortlist},
                    self.profile,
                    saved["settings"]["weights"],
                    ranking_policy_version=saved["settings"]["ranking_policy_version"],
                )
            ),
            10,
        )
        usage = token_report(self.store, run["id"])["report"]
        screening = next(
            stage for stage in usage["stages"] if stage["key"] == "screening"
        )
        self.assertEqual(screening["calls"], 4)
        self.assertEqual(screening["total_tokens"], 105)
        caps = [
            screening_call_limit({**saved["settings"], "max_assessments": cap})
            for cap in range(53)
        ]
        self.assertEqual(caps, sorted(caps))
        self.assertEqual(caps[-1], 16)
        self.assertEqual(
            list((self.store.root / "recommendations" / run["id"]).glob("relevance-*")),
            [],
        )

    def test_fallback_intent_keeps_the_topic_and_uses_the_query_that_ran(self):
        from broader_vids.recommendations.relevance_screening import screen_search_batch

        topic, detailed, fallback = (
            "Linear algebra",
            "线性代数 奇异值分解 图像压缩",
            "线性代数",
        )
        lecture, creator_video, unrelated = [
            item(i, "familiar", platform="bilibili") for i in range(1, 4)
        ]
        lecture["title"] = "线性代数第一讲：向量"
        creator_video["title"] = "线性代数：向量空间"
        unrelated["title"] = "歌曲《线性代数》翻唱"
        for value in (lecture, unrelated):
            value["origins"][0].update(
                source="search",
                topic_label=topic,
                initial_query=detailed,
                query=fallback,
            )
        creator_video["origins"][0].update(
            source="creator_search",
            topic_label=topic,
            query="课程频道",
            seed_query=detailed,
            seed_search_query=fallback,
        )
        lecture["origins"].append(
            {
                "source": "search",
                "topic_label": "Image compression",
                "query": "图像压缩",
                "initial_query": None,
            }
        )
        source = [lecture, creator_video, unrelated]
        run = self.run_data(source, platform="bilibili")
        for policy, expected_query in (
            (EXECUTED_QUERY_POLICY, fallback),
            (SCREENING_RELEVANCE_POLICY, detailed),
        ):
            with self.subTest(policy=policy):
                run["settings"]["ranking_policy_version"] = policy
                active = {"eligible": copy.deepcopy(source)}
                run["state"].update(
                    screening_rejections={}, collection={"search_rejected_intents": {}}
                )

                def worker(prompt, *_):
                    guidance, raw = prompt.split("\n", 1)
                    payload = json.loads(raw)
                    intents = payload["intents"]
                    self.assertCountEqual(
                        intents.values(),
                        [[topic, expected_query], ["Image compression", "图像压缩"]],
                    )
                    if expected_query == fallback:
                        self.assertIn(
                            "A general linear algebra lecture can match", guidance
                        )
                    return {
                        "videos": [
                            {
                                "index": video["index"],
                                "matches": [
                                    key
                                    for key in video["intent_ids"]
                                    if intents[str(key)] == [topic, fallback]
                                    and video["index"] != 2
                                ],
                            }
                            for video in payload["videos"]
                        ]
                    }, None

                admitted = screen_search_batch(
                    self.store, run, active, lambda: 100, lambda: None, runner=worker
                )
                if expected_query == fallback:
                    self.assertEqual(
                        [video["canonical_id"] for video in admitted],
                        [lecture["canonical_id"], creator_video["canonical_id"]],
                    )
                    self.assertEqual(admitted[0]["origins"], [lecture["origins"][0]])
                else:
                    self.assertEqual(admitted, [])
                self.assertEqual(
                    run["state"]["collection"]["search_rejected_intents"][
                        unrelated["canonical_id"]
                    ],
                    [[topic, expected_query]],
                )

    def test_shortlist_uses_checked_prefix_at_cap_and_resumes_classification(self):
        from broader_vids.recommendations.service import enrich_buffer

        candidates = [item(i, "familiar") for i in range(1, 72)] + [
            item(i, "exploratory") for i in range(100, 129)
        ]
        for value in candidates:
            origin = value["origins"][0]
            origin.update(source="search", query=origin["domains"][0])
            value["origins"].append(
                {"source": "creator_archive", "creator_id": "unseeded"}
            )
        run = self.run_data(candidates, max_requests=20, ranking_policy=9)
        calls = []
        dropped = set()

        def runner(prompt, *_):
            self.assertEqual(self.store.request_count(run["id"]), 80)
            videos = json.loads(prompt.split("\n", 1)[1])["videos"]
            calls.append([video["index"] for video in videos])
            if len(calls) == 2:
                raise EvidencePending(
                    "Fixture interruption", scope="run", category="authentication"
                )
            if len(calls) == 1:
                self.assertEqual(len(videos), 50)
                videos = videos[:-1]
                dropped.update(v["title"] for v in videos if v["index"] < 20)
            return {
                "videos": [
                    {
                        "index": row["index"],
                        "matches": row["intent_ids"] if row["index"] >= 25 else [],
                        "uncertain": row["intent_ids"]
                        if 20 <= row["index"] < 25
                        else [],
                    }
                    for row in videos
                ]
            }, None

        def enrich(value):
            enrich_buffer(
                self.store,
                value,
                PublicHttp(self.store, value, anonymous_session=True),
                lambda: 100,
                lambda: self.store.save(value),
            )

        with (
            patch(
                "broader_vids.recommendations.service.collect_snapshot", self.snapshot
            ),
            patch(
                "broader_vids.recommendations.relevance_screening.worker_runner",
                return_value=runner,
            ),
        ):
            with self.assertRaises(BudgetExhausted):
                enrich(run)
            self.assertEqual(len(run["state"]["buffer"]), 20)
            self.assertFalse(calls)
            increase_request_limit(self.store, run["id"], 80)
            with self.assertRaisesRegex(EvidencePending, "Fixture interruption"):
                enrich(self.store.get(run["id"]))
            checkpoint = self.store.get(run["id"])
            state = checkpoint["state"]
            self.assertEqual(len(state["buffer"]), 80)
            self.assertEqual(state["collection"]["stopped_at"], "request_cap")
            self.assertEqual(
                [batch["scanned"] for batch in state["collection"]["history"]], [20, 60]
            )
            self.assertEqual(len(state["collection"]["seen"]), 80)
            self.assertFalse(state["shortlist"])
            enrich(checkpoint)
        self.assertEqual(calls[1:], [[49], [49]])
        self.assertEqual(len(set(self.fetched)), 80)
        self.assertEqual(state["phase"], "assess")
        self.assertEqual(len(state["shortlist"]), 30)
        self.assertEqual(
            sum(item["search_relevance_pending"] for item in state["shortlist"]), 5
        )
        self.assertTrue(
            dropped.isdisjoint(item["title"] for item in state["shortlist"])
        )
        self.assertEqual(len(state["screening_rejections"]), 20)
        self.assertNotIn("shortlist_relevance", state)

    def test_late_relevance_expands_only_for_missing_slots_and_resumes(self):
        from broader_vids.recommendations.service import enrich_buffer

        for rejected, sizes in ((0, [50]), (31, [50, 25, 1]), (70, [50, 25, 1, 25])):
            with self.subTest(rejected=rejected):
                candidates = [
                    item(i, "familiar" if i <= 71 else "exploratory")
                    for i in range(1, 101)
                ]
                for value in candidates:
                    value["origins"][0].update(source="search", query="one query")
                run = self.run_data(candidates)
                calls = []

                def runner(prompt, *_):
                    videos = json.loads(prompt.splitlines()[1])["videos"]
                    calls.append([row["index"] for row in videos])
                    if len(calls) == 2:
                        videos = videos[:-1]
                    if len(calls) == 3 and rejected == 31:
                        raise EvidencePending(
                            "Interrupted", scope="run", category="authentication"
                        )
                    return {
                        "videos": [
                            {
                                "index": row["index"],
                                "matches": row["intent_ids"]
                                if row["index"] >= rejected
                                else [],
                                "uncertain": [],
                            }
                            for row in videos
                        ]
                    }, None

                def enrich(saved):
                    enrich_buffer(
                        self.store,
                        saved,
                        None,
                        lambda: 100,
                        lambda: self.store.save(saved),
                    )

                with (
                    patch(
                        "broader_vids.recommendations.service.collect_snapshot",
                        self.snapshot,
                    ),
                    patch(
                        "broader_vids.recommendations.relevance_screening.worker_runner",
                        return_value=runner,
                    ),
                ):
                    if rejected == 31:
                        with self.assertRaisesRegex(EvidencePending, "Interrupted"):
                            enrich(run)
                        run = self.store.get(run["id"])
                        self.assertEqual(
                            len(
                                run["state"]["shortlist_relevance"]["search_decisions"]
                            ),
                            74,
                        )
                        self.assertEqual(calls[-1], [74])
                    enrich(run)
                state = run["state"]
                self.assertEqual(
                    [len(c) for c in calls], sizes + ([1] if rejected == 31 else [])
                )
                self.assertEqual(len(state["shortlist"]), min(35, 100 - rejected))
                self.assertEqual(state["screening_model_calls"], len(calls))
                summary = state["inspection_summary"]
                self.assertEqual(summary["rejected"], rejected)
                self.assertEqual(summary["considered"] + summary["unchecked"], 100)
                self.assertEqual(summary["target"], {"familiar": 35, "exploratory": 0})
                self.assertEqual(state["relevance_checked"], summary["considered"])
                self.assertEqual(
                    len({i["canonical_id"] for i in state["shortlist"]}),
                    len(state["shortlist"]),
                )
                self.assertTrue(all(i["search_screened"] for i in state["shortlist"]))
                self.assertNotIn("shortlist_relevance", state)
                self.assertEqual(
                    list(
                        (self.store.root / "recommendations" / run["id"]).glob(
                            "relevance-*"
                        )
                    ),
                    [],
                )

    def test_relevance_reserves_assessments_and_fills_gaps_with_confirmed_matches(self):
        from broader_vids.recommendations.relevance_screening import select_shortlist

        candidates = [
            item(i, "familiar" if i < 20 else "exploratory") for i in range(100)
        ]
        for i, value in enumerate(candidates):
            value.update(inspection_priority=100 - i)
            value["origins"][0].update(source="search", query=f"query {i % 7}")
        run = self.run_data(candidates)
        run["settings"]["max_assessments"] = 38
        run["state"].update(
            screening_rejections={}, rejections={}, planning_model_calls=1
        )

        def respond(prompt, *_):
            return {
                "videos": [
                    {
                        "index": row["index"],
                        "matches": row["intent_ids"] if row["index"] >= 10 else [],
                        "uncertain": row["intent_ids"] if row["index"] < 10 else [],
                    }
                    for row in json.loads(prompt.splitlines()[1])["videos"]
                ]
            }, None

        with patch(
            "broader_vids.recommendations.relevance_screening.worker_runner",
            return_value=respond,
        ):
            selected = select_shortlist(
                self.store, run, {"eligible": candidates}, 35, lambda: 60, lambda: None
            )
        summary = run["state"]["inspection_summary"]
        self.assertEqual(summary["target"], {"familiar": 20, "exploratory": 15})
        self.assertEqual(summary["actual"], {"familiar": 10, "exploratory": 25})
        self.assertEqual(
            (summary["stop_reason"], summary["model_calls"], summary["unchecked"]),
            ("screening_allowance", 1, 50),
        )
        self.assertTrue(all(i["search_screened"] for i in selected))

    def test_rediscovered_pending_video_keeps_its_direct_origin_at_creator_cap(self):
        from broader_vids.recommendations.service import execute_recommendation

        archive = {"source": "creator_archive", "seed_search_query": "algebra"}
        direct = {"source": "search", "query": "matrix multiplication"}
        rows = [item(i, "familiar") for i in range(1, 7)]
        for row in rows:
            row.update(creator_id="creator", origins=[archive])
        pending = rows[-1]
        with self.store.db:
            self.store.db.execute(
                "INSERT INTO video_state VALUES(?,?,?,0,0,1,?)",
                (pending["canonical_id"], "youtube", json.dumps(pending), utc_now()),
            )
        by_id = {row["canonical_id"]: row for row in rows}
        by_id[pending["canonical_id"]] = {**pending, "origins": [direct]}
        discovery = self.store.create(
            "youtube",
            {"kind": "discovery"},
            {
                "phase": "finished",
                "candidates": by_id,
            },
        )
        identifier = create_recommendation(
            self.store,
            "youtube",
            discovery_run=discovery,
            assessment_model="fixture-model",
            reasoning_effort="low",
        )
        with patch(
            "broader_vids.recommendations.service.enrich_buffer",
            side_effect=EvidencePending("Stop at metadata boundary."),
        ):
            run = execute_recommendation(self.store, identifier)
        pool = {
            item["canonical_id"]: item["origins"]
            for item in run["state"]["candidate_pool"]
        }
        self.assertEqual(len(pool), 5)
        self.assertEqual(pool[pending["canonical_id"]], [archive, direct])

    def test_cap_between_batches_releases_unexamined_reservations(self):
        queued = [item(i, "exploratory") for i in range(100, 129)]
        run = self.run_data(queued, max_requests=1)
        checked = [item(i, "familiar") for i in range(1, 72)]
        run["state"]["buffer"] = checked
        request = self.store.begin_request(run["id"], "fixture")
        self.store.end_request(request, "ok")
        self.collect(run, http=PublicHttp(self.store, run, anonymous_session=True))

        collection = run["state"]["collection"]
        self.assertEqual(collection["stopped_at"], "request_cap")
        self.assertNotIn("active", collection)
        self.assertEqual(
            set(collection["seen"]), {row["canonical_id"] for row in checked}
        )
        self.assertFalse(self.fetched)

    def test_delayed_metadata_access_denial_takes_priority_over_request_cap(self):
        run = self.run_data(
            [item(100, "exploratory", platform="bilibili")], platform="bilibili"
        )
        run["state"]["buffer"] = [
            item(i, "familiar", platform="bilibili") for i in range(1, 72)
        ]
        worker_pool = Mock(first_error=None)
        worker_pool.get.side_effect = BudgetExhausted(
            "Cap reached.", resource="http_requests"
        )

        def joined(*_):
            worker_pool.first_error = AccessPaused("Bilibili denied the last request.")

        with patch(
            "broader_vids.recommendations.collection_batches.SnapshotPool"
        ) as pool:
            pool.return_value.__enter__.return_value = worker_pool
            pool.return_value.__exit__.side_effect = joined
            with self.assertRaisesRegex(AccessPaused, "denied the last request"):
                self.collect(run)
        self.assertNotIn("stopped_at", run["state"]["collection"])
        self.assertFalse(run["state"]["shortlist"])

    def test_creator_only_cap_leaves_direct_search_and_home_candidates_available(self):
        from broader_vids.recommendations.collection_policy import (
            limit_creator_expansion,
        )

        values = [
            {
                "creator_id": creator,
                "origins": [
                    {"source": "creator_archive", "seed_search_query": "algebra"}
                ],
            }
            for creator in ("a", "b", "c", "d")
            for _ in range(6)
        ]
        independent = [
            {
                "creator_id": "a",
                "origins": [{"source": "creator_archive"}, {"source": source}],
            }
            for source in ("search", "home")
        ]
        unseeded = {"creator_id": "e", "origins": [{"source": "creator_archive"}]}
        result = list(limit_creator_expansion([*values, *independent, unseeded]))
        self.assertEqual(
            Counter(row["creator_id"] for row in result[:-2]), {"a": 4, "b": 4, "c": 4}
        )
        self.assertEqual(
            [value["origins"] for value in result[-2:]],
            [[{"source": "search"}], [{"source": "home"}]],
        )

    def test_relevance_receives_the_selected_part_of_a_bilibili_archive(self):
        from broader_vids.recommendations.relevance_screening import _video

        value = item(1, "familiar", platform="bilibili")
        value.update(part_index=2)
        value["engagement"].update(
            title="Two cities",
            pages=[
                {"page": 1, "part": "Yerevan walking tour"},
                {"page": 2, "part": "Tbilisi walking tour"},
            ],
        )
        video = _video(value, 0, [0])
        self.assertEqual(video["title"], "Two cities")
        self.assertEqual(video["part_title"], "Tbilisi walking tour")

    def test_unavailable_metadata_is_reported_and_replaced_in_the_same_lane(self):
        values = [item(i + 1, "familiar", platform="bilibili") for i in range(71)] + [
            item(i + 200, "exploratory", platform="bilibili") for i in range(30)
        ]
        run = self.run_data(values, platform="bilibili")
        unavailable = values[71]
        original = self.snapshot

        def snapshot(http, value):
            if value["canonical_id"] == unavailable["canonical_id"]:
                error = BilibiliVideoUnavailable(value["video_id"])
                error.attempts = 4
                raise error
            return {
                **original(http, value),
                "coins": 20,
                "favorites": 40,
                "metadata_version": 2,
                "provenance_status": "complete",
            }

        self.snapshot = snapshot
        self.collect(run)
        saved = self.store.get(run["id"])
        self.assertEqual(
            saved["state"]["collection"]["counts"], {"familiar": 71, "exploratory": 29}
        )
        self.assertEqual(len(saved["state"]["buffer"]), 100)
        self.assertNotIn(
            unavailable["canonical_id"],
            {value["canonical_id"] for value in saved["state"]["buffer"]},
        )
        (failure,) = candidate_failures(self.store, saved)
        self.assertEqual(failure["canonical_id"], unavailable["canonical_id"])
        self.assertEqual(failure["metadata_attempts"], 4)
        self.assertEqual(failure["download_outcome"], "not_attempted")
        self.assertEqual(failure["status"], "skipped")
        fetched = list(self.fetched)
        self.collect(saved)
        self.assertEqual(self.fetched, fetched)
        self.assertEqual(candidate_failures(self.store, saved), [failure])

    def test_refill_requests_only_the_missing_lane_and_duplicates_do_not_fill_slots(
        self,
    ):
        initial = [item(i + 1, "familiar") for i in range(71)] + [
            item(i + 200, "exploratory", 0) for i in range(29)
        ]
        run = self.run_data(initial)
        lanes = []
        added = [item(i + 1000, "exploratory", 100 + i) for i in range(100)]

        def refill(store, run, remaining, save, *, lane):
            lanes.append(lane)
            run["state"]["candidate_pool"].extend([*initial[:10], *added])
            save()
            return True

        self.collect(run, refill)
        self.assertEqual(lanes, ["exploratory"])
        self.assertEqual(len(self.fetched), 158)
        selected = {value["canonical_id"] for value in run["state"]["buffer"]}
        self.assertEqual(len(selected), 100)
        self.assertTrue({value["canonical_id"] for value in added[29:58]} <= selected)
        self.assertEqual(
            run["state"]["collection"]["counts"], {"familiar": 71, "exploratory": 29}
        )

    def test_refill_preserves_admitted_lanes_in_continuous_and_reloaded_rounds(self):
        from broader_vids.recommendations.service import enrich_buffer

        for interrupted, offset in ((False, 0), (True, 1000)):
            with self.subTest(interrupted=interrupted):
                familiar = [item(offset + i, "familiar") for i in range(1, 71)]
                exploratory = [item(offset + i, "exploratory") for i in range(100, 129)]
                run = self.run_data(familiar + exploratory)
                discovered = item(offset + 71, "familiar")
                known_ids = {value["canonical_id"] for value in exploratory[:5]}

                def refill(store, value, remaining, save, *, lane):
                    self.assertEqual(lane, "familiar")
                    pool = value["state"]["candidate_pool"]
                    for candidate in pool:
                        if candidate["canonical_id"] in known_ids:
                            candidate["origins"].extend(discovered["origins"])
                    pool.append(discovered)
                    save()
                    return True

                if interrupted:
                    with self.assertRaises(EvidencePending):
                        self.collect(
                            run,
                            refill=Mock(side_effect=EvidencePending("Stop at refill.")),
                        )
                    run = self.store.get(run["id"])
                self.collect(run, refill=refill)
                state = run["state"]
                self.assertEqual(len(state["buffer"]), 100)
                self.assertEqual(
                    state["collection"]["counts"], {"familiar": 71, "exploratory": 29}
                )
                self.assertTrue(all(len(i["origins"]) == 1 for i in state["buffer"]))
                self.assertEqual(
                    sum(len(i["origins"]) == 2 for i in state["candidate_pool"]), 5
                )
                with patch(
                    "broader_vids.recommendations.service.screen", wraps=screen
                ) as rank:
                    enrich_buffer(
                        self.store, run, None, lambda: 100, lambda: self.store.save(run)
                    )
                self.assertEqual(
                    sum(len(i["origins"]) == 2 for i in rank.call_args.args[0]), 5
                )
                self.assertTrue(all(len(i["origins"]) == 1 for i in state["buffer"]))

    def test_final_missing_slot_only_fetches_a_small_ranked_batch(self):
        qualified = [item(i, "familiar") for i in range(1, 71)] + [
            item(i, "exploratory") for i in range(100, 129)
        ]
        remaining = [item(i, "familiar", i) for i in range(200, 300)]
        run = self.run_data(remaining)
        run["state"]["buffer"] = qualified
        self.collect(run, http=PublicHttp(self.store, run, anonymous_session=True))

        self.assertEqual(self.store.request_count(run["id"]), 2)
        self.assertEqual(
            run["state"]["buffer"][-1]["canonical_id"], remaining[1]["canonical_id"]
        )
        self.assertEqual(
            run["state"]["collection"]["counts"], {"familiar": 71, "exploratory": 29}
        )

    def test_request_pause_keeps_partial_batch_and_resume_does_not_fetch_processed_items(
        self,
    ):
        values = [item(i + 1, "familiar") for i in range(71)] + [
            item(i + 200, "exploratory") for i in range(29)
        ]
        run = self.run_data(
            values, max_requests=20, ranking_policy=EXECUTED_QUERY_POLICY
        )
        with self.assertRaises(BudgetExhausted):
            self.collect(run, http=PublicHttp(self.store, run, anonymous_session=True))
        saved = copy.deepcopy(self.store.get(run["id"]))
        self.assertEqual(saved["state"]["collection"]["active"]["index"], 20)
        self.assertEqual(saved["state"]["buffer"], [])
        increase_request_limit(self.store, run["id"], 160)
        resumed = self.store.get(run["id"])
        self.assertEqual(resumed["state"], saved["state"])
        self.collect(
            resumed, http=PublicHttp(self.store, resumed, anonymous_session=True)
        )
        self.assertEqual(len(resumed["state"]["buffer"]), 100)
        self.assertEqual(len(set(self.fetched)), 100)
        self.assertEqual(len(self.fetched), 100)
        self.assertEqual(self.store.request_count(run["id"]), 100)
        self.assertNotIn("active", resumed["state"]["collection"])

    def test_source_exhaustion_does_not_replace_missing_exploration_with_familiar_videos(
        self,
    ):
        values = [item(i + 1, "familiar") for i in range(200)] + [
            item(i + 1000, "exploratory") for i in range(10)
        ]
        run = self.run_data(values)

        def exhausted(*args, **kwargs):
            self.assertEqual(kwargs["lane"], "exploratory")
            self.assertEqual(len(self.fetched), 81)
            return False

        self.collect(run, refill=exhausted)
        self.assertEqual(run["state"]["collection"]["stopped_at"], "sources_exhausted")
        self.assertEqual(len(run["state"]["buffer"]), 81)
        self.assertEqual(
            run["state"]["collection"]["counts"], {"familiar": 71, "exploratory": 10}
        )
        self.assertEqual(run["state"]["shortlist"], [])
        self.assertEqual(
            Counter(
                collection_lane(value, self.profile) for value in run["state"]["buffer"]
            )["familiar"],
            71,
        )

    def test_bilibili_refill_never_reuses_authenticated_metadata_cookies(self):
        source = self.store.create("bilibili", {"kind": "discovery"}, {"plan": []})
        identifier = create_recommendation(
            self.store,
            "bilibili",
            assessment_model="fixture-model",
            reasoning_effort="low",
        )
        run = self.store.get(identifier)
        run["state"].update(
            discovery_run=source,
            candidate_pool=[],
            refill_tasks=[{"query": "数学", "done": False, "page": 2}],
        )
        visitor = Mock(cookies={"SESSDATA": "private-test-value"})
        provider = Mock()
        provider.search.side_effect = ValueError("End isolated request test")
        with (
            patch("broader_vids.recommendations.collection.PublicHttp") as factory,
            patch(
                "broader_vids.discovery.sources.BilibiliDiscovery",
                return_value=provider,
            ),
        ):
            with self.assertRaisesRegex(ValueError, "End isolated request test"):
                refill_candidates(
                    self.store, run, lambda: 60, lambda: None, visitor_session=visitor
                )
        self.assertNotIn("cookie_jar", factory.call_args.kwargs)

    def test_targeted_continuation_keeps_attribution_and_stops_repeated_cursor(self):
        plans = [
            {
                "query": "algebra",
                "family_id": "familiar",
                "domains": ["mathematics"],
                "new_topic": False,
            },
            {
                "query": "ecology",
                "family_id": "exploratory",
                "domains": ["ecology"],
                "new_topic": True,
            },
        ]
        source = self.store.create(
            "youtube",
            {"kind": "discovery", "buffer_limit": 1000},
            {
                "client_version": "fixture",
                "candidates": {},
                "creators": {},
                "plan": plans,
                "pages": [
                    {
                        **p,
                        "source": "search",
                        "continuation": p["family_id"] + "-cursor",
                    }
                    for p in plans
                ],
            },
        )
        run = self.run_data([])
        run["state"]["discovery_run"] = source
        visitor = PublicHttp(self.store, run, anonymous_session=True)
        provider = Mock()
        provider.search.return_value = (
            [item(1001, "exploratory")],
            "exploratory-cursor",
        )
        with (
            patch(
                "broader_vids.recommendations.collection.PublicHttp",
                return_value=Mock(last_receipt={}),
            ) as factory,
            patch(
                "broader_vids.discovery.sources.YouTubeDiscovery", return_value=provider
            ),
        ):
            self.assertTrue(
                refill_candidates(
                    self.store,
                    run,
                    lambda: 100,
                    lambda: self.store.save(run),
                    lane="exploratory",
                    visitor_session=visitor,
                )
            )
            self.assertFalse(
                refill_candidates(
                    self.store,
                    run,
                    lambda: 100,
                    lambda: self.store.save(run),
                    lane="exploratory",
                )
            )
        self.assertIs(factory.call_args.kwargs["cookie_jar"], visitor.cookies)
        self.assertIs(factory.call_args.kwargs["clock"], visitor.clock)
        provider.search.assert_called_once_with(
            "ecology", "fixture", "exploratory-cursor"
        )
        origin = run["state"]["candidate_pool"][0]["origins"][-1]
        self.assertTrue(origin["new_topic"])
        self.assertEqual(origin["family_id"], "exploratory")
        run["state"]["refill_tasks"] = None
        provider.reset_mock()
        provider.search.side_effect = [
            ([item(1002, "exploratory")], "next-cursor"),
            ([item(1002, "exploratory")], "third-cursor"),
        ]
        with (
            patch(
                "broader_vids.recommendations.collection.PublicHttp",
                return_value=Mock(last_receipt={}),
            ),
            patch(
                "broader_vids.discovery.sources.YouTubeDiscovery", return_value=provider
            ),
        ):
            for expected in (True, True, False):
                self.assertEqual(
                    refill_candidates(
                        self.store,
                        run,
                        lambda: 100,
                        lambda: self.store.save(run),
                        lane="exploratory",
                    ),
                    expected,
                )
        self.assertEqual(provider.search.call_count, 2)

    def test_more_than_320_requests_resumes_the_next_batch_without_relaxing_balance(
        self,
    ):
        familiar = [item(i + 1, "familiar") for i in range(71)]
        exploratory = [
            item(i + 1000, "exploratory", 100 + i if 109 <= i < 129 or i >= 229 else 0)
            for i in range(329)
        ]
        run = self.run_data(
            familiar + exploratory, ranking_policy=EXECUTED_QUERY_POLICY
        )
        with self.assertRaises(BudgetExhausted):
            self.collect(run, http=PublicHttp(self.store, run, anonymous_session=True))
        self.assertEqual(self.store.request_count(run["id"]), 320)
        self.assertEqual(run["state"]["collection"]["batches_completed"], 3)
        self.assertEqual(
            run["state"]["collection"]["counts"], {"familiar": 71, "exploratory": 20}
        )
        self.assertEqual(run["state"]["collection"]["active"]["index"], 20)
        self.assertIn(
            "In the unfinished batch, 20 passed metadata checks. "
            "Admission to the pool is pending.",
            collection_budget_message(self.store, run),
        )
        self.assertEqual(run["state"]["shortlist"], [])
        max_limit_run = {**run, "settings": {**run["settings"], "max_requests": 1000}}
        with patch.object(self.store, "request_count", return_value=1000):
            at_maximum = collection_budget_message(self.store, max_limit_run)
        self.assertIn(
            "The round reached the maximum metadata request limit.", at_maximum
        )
        self.assertNotIn("Increase --max-requests", at_maximum)
        increase_request_limit(self.store, run["id"], 500)
        resumed = self.store.get(run["id"])
        self.collect(
            resumed, http=PublicHttp(self.store, resumed, anonymous_session=True)
        )
        self.assertEqual(
            resumed["state"]["collection"]["counts"],
            {"familiar": 71, "exploratory": 29},
        )
        self.assertEqual(resumed["state"]["collection"]["batches_completed"], 4)
        self.assertEqual(self.store.request_count(run["id"]), 400)
        self.assertEqual(len(set(self.fetched)), len(self.fetched))
        self.assertNotIn("active", resumed["state"]["collection"])
