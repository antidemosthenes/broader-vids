import copy
import json
import unittest
from unittest.mock import Mock

from broader_vids.recommendations.engagement import collect_snapshot, metadata_fresh
from broader_vids.recommendations.ranking import CURRENT_RANKING_POLICY, rank_slate
from broader_vids.recommendations.series import long_series, series_details
from test_recommendations import candidate


def collection_view(titles, duration=3600):
    episodes = []
    for i, title in enumerate(titles, 1):
        episodes.append(
            {
                "bvid": candidate(i, "bilibili")["video_id"],
                "season_id": 300667,
                "section_id": 15,
                "title": title,
                "arc": {"title": title, "duration": duration, "owner": {"mid": 45}},
            }
        )
    return {
        "bvid": episodes[0]["bvid"],
        "title": titles[0],
        "desc": "Test lectures",
        "copyright": 1,
        "stat": {},
        "videos": 1,
        "pages": [{"cid": 100, "page": 1, "duration": duration}],
        "ugc_season": {
            "id": 300667,
            "title": "课程合集",
            "ep_count": len(episodes),
            "sections": [{"id": 15, "title": "正片", "episodes": episodes}],
        },
    }


def with_collection(view):
    http = Mock(spec=["get_json", "last_receipt"], last_receipt={})
    http.get_json.return_value = {"code": 0, "data": {"View": view, "Tags": []}}
    item = candidate(1, "bilibili")
    item["engagement"] = collect_snapshot(http, item)
    http.get_json.assert_called_once()
    return item


class CollectionSeriesTests(unittest.TestCase):
    def test_interleaved_series_isolate_target_and_ignore_announcements(self):
        titles = [
            "MIT Quantum Dynamics Lecture 2: States",
            "Stanford Quantum Dynamics Lecture 1",
            "MIT Quantum Dynamics Lecture 1: Intro",
            "Stanford Quantum Dynamics Lecture 2",
            "MIT Quantum Dynamics trailer",
            "MIT Quantum Dynamics Lecture 4",
            "MIT Quantum Dynamics Lecture 5",
            "MIT Quantum Dynamics Lecture 6",
            "MIT Quantum Dynamics Lecture 8",
        ]
        view = collection_view(titles)
        item = with_collection(view)
        result = long_series(item)
        self.assertEqual(result["source"], "bilibili_collection")
        self.assertEqual(result["part_count"], 6)
        self.assertEqual(result["total_duration_seconds"], 21600)
        self.assertEqual(result["collection_size"], 9)
        self.assertEqual(
            result["member_ids"],
            [candidate(i, "bilibili")["video_id"] for i in [3, 1, 6, 7, 8, 9]],
        )
        self.assertIsNone(long_series(item, 11))
        self.assertTrue(metadata_fresh(item["engagement"], "bilibili", 12))
        legacy = dict(item["engagement"], metadata_version=2)
        self.assertTrue(metadata_fresh(legacy, "bilibili", 11))
        self.assertFalse(metadata_fresh(legacy, "bilibili", 12))
        for version in (3, 4, 5, 6):
            legacy["metadata_version"] = version
            self.assertFalse(metadata_fresh(legacy, "bilibili", CURRENT_RANKING_POLICY))

    def test_named_hash_series_takes_priority_over_shared_suffix(self):
        durations = {4: 894, 1: 1524, 2: 1250, 5: 904, 6: 844, 7: 681, 8: 1957, 9: 1327}
        suffix = "，2026最新电赛教程，控制题"
        titles = [
            f"【电赛】TI教程#{n}{'_' if n == 1 else '，'}主题{n}{suffix}"
            + ("MSPM0" if n >= 5 else "")
            for n in durations
        ]
        titles.extend(
            [
                "电赛TI教程答疑" + suffix,
                "【电赛】小车教程#1" + suffix,
                "云台教程#4" + suffix,
            ]
        )
        view = collection_view(titles, 894)
        view["title"] = titles[0].replace("【电赛】", "电赛")
        rows = view["ugc_season"]["sections"][0]["episodes"]
        for row, duration in zip(rows, durations.values()):
            row["arc"]["duration"] = duration
        item = with_collection(view)
        details = series_details(item, CURRENT_RANKING_POLICY)
        self.assertEqual(details["series_name"], "【电赛】TI教程")
        self.assertIn("【电赛】TI教程#{n}", details["matching_rule"])
        self.assertEqual(details["part_count"], 8)
        self.assertEqual(details["total_duration_seconds"], 9381)
        self.assertEqual(
            details["member_ids"], [rows[i]["bvid"] for i in (1, 2, 0, 3, 4, 5, 6, 7)]
        )
        self.assertIsNone(long_series(item))

    def test_hash_series_accepts_cosmetic_variants_but_verifies_the_selected_title(
        self,
    ):
        view = collection_view(["【基础】控制＃１，入门", "基础控制#2_实践"], 9100)
        view["title"] = "[基础]控制#1，入门"
        self.assertEqual(long_series(with_collection(view))["part_count"], 2)
        for other in ["进阶控制#1，入门", "基础控制#2，入门", "基础控制#1，其他"]:
            with self.subTest(other=other):
                view["title"] = other
                self.assertIsNone(long_series(with_collection(view)))

    def test_redundant_leading_number_is_not_part_of_the_hash_label(self):
        view = collection_view(["01. 【电赛】TI教程#1", "02. 【电赛】TI教程#2"], 9100)
        self.assertEqual(
            long_series(with_collection(view))["series_name"], "【电赛】TI教程"
        )

    def test_hash_series_rejects_ambiguous_numbers_and_unrelated_names(self):
        for titles in [
            ["控制教程#1", "控制教程#1", "控制教程#2"],
            ["控制教程#1", "控制教程#3"],
            ["控制教程#2025", "控制教程#2026"],
            ["控制教程#1，电赛入门实践课程", "小车教程#2，电赛入门实践课程"],
            [
                "控制教程答疑，电赛入门实践课程",
                "控制教程#1，电赛入门实践课程",
                "控制教程#2，电赛入门实践课程",
            ],
            ["控制教程#1，入门", "控制教程#2，预告"],
        ]:
            with self.subTest(titles=titles):
                self.assertIsNone(
                    long_series(with_collection(collection_view(titles, 9100)))
                )

    def test_snapshot_keeps_only_matched_ids_and_a_bounded_title_sample(self):
        titles = [f"第{n}课-电学-主题{n}" for n in range(1, 31)]
        view = collection_view(titles + ["无关视频"])
        item = json.loads(json.dumps(with_collection(view)))
        snapshot = item["engagement"]["collection"]
        self.assertNotIn("episodes", snapshot)
        self.assertNotIn("无关视频", json.dumps(snapshot, ensure_ascii=False))
        self.assertEqual(snapshot["part_titles"], titles[:6] + titles[-6:])
        self.assertEqual(snapshot["collection_size"], 31)
        self.assertEqual(len(snapshot["member_ids"]), 30)
        self.assertEqual(long_series(item)["total_duration_seconds"], 30 * 3600)

    def test_invalid_cached_match_cannot_trigger_the_deduction(self):
        view = collection_view(["第一课-电学-电场", "第二课-电学-磁场"], 9100)
        item = with_collection(view)
        self.assertIsNotNone(long_series(item))
        for change in [
            {"video_id": candidate(2, "bilibili")["video_id"]},
            {"member_ids": [item["video_id"], item["video_id"]]},
            {"member_ids": [item["video_id"], "invalid"]},
            {"part_count": 3},
            {"collection_size": 1},
            {"total_duration_seconds": "18200"},
            {"part_titles": ["Only one title"]},
            {"part_titles": [None, "Title"]},
            {"part_count": 2.0},
            {"matching_rule": []},
            {"series_name": " "},
            {"section_id": False},
        ]:
            with self.subTest(change=change):
                changed = copy.deepcopy(item)
                changed["engagement"]["collection"].update(change)
                self.assertIsNone(long_series(changed))

    def test_inconsistent_selected_archive_is_not_counted(self):
        view = collection_view(["光学 第1讲", "光学 第2讲"], 9100)
        view["aid"] = 10
        arc = view["ugc_season"]["sections"][0]["episodes"][0]["arc"]
        arc["aid"] = 11
        self.assertIsNone(long_series(with_collection(view)))
        arc["aid"] = 10
        view["title"] = "另一门课程"
        self.assertIsNone(long_series(with_collection(view)))

    def test_collection_cannot_override_the_duration_of_the_selected_upload(self):
        view = collection_view(["光学 第1讲", "光学 第2讲"], 600)
        view["ugc_season"]["sections"][0]["episodes"][0]["arc"]["duration"] = 18000
        for declared in (None, 18000):
            if declared:
                view["duration"] = declared
            item = with_collection(view)
            self.assertIsNone(long_series(item))
            self.assertIn(
                "inconsistent", series_details(item, CURRENT_RANKING_POLICY)["reason"]
            )

    def test_normalization_sequence_and_numbered_section(self):
        for left, right in [
            ("【高清】量子動力學 第十二講：能量", "量子 动力学第１３讲 动量【附课件】"),
            ("高等数学 第一百零二课", "高等数学 第103课时"),
            ("Physics Lesson 03", "PHYSICS lesson 4"),
            ("Physics Course 1", "Physics Course 2"),
            ("Physics Part 1", "Physics Part 2"),
            ("Physics EP03", "Physics Episode 04"),
            ("Lecture 1 Intro", "Lecture 2 Wave functions"),
        ]:
            with self.subTest(left=left):
                view = collection_view([left, right], 9200)
                view["ugc_season"]["sections"][0]["title"] = "MIT Quantum Mechanics"
                self.assertEqual(long_series(with_collection(view))["part_count"], 2)

    def test_same_position_across_sections(self):
        view = collection_view(
            [
                "优质课高中/省赛 涡流、电磁阻尼和电磁驱动",
                "优质课高中/市赛 万有引力定律",
                "其他 优质课高中/省赛 光学",
                "优质课高中／省赛 万有引力定律",
                "优质课高中/省赛：张老师 机械波",
            ],
            6000,
        )
        season = view["ugc_season"]
        season["title"] = "高中优质课"
        rows = season["sections"][0]["episodes"]
        rows[0]["title"] = "涡流"
        rows[1]["title"] = "优质课高中/省赛 万有引力定律"
        other = rows.pop()
        other["section_id"] = 16
        season["sections"].append({"id": 16, "episodes": [other]})
        rows.append(copy.deepcopy(rows[-1]))
        season["ep_count"] += 1
        item = with_collection(view)
        self.assertIsNone(long_series(item))
        self.assertEqual(series_details(item, 12)["total_duration_seconds"], 18000)
        other["arc"]["duration"] += 1
        result = long_series(with_collection(view))
        self.assertEqual(result["series_name"], "优质课高中/省赛")
        self.assertEqual(result["collection_size"], 5)
        self.assertEqual(result["part_count"], 3)
        self.assertEqual(result["total_duration_seconds"], 18001)
        self.assertEqual(
            result["member_ids"],
            [rows[0]["bvid"], rows[3]["bvid"], other["bvid"]],
        )

    def test_label_applies_to_any_collection_and_keeps_distinct_categories_separate(
        self,
    ):
        view = collection_view(
            ["优质课高中/省赛 电磁学", "优质课高中/市赛 热学"], 19000
        )
        self.assertIsNone(long_series(with_collection(view)))
        season = view["ugc_season"]
        rows = season["sections"][0]["episodes"]
        rows[1]["arc"]["title"] = rows[1]["title"] = "优质课高中/省赛 热学"
        self.assertIsNotNone(long_series(with_collection(view)))
        season["id"] = 300668
        for row in rows:
            row["season_id"] = season["id"]
        self.assertIsNotNone(long_series(with_collection(view)))

    def test_same_middle_position_without_transitive_matches(self):
        for label in ["大学物理实验课堂", "Practical Physics Workshop", "【基础光学】"]:
            titles = [
                f"光学 {label} 反射",
                "光学 独立讲座",
                f"磁场 {label} 感应",
                f"刚体运动 {label} 经典力学专题",
                "经典力学专题 平抛运动",
                f"{label} 预告",
                f"{label} 运动",
                f"力学 {label}",
            ]
            with self.subTest(label=label):
                result = long_series(with_collection(collection_view(titles, 6100)))
                self.assertEqual(result["part_titles"], [titles[i] for i in (0, 2, 3)])
                self.assertEqual(result["total_duration_seconds"], 18300)

    def test_infer_numbered_title_pattern_and_separate_parallel_courses(self):
        titles = [
            "第一课-电学-法拉第",
            "第一课-力学-牛顿",
            "第二课-电学-电场线",
            "第二课-力学-惯性",
            "第三课-磁学-电学",
            "第四课-谈谈电学-电荷",
            "第五课:电学:电流",
        ]
        item = with_collection(collection_view(titles, 3600))
        details = series_details(item, CURRENT_RANKING_POLICY)
        self.assertEqual(details["series_name"], "电学")
        self.assertIn("第{n}课-电学-{topic}", details["matching_rule"])
        self.assertEqual(details["part_titles"], [titles[0], titles[2]])
        self.assertEqual(details["total_duration_seconds"], 7200)
        self.assertIsNone(long_series(item))
        titles[0], titles[2] = titles[2], titles[0]
        result = long_series(with_collection(collection_view(titles, 9100)))
        self.assertEqual(result["part_titles"], [titles[2], titles[0]])

    def test_infer_layout_from_stable_fields_and_separators(self):
        for titles in [
            ["第一课-电学-法拉第", "第２课 — 电学 — 电场线"],
            ["电学-第一课-法拉第", "电学-第二课-电场线"],
            ["法拉第-电学-第一课", "电场线的方向-电学-第二课"],
            ["第一课-法拉第-电学", "第二课-电场线-电学"],
            ["01|电学|法拉第", "02|电学|电场线"],
            ["法拉第-电学-实验", "电场线的方向-电学-演示"],
            ["【电学】法拉第", "【电学】电场线"],
        ]:
            with self.subTest(titles=titles):
                result = long_series(with_collection(collection_view(titles, 9100)))
                self.assertEqual(result["series_name"], "电学")
                self.assertEqual(result["part_titles"], titles)
                self.assertIn("Title pattern", result["matching_rule"])

    def test_repeated_subject_separates_courses_under_one_heading(self):
        titles = [
            "物理-第一课-电学-法拉第",
            "物理-第一课-力学-牛顿",
            "物理-第二课-电学-电场线",
            "物理-第二课-力学-惯性",
        ]
        result = long_series(with_collection(collection_view(titles, 9100)))
        self.assertIn("物理-第{n}课-电学-{topic}", result["matching_rule"])
        self.assertEqual(result["part_titles"], titles[::2])
        result = long_series(with_collection(collection_view(titles[:3], 9100)))
        self.assertEqual(result["part_titles"], titles[::2])

    def test_repeated_topics_cannot_override_a_valid_episode_sequence(self):
        titles = [
            "第一课-电学-实验演示",
            "第二课-电学-课后练习",
            "第一课-力学-实验演示",
            "第二课-力学-课后练习",
        ]
        result = long_series(with_collection(collection_view(titles, 9100)))
        self.assertEqual(result["series_name"], "电学")
        self.assertEqual(result["part_titles"], titles[:2])

    def test_unnumbered_parallel_courses_take_priority_over_a_shared_heading(self):
        titles = [
            "大学物理实验课堂-电学-电场",
            "大学物理实验课堂-力学-牛顿",
            "大学物理实验课堂-电学-电势",
            "大学物理实验课堂-力学-惯性",
        ]
        item = with_collection(collection_view(titles, 5000))
        result = series_details(item, CURRENT_RANKING_POLICY)
        self.assertEqual(result["part_titles"], titles[::2])
        self.assertEqual(result["total_duration_seconds"], 10000)
        self.assertIsNone(long_series(item))

    def test_shared_word_without_a_common_pattern_is_insufficient(self):
        for titles in [
            ["第一课-电学-法拉第", "第二课-电场线-电学"],
            ["第一课-电学-法拉第", "第二课:电学:电场线"],
            ["第一课-电学-法拉第", "第二课-电学基础-电场线"],
            ["第一课-电-法拉第", "第二课-电-电场线"],
            ["第一课-电学-法拉第", "第二课-电学-电场线", "第二课-电学-电荷"],
            ["第一课-电学-法拉第", "第三课-电学-电场线"],
            ["电学-法拉第", "电学-电场线"],
            ["1-电学-法拉第", "2-力学-牛顿"],
            ["法拉第 电学 演示", "热学 电学 公开课"],
            ["光学-大学物理实验课堂-演示", "入门-光学-大学物理实验课堂-解析"],
        ]:
            with self.subTest(titles=titles):
                self.assertIsNone(
                    long_series(with_collection(collection_view(titles, 9100)))
                )

    def test_leading_numbers_as_sequence_evidence(self):
        for titles in [
            ["1 幺半群1", "2 幺半群2", "3 群的定义"],
            ["01. 原子", "０２、分子", "【03】物质"],
            ["一、集合", "二、映射", "三、关系"],
        ]:
            with self.subTest(titles=titles):
                view = collection_view(
                    [titles[1], "课程介绍", titles[2], titles[0]], 6100
                )
                result = long_series(with_collection(view))
                self.assertEqual(result["part_titles"], titles)
                self.assertEqual(result["matching_rule"], "Consecutive leading numbers")

    def test_numbered_courses_with_shared_suffixes(self):
        titles = [
            "02 矩阵 | 大学线性代数课程",
            "01 平面 | 解析几何基础课程",
            "01 向量 | 大学线性代数课程",
            "02 圆锥 | 解析几何基础课程",
        ]
        result = long_series(with_collection(collection_view(titles, 9100)))
        self.assertEqual(result["part_titles"], [titles[2], titles[0]])
        self.assertEqual(result["series_name"], "大学线性代数课程")

    def test_numbers_in_a_subtopic_do_not_hide_the_shared_series(self):
        titles = [
            "优质课高中/省赛 重力与弹力 第一课时",
            "优质课高中/省赛 重力与弹力 第二课时",
            "优质课高中/省赛 摩擦力",
            "优质课高中/全国赛 摩擦力",
        ]
        result = long_series(with_collection(collection_view(titles, 6100)))
        self.assertEqual(result["part_titles"], titles[:3])

    def test_display_prefix_must_preserve_the_original_title(self):
        view = collection_view(["幺半群", "群的定义"], 9100)
        first, second = view["ugc_season"]["sections"][0]["episodes"]
        first["title"] = "1 幺半群"
        second["title"] = "2 其他"
        self.assertIsNone(long_series(with_collection(view)))
        second["title"] = "2 群的定义"
        self.assertEqual(long_series(with_collection(view))["part_count"], 2)

    def test_ambiguous_labels_and_weak_numbers_do_not_form_a_group(self):
        for titles in [
            ["2024 量子力学", "2025 量子力学"],
            ["1.25 光学", "2.50 热学"],
            ["1 入门", "3 进阶"],
            ["1 入门", "2 进阶", "1 其他"],
            ["大学物理实验课堂/省赛 入门", "光学 大学物理实验课堂/市赛 其他"],
            [
                "大学物理实验课堂 电磁学实验精讲",
                "大学物理实验课堂 热学",
                "力学 电磁学实验精讲",
            ],
            ["MIT Quantum Dynamics", "Stanford Quantum Dynamics"],
            ["MIT Quantum Dynamics Advanced", "Stanford Quantum Dynamics Advanced"],
            [
                "Oxford University Quantum Dynamics Advanced",
                "Stanford University Quantum Dynamics Advanced",
            ],
            [
                "University of Oxford Quantum Dynamics Advanced",
                "University of Toronto Quantum Dynamics Advanced",
            ],
            ["量子动力学 - MIT", "量子动力学 - Stanford"],
            ["MIT - Quantum Dynamics", "Stanford - Quantum Dynamics"],
            ["独立视频 量子动力学", "公开课 量子动力学"],
            ["清华大学 量子动力学基础课程", "北京大学 量子动力学基础课程"],
        ]:
            with self.subTest(titles=titles):
                self.assertIsNone(
                    long_series(with_collection(collection_view(titles, 9100)))
                )

    def test_number_only_match_stops_at_a_gap_or_section_boundary(self):
        view = collection_view(["2 群的定义", "1 幺半群", "5 习题", "3 群同态"], 9100)
        sections = view["ugc_season"]["sections"]
        other = sections[0]["episodes"].pop()
        other["section_id"] = 16
        sections.append({"id": 16, "episodes": [other]})
        result = long_series(with_collection(view))
        self.assertEqual(result["part_titles"], ["1 幺半群", "2 群的定义"])
        self.assertEqual(result["total_duration_seconds"], 18200)

    def test_prefix_deduction_requires_a_recorded_course(self):
        titles = ["优质课高中/省赛 涡流、电磁阻尼和电磁驱动"] + [
            f"优质课高中/省赛 {topic}"
            for topic in ["万有引力", "热学", "磁场", "波动", "光学", "运动学"]
        ]
        item = with_collection(collection_view(titles, 2596))
        item["title"] = titles[0]
        item["engagement_score"] = {"score": 50}
        evidence = {item["canonical_id"]: {"quality": 75, "duration_seconds": 2596}}
        for confidence, expected in [("low", 0), ("medium", 25), ("high", 25)]:
            item["interest_alignment"] = {
                "course_recording": {
                    "status": "recorded_course",
                    "confidence": confidence,
                }
            }
            ranked = rank_slate(
                [item],
                evidence,
                {"interests": ["physics"]},
                {
                    "quality": 1,
                    "interest": 0,
                    "engagement": 0,
                    "recency": 0,
                    "diversity": 0,
                },
                ranking_policy_version=CURRENT_RANKING_POLICY,
            )
            self.assertEqual(
                ranked[0]["ranking_adjustments"]["course_series_penalty"], expected
            )
            self.assertEqual(ranked[0]["score"], 75 - expected)

    def test_independent_videos_and_ambiguities(self):
        for titles in [
            [
                "量子动力学 MIT 完整版",
                "量子动力学 Stanford 完整版",
                "量子动力学 公开课",
            ],
            ["Quantum dynamics 2025", "Quantum dynamics 2026"],
            ["量子动力学 第1讲", "量子动力学 第3讲"],
            ["MIT Lecture 1", "MIT Lecture 2", "MIT Lecture 1"],
            ["Physics 2025 Lecture 1", "Physics 2026 Lecture 2"],
            ["MIT Course 2025", "MIT Course 2026"],
            ["Physics Lecture 1 (2025)", "Physics Lecture 2 (2026)"],
            ["光学 第一讲 清华大学", "光学 第二讲 北京大学"],
            ["Physics Lecture 1 trailer", "Physics Lecture 2"],
            ["Lecture 1 Intro", "Lecture 2 History"],
            ["力学 第1讲【李老师】", "力学 第2讲【王老师】"],
            ["Physics Lecture 1 Part 1", "Physics Lecture 2 Part 1"],
        ]:
            with self.subTest(titles=titles):
                item = with_collection(collection_view(titles, 10000))
                self.assertIsNone(long_series(item))
                self.assertIn("reason", series_details(item, 12))

    def test_section_source_and_display_boundaries(self):
        view = collection_view(["磁学 第一讲", "磁学 第二讲"], 9100)
        sections = view["ugc_season"]["sections"]
        second = sections[0]["episodes"][1]
        second["arc"]["owner"]["mid"] = 90
        self.assertIsNone(long_series(with_collection(view)))
        second["arc"]["owner"]["mid"] = 45
        second["title"] = "磁学 第三讲"
        self.assertIsNone(long_series(with_collection(view)))
        second["title"] = "电学 第二讲"
        self.assertIsNone(long_series(with_collection(view)))
        second["title"] = "磁学 第二讲"
        second["section_id"] = 16
        sections.append({"id": 16, "episodes": [sections[0]["episodes"].pop()]})
        self.assertEqual(long_series(with_collection(view))["part_count"], 2)

    def test_display_numbering_must_agree_with_original_course(self):
        view = collection_view(["MIT Physics Intro", "Stanford Mechanics Intro"], 9200)
        first, second = view["ugc_season"]["sections"][0]["episodes"]
        first["title"] = "MIT Physics Lecture 1"
        second["title"] = "MIT Physics Lecture 2"
        self.assertIsNone(long_series(with_collection(view)))
        second["arc"]["title"] = "MIT Physics Mechanics"
        self.assertEqual(long_series(with_collection(view))["part_count"], 2)
        view["duration"] = 600
        self.assertIsNone(long_series(with_collection(view)))

    def test_verification_and_duplicate_identity(self):
        view = collection_view(["物理 第1讲", "物理 第2讲"], 9100)
        season = view["ugc_season"]
        rows = season["sections"][0]["episodes"]
        rows.append(copy.deepcopy(rows[-1]))
        season["ep_count"] += 1
        item = with_collection(view)
        self.assertEqual(long_series(item)["total_duration_seconds"], 18200)
        for row in [
            {"arc": {}},
            {"bvid": "wrong"},
            {"season_id": 8},
            {"section_id": 55},
            {"arc": {"duration": -50, "title": "物理 第2讲"}},
            {"title": "冲突"},
        ]:
            with self.subTest(row=row):
                changed = copy.deepcopy(view)
                changed["ugc_season"]["sections"][0]["episodes"][-1].update(row)
                self.assertIsNone(long_series(with_collection(changed)))
        season["ep_count"] = 4
        self.assertIn("incomplete", series_details(with_collection(view), 12)["reason"])
        season["ep_count"] = 3
        rows[0]["bvid"] = candidate(9, "bilibili")["video_id"]
        self.assertIsNone(long_series(with_collection(view)))

    def test_only_group_duration_counts_and_archive_takes_precedence(self):
        view = collection_view(
            [f"光学 第{i}集" for i in range(1, 6)] + ["其他 第1集", "其他 第2集"]
        )
        self.assertIsNone(long_series(with_collection(view)))
        view["ugc_season"]["sections"][0]["episodes"][2]["arc"]["duration"] += 1
        view["videos"] = 2
        view["pages"] = [{"page": 1, "duration": 1200}, {"page": 2, "duration": 2400}]
        item = with_collection(view)
        self.assertEqual(long_series(item)["total_duration_seconds"], 18001)
        item["engagement"]["pages"][1]["duration"] = 17000
        self.assertEqual(long_series(item)["source"], "bilibili_parts")
        self.assertEqual(long_series(item, 11)["total_duration_seconds"], 18200)
        view["pages"][1]["duration"] = 17000
        item = with_collection(view)
        self.assertIsNone(item["engagement"]["collection"])
        self.assertEqual(long_series(item)["source"], "bilibili_parts")

    def test_archive_samples_available_titles_in_page_order(self):
        view = collection_view(["Physics"])
        view["videos"] = 16
        view["pages"] = [
            {"page": n, "duration": 1500, "part": str(n) if 1 < n < 16 else None}
            for n in range(16, 0, -1)
        ]
        details = long_series(with_collection(view))
        self.assertEqual(
            details["part_titles"], [str(n) for n in (*range(2, 8), *range(10, 16))]
        )
