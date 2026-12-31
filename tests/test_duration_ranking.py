import unittest
from unittest.mock import patch

from broader_vids.recommendations.ranking import CURRENT_RANKING_POLICY, rank_slate
from test_recommendations import candidate, quality


class DurationRankingTests(unittest.TestCase):
    def rank_one(
        self,
        duration,
        *,
        ranking_policy_version=CURRENT_RANKING_POLICY,
        learning=None,
        width=None,
        height=None,
        platform="youtube",
        engagement=None,
        course_recording=None,
    ):
        item = candidate(1, platform)
        item["engagement_score"] = {"score": 50}
        if engagement is not None:
            item["engagement"] = engagement
        if course_recording is not None:
            item["interest_alignment"] = {"course_recording": course_recording}
        item["ranking_adjustments"] = {"version": 2, "final_score": 1}
        observation = quality("fixture")
        observation.update(duration_seconds=duration, width=width, height=height)
        weights = {
            "quality": 1.0,
            "interest": 0.0,
            "engagement": 0.0,
            "recency": 0.0,
            "diversity": 0.0,
        }
        ranked = rank_slate(
            [item],
            {item["canonical_id"]: observation},
            {"interests": ["mathematics"]},
            weights,
            learning=learning,
            ranking_policy_version=ranking_policy_version,
        )
        return ranked[0] if ranked else None

    def test_duration_penalty_boundaries(self):
        expected = {
            61: (9.9583, 19.9167, 29.9545),
            120: (7.5, 15.0, 27.2727),
            180: (5.0, 10.0, 24.5455),
            240: (2.5, 5.0, 21.8182),
            256.73: (1.8029, 3.6058, 21.0577),
            300: (0.0, 0.0, 19.0909),
            600: (0.0, 0.0, 5.4545),
            719: (0.0, 0.0, 0.0455),
            720: (0.0, 0.0, 0.0),
            5400: (0.0, 0.0, 0.0),
        }
        self.assertIsNone(self.rank_one(60))
        self.assertIsNone(self.rank_one(5401))
        for duration, (original, previous, current) in expected.items():
            for policy in range(2, CURRENT_RANKING_POLICY + 1):
                penalty = (
                    original if policy == 2 else previous if policy < 10 else current
                )
                with self.subTest(duration=duration, policy=policy):
                    selected = self.rank_one(duration, ranking_policy_version=policy)
                    adjustment = selected["ranking_adjustments"]
                    self.assertEqual(adjustment["version"], 2)
                    self.assertEqual(adjustment["score_before_duration_penalty"], 80.0)
                    self.assertEqual(adjustment["short_video_penalty"], penalty)
                    self.assertEqual(adjustment["final_score"], selected["score"])
                    self.assertEqual(selected["score"], round(80 - penalty, 4))

    def test_portrait_penalty_uses_verified_dimensions_and_stacks_with_duration(self):
        dimensions = (
            (360, 640, 5),
            (640, 360, 0),
            (640, 640, 0),
            (None, 640, 0),
            (360, None, 0),
            (0, 640, 0),
            (True, 640, 0),
        )
        for platform in ("youtube", "bilibili"):
            for width, height, expected in dimensions:
                with self.subTest(platform=platform, width=width, height=height):
                    selected = self.rank_one(
                        720, width=width, height=height, platform=platform
                    )
                    adjustment = selected["ranking_adjustments"]
                    self.assertEqual(adjustment["portrait_video_penalty"], expected)
                    self.assertEqual(selected["score"], 80 - expected)
                    self.assertEqual(selected["quality_evidence"]["quality"], 80)
        for policy in (1, 2, 3):
            selected = self.rank_one(
                600, width=360, height=640, ranking_policy_version=policy
            )
            self.assertEqual(selected["score"], 80)
            self.assertNotIn(
                "portrait_video_penalty", selected.get("ranking_adjustments", {})
            )
        from broader_vids.policy import Policy

        item = candidate(1)
        item["engagement_score"] = {"score": 50}
        observation = {
            **quality("fixture"),
            "duration_seconds": 720,
            "topics": {"broad": ["mathematics"]},
            "width": 360,
            "height": 640,
        }
        scored = [
            rank_slate(
                [item],
                {item["canonical_id"]: observation},
                {"interests": ["mathematics"]},
                Policy().weights,
                ranking_policy_version=policy,
            )[0]
            for policy in (3, CURRENT_RANKING_POLICY)
        ]
        self.assertEqual(scored[0]["score"] - scored[1]["score"], 5)
        self.assertEqual(scored[0]["components"], scored[1]["components"])
        selected = self.rank_one(256.73, width=360, height=640, platform="bilibili")
        self.assertEqual(
            selected["ranking_adjustments"]["video_dimensions"],
            {"width": 360, "height": 640},
        )
        self.assertEqual(
            selected["ranking_adjustments"]["short_video_penalty"], 21.0577
        )
        self.assertEqual(selected["score"], 53.9423)

    def test_course_series_deduction_requires_both_conditions_and_preserves_legacy(
        self,
    ):
        engagement = {
            "identity_verified": True,
            "scope": "archive",
            "source": "public_video_metadata",
            "declared_part_count": 2,
            "pages": [
                {"page": 1, "cid": 101, "duration": 10000},
                {"page": 2, "cid": 102, "duration": 10000},
            ],
        }
        for status, confidence, deduction in (
            ("recorded_course", "high", 25),
            ("recorded_course", "medium", 25),
            ("recorded_course", "low", 0),
            ("other", "high", 0),
            ("unknown", "low", 0),
        ):
            with self.subTest(status=status, confidence=confidence):
                selected = self.rank_one(
                    180,
                    platform="bilibili",
                    width=360,
                    height=640,
                    engagement=engagement,
                    course_recording={
                        "status": status,
                        "confidence": confidence,
                        "rationale": "Fixture content evidence.",
                    },
                )
                adjustment = selected["ranking_adjustments"]
                self.assertEqual(adjustment["course_series_penalty"], deduction)
                self.assertEqual(adjustment["course_series"]["part_count"], 2)
                self.assertEqual(selected["score"], round(50.4545 - deduction, 4))
                self.assertEqual(selected["components"]["quality"], 80)
        classification = {
            "status": "recorded_course",
            "confidence": "high",
            "rationale": "Recorded lessons.",
        }
        legacy = self.rank_one(
            600,
            platform="bilibili",
            engagement=engagement,
            course_recording=classification,
            ranking_policy_version=4,
        )
        self.assertEqual(legacy["score"], 80)
        self.assertNotIn("course_series_penalty", legacy["ranking_adjustments"])
        youtube = self.rank_one(
            600, engagement=engagement, course_recording=classification
        )
        self.assertEqual(youtube["ranking_adjustments"]["course_series_penalty"], 0)
        engagement["pages"][1]["duration"] = 8000
        exact_boundary = self.rank_one(
            600,
            platform="bilibili",
            engagement=engagement,
            course_recording=classification,
        )
        self.assertEqual(exact_boundary["score"], 74.5455)
        self.assertEqual(
            exact_boundary["ranking_adjustments"]["course_series_penalty"], 0
        )
        engagement["pages"][1]["duration"] = 10000
        for before, expected in ((73.25, 18.7045), (4, 0)):
            with (
                self.subTest(learned_score=before),
                patch("broader_vids.learning.features.capture", return_value={}),
                patch(
                    "broader_vids.learning.service.score_components", return_value={}
                ),
                patch(
                    "broader_vids.learning.service.final_score",
                    return_value=(before, {"quality": before}, {"base_score": before}),
                ) as model,
            ):
                selected = self.rank_one(
                    180,
                    platform="bilibili",
                    width=360,
                    height=640,
                    engagement=engagement,
                    course_recording=classification,
                    learning={"profile": {}, "models": {}},
                )
            self.assertEqual(model.call_count, 1)
            self.assertEqual(selected["score"], expected)

    def test_adjustment_follows_learned_score_and_is_not_reapplied(self):
        learning = {"profile": {}, "models": {}}
        for before, expected in ((73.25, 43.7045), (4, 0)):
            with (
                self.subTest(before=before),
                patch("broader_vids.learning.features.capture", return_value={}),
                patch(
                    "broader_vids.learning.service.score_components", return_value={}
                ),
                patch(
                    "broader_vids.learning.service.final_score",
                    return_value=(before, {"quality": before}, {"base_score": before}),
                ) as final_score,
            ):
                selected = self.rank_one(180, learning=learning, width=360, height=640)
            self.assertEqual(final_score.call_count, 1)
            self.assertEqual(
                selected["ranking_adjustments"]["score_before_duration_penalty"], before
            )
            self.assertEqual(
                selected["ranking_adjustments"]["short_video_penalty"], 24.5455
            )
            self.assertEqual(
                selected["ranking_adjustments"]["portrait_video_penalty"], 5
            )
            self.assertEqual(selected["score"], expected)
            self.assertEqual(selected["ranking_adjustments"]["final_score"], expected)

    def test_preview_uses_saved_duration_policy_and_interest_alignment(self):
        from contextlib import closing
        import tempfile
        from broader_vids.learning.alignment import fingerprint
        from broader_vids.preferences import set_profile
        from broader_vids.recommendations.preview import update_preview
        from broader_vids.recommendations.service import create_recommendation
        from broader_vids.storage import Store

        with (
            tempfile.TemporaryDirectory() as directory,
            closing(Store(directory)) as store,
        ):
            set_profile(store, ["crime"])
            run = store.get(
                create_recommendation(
                    store,
                    "youtube",
                    assessment_model="fixture-model",
                    reasoning_effort="low",
                )
            )
            self.assertEqual(
                run["settings"]["ranking_policy_version"], CURRENT_RANKING_POLICY
            )
            item = candidate(1)
            item["engagement_score"] = {"score": 50}
            observation = {
                **quality("fixture"),
                "duration_seconds": 180,
                "width": 360,
                "height": 640,
                "topics": {
                    "specific": ["Art theft"],
                    "broad": ["Art"],
                    "confidence": "high",
                },
            }
            key = item["canonical_id"]
            run["state"].update(shortlist=[item], evidence={key: observation})
            run["state"]["interest_alignment"] = {
                "records": {
                    key: {
                        "version": 1,
                        "matches": ["crime"],
                        "confidence": "high",
                        "fingerprint": fingerprint(item, observation, run["settings"]),
                    }
                }
            }
            for policy, penalty in (
                (1, 0),
                (2, 5),
                (3, 10),
                (4, 10),
                (9, 10),
                (CURRENT_RANKING_POLICY, 24.5455),
            ):
                with (
                    self.subTest(policy=policy),
                    patch(
                        "broader_vids.recommendations.preview.cached_quality",
                        return_value=observation,
                    ),
                ):
                    run["settings"]["ranking_policy_version"] = policy
                    update_preview(store, run)
                selected = run["state"]["preview"][0]
                self.assertEqual(selected["interest_alignment"]["matches"], ["crime"])
                if policy >= 2:
                    adjustment = selected["ranking_adjustments"]
                    self.assertEqual(adjustment["short_video_penalty"], penalty)
                    self.assertAlmostEqual(
                        selected["score"],
                        adjustment["score_before_duration_penalty"]
                        - penalty
                        - (5 if policy >= 4 else 0),
                    )
                else:
                    self.assertNotIn("ranking_adjustments", selected)
            self.assertEqual(
                store.db.execute(
                    "SELECT COUNT(*) FROM recommendation_exposures"
                ).fetchone()[0],
                0,
            )

            from broader_vids.recommendations.service import _publish_locked
            from broader_vids.learning.service import ensure_model
            from broader_vids.storage import utc_now
            import json

            with store.db:
                store.db.execute(
                    "INSERT INTO video_state VALUES(?,?,?,0,0,1,?)",
                    (key, "youtube", json.dumps(item), utc_now()),
                )
                store.db.execute(
                    "INSERT INTO recommendation_exposures VALUES(?,?,?,?)",
                    (run["id"], key, 1, utc_now()),
                )
            with patch(
                "broader_vids.recommendations.preview.cached_quality",
                return_value=observation,
            ):
                update_preview(store, run)
            _publish_locked(store, run, ensure_model(store), prepare_only=True)
            self.assertEqual(run["state"]["preview"], run["state"]["selected"])
            self.assertAlmostEqual(
                run["state"]["selected"][0]["components"]["diversity"], 100 / 1.1
            )

    def test_legacy_policy_preserves_score_and_shape(self):
        selected = self.rank_one(120, ranking_policy_version=1)
        self.assertEqual(selected["score"], 80.0)
        self.assertNotIn("ranking_adjustments", selected)
        with self.assertRaisesRegex(ValueError, "Unsupported ranking policy"):
            self.rank_one(120, ranking_policy_version=CURRENT_RANKING_POLICY + 1)


if __name__ == "__main__":
    unittest.main()
