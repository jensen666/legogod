# -*- coding: utf-8 -*-
"""tools/shape_review.py（方案 03 项历史失败复盘）的回归测试。

只读历史证据（artifacts/e2e-20/20261114-1332-mode20-paired），不联网、不调用真实模型。
覆盖：40 任务覆盖、失败口径与主因合计可复算、初稿 vs 终稿复算、断言误判离线审计、
证据可用性标记、旁证分母隔离、交付 JSON/MD 与工具重算一致。
"""
import json
import os
import sys
import unittest
from collections import Counter

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from tools import shape_review as review  # noqa: E402

_REPORT = None


def report():
    """构建一次报告，供全部用例复用（40 任务/约 140 个模型文件）。"""
    global _REPORT
    if _REPORT is None:
        _REPORT = review.build_report()
    return _REPORT


def task(case_id, arm):
    for item in report()["tasks"]:
        if item["case"] == case_id and item["arm"] == arm:
            return item
    raise AssertionError(f"任务缺失：{case_id}/{arm}")


class ReviewCoverageTest(unittest.TestCase):
    def test_report_covers_40_tasks(self):
        data = report()
        self.assertEqual(data["scope"]["tasks"], 40)
        self.assertEqual(len(data["tasks"]), 40)
        combos = {(item["case"], item["arm"]) for item in data["tasks"]}
        self.assertEqual(len(combos), 40)
        for case_id in review.CASES:
            for arm in review.ARMS:
                self.assertIn((case_id, arm), combos)

    def test_every_task_has_required_fields(self):
        required = (
            "case", "arm", "run_id", "failed", "failure_basis", "main_cause",
            "secondary_causes", "earliest_stage", "draft_vs_final",
            "revisions", "evidence", "feature_failures",
        )
        for item in report()["tasks"]:
            for key in required:
                self.assertIn(key, item, f"{item['case']}/{item['arm']} 缺字段 {key}")

    def test_self_check_all_ok(self):
        self.assertTrue(report()["self_check"]["all_ok"], report()["self_check"])


class FailureCaliberTest(unittest.TestCase):
    def test_failure_caliber_matches_task_flags(self):
        tasks = report()["tasks"]
        failed = [item for item in tasks if item["failed"]]
        expected = [item for item in tasks
                    if not item["task_ok"] or item.get("assert_ok_recomputed") is False]
        self.assertEqual(len(failed), len(expected))
        self.assertEqual(report()["stats"]["failed"], len(failed))
        self.assertEqual(report()["stats"]["passed"], len(tasks) - len(failed))
        for item in failed:
            self.assertIn(item["failure_basis"],
                          ("交付但需求断言未通过", "未交付"))
            if not item["delivered"]:
                self.assertEqual(item["failure_basis"], "未交付")

    def test_main_cause_sum_recomputed_from_tasks(self):
        """主因计数必须能从逐题记录复算；防止交付物与统计硬编码脱节。"""
        stats = report()["stats"]
        failed = [item for item in report()["tasks"] if item["failed"]]
        counter = Counter(item["main_cause"] for item in failed)
        reported = {item["cause"]: item["count"] for item in stats["main_cause_counts"]}
        self.assertEqual(reported, dict(counter))
        self.assertEqual(stats["main_cause_sum"], len(failed))
        self.assertEqual(sum(reported.values()), len(failed))

    def test_taxonomy_and_stage_values_are_fixed(self):
        tasks = report()["tasks"]
        failed = [item for item in tasks if item["failed"]]
        self.assertEqual(tuple(report()["taxonomy"]), review.FAILURE_CAUSES)
        for item in failed:
            self.assertIn(item["main_cause"], review.FAILURE_CAUSES)
            for cause in item["secondary_causes"]:
                self.assertIn(cause, review.FAILURE_CAUSES)
                self.assertNotEqual(cause, item["main_cause"])
            self.assertIn(item["earliest_stage"], review.STAGES)
            self.assertIn(item["draft_vs_final"], review.DVF)

    def test_success_tasks_have_no_cause(self):
        for item in report()["tasks"]:
            if not item["failed"]:
                self.assertIsNone(item["main_cause"])
                self.assertEqual(item["secondary_causes"], [])

    def test_block_count_only_tasks_are_separate(self):
        """仅块数不足单独归类：该组硬失败只差目标规模；如另有特征失败须由断言误判次因解释。"""
        for item in report()["tasks"]:
            if item["draft_vs_final"] != "仅块数不足":
                continue
            self.assertTrue(item["block_fail"], f"{item['case']}/{item['arm']} 块数未达标")
            feature_failures = [check for check in item["feature_failures"]
                                if check["name"] != "require_parts"]
            if feature_failures:
                self.assertIn("评审或断言误判", item["secondary_causes"],
                              f"{item['case']}/{item['arm']} 特征失败未归因")
                self.assertEqual(item["assertion_audit"] is not None, True,
                                 f"{item['case']}/{item['arm']} 缺断言审计证据")


class DraftVsFinalTest(unittest.TestCase):
    def _feature(self, case_id, arm, name):
        for check in task(case_id, arm)["feature_failures"]:
            if check["name"] == name:
                return check
        raise AssertionError(f"{case_id}/{arm} 无失败检查 {name}")

    def test_revision_regression_cases(self):
        """初稿已通过的检查在终稿失败：M07-fid 收分、M06-fid 非实心、M01-fid 并集。"""
        self.assertTrue(self._feature("M07", "fidelity", "cigar_taper_min")["draft_ok"])
        self.assertTrue(self._feature("M06", "fidelity", "g_not_solid_block")["draft_ok"])
        self.assertTrue(self._feature("M01", "fidelity", "parts_union_components")["draft_ok"])

    def test_initial_draft_failures_are_not_retrofitted(self):
        """初稿即失败的检查不得被标成 draft_ok（不从终稿反推初稿）。"""
        # M05-fast/M12-fast 已由 2026-12-15 测量修正翻转（旧断言误判），改用仍失败案例。
        self.assertFalse(self._feature("M01", "fast", "wall_opening_min")["draft_ok"])
        self.assertFalse(self._feature("M17", "fidelity", "shell_roof_min")["draft_ok"])
        self.assertFalse(self._feature("M16", "fast", "legs_splay_min")["draft_ok"])

    def test_draft_final_revisions_recorded(self):
        item = task("M06", "fidelity")
        versions = item["evidence"]["model_revisions"]
        self.assertEqual(versions[0], "r001")
        self.assertEqual(versions[-1], "r007")
        self.assertEqual(len(versions), len(item["revision_chain"]))


class AssertionAuditTest(unittest.TestCase):
    """已确认的断言误判候选必须能用最终模型离线复算，不靠人工口述。"""

    def test_crenellation_part_mismatch_fixed_by_measurement_correction(self):
        for case_id in ("M05",):
            for arm in review.ARMS:
                audit = task(case_id, arm)["assertion_audit"]
                self.assertEqual(audit["kind"], "crenellated_top_min")
                # 2026-12-15 测量修正后：窄判据也会并入顶部独立垛口部位，旧误判已修复。
                self.assertTrue(audit["narrow_ok"])
                self.assertTrue(audit["wide_ok"])
                self.assertGreater(audit["battlements_cells"], 0)
                self.assertFalse(task(case_id, arm)["failed"])
                self.assertTrue(task(case_id, arm)["measurement_flip"])

    def test_bridge_pier_projection_mismatch(self):
        m13 = task("M13", "fidelity")["assertion_audit"]
        self.assertEqual(m13["kind"], "g_legs_separate_min")
        self.assertEqual(m13["required"], 4)
        self.assertLess(m13["xz_components_all"], m13["required"])
        self.assertGreaterEqual(m13["contact_components"], m13["required"])
        # 测量修正后 M13-fidelity 已按落地层独立墩脚通过（旧断言按整体 xz 投影误判）。
        self.assertFalse(task("M13", "fidelity")["failed"])
        self.assertTrue(task("M13", "fidelity")["measurement_flip"])
        m03 = task("M03", "fidelity")["assertion_audit"]
        self.assertEqual(m03["required"], 2)
        self.assertLess(m03["xz_components_all"], m03["required"])
        self.assertGreaterEqual(m03["contact_components"], m03["required"])

    def test_body_alias_mismatch(self):
        audit = task("M02", "fidelity")["assertion_audit"]
        self.assertEqual(audit["kind"], "parts_adjacent_min")
        self.assertFalse(audit["narrow_ok"])
        self.assertTrue(audit["alias_ok"])

    def test_audit_only_on_relevant_cases(self):
        kinds = {item["case"] for item in report()["tasks"]
                 if item.get("assertion_audit")}
        self.assertEqual(kinds, {"M02", "M03", "M05", "M11", "M13"})


class EvidenceAvailabilityTest(unittest.TestCase):
    def test_every_task_has_run_and_model_evidence(self):
        for item in report()["tasks"]:
            self.assertTrue(item["evidence"]["run_record"])
            self.assertGreaterEqual(len(item["evidence"]["model_revisions"]), 1)
            self.assertTrue(item["evidence"]["model_revisions"][0].startswith("r"))

    def test_common_evidence_gaps_are_marked(self):
        for item in report()["tasks"]:
            missing = "；".join(item["evidence"]["missing"])
            self.assertIn("规划正文", missing)
            self.assertFalse(item["evidence"]["plan_payload_present"])
            self.assertFalse(item["evidence"]["draft_solution_present"])

    def test_not_delivered_case_marks_skipped_assertion(self):
        item = task("M11", "fast")
        self.assertFalse(item["delivered"])
        self.assertEqual(item["failure_basis"], "未交付")
        self.assertIsNotNone(item["assertion_skipped"])
        self.assertFalse(item["evidence"]["assertion_present"])
        self.assertFalse(item["evidence"]["has_solution"])

    def test_delivered_cases_have_solution_and_steps(self):
        for item in report()["tasks"]:
            if item["delivered"]:
                self.assertTrue(item["evidence"]["has_solution"],
                                f"{item['case']}/{item['arm']} 缺 solution")
                self.assertTrue(item["evidence"]["has_steps_md"],
                                f"{item['case']}/{item['arm']} 缺拼装步骤")


class MeasurementCorrectionTest(unittest.TestCase):
    """2026-12-15 测量修正后的历史复盘：按当前冻结断言重算并保留旧→新说明。"""

    def test_flip_list_and_numbers(self):
        mc = report()["measurement_correction"]
        self.assertEqual(mc["flipCount"], 4)
        self.assertEqual(mc["recordedRequirementPass"], 10)
        self.assertEqual(mc["recomputedRequirementPass"], 14)
        self.assertEqual(report()["stats"]["failed"], 26)
        self.assertEqual(report()["stats"]["passed"], 14)
        pairs = {(item["case"], item["arm"]) for item in mc["flips"]}
        self.assertEqual(pairs, {("M05", "fast"), ("M05", "fidelity"),
                                 ("M12", "fast"), ("M13", "fidelity")})
        self.assertTrue(mc["assertionVersion"].startswith("m-assert-v1-"))

    def test_flip_tasks_are_measurement_only(self):
        for item in report()["measurement_correction"]["flips"]:
            task_item = task(item["case"], item["arm"])
            self.assertTrue(task_item["measurement_flip"])
            self.assertEqual(task_item["measurement_flip"]["from"], "旧断言记录未通过")
            self.assertEqual(task_item["measurement_flip"]["to"], "当前冻结断言复算通过")
            self.assertFalse(task_item["failed"])
            self.assertTrue(item["recordedFailing"])

    def test_undelivered_failure_not_flipped(self):
        """未交付（断言跳过）不能当成测量修正翻转（M11-fast）。"""
        m11 = task("M11", "fast")
        self.assertTrue(m11["failed"])
        self.assertFalse(m11["delivered"])
        self.assertIsNone(m11["measurement_flip"])

    def test_markdown_has_measurement_section(self):
        md_path = os.path.join(ROOT, review.OUT_DIR, review.MD_NAME)
        text = open(md_path, "r", encoding="utf-8").read()
        self.assertIn("测量修正（旧断言 → 当前断言）", text)
        for run_id in ("a3374af1", "006d2d12", "5c1fda95", "191a4727"):
            self.assertIn(run_id, text)


class SideEvidenceAndOutputTest(unittest.TestCase):
    def test_side_evidence_has_separate_denominator(self):
        side = report()["side_evidence"]
        self.assertTrue(side["present"])
        self.assertIn("不混", side["note"])
        self.assertEqual(report()["stats"]["tasks_total"], 40)
        self.assertIn("off", side["arms"])
        self.assertIn("on", side["arms"])

    def test_delivered_json_matches_tool(self):
        json_path = os.path.join(ROOT, review.OUT_DIR, review.JSON_NAME)
        self.assertTrue(os.path.exists(json_path), "交付 JSON 不存在")
        with open(json_path, "r", encoding="utf-8") as handle:
            delivered = json.load(handle)
        built = report()
        self.assertEqual(delivered["schema"], built["schema"])
        self.assertEqual(delivered["stats"], built["stats"])
        self.assertEqual(delivered["self_check"], built["self_check"])
        self.assertEqual([item["case"] + "/" + item["arm"] for item in delivered["tasks"]],
                         [item["case"] + "/" + item["arm"] for item in built["tasks"]])

    def test_delivered_markdown_has_required_sections(self):
        md_path = os.path.join(ROOT, review.OUT_DIR, review.MD_NAME)
        self.assertTrue(os.path.exists(md_path), "交付 MD 不存在")
        with open(md_path, "r", encoding="utf-8") as handle:
            text = handle.read()
        for title in ("失败口径与计数", "测量修正（旧断言 → 当前断言）",
                      "40 任务逐题归因表", "证据可用性扫描",
                      "同题初稿 vs 终稿", "前三类问题",
                      "主要问题是否在造型", "旁证：几何契约", "复算方法与自检"):
            self.assertIn(title, text)
        rows = 0
        for line in text.splitlines():
            parts = line.split("|")
            if len(parts) > 2 and parts[1].strip().isdigit():
                rows += 1
        self.assertGreaterEqual(rows, 40, "逐题/证据表行数不足")


if __name__ == "__main__":
    unittest.main()
