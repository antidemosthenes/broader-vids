from collections import Counter
import copy
import json
import tempfile
import unittest
from unittest.mock import Mock, patch

from broader_vids.evidence.media import EvidencePending
from broader_vids.http import BudgetExhausted, PublicHttp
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
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.store = Store(self.directory.name)
        self.addCleanup(self.store.close)
        self.profile = set_profile(self.store, ["math"])
        self.fetched = []

    def run_data(self, candidates, max_requests=320, platform="youtube"):
        identifier = create_recommendation(
            self.store,
            platform,
            max_requests=max_requests,
            assessment_model="fixture-model",
            reasoning_effort="low",
        )
        run = self.store.get(identifier)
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

    def test_repeated_batches_fill_deficient_lanes_with_their_best_survivors(self):
        familiar = [
            item(i + 1, "familiar", 0 if i < 20 else 100 + i) for i in range(200)
        ]
        exploratory = [
            item(1000 + i, "exploratory", 0 if i < 25 or 29 <= i < 69 else 200 + i)
            for i in range(250)
        ]
        run = self.run_data(familiar + exploratory)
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
        run = self.run_data(familiar + exploratory)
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
        from broader_vids.recommendations.relevance import SCREENING_RELEVANCE_POLICY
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
            (run["settings"]["ranking_policy_version"], fallback),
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
        self.assertEqual(len(self.fetched), 200)
        selected = {value["canonical_id"] for value in run["state"]["buffer"]}
        self.assertEqual(len(selected), 100)
        self.assertTrue({value["canonical_id"] for value in added[-29:]} <= selected)
        self.assertEqual(
            run["state"]["collection"]["counts"], {"familiar": 71, "exploratory": 29}
        )

    def test_request_pause_keeps_partial_batch_and_resume_does_not_fetch_processed_items(
        self,
    ):
        values = [item(i + 1, "familiar") for i in range(71)] + [
            item(i + 200, "exploratory") for i in range(29)
        ]
        run = self.run_data(values, max_requests=20)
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
        with self.assertRaisesRegex(EvidencePending, "0 familiar and 19 exploratory"):
            self.collect(run)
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
        run = self.run_data(familiar + exploratory)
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
