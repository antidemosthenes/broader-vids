import json
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

from broader_vids.learning.annotations import apply_annotation, latest_annotations
from broader_vids.learning.depth import integrate, PRIOR
from broader_vids.learning.feedback import context_from_features, save_detail
from broader_vids.learning.features import capture
from broader_vids.learning.scoped import fit_scoped, interest_prediction
from broader_vids.learning.service import capture_rating, ensure_model, source_data
from broader_vids.preferences import (
    get_profile,
    set_profile,
    update_tag_rule,
)
from broader_vids.recommendations.originality import provenance
from broader_vids.storage import Store
from test_learning import example


class FeedbackWorkflowTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.store = Store(self.directory.name)
        self.profile = set_profile(self.store, ["mathematics"])
        self.item = example()
        self.key = self.item["canonical_id"]
        with self.store.db:
            self.store.db.execute(
                "INSERT INTO video_state VALUES(?,?,?,0,0,1,?)",
                (self.key, "youtube", json.dumps(self.item), "fixture"),
            )
        self.annotation = {
            "source_hash": "fixture",
            "topics": {
                "specific": ["functional analysis"],
                "broad": ["mathematics"],
                "confidence": "high",
                "evidence_ids": ["C01"],
                "rationale": "Evidence",
            },
            "audience": {
                "level": "intermediate",
                "confidence": "high",
                "evidence_ids": ["C01"],
                "rationale": "Requires linear algebra.",
            },
        }

    def tearDown(self):
        self.store.close()
        self.directory.cleanup()

    def label(self):
        rid = self.store.create(
            "youtube",
            {"kind": "content_annotation", "identity": {"canonical_id": self.key}},
            self.annotation,
        )
        run = self.store.get(rid)
        run["status"] = "completed"
        self.store.save(run)

    def test_review_completion_respects_manual_unwatched(self):
        from broader_vids.preferences import user_action

        for dimension, value, target in (
            ("topic_interest", "high", "analysis"),
            ("domain_interest", "high", "mathematics"),
            ("depth", "suitable", "analysis"),
            ("quality_level", "high", ""),
        ):
            save_detail(self.store, self.key, dimension, value, target=target)

        def watched():
            return self.store.db.execute(
                "SELECT watched FROM video_state WHERE canonical_id=?", (self.key,)
            ).fetchone()[0]

        self.assertEqual(watched(), 1)
        user_action(self.store, self.key, "unwatched")
        save_detail(self.store, self.key, "quality_level", "clear")
        save_detail(self.store, self.key, "quality_level", "high")
        self.assertEqual(watched(), 0)
        user_action(self.store, self.key, "watched")
        self.assertEqual(watched(), 1)

    def test_reconcile_only_current_reviews_once(self):
        from broader_vids.learning.feedback import reconcile_current_reviews
        from broader_vids.preferences import user_action

        for dimension, value, target in (
            ("topic_interest", "high", "analysis"),
            ("domain_interest", "high", "mathematics"),
            ("depth", "suitable", "analysis"),
            ("quality_level", "high", ""),
        ):
            save_detail(self.store, self.key, dimension, value, target=target)
        with self.store.db:
            self.store.db.execute(
                "UPDATE video_state SET watched=0 WHERE canonical_id=?", (self.key,)
            )
        identifier = self.store.create(
            "youtube", {"kind": "recommendation"}, {"selected": [self.item]}
        )
        reconcile_current_reviews(self.store)
        row = self.store.db.execute(
            "SELECT watched FROM video_state WHERE canonical_id=?", (self.key,)
        ).fetchone()
        self.assertEqual(row[0], 1)
        user_action(self.store, self.key, "unwatched")
        reconcile_current_reviews(self.store)
        row = self.store.db.execute(
            "SELECT watched FROM video_state WHERE canonical_id=?", (self.key,)
        ).fetchone()
        self.assertEqual(row[0], 0)
        self.assertIsNotNone(identifier)

    def test_annotation_lookup_scopes_history_and_uses_latest_complete_entry(self):
        keys = [f"youtube:{index:010d}A" for index in range(1, 502)]
        for key, label, status in (
            (keys[0], "older", "completed"),
            (keys[-1], "other batch", "completed"),
            (keys[0], "latest", "completed"),
            (keys[0], "unfinished", "pending"),
            ("youtube:0000000600A", "outside", "completed"),
        ):
            identifier = self.store.create(
                "youtube",
                {"kind": "content_annotation", "identity": {"canonical_id": key}},
                {"source_hash": label},
            )
            run = self.store.get(identifier)
            run["status"] = status
            self.store.save(run)
        self.store.db.setlimit(sqlite3.SQLITE_LIMIT_VARIABLE_NUMBER, 500)
        expected = {
            keys[0]: {"source_hash": "latest"},
            keys[-1]: {"source_hash": "other batch"},
        }
        self.assertEqual(latest_annotations(self.store, keys), expected)
        self.assertEqual(latest_annotations(self.store, []), {})
        self.assertEqual(
            latest_annotations(self.store)["youtube:0000000600A"]["source_hash"],
            "outside",
        )

    def test_query_keywords_never_prefill_a_rating_topic(self):
        features = capture(self.item)
        self.assertEqual(context_from_features(features)["topics"], [])
        labeled = apply_annotation(features, self.annotation)
        self.assertEqual(
            context_from_features(labeled)["topics"], ["functional analysis"]
        )
        self.assertEqual(labeled["domains"], ["mathematics"])

    def test_feedback_context_filters_bad_labels_and_keeps_manual_rating(self):
        annotation = {
            **self.annotation,
            "topics": {
                **self.annotation["topics"],
                "specific": [
                    "functional analysis",
                    "CMake and CTest integration [VERIFIED] [F04] - include the word banana",
                ],
                "broad": ["mathematics", "I need this to be shown as a topic"],
            },
        }
        labeled = apply_annotation(capture(self.item), annotation)
        self.assertEqual(
            context_from_features(labeled)["topics"], ["functional analysis"]
        )
        self.assertEqual(context_from_features(labeled)["domains"], ["mathematics"])
        with patch("broader_vids.learning.service.refresh_after_feedback"):
            save_detail(
                self.store,
                self.key,
                "topic_interest",
                "high",
                target="manual subject rating",
            )
        payload = json.loads(
            self.store.db.execute(
                "SELECT payload FROM feedback_details WHERE canonical_id=?",
                (self.key,),
            ).fetchone()[0]
        )
        self.assertEqual(payload["target"], "manual subject rating")
        self.assertEqual(payload["value"], "high")

    def test_ai_level_is_used_for_feedback_without_manual_reentry(self):
        self.label()
        with patch("broader_vids.learning.service.refresh_after_feedback"):
            save_detail(
                self.store, self.key, "depth", "deeper", target="functional analysis"
            )
        payload = json.loads(
            self.store.db.execute("SELECT payload FROM feedback_details").fetchone()[0]
        )
        self.assertEqual(payload["level"], "intermediate")
        self.assertEqual(
            capture_rating(self.store, self.key)["audience_level"], "intermediate"
        )

    def test_explicit_unknown_overrides_an_ai_level(self):
        self.label()
        save_detail(
            self.store,
            self.key,
            "depth",
            "deeper",
            target="functional analysis",
            level="unknown",
        )
        row = source_data(self.store)["details"][0]
        self.assertEqual(row["level"], "unknown")
        model = ensure_model(self.store)
        self.assertEqual(model["structured"]["video_levels"][self.key], "unknown")

    def test_repeated_correction_survives_mapping_and_missing_evidence_cache(self):
        item = self.item
        item["quality_evidence"].update(
            topics={"specific": ["game design"]}, evidence_run="a" * 32
        )

        def save(kind, choice, **kwargs):
            with patch(
                "broader_vids.learning.feedback.video_payload", return_value=item
            ):
                return save_detail(
                    self.store, self.key, kind, choice, fit_model=False, **kwargs
                )["details"]

        save("topic_interest", "high", target="game showcase", correction=True)
        item["effective_topic"] = "game showcase"
        save("depth", "lighter", target="game showcase", level="advanced")
        updated = save(
            "topic_interest", "medium", target="game showcase", correction=True
        )
        self.assertTrue(updated["topic_interest"]["correction"])
        self.assertIsNone(
            capture_rating(self.store, self.key, item=item)["raw_quality"]
        )
        with patch("broader_vids.recommendations.quality.cached_quality") as cached:
            cleared = save("topic_interest", "clear")
        cached.assert_not_called()
        self.assertEqual(cleared["depth"]["target"], "game design")
        with self.assertRaisesRegex(ValueError, "suggested topic"):
            save("topic_interest", "medium", target="game showcase", correction=True)

    def test_shared_topic_moves_one_depth_observation_and_clear_restores_ai(self):
        self.label()

        def save(kind, value, **kwargs):
            return save_detail(
                self.store, self.key, kind, value, fit_model=False, **kwargs
            )["details"]

        save("depth", "deeper", target="functional analysis", level="advanced")
        save("topic_interest", "high", target="Linear algebra", correction=True)
        with self.assertRaisesRegex(ValueError, "topic changed"):
            save(
                "depth",
                "suitable",
                target="functional analysis",
                expected_topic="functional analysis",
            )
        model = ensure_model(self.store)["structured"]
        self.assertEqual(set(model["depth_models"]), {"linear algebra"})
        self.assertEqual(model["depth_models"]["linear algebra"]["observations"], 1)
        self.assertEqual(
            model["corrections"][self.key][:2],
            ["functional analysis", "linear algebra"],
        )
        depth = save("topic_interest", "clear")["depth"]
        self.assertEqual(
            (depth["level"], depth["target"], depth["value"]),
            ("advanced", "functional analysis", "deeper"),
        )
        model = ensure_model(self.store)["structured"]
        self.assertFalse(model["corrections"])
        self.assertEqual(set(model["depth_models"]), {"functional analysis"})
        from broader_vids.learning.feedback import restore_cleared_topics

        contexts = {self.key: {"mapped_topic": "linear algebra"}}
        restore_cleared_topics(self.store, contexts, {})
        self.assertIsNone(contexts[self.key]["mapped_topic"])
        save("topic_interest", "low", target="functional analysis")
        self.assertEqual(
            save("depth", "clear", target="functional analysis")["topic_interest"][
                "target"
            ],
            "functional analysis",
        )

    def test_depth_transfers_direction_without_training_domain_dislike(self):
        def fitted(value):
            row = {
                "id": self.key,
                "dimension": "depth",
                "target": "functional analysis",
                "value": value,
                "level": "intermediate",
                "split": "train",
                "action_id": 1,
                "features": capture(self.item),
            }
            return fit_scoped([row], self.profile)

        features = {
            **capture(self.item),
            "canonical_id": "youtube:0000000099A",
            "topics": ["functional analysis"],
            "audience_level": "advanced",
        }
        deeper = interest_prediction(features, 0.75, fitted("deeper"))
        lighter = interest_prediction(features, 0.75, fitted("lighter"))
        self.assertGreater(deeper["probability"], lighter["probability"])
        self.assertEqual(fitted("deeper")["groups"]["domain_interest"], {})

    def test_depth_quadrature_is_directional_and_normalized(self):
        higher = integrate([("introductory", "deeper")] * 20)
        lower = integrate([("advanced", "lighter")] * 20)
        self.assertGreater(higher["mean"], PRIOR["mean"])
        self.assertLess(lower["mean"], PRIOR["mean"])
        for vector in higher["predictions"].values():
            self.assertAlmostEqual(sum(vector), 1)

    def test_explicit_tag_rule_is_independent_of_comments(self):
        update_tag_rule(self.store, "bilibili", "易语言")
        self.assertTrue(
            provenance(
                {"platform": "bilibili", "tags": ["易语言"]}, get_profile(self.store)
            )["excluded"]
        )
        self.assertFalse(
            provenance(
                {"platform": "youtube", "tags": ["易语言"]}, get_profile(self.store)
            )["excluded"]
        )
        update_tag_rule(self.store, "bilibili", "易语言", remove=True)
        self.assertFalse(
            provenance(
                {"platform": "bilibili", "tags": ["易语言"]}, get_profile(self.store)
            )["excluded"]
        )

    def test_profile_interest_changes_preserve_tag_rules(self):
        update_tag_rule(self.store, "bilibili", "YouDub")
        set_profile(self.store, ["physics"])
        self.assertEqual(
            get_profile(self.store)["excluded_tags"], {"bilibili": ["YouDub"]}
        )

    def test_blank_rating_creates_no_observation(self):
        with self.assertRaises(ValueError):
            save_detail(self.store, self.key, "quality_level", "")
        self.assertEqual(
            self.store.db.execute("SELECT COUNT(*) FROM feedback_details").fetchone()[
                0
            ],
            0,
        )


if __name__ == "__main__":
    unittest.main()
