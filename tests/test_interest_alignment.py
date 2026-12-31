import copy
import json
import tempfile
import unittest
from unittest.mock import patch

from broader_vids.http import BudgetExhausted
from broader_vids.learning.alignment import (
    ALIGNMENT_VERSION,
    aligned_items,
    fingerprint,
    prepare_alignment,
)
from broader_vids.learning.features import capture, interest_prior, affinity_features
from broader_vids.learning.scoped import group_key, interest_prediction
from broader_vids.storage import Store
from broader_vids.token_usage import report
from test_recommendations import candidate


class InterestAlignmentTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.store = Store(self.directory.name)

    def tearDown(self):
        self.store.close()
        self.directory.cleanup()

    def create_run(
        self, records, *, interests=None, overrides=None, platform="youtube"
    ):
        interests = interests or ["crime", "math"]
        items, evidence = [], {}
        for index, topic, broad, domains in records:
            item = candidate(index, platform)
            item.update(
                title=topic,
                domains=domains,
                origins=[{"family_id": f"family-{index}", "domains": domains}],
            )
            items.append(item)
            evidence[item["canonical_id"]] = {
                "quality": 75,
                "duration_seconds": 900,
                "evidence_run": f"evidence-{index}",
                "summary": f"Evidence about {topic}.",
                "topics": {"specific": [topic], "broad": [broad]},
            }
        settings = {
            "kind": "recommendation",
            "interest_alignment_version": ALIGNMENT_VERSION,
            "worker_host": "codex",
            "assessment_model": "fixture-model",
            "reasoning_effort": "low",
            "max_assessments": 52,
            "profile": {"interests": interests},
            **(overrides or {}),
        }
        state = {
            "shortlist": items,
            "evidence": evidence,
            "model_calls": 0,
            "alignment_model_calls": 0,
            "planning_model_calls": 0,
        }
        run_id = self.store.create(platform, settings, state)
        return self.store.get(run_id)

    def prepare(self, run, runner, remaining=lambda: 30):
        prepare_alignment(
            self.store,
            run,
            lambda: self.store.save(run),
            remaining,
            runner=runner,
        )

    @staticmethod
    def response_for(prompt, *, confidence="high"):
        request = json.loads(prompt.split("\n", 1)[1])
        videos = request["videos"]
        output = []
        for video in videos:
            is_crime = "art crime" in video["summary"].lower()
            output.append(
                {
                    "canonical_id": video["canonical_id"],
                    "matches": ["crime"] if is_crime else [],
                    "confidence": confidence,
                    "rationale": "The assessed content supports this match.",
                }
            )
        travel = [
            {"canonical_id": video["canonical_id"], "travel_destinations": []}
            for video in videos
            if video.get("classify_travel")
        ]
        return {"videos": output, **({"destinations": travel} if travel else {})}

    def test_topic_reference_limits(self):
        from broader_vids.learning.topic_references import index_topics, references

        compiled = index_topics(
            {
                "corrections": {
                    i: ["游戏设计", f"游戏宣传 {i}", "x" * 180] for i in range(100)
                }
            }
        )
        item = {"topics": {"specific": ["游戏设计"]}, "title": "", "summary": ""}
        refs = references(compiled, {str(i): item for i in range(35)})
        self.assertEqual(len(refs["choices"]["0"]), 5)
        self.assertEqual(len(refs["sample_ids"]["0"]), 3)
        self.assertLessEqual(len(refs["examples"]), 12)
        self.assertLessEqual(
            len(json.dumps(refs, ensure_ascii=False, separators=(",", ":"))), 5960
        )

    def test_topic_mapping_uses_one_text_batch_and_keeps_raw_labels(self):
        from broader_vids.learning.topic_references import mappings

        run = self.create_run([(1, "Game design", "gaming", [])])
        run["state"]["learning_snapshot"] = {"id": "fixture"}
        key = run["state"]["shortlist"][0]["canonical_id"]
        model = {
            "structured": {
                "corrections": {
                    "private-id": [
                        "game design",
                        "game promotion",
                        "Showcases a new release.",
                    ]
                }
            }
        }

        def runner(prompt, schema, output, images, timeout):
            self.assertFalse(images)
            self.assertNotIn("private-id", prompt)
            refs = json.loads(prompt.split("\n", 1)[1])["topic_refs"]
            self.assertEqual(refs["labels"], ["game promotion"])
            row = dict(
                canonical_id=key,
                topic="game promotion",
                confidence="high",
                rationale="Showcase",
            )
            for invalid in (
                [row, row],
                [dict(row, topic="unseen")],
                [dict(row, confidence="low")],
                [dict(row, canonical_id="unknown")],
            ):
                self.assertFalse(
                    mappings({"topic_mappings": invalid}, refs, {key: None})
                )
            return {**self.response_for(prompt), "topic_mappings": [row]}, None

        with patch(
            "broader_vids.recommendations.learning_snapshot.round_learning",
            return_value=model,
        ):
            self.prepare(run, runner)
            self.prepare(run, runner)
        self.assertEqual(run["state"]["alignment_model_calls"], 1)
        item = aligned_items(run, run["state"]["shortlist"])[0]
        features = capture(item, run["state"]["evidence"][key])
        self.assertEqual(features["topics"], ["game promotion"])
        self.assertEqual(features["content_topics"], ["game design"])

    def test_content_alignment_preserves_evidence_and_scoped_precedence(self):
        run = self.create_run(
            [
                (1, "Art crime investigation", "Art crime", ["crime"]),
                (2, "Art history overview", "Art history", ["art history"]),
                (3, "Art history without broad label", "", ["crime"]),
            ]
        )
        calls = []

        def runner(prompt, *_args):
            calls.append(prompt)
            return self.response_for(prompt), {
                "input_tokens": 120,
                "output_tokens": 20,
                "cached_input_tokens": 0,
            }

        self.prepare(run, runner)
        self.assertEqual(len(calls), 1)
        self.assertEqual(run["state"]["model_calls"], 0)
        self.assertEqual(run["state"]["alignment_model_calls"], 1)
        self.assertEqual(
            run["state"]["interest_alignment"]["records"]["youtube:0000000001A"][
                "matches"
            ],
            ["crime"],
        )

        items = aligned_items(run, run["state"]["shortlist"])
        aligned = capture(items[0], run["state"]["evidence"][items[0]["canonical_id"]])
        unrelated = capture(
            items[1], run["state"]["evidence"][items[1]["canonical_id"]]
        )
        self.assertEqual(aligned["domains"], ["crime"])
        self.assertEqual(aligned["content_domains"], ["art crime"])
        self.assertEqual(interest_prior(aligned, run["settings"]["profile"]), 0.75)
        self.assertEqual(interest_prior(unrelated, run["settings"]["profile"]), 0.35)

        uncertain = capture(
            items[2], run["state"]["evidence"][items[2]["canonical_id"]]
        )
        self.assertEqual(uncertain["domains"], [])
        self.assertEqual(interest_prior(uncertain, run["settings"]["profile"]), 0.5)

        self.assertIn("domain:crime", affinity_features(aligned))
        self.assertIn("domain:art crime", affinity_features(aligned))
        raw_subject = interest_prediction(
            aligned,
            0.75,
            {"groups": {"domain_interest": {group_key("art crime"): {"mean": 0.1}}}},
        )
        self.assertEqual(raw_subject["probability"], 0.1)

        video_id = aligned["canonical_id"]
        prediction = interest_prediction(
            aligned,
            0.5,
            {
                "groups": {
                    "domain_interest": {group_key("crime"): {"mean": 0.8}},
                    "topic_interest": {
                        group_key("art crime investigation"): {"mean": 0.2}
                    },
                    "depth": {
                        group_key("art crime investigation", "intermediate"): {
                            "mean": 0.1,
                            "observations": 1,
                        }
                    },
                },
                "video_levels": {video_id: "intermediate"},
                "depth_models": {},
            },
        )
        self.assertEqual(prediction["scope"], "topic_interest")
        self.assertEqual(prediction["matches"], ["art crime investigation"])
        self.assertAlmostEqual(prediction["depth"]["suitability"], 0.1)
        self.assertAlmostEqual(prediction["probability"], 0.0270270270)

        usage = next(
            stage
            for stage in report(self.store, run["id"])["report"]["stages"]
            if stage["key"] == "alignment"
        )
        self.assertEqual(usage["calls"], 1)
        self.assertEqual(usage["input_tokens"], 120)
        self.assertEqual(usage["output_tokens"], 20)

    def test_subject_relevance_does_not_require_a_confirmed_crime(self):
        run = self.create_run(
            [
                (
                    1,
                    "Suspected animal poisoning investigation",
                    "Community safety",
                    ["animals"],
                ),
                (2, "Pet care with a brief poisoning warning", "Pet care", ["crime"]),
                (
                    3,
                    "Unsolved murder investigation",
                    "Historical investigations",
                    ["history"],
                ),
            ]
        )
        keys = [item["canonical_id"] for item in run["state"]["shortlist"]]
        run["state"]["evidence"][keys[0]]["summary"] = (
            "Investigates suspected animal poisoning with surveillance and testing requests. The allegation remains unverified."
        )
        evidence = copy.deepcopy(run["state"]["evidence"])
        calls = []

        def runner(prompt, *_args):
            instructions, raw = prompt.split("\n", 1)
            self.assertIn("A confirmed offense is not required.", instructions)
            self.assertIn(
                "A pet-care video that briefly mentions possible poisoning need not match crime.",
                instructions,
            )
            self.assertIn(
                "Confidence measures topic relevance, not the probability that an allegation is true.",
                instructions,
            )
            self.assertIn(
                "Preserve uncertainty about allegations in the rationale.", instructions
            )
            self.assertEqual(len(json.loads(raw)["videos"]), 3)
            calls.append(True)
            return {
                "videos": [
                    {
                        "canonical_id": key,
                        "matches": ["crime"] if index != 1 else [],
                        "confidence": "high",
                        "rationale": rationale,
                    }
                    for index, (key, rationale) in enumerate(
                        zip(
                            keys,
                            [
                                "The central subject is a suspected poisoning investigation. The allegation remains unverified.",
                                "Animal care is central. Possible poisoning is mentioned only briefly.",
                                "The central subject is an unresolved murder investigation.",
                            ],
                        )
                    )
                ],
                "destinations": [
                    {"canonical_id": key, "travel_destinations": []} for key in keys
                ],
            }, None

        self.prepare(run, runner)
        self.assertEqual(len(calls), 1)
        self.assertEqual(run["state"]["evidence"], evidence)
        items = aligned_items(run, run["state"]["shortlist"])
        matches = [
            capture(item, evidence[item["canonical_id"]])["domains"] for item in items
        ]
        self.assertEqual(matches, [["crime"], ["pet care"], ["crime"]])
        self.assertEqual(run["state"]["model_calls"], 0)
        self.assertEqual(run["state"]["alignment_model_calls"], 1)
        self.assertEqual(
            list((self.store.root / "recommendations" / run["id"]).glob("alignment-*")),
            [],
        )

    def test_partial_output_retries_only_unresolved_and_low_confidence_is_ignored(self):
        run = self.create_run(
            [
                (1, "Art crime one", "Art crime", ["crime"]),
                (2, "Art crime two", "Art crime", ["crime"]),
                (3, "Art history", "Art history", ["art history"]),
            ]
        )
        keys = [item["canonical_id"] for item in run["state"]["shortlist"]]
        prompts = []

        def runner(prompt, *_args):
            prompts.append(prompt)
            request = json.loads(prompt.split("\n", 1)[1])
            pending = request["videos"]
            if len(prompts) == 1:
                response = {
                    "videos": [
                        {
                            "canonical_id": keys[0],
                            "matches": ["crime"],
                            "confidence": "high",
                            "rationale": "Clear content match.",
                        },
                        {
                            "canonical_id": keys[1],
                            "matches": ["not an interest"],
                            "confidence": "high",
                            "rationale": "Invalid interest must be retried.",
                        },
                        {
                            "canonical_id": "youtube:9999999999A",
                            "matches": [],
                            "confidence": "high",
                            "rationale": "Unknown identifier is ignored.",
                        },
                    ]
                }
            else:
                self.assertEqual(
                    {video["canonical_id"] for video in pending}, set(keys[1:])
                )
                response = {
                    "videos": [
                        {
                            "canonical_id": keys[1],
                            "matches": ["crime"],
                            "confidence": "high",
                            "rationale": "Clear content match.",
                        },
                        {
                            "canonical_id": keys[2],
                            "matches": ["crime"],
                            "confidence": "low",
                            "rationale": "Uncertain match is not applied.",
                        },
                    ]
                }
            response["destinations"] = [
                {"canonical_id": video["canonical_id"], "travel_destinations": []}
                for video in pending
                if video.get("classify_travel")
            ]
            return response, None

        self.prepare(run, runner)
        alignment = run["state"]["interest_alignment"]
        self.assertEqual(len(prompts), 2)
        self.assertEqual(alignment["attempts"][0]["status"], "partial")
        self.assertEqual(alignment["attempts"][1]["status"], "completed")
        self.assertEqual(alignment["records"][keys[0]]["matches"], ["crime"])
        self.assertEqual(alignment["records"][keys[1]]["matches"], ["crime"])
        self.assertEqual(alignment["records"][keys[2]]["matches"], [])
        self.assertEqual(alignment["records"][keys[2]]["confidence"], "low")
        self.assertEqual(run["state"]["alignment_warnings"][0]["canonical_id"], keys[2])
        low_confidence_item = aligned_items(run, run["state"]["shortlist"])[2]
        low_confidence_features = capture(
            low_confidence_item, run["state"]["evidence"][keys[2]]
        )
        self.assertEqual(low_confidence_features["domains"], ["art history"])
        self.assertEqual(
            interest_prior(low_confidence_features, run["settings"]["profile"]), 0.35
        )

        exhausted = self.create_run(
            [(4, "Art crime unresolved", "Art crime", ["crime"])]
        )
        retry_calls = []

        def invalid_runner(prompt, *_args):
            retry_calls.append(prompt)
            request = json.loads(prompt.split("\n", 1)[1])
            key = request["videos"][0]["canonical_id"]
            return {
                "videos": [
                    {
                        "canonical_id": key,
                        "matches": ["not an interest"],
                        "confidence": "high",
                        "rationale": "Invalid interest remains unresolved.",
                    }
                ]
            }, None

        self.prepare(exhausted, invalid_runner)
        attempts = exhausted["state"]["interest_alignment"]["attempts"]
        self.assertEqual(len(retry_calls), 4)
        self.assertEqual(len(attempts), 4)
        self.assertEqual(attempts[-1]["number"], 4)
        self.assertNotIn(
            "youtube:0000000004A",
            exhausted["state"]["interest_alignment"]["records"],
        )

    def test_search_relevance_checks_original_intent_and_keeps_independent_sources(
        self,
    ):
        from broader_vids.policy import Policy
        from broader_vids.recommendations.ranking import rank_slate
        from broader_vids.recommendations.relevance import (
            RELEVANCE_RANKING_POLICY,
            verified_origins,
        )

        run = self.create_run(
            [
                (1, '"Violent Crimes" from an Alternate Universe', "Music", ["crime"]),
                (2, "Murder investigation", "Criminal investigation", ["crime"]),
                (3, "Other cover of Violent Crimes", "Music", ["crime"]),
                (4, "An unverified candidate", "Music", ["crime"]),
            ]
        )
        items = run["state"]["shortlist"]
        search = {
            "source": "search",
            "query": "violent crime",
            "initial_query": "homicide investigation forensic evidence",
            "topic_label": "Violent crime",
            "domains": ["crime"],
            "node_id": "crime-node",
        }
        for item in items:
            item.update(origins=[search], engagement_score={"score": 60})
        items[1]["origins"] = [
            {
                "source": "creator_archive",
                "query": "A creator",
                "seed_query": search["initial_query"],
                "topic_label": search["topic_label"],
                "node_id": "crime-node",
            },
            {"source": "search", "query": "road trips", "node_id": "travel-node"},
        ]
        items[2]["origins"].append({"source": "home"})
        ids = [item["canonical_id"] for item in items]
        calls = []

        def runner(prompt, *_args):
            data = json.loads(prompt.split("\n", 1)[1])
            calls.append(data)
            if len(calls) == 1:
                self.assertEqual(
                    data["videos"][0]["search_intents"],
                    [["Violent crime", "homicide investigation forensic evidence"]],
                )
                self.assertEqual(
                    data["videos"][1]["search_intents"][0],
                    data["videos"][0]["search_intents"][0],
                )
            result = self.response_for(prompt)
            result["search_relevance"] = [
                {
                    "canonical_id": video["canonical_id"],
                    "search_matches": match,
                }
                for video in data["videos"]
                if video.get("search_intents")
                for match in [
                    {ids[0]: [], ids[1]: [0], ids[2]: [], ids[3]: [99]}[
                        video["canonical_id"]
                    ]
                ]
            ]
            if len(calls) == 1:
                result["videos"][1]["matches"] = ["crime"]
            return result, None

        self.prepare(run, runner)
        self.assertEqual(len(calls), 4)
        self.assertEqual([v["canonical_id"] for v in calls[-1]["videos"]], [ids[3]])
        records = aligned_items(run, items)
        rejections = {}
        ranked = rank_slate(
            records,
            run["state"]["evidence"],
            run["settings"]["profile"],
            Policy().weights,
            ranking_policy_version=RELEVANCE_RANKING_POLICY,
            relevance_rejections=rejections,
        )
        self.assertEqual(set(rejections), {ids[0], ids[3]})
        self.assertEqual(rejections[ids[0]], "search_not_relevant")
        self.assertEqual(rejections[ids[3]], "search_relevance_unverified")
        self.assertEqual([r["canonical_id"] for r in ranked], [ids[1], ids[2]])
        self.assertEqual([r["related"] for r in ranked], [True, False])
        self.assertEqual(
            [r["node_id"] for r in verified_origins(ranked[0])], ["crime-node"]
        )
        self.assertEqual(verified_origins(ranked[1]), [{"source": "home"}])
        observation = dict(
            run["state"]["evidence"][ids[2]], topics={"broad": ["Music"]}
        )
        features = capture(ranked[1], observation)
        prior = {
            "groups": {"topic_interest": {group_key("Violent crime"): {"mean": 0.99}}}
        }
        self.assertEqual(features["topics"], [])
        self.assertEqual(
            interest_prediction(features, 0.35, prior)["probability"], 0.35
        )
        before = fingerprint(
            items[0], run["state"]["evidence"][ids[0]], run["settings"]
        )
        items[0]["origins"] = [{**search, "initial_query": "music production"}]
        self.assertNotEqual(
            before,
            fingerprint(items[0], run["state"]["evidence"][ids[0]], run["settings"]),
        )
        self.assertNotIn("interest_alignment", aligned_items(run, [items[0]])[0])

    def test_only_unresolved_shortlist_matches_use_assessed_content(self):
        from broader_vids.policy import Policy
        from broader_vids.recommendations.ranking import rank_slate
        from broader_vids.recommendations.relevance import SHORTLIST_RELEVANCE_POLICY

        run = self.create_run(
            [
                (1, "Algebra lecture", "Mathematics", ["math"]),
                (2, "Matrix examples", "Mathematics", ["math"]),
                (3, "Song about numbers", "Music", ["math"]),
            ],
            overrides={"ranking_policy_version": SHORTLIST_RELEVANCE_POLICY},
        )
        items = run["state"]["shortlist"]
        for index, item in enumerate(items):
            item.update(
                origins=[
                    {
                        "source": "search",
                        "topic_label": "Algebra",
                        "query": "algebra",
                        "initial_query": "algebra matrix decomposition",
                    }
                ],
                search_screened=index == 0,
                search_relevance_pending=index != 0,
                engagement_score={"score": 60},
            )
        ids = [item["canonical_id"] for item in items]

        def runner(prompt, *_):
            videos = json.loads(prompt.split("\n", 1)[1])["videos"]
            self.assertNotIn("search_intents", videos[0])
            for video in videos[1:]:
                self.assertEqual(video["search_intents"], [["Algebra", "algebra"]])
            result = self.response_for(prompt)
            result["search_relevance"] = [
                {"canonical_id": ids[1], "search_matches": [0]},
                {"canonical_id": ids[2], "search_matches": []},
            ]
            return result, None

        self.prepare(run, runner)
        for confirmed, expected in ((True, ids[:2]), (False, ids[:1])):
            if not confirmed:
                run["state"]["interest_alignment"]["records"][ids[1]].pop(
                    "search_matches"
                )
            results = rank_slate(
                aligned_items(run, items),
                run["state"]["evidence"],
                run["settings"]["profile"],
                Policy().weights,
                ranking_policy_version=SHORTLIST_RELEVANCE_POLICY,
            )
            self.assertCountEqual([row["canonical_id"] for row in results], expected)

    def test_legacy_discovery_and_carryover_recover_their_own_search_intents(self):
        from broader_vids.recommendations.relevance import (
            restore_search_intents,
            search_intents,
        )

        def discovery(original, executed):
            return self.store.create(
                "youtube",
                {"kind": "discovery"},
                {
                    "plan": [
                        {
                            "family_id": "crime-node",
                            "query": executed,
                            "initial_query": original,
                        }
                    ],
                    "creators": {
                        "channel": {
                            "family_id": "crime-node",
                            "seed_query": original,
                        }
                    },
                },
            )

        old = discovery("homicide forensic evidence", "violent crime")
        new = discovery("robbery investigation", "crime history")
        receipt = {"request_id": self.store.begin_request(old, "fixture")}
        item = candidate(1)
        item["origins"] = [
            {
                "source": "search",
                "family_id": "crime-node",
                "query": "crime history",
                "topic_label": "Violent crime",
            }
        ]
        carryover = candidate(2)
        carryover.update(
            carryover=True,
            origins=[
                {
                    "source": "creator_archive",
                    "family_id": "crime-node",
                    "creator_id": "channel",
                    "query": "Channel name",
                    "topic_label": "Violent crime",
                    "receipt": receipt,
                }
            ],
        )
        restore_search_intents(self.store, [item, carryover], new)
        self.assertEqual(
            search_intents(item), [("Violent crime", "robbery investigation")]
        )
        self.assertEqual(
            search_intents(carryover), [("Violent crime", "homicide forensic evidence")]
        )
        restore_search_intents(
            self.store, [item, carryover], new, use_executed_query=True
        )
        self.assertEqual(
            search_intents(item, use_executed_query=True),
            [("Violent crime", "crime history")],
        )
        self.assertEqual(
            search_intents(carryover, use_executed_query=True),
            [("Violent crime", "violent crime")],
        )

        origin = {**carryover["origins"][0], "receipt": None}
        origin.pop("seed_search_query")
        missing_receipt = {**carryover, "carryover": False, "origins": [origin]}
        restore_search_intents(
            self.store, [missing_receipt], new, use_executed_query=True
        )
        self.assertNotIn("seed_search_query", origin)
        self.assertEqual(
            search_intents(missing_receipt, use_executed_query=True),
            [("Violent crime", "homicide forensic evidence")],
        )

    def test_travel_alignment_classifies_the_previous_legacy_list_in_the_same_call(
        self,
    ):
        from broader_vids.recommendations.relevance import recent_destinations

        run = self.create_run(
            [(1, "North Coast 500", "Landscape", ["travel"])],
            overrides={
                "previous_travel": [
                    {
                        "canonical_id": "youtube:0000000002A",
                        "title": "冰岛环岛自驾",
                        "topics": ["自驾", "公路风光"],
                        "summary": "A self-drive itinerary around Iceland.",
                    },
                    {
                        "canonical_id": "youtube:0000000003A",
                        "travel_destinations": ["JP"],
                    },
                ]
            },
        )
        key = run["state"]["shortlist"][0]["canonical_id"]

        run["state"]["evidence"][key].update(
            topics=None,
            summary="A first-person record of driving around the Scottish Highlands.",
        )

        def runner(prompt, schema_path, *_args):
            data = json.loads(prompt.split("\n", 1)[1])
            prior = data["previous_travel"]
            self.assertEqual(len(prior), 1)
            self.assertTrue(data["videos"][0]["classify_travel"])
            schema = json.loads(schema_path.read_text())
            self.assertEqual(schema["properties"]["destinations"]["maxItems"], 2)
            return {
                **self.response_for(prompt),
                "destinations": [
                    {"canonical_id": key, "travel_destinations": ["GB"]},
                    {
                        "canonical_id": prior[0]["canonical_id"],
                        "travel_destinations": ["IS"],
                    },
                ],
            }, None

        self.prepare(run, runner)
        self.prepare(run, runner)
        self.assertEqual(run["state"]["alignment_model_calls"], 1)
        self.assertEqual(recent_destinations(run), {"IS", "JP"})
        scored = aligned_items(run, run["state"]["shortlist"])[0]
        self.assertEqual(scored["interest_alignment"]["travel_destinations"], ["GB"])
        from broader_vids.recommendations.relevance import destination_codes

        for invalid_code in ("UK", "AA", "ZZ"):
            self.assertIsNone(
                destination_codes({"travel_destinations": [invalid_code]})
            )

    def test_cache_reuses_exact_fingerprint_and_invalidates_all_input_changes(self):
        changes = (
            (
                "mapping_policy",
                lambda run: run["settings"].update(interest_alignment_version=1),
            ),
            (
                "interests",
                lambda run: run["settings"]["profile"].update(
                    interests=["crime", "art"]
                ),
            ),
            ("host", lambda run: run["settings"].update(worker_host="claude")),
            (
                "model",
                lambda run: run["settings"].update(assessment_model="another-model"),
            ),
            (
                "evidence",
                lambda run: run["state"]["evidence"]["youtube:0000000001A"].update(
                    evidence_run="new-evidence"
                ),
            ),
        )
        for label, mutate in changes:
            with self.subTest(input=label):
                run = self.create_run([(1, "Art crime", "Art crime", ["crime"])])
                calls = []

                def runner(prompt, *_args):
                    calls.append(prompt)
                    return self.response_for(prompt), None

                self.prepare(run, runner)
                self.prepare(run, runner)
                self.assertEqual(len(calls), 1)
                mutate(run)
                self.prepare(run, runner)
                self.assertEqual(len(calls), 2)
                if label == "mapping_policy":
                    key = run["state"]["shortlist"][0]["canonical_id"]
                    self.assertEqual(
                        fingerprint(
                            run["state"]["shortlist"][0],
                            run["state"]["evidence"][key],
                            run["settings"],
                        ),
                        "98cf449453a9775f7fa4017983f0b382053b4e7d51feac306642832028f7a608",
                    )
                    self.assertNotIn("A confirmed offense is not required.", calls[-1])
                    self.prepare(run, runner)
                    self.assertEqual(len(calls), 2)
                    run["settings"]["interest_alignment_version"] = 999
                    with self.assertRaisesRegex(
                        ValueError, "unsupported interest-mapping policy"
                    ):
                        self.prepare(run, runner)
                    self.assertEqual(len(calls), 2)

    def test_manual_publication_prepares_alignment_and_resumes_alignment_phase(self):
        from broader_vids.preferences import set_profile
        from broader_vids.recommendations.service import (
            create_recommendation,
            publish_recommendation,
        )

        set_profile(self.store, ["crime", "mathematics"])
        for phase, budget in (("assess", 52), ("alignment", 52), ("alignment", 0)):
            with self.subTest(phase=phase, budget=budget):
                rid = create_recommendation(
                    self.store,
                    "youtube",
                    assessment_model="fixture-model",
                    reasoning_effort="low",
                    max_assessments=budget,
                )
                run = self.store.get(rid)
                self.assertEqual(
                    run["settings"]["interest_alignment_version"],
                    ALIGNMENT_VERSION,
                )
                item = candidate(1)
                item.update(title="Art crime", engagement_score={"score": 50})
                key = item["canonical_id"]
                observation = {
                    "canonical_id": key,
                    "quality": 75,
                    "duration_seconds": 900,
                    "evidence_run": "fixture-evidence",
                    "summary": "An art crime investigation.",
                    "topics": {"specific": ["Art theft"], "broad": ["Art crime"]},
                }
                run["state"].update(
                    phase=phase,
                    shortlist=[item],
                    evidence={key: observation},
                    assessment_index=1,
                )
                self.store.save(run)
                calls = []

                def runner(prompt, *_args):
                    calls.append(prompt)
                    return self.response_for(prompt), {
                        "input_tokens": 120,
                        "output_tokens": 20,
                        "cached_input_tokens": 0,
                    }

                with patch(
                    "broader_vids.recommendations.service.cached_quality",
                    return_value=observation,
                ):
                    published = publish_recommendation(
                        self.store, rid, allow_incomplete=True, alignment_runner=runner
                    )
                selected = published["state"]["selected"][0]
                self.assertEqual(len(calls), int(budget > 0))
                self.assertTrue(selected["content_interest_only"])
                if budget:
                    self.assertEqual(
                        selected["interest_alignment"]["matches"], ["crime"]
                    )
                    saved = json.loads(
                        self.store.db.execute(
                            "SELECT payload FROM video_state WHERE canonical_id=?",
                            (key,),
                        ).fetchone()[0]
                    )
                    self.assertEqual(saved["interest_alignment"]["matches"], ["crime"])
                else:
                    self.assertNotIn("interest_alignment", selected)
                    self.assertTrue(published["state"]["alignment_warnings"])

    def test_collection_alignment_survives_resume_and_tracks_membership(self):
        from broader_vids.recommendations.ranking import rank_slate
        from test_collection_series import collection_view, with_collection

        run = self.create_run(
            [(1, "Physics", "Science", [])],
            platform="bilibili",
            overrides={"ranking_policy_version": 12},
        )
        item = run["state"]["shortlist"][0]
        view = collection_view(
            [f"Physics Lecture {i}" for i in range(1, 7)] + ["Trailer"]
        )
        item["engagement"] = with_collection(view)["engagement"]
        item["engagement_score"] = {"score": 50}
        calls = []

        def runner(prompt, *_args):
            calls.append(prompt)
            series = json.loads(prompt.split("\n", 1)[1])["videos"][0]["course_series"]
            self.assertEqual(series["part_count"], 6)
            self.assertNotIn("member_ids", series)
            self.assertNotIn("Trailer", prompt)
            response = self.response_for(prompt)
            response["course_recordings"] = [
                {
                    "canonical_id": item["canonical_id"],
                    "status": "recorded_course",
                    "confidence": "medium",
                    "rationale": "Recorded classroom lectures.",
                }
            ]
            return response, {}

        self.prepare(run, runner)
        run = self.store.get(run["id"])
        self.prepare(run, runner)
        self.assertEqual(len(calls), 1)
        state = run["state"]
        items = aligned_items(run, state["shortlist"])
        for version, expected in [(11, 75), (12, 50)]:
            ranked = rank_slate(
                items,
                state["evidence"],
                run["settings"]["profile"],
                {
                    "quality": 1,
                    "interest": 0,
                    "engagement": 0,
                    "recency": 0,
                    "diversity": 0,
                },
                ranking_policy_version=version,
            )
            self.assertEqual(ranked[0]["score"], expected)
        self.assertEqual(
            len(ranked[0]["ranking_adjustments"]["course_series"]["member_ids"]), 6
        )
        collection = state["shortlist"][0]["engagement"]["collection"]
        collection["member_ids"][1] = candidate(20, "bilibili")["video_id"]
        self.assertNotIn(
            "interest_alignment", aligned_items(run, state["shortlist"])[0]
        )
        self.prepare(run, runner)
        collection["total_duration_seconds"] += 1
        self.assertNotIn(
            "interest_alignment", aligned_items(run, state["shortlist"])[0]
        )

    def test_course_classification_shares_the_batch_and_reuses_verified_records(self):
        from broader_vids.recommendations.ranking import (
            CURRENT_RANKING_POLICY,
            rank_slate,
        )

        run = self.create_run(
            [
                (1, "Distributed systems lessons", "Computer science", []),
                (2, "Independent explanations", "Computer science", []),
                (3, "Standalone documentary", "Art", []),
            ],
            platform="bilibili",
            overrides={"ranking_policy_version": CURRENT_RANKING_POLICY},
        )
        for item in run["state"]["shortlist"][:2]:
            item["engagement"].update(
                identity_verified=True,
                scope="archive",
                source="public_video_metadata",
                canonical_id=item["canonical_id"],
                declared_part_count=2,
                pages=[
                    {"page": 1, "cid": 101, "duration": 10000},
                    {"page": 2, "cid": 102, "duration": 10000},
                ],
            )
            item["engagement_score"] = {"score": 50}
        calls = []

        def runner(prompt, schema, *_args):
            calls.append(prompt)
            request = json.loads(prompt.split("\n", 1)[1])
            self.assertIn(
                "recorded_course",
                json.loads(schema.read_text())["properties"]["course_recordings"][
                    "items"
                ]["properties"]["status"]["enum"],
            )
            output = self.response_for(prompt)
            output["course_recordings"] = []
            self.assertEqual(len(request["videos"]), 3)
            self.assertEqual(
                json.loads(schema.read_text())["properties"]["course_recordings"][
                    "maxItems"
                ],
                2,
            )
            for index, video in enumerate(
                video for video in request["videos"] if "course_series" in video
            ):
                self.assertEqual(
                    video["course_series"]["total_duration_seconds"], 20000
                )
                output["course_recordings"].append(
                    {
                        "canonical_id": video["canonical_id"],
                        "status": "recorded_course" if index == 0 else "other",
                        "confidence": "high",
                        "rationale": "The assessed presentation supports this format.",
                    }
                )
            return output, {}

        self.prepare(run, runner)
        self.prepare(run, runner)
        self.assertEqual(len(calls), 1)
        self.assertEqual(run["state"]["alignment_model_calls"], 1)
        items = aligned_items(run, run["state"]["shortlist"])
        for item in items:
            item.setdefault("engagement_score", {"score": 50})
        ranked = rank_slate(
            items,
            run["state"]["evidence"],
            run["settings"]["profile"],
            {
                "quality": 1,
                "interest": 0,
                "engagement": 0,
                "recency": 0,
                "diversity": 0,
            },
            ranking_policy_version=CURRENT_RANKING_POLICY,
        )
        self.assertEqual([item["score"] for item in ranked], [75, 75, 50])
        self.assertEqual(ranked[-1]["ranking_adjustments"]["course_series_penalty"], 25)
        self.assertNotIn("course_series_warnings", run["state"])
        first = run["state"]["shortlist"][0]
        record = run["state"]["interest_alignment"]["records"][first["canonical_id"]]
        record["course_recording"].update(status="unknown", confidence="low")
        self.prepare(run, runner)
        self.assertEqual(len(calls), 1)
        self.assertEqual(
            run["state"]["course_series_warnings"][0]["canonical_id"],
            first["canonical_id"],
        )
        before = fingerprint(
            first, run["state"]["evidence"][first["canonical_id"]], run["settings"]
        )
        first["engagement"]["pages"][1]["duration"] = 8000
        self.assertNotEqual(
            fingerprint(
                first, run["state"]["evidence"][first["canonical_id"]], run["settings"]
            ),
            before,
        )
        self.assertNotIn("interest_alignment", aligned_items(run, [first])[0])
        self.assertEqual(
            list((self.store.root / "recommendations" / run["id"]).glob("alignment-*")),
            [],
        )

    def test_partial_course_and_interest_results_survive_independent_retry_exhaustion(
        self,
    ):
        for invalid_kind in ("course", "interest"):
            with self.subTest(invalid_kind=invalid_kind):
                run = self.create_run(
                    [(1, "Art crime", "Art crime", ["crime"])],
                    platform="bilibili",
                    overrides={
                        "ranking_policy_version": 5,
                        "interest_alignment_version": 2,
                    },
                )
                item = run["state"]["shortlist"][0]
                item["engagement"].update(
                    identity_verified=True,
                    scope="archive",
                    source="public_video_metadata",
                    pages=[
                        {"page": 1, "cid": 101, "duration": 10000},
                        {"page": 2, "cid": 102, "duration": 10000},
                    ],
                )
                calls = []

                def runner(prompt, schema, *_args):
                    calls.append(prompt)
                    result = self.response_for(prompt)
                    request = json.loads(prompt.split("\n", 1)[1])
                    properties = json.loads(schema.read_text())["properties"]
                    if invalid_kind == "course":
                        if len(calls) > 1:
                            self.assertTrue(
                                all(
                                    video.get("match_interests") is False
                                    for video in request["videos"]
                                )
                            )
                            result["videos"] = []
                        result["course_recordings"] = [
                            {"canonical_id": item["canonical_id"], "status": "invalid"}
                        ]
                    else:
                        for record in result["videos"]:
                            record["matches"] = ["invented interest"]
                        if len(calls) == 1:
                            result["course_recordings"] = [
                                {
                                    "canonical_id": item["canonical_id"],
                                    "status": "recorded_course",
                                    "confidence": "high",
                                    "rationale": "Recorded lessons.",
                                }
                            ]
                        else:
                            self.assertNotIn("course_recordings", properties)
                            self.assertTrue(
                                all(
                                    "course_series" not in video
                                    for video in request["videos"]
                                )
                            )
                    return result, {}

                self.prepare(run, runner)
                self.assertEqual(len(calls), 4)
                saved = run["state"]["interest_alignment"]["records"][
                    item["canonical_id"]
                ]
                if invalid_kind == "course":
                    self.assertEqual(saved["matches"], ["crime"])
                    self.assertNotIn("course_recording", saved)
                    self.assertNotIn("alignment_warnings", run["state"])
                    self.assertTrue(run["state"]["course_series_warnings"])
                else:
                    self.assertEqual(
                        saved["course_recording"]["status"], "recorded_course"
                    )
                    self.assertNotIn("matches", saved)
                    self.assertNotIn("course_series_warnings", run["state"])
                    self.assertTrue(run["state"]["alignment_warnings"])
                self.assertEqual(
                    list(
                        (self.store.root / "recommendations" / run["id"]).glob(
                            "alignment-*"
                        )
                    ),
                    [],
                )

    def test_expired_deadline_does_not_call_runner_or_leave_temp_files(self):
        run = self.create_run([(1, "Art crime", "Art crime", ["crime"])])
        calls = []

        def runner(*_args):
            calls.append(True)
            raise AssertionError("Runner must not be called after deadline")

        with self.assertRaises(BudgetExhausted):
            self.prepare(run, runner, remaining=lambda: 0)
        self.assertEqual(calls, [])
        self.assertEqual(run["state"]["alignment_model_calls"], 0)
        self.assertEqual(run["state"]["interest_alignment"]["attempts"], [])
        recommendation_dir = self.store.root / "recommendations" / run["id"]
        self.assertEqual(list(recommendation_dir.glob("alignment-*")), [])


if __name__ == "__main__":
    unittest.main()
