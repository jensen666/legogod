# -*- coding: utf-8 -*-
"""评审三态分离 + 统计口径的确定性回归测试（全部本地合成数据，不联网、不调 LLM）。

覆盖：
  1. 断言层（tools/e2e_assert_mode20.py）：review_unavailable / review_failed / review_stale
     三态互不等价——只有「评审不可用」可豁免「已交付必须有评审结果」；「评审已执行但未达标」
     与「评审过期」不豁免，且失败信息写清三态；
  2. 统计层（tools/scale_pair_report.py）：评审三态归类、难度分层以冻结案例池 tier 为准
     （M14 = 复杂）、费用按 fast/fidelity 分别判定（费用未知不得判定达标）。
"""
import os
import sys
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from tools.e2e_assert_mode20 import (  # noqa: E402
    REVIEW_FAILED, REVIEW_STALE, REVIEW_UNAVAILABLE, check_objects_m,
)
from tools import scale_pair_report as spr  # noqa: E402

FAKE_DESC = "测试需求：目标约 10 块积木"


def _cells_to_boxes(cells):
    groups = {}
    for (x, y, z) in cells:
        groups.setdefault((y, z), []).append(x)
    boxes = []
    for (y, z), xs in groups.items():
        xs.sort()
        start = prev = xs[0]
        for value in xs[1:]:
            if value == prev + 1:
                prev = value
                continue
            boxes.append({"x1": start, "x2": prev, "z1": z, "z2": z, "y1": y, "y2": y})
            start = prev = value
        boxes.append({"x1": start, "x2": prev, "z1": z, "z2": z, "y1": y, "y2": y})
    return boxes


def _fake_model():
    cells = {(0, 0, 0), (1, 0, 0)}
    part = {"id": "body", "name": "身体", "role": "solid", "voxels": len(cells),
            "boxes": _cells_to_boxes(cells)}
    layers = [{"y": 0, "rows": ["##"], "cells": [[0, 0], [1, 0]], "module": ["m"],
               "color": None, "colorRows": ["LL"], "count": 2}]
    return {"name": "测试M", "grid": {"w": 2, "d": 1}, "totalVoxels": 2, "slopeVoxels": 0,
            "layers": layers, "parts": [part], "ops": [], "track": "ops"}


def _fake_solution(n_steps=5):
    steps = [{"piece": "B1x1", "x": 0, "z": 0, "layer": 0, "rotate": False, "step": i + 1}
             for i in range(n_steps)]
    return {"validation": {"ok": True}, "steps": steps}


def _fake_case(**over):
    case = {"id": "MXX", "name": "测试案例", "tier": "简单", "desc": FAKE_DESC,
            "target_blocks": 10, "require_parts": [], "checks": [["layers_min", 1]]}
    case.update(over)
    return case


def _fake_record(**over):
    record = {"ok": True, "runId": "x", "revision": 1, "artifacts": {},
              "finalGateReplay": {"ok": True, "errors": []},
              "desc": FAKE_DESC, "mode": "fidelity",
              "counts": {"revise_class1": 0, "revise_class2": 0, "revise_visual": 0}}
    record.update(over)
    return record


class ReviewStateAssertionTest(unittest.TestCase):
    """断言层：三态分离，语义自洽。"""

    def setUp(self):
        patcher = mock.patch("tools.e2e_assert.validate_solution",
                             return_value={"ok": True, "errors": []})
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_unavailable_is_the_only_exemption(self):
        """只有 review_unavailable（评审服务不可用）可豁免「已交付必须有评审结果」。"""
        errors, metrics = check_objects_m(
            _fake_record(reviewFlag=REVIEW_UNAVAILABLE), _fake_model(), _fake_solution(5),
            _fake_case())
        self.assertEqual(errors, [], errors)
        self.assertTrue(metrics["mode_facts"]["review_unavailable"])
        self.assertFalse(metrics["mode_facts"]["review_failed"])
        self.assertFalse(metrics["mode_facts"]["review_stale"])
        self.assertEqual(metrics["mode_review_state"], REVIEW_UNAVAILABLE)

    def test_failed_is_not_treated_as_unavailable(self):
        """review_failed（评过了但分不够）不是评审不可用：缺评审结果即报错，错误信息写清三态。"""
        errors, metrics = check_objects_m(
            _fake_record(reviewFlag=REVIEW_FAILED), _fake_model(), _fake_solution(5),
            _fake_case())
        self.assertTrue(any(REVIEW_FAILED in e for e in errors), errors)
        self.assertTrue(any("不是评审不可用" in e for e in errors), errors)
        self.assertFalse(metrics["mode_facts"]["review_unavailable"])
        self.assertTrue(metrics["mode_facts"]["review_failed"])
        self.assertEqual(metrics["mode_review_state"], REVIEW_FAILED)

    def test_stale_is_recorded_separately(self):
        """review_stale（评审过期）单独记，也不是评审不可用。"""
        errors, metrics = check_objects_m(
            _fake_record(reviewFlag=REVIEW_STALE), _fake_model(), _fake_solution(5),
            _fake_case())
        self.assertTrue(any(REVIEW_STALE in e for e in errors), errors)
        self.assertFalse(metrics["mode_facts"]["review_unavailable"])
        self.assertTrue(metrics["mode_facts"]["review_stale"])
        self.assertEqual(metrics["mode_review_state"], REVIEW_STALE)

    def test_failed_with_review_payload_is_delivered_but_not_qualified(self):
        """有评审结果且标 review_failed：记录自洽不算错，但状态是「有评审但未达标」。"""
        errors, metrics = check_objects_m(
            _fake_record(reviewFlag=REVIEW_FAILED, review={"scores": {"overall": 5.0}}),
            _fake_model(), _fake_solution(5), _fake_case())
        self.assertEqual(errors, [], errors)
        self.assertEqual(metrics["mode_review_state"], REVIEW_FAILED)
        self.assertFalse(metrics["mode_facts"]["review_unavailable"])

    def test_missing_review_without_flag_fails(self):
        """既无评审也无任何标记 → 仍按缺证据报错（不得把三态当兜底豁免）。"""
        errors, metrics = check_objects_m(
            _fake_record(), _fake_model(), _fake_solution(5), _fake_case())
        self.assertTrue(any("缺少视觉评审结果" in e for e in errors), errors)
        self.assertEqual(metrics["mode_review_state"], "missing")


class PairReportCaliberTest(unittest.TestCase):
    """统计层：三态归类、tier 来源、分模式费用判定。"""

    def test_review_state_classification(self):
        self.assertEqual(
            spr._review_state(REVIEW_FAILED, False, True, False, True, True, "fidelity"),
            REVIEW_FAILED)
        self.assertEqual(
            spr._review_state(REVIEW_UNAVAILABLE, True, False, False, False, True, "fidelity"),
            REVIEW_UNAVAILABLE)
        self.assertEqual(
            spr._review_state(REVIEW_STALE, False, False, True, True, True, "fidelity"),
            REVIEW_STALE)
        self.assertEqual(
            spr._review_state(None, False, False, False, True, True, "fidelity"), "scored")
        self.assertEqual(
            spr._review_state(None, False, False, False, False, True, "fidelity"), "missing")
        self.assertEqual(
            spr._review_state(None, False, False, False, False, False, "fast"), "not_reviewed")

    def test_tier_comes_from_frozen_case_pool(self):
        """难度分层唯一来源 = M_CASES.tier（M14 = 复杂）。"""
        self.assertEqual(spr._tier_of("M14"), "复杂")
        self.assertEqual(spr._tier_of("M10"), "简单")
        self.assertIsNone(spr._tier_of("S16"))

    def test_cost_gate_split_by_mode(self):
        """费用按模式分别判定：未知费用不按零算、不可全量核验时不得判定达标。"""
        old = {"costSum": 1.0, "costKnown": 20, "tasks": 20}
        new = {"costSum": 1.1, "costKnown": 20, "tasks": 20}
        verdict = spr._cost_compare(old, new, "fast")
        self.assertTrue(verdict["verdict"])
        self.assertAlmostEqual(verdict["ratio"], 1.1, places=4)
        over = spr._cost_compare(old, {"costSum": 1.3, "costKnown": 20, "tasks": 20}, "fast")
        self.assertFalse(over["verdict"])
        unknown = spr._cost_compare(old, {"costSum": None, "costKnown": 0, "tasks": 20}, "fast")
        self.assertFalse(unknown["verdict"])
        self.assertIn("无法判定", unknown["note"])
        partial = spr._cost_compare(old, {"costSum": 0.5, "costKnown": 19, "tasks": 20}, "fast")
        self.assertFalse(partial["verdict"])
        self.assertIn("无法判定", partial["note"])

    def test_elapsed_gate_missing_p50_is_not_a_pass(self):
        """P50 缺失 → 无法判定（不得用 0 冒充通过）。"""
        verdict = spr._elapsed_compare({"p50S": None}, {"p50S": 10.0}, "fast")
        self.assertFalse(verdict["verdict"])
        self.assertIn("无法判定", verdict["note"])


if __name__ == "__main__":
    unittest.main()
