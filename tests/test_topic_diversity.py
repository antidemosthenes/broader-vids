from collections import Counter
from contextlib import closing
import tempfile
import unittest

from broader_vids.exploration.domains import (
    nodes,
    put_node,
    seed_interests,
    select_existing,
)
from broader_vids.policy import Policy
from broader_vids.preferences import get_profile, set_profile
from broader_vids.recommendations.diversity import query_keys, same_topic, signature
from broader_vids.recommendations.ranking import (
    CURRENT_RANKING_POLICY,
    rank_slate,
    screen,
)
from broader_vids.storage import Store
from test_recommendations import candidate, quality


def video(index, query, primary=None, *, title=None):
    item = candidate(index)
    item.update(
        creator_id=str(index),
        title=title or f"Video {index}",
        origins=[{"query": query, "domains": ["mathematics"]}] if query else [],
        engagement_score={"score": 100 - index},
    )
    observation = quality(str(index))
    observation["topics"] = {
        "specific": [primary] if primary else [],
        "broad": ["mathematics"],
        "confidence": "high",
    }
    return item, observation


def rank(records, version=5, **kwargs):
    return rank_slate(
        [item for item, _ in records],
        {item["canonical_id"]: observation for item, observation in records},
        {"interests": ["mathematics"]},
        {key: float(key == "engagement") for key in Policy().weights},
        policy_version=version,
        ranking_policy_version=kwargs.pop("ranking_policy", 1),
        **kwargs,
    )


class TopicDiversityTests(unittest.TestCase):
    def test_duration_priority_and_home_balance_are_inspection_only(self):
        items = [candidate(i, "bilibili") for i in range(1, 5)]
        for item in items:
            item.update(
                origins=[{"source": "home", "family_id": "home"}], duration_seconds=720
            )
        items[3]["duration_seconds"] = 61
        items[0]["origins"] = [{"source": "search", "query": "travel"}]
        ranked, _ = screen(items, [], {}, {"interests": []}, ranking_policy_version=10)
        self.assertEqual(
            [i["video_id"] for i in ranked],
            [items[i]["video_id"] for i in (2, 0, 1, 3)],
        )
        self.assertGreater(ranked[-1]["screening_score"], ranked[0]["screening_score"])
        self.assertFalse(
            same_topic(
                signature(items[1], {}, executed=True),
                signature(items[2], {}, executed=True),
            )
        )
        creator = {
            "origins": [
                {
                    "source": "creator_archive",
                    "seed_search_query": "Travel",
                    "family_id": "one",
                }
            ]
        }
        self.assertEqual(query_keys(creator, executed=True), {"query:travel"})

    def test_topic_cost_is_linear_for_new_rounds_and_preserves_final_scores(self):
        records = [video(i, "same", "same") for i in range(1, 5)] + [
            video(5, "other", "other")
        ]
        for (item, observation), score in zip(records, [45, 41, 39, 38, 34]):
            observation["duration_seconds"] = 720
            item["engagement_score"]["score"] = score
        for policy, costs, priorities in (
            (10, [0, 0, 8, 16, 16], [45, 34, 33, 23, 22]),
            (CURRENT_RANKING_POLICY, [0, 0, 20, 40, 60], [45, 34, 21, -1, -22]),
        ):
            with self.subTest(policy=policy):
                result = rank(records, ranking_policy=policy)
                self.assertEqual([i["score"] for i in result], [45, 34, 41, 39, 38])
                diversity = [i["selection_diversity"] for i in result]
                self.assertEqual(
                    [d["overlap_count"] for d in diversity], [0, 0, 1, 2, 3]
                )
                self.assertEqual([d["selection_cost"] for d in diversity], costs)
                self.assertEqual(
                    [d["selection_priority"] for d in diversity], priorities
                )
        records[-1][0]["engagement_score"]["score"] = 25
        self.assertEqual(
            rank(records, ranking_policy=CURRENT_RANKING_POLICY)[1]["score"], 25
        )
        self.assertEqual(rank(records, ranking_policy=10)[1]["score"], 41)
        records[-1][0]["engagement_score"]["score"] = 20
        self.assertEqual(
            rank(records, ranking_policy=CURRENT_RANKING_POLICY)[1]["score"], 41
        )
        self.assertEqual(rank(records, ranking_policy=10)[1]["score"], 41)
        self.assertEqual(rank(records, ranking_policy=9)[1]["score"], 20)

    def test_inspection_covers_available_queries_before_repeating_them(self):
        items = [candidate(index + 1) for index in range(98)]
        for index, item in enumerate(items):
            item["origins"] = [
                {"query": f"Search topic {index // 7}", "domains": ["mathematics"]}
            ]
        selected, _ = screen(
            items, [], {}, {"interests": ["mathematics"]}, policy_version=5
        )
        counts = Counter(next(iter(query_keys(item))) for item in selected)
        self.assertEqual(len(selected), 35)
        self.assertEqual(len(counts), 14)
        self.assertEqual(set(counts.values()), {2, 3})
        with self.assertRaisesRegex(ValueError, "Unsupported screening policy"):
            screen(items, [], {}, {"interests": ["mathematics"]}, policy_version=3)

    def test_repeated_queries_do_not_displace_distinct_assessed_topics(self):
        records = [
            video(i, "mapo tofu recipe", f"Recipe variation {i}") for i in range(1, 11)
        ]
        records += [
            video(i, f"Other query {i}", f"Other topic {i}") for i in range(11, 20)
        ]
        result = rank(records)
        self.assertEqual(len(result), 10)
        self.assertEqual(
            sum("query:mapo tofu recipe" in query_keys(item) for item in result), 1
        )
        self.assertFalse(any(item["selection_diversity"]["relaxed"] for item in result))
        with self.assertRaisesRegex(ValueError, "Unsupported scoring policy"):
            rank(records, version=3)

    def test_primary_topic_variants_match_across_queries_without_capping_broad_domains(
        self,
    ):
        records = [
            video(1, "first recipe", "Mapo tofu"),
            video(2, "vegan food", "Vegan mapo tofu"),
            video(3, "family cooking", "Cantonese-style mapo tofu"),
            video(4, "graphs", "Dijkstra’s algorithm"),
            video(5, "paths", "Dijkstra algorithm"),
        ]
        records += [
            video(i, f"Query {i}", f"Distinct subject {i}") for i in range(6, 14)
        ]
        result = rank(records)
        keys = {item["canonical_id"] for item in result}
        self.assertEqual(
            len(keys & {records[i][0]["canonical_id"] for i in range(3)}), 1
        )
        self.assertEqual(len(keys & {records[i][0]["canonical_id"] for i in (3, 4)}), 1)
        self.assertEqual(len(result), 10)
        self.assertTrue(all(item["related"] for item in result))

    def test_school_courses_do_not_dominate_a_varied_slate(self):
        records = [
            video(1, "optics", "Double-slit interference", title="高考双缝干涉"),
            video(2, "biology", "Plant auxin", title="高中生物选修"),
            video(3, "mechanics", "Angular momentum", title="High-school physics"),
        ]
        records += [video(i, f"Other {i}", f"Other subject {i}") for i in range(4, 13)]
        result = rank(records)
        self.assertEqual(len(result), 10)
        self.assertEqual(
            sum(
                item["canonical_id"]
                in {records[i][0]["canonical_id"] for i in range(3)}
                for item in result
            ),
            1,
        )

    def test_sparse_and_unknown_topics_fill_safely_without_inventing_evidence(self):
        repeated = [
            video(i, "only available query", "Same topic") for i in range(1, 13)
        ]
        result = rank(repeated)
        self.assertEqual(len(result), 10)
        self.assertTrue(
            all(item["selection_diversity"]["relaxed"] for item in result[1:])
        )
        unknown = [video(i, None) for i in range(1, 13)]
        self.assertFalse(
            any(item["selection_diversity"]["relaxed"] for item in rank(unknown))
        )
        repeated[-1][1]["quality"] = 59
        self.assertNotIn(
            repeated[-1][0]["canonical_id"],
            {item["canonical_id"] for item in rank(repeated[-3:])},
        )
        a, b = (
            signature(*video(20, None, "Algebra")),
            signature(*video(21, None, "Algebraic geometry")),
        )
        self.assertFalse(same_topic(a, b))
        shared = video(22, "first")[0]
        shared["origins"].append({"query": "second"})
        self.assertEqual(len(query_keys(shared)), 2)
        self.assertEqual(query_keys({"origins": [{"query": "!!!"}]}), frozenset())

    def test_destination_prefers_an_intervening_list_and_relaxes_if_needed(self):
        records = [
            video(1, "Iceland campervan", "Driving Iceland"),
            video(2, "Iceland hiking", "Icelandic trail guide"),
            video(3, "Vietnam travel", "Vietnam food tour"),
        ]
        records.extend(video(i, f"Query {i}", f"Subject {i}") for i in range(4, 13))
        for (item, _), destination in zip(records, ("IS", "IS", "VN")):
            item["interest_alignment"] = {"travel_destinations": [destination]}

        cooled = rank(
            records, ranking_policy=CURRENT_RANKING_POLICY, previous_destinations={"IS"}
        )
        self.assertEqual(cooled[0]["canonical_id"], records[2][0]["canonical_id"])
        self.assertTrue(
            all(
                i["canonical_id"]
                not in {records[0][0]["canonical_id"], records[1][0]["canonical_id"]}
                for i in cooled
            )
        )
        later = rank(
            records, ranking_policy=CURRENT_RANKING_POLICY, previous_destinations={"VN"}
        )
        self.assertEqual(later[0]["canonical_id"], records[0][0]["canonical_id"])
        self.assertNotEqual(later[1]["canonical_id"], records[1][0]["canonical_id"])
        cooled = rank(
            records[:3],
            ranking_policy=CURRENT_RANKING_POLICY,
            previous_destinations={"IS"},
        )
        self.assertEqual(len(cooled), 3)
        self.assertTrue(cooled[1]["selection_diversity"]["recent_destination"])
        self.assertTrue(cooled[2]["selection_diversity"]["relaxed"])

    def test_prior_destinations_follow_actual_same_platform_publication_order(self):
        import json
        from broader_vids.recommendations.relevance import (
            previous_travel,
            recent_destinations,
        )
        from broader_vids.recommendations.service import (
            _publication_scope,
            create_recommendation,
        )

        with (
            tempfile.TemporaryDirectory() as directory,
            closing(Store(directory)) as store,
        ):
            set_profile(store, ["travel"])
            item = candidate(1)
            item["interest_alignment"] = {"travel_destinations": ["NO"]}

            def publish(platform, number, timestamp, codes):
                video = candidate(number, platform)
                video["interest_alignment"] = {"travel_destinations": codes}
                rid = store.create(
                    platform,
                    {"kind": "recommendation"},
                    {"selected": [video], "published_at": timestamp},
                )
                with store.db:
                    store.db.execute(
                        "INSERT INTO video_state VALUES(?,?,?,0,0,1,?)",
                        (video["canonical_id"], platform, json.dumps(video), timestamp),
                    )
                    store.db.execute(
                        "INSERT INTO recommendation_exposures VALUES(?,?,1,?)",
                        (rid, video["canonical_id"], timestamp),
                    )

            publish("youtube", 1, "2026-11-25T07:00:00+00:00", ["NO"])
            paused = create_recommendation(
                store,
                "youtube",
                assessment_model="fixture-model",
                reasoning_effort="low",
            )
            store.create("youtube", {"kind": "recommendation"}, {"preview": [item]})
            publish("youtube", 2, "2026-11-25T07:10:00+00:00", ["IS"])
            publish("bilibili", 3, "2026-11-25T07:20:00+00:00", ["JP"])
            self.assertEqual(
                store.get(paused)["settings"]["previous_travel"][0][
                    "travel_destinations"
                ],
                ["NO"],
            )
            with _publication_scope(store, paused, "youtube") as run:
                self.assertEqual(recent_destinations(run), {"IS"})
            self.assertEqual(
                previous_travel(store, "bilibili")[0]["travel_destinations"], ["JP"]
            )
            publish("youtube", 4, "2026-11-25T07:30:00+00:00", [])
            self.assertEqual(previous_travel(store, "youtube"), [])

    def test_removed_interest_branches_leave_automatic_selection_and_can_return(self):
        with (
            tempfile.TemporaryDirectory() as directory,
            closing(Store(directory)) as store,
        ):
            set_profile(store, ["mathematics", "music"])
            seed_interests(store)
            current = nodes(store)
            music = next(n for n in current.values() if n["label"] == "music")
            child = {
                **music,
                "id": "music-child",
                "label": "Jazz",
                "origin": "exploration",
                "parents": [music["id"]],
                "ancestors": [music["id"]],
                "depth": 2,
            }
            with store.db:
                put_node(store, child)
            set_profile(store, ["mathematics"])
            profile = get_profile(store)
            chosen = select_existing(store, profile, 1)
            self.assertEqual([n["label"] for n in chosen], ["mathematics"])
            self.assertIn(music["id"], nodes(store))
            self.assertIn(child["id"], nodes(store))
            set_profile(store, ["mathematics", "music"])
            chosen = select_existing(store, get_profile(store), 1)
            self.assertTrue(any(n["label"] in {"music", "Jazz"} for n in chosen))
