# -*- coding: utf-8 -*-
"""§4.2「总费用」门槛的假通过缺陷 + 需求方豁免通道的回归测试。

真实缺陷（2026-12-19 自检发现）：`tools/scale_pair_report.py` 的旧口径门槛用
`(costSum or 0)` 参与比较——**费用缺失时按 0 算**，`0 <= 0 * 1.15` 恒成立，
于是「费用完全不可核验」会被判成**达成**（假通过）。这与需求 §4.5
「费用未知不按零计算，无法核验费用门槛时不得判定达标」直接冲突。
`tools/check_gates.py` 又恰好读的是这份旧口径列表，等于把假通过直接放进了闸门。

本测试锁定三条：
  1. 费用缺失时旧口径门槛必须判「无法判定」（达成=False），不得 0 ≤ 0 假通过；
  2. 闸门判定优先用新口径（caliberV2），旧口径里的假通过不得被采信；
  3. 需求方显式豁免（--waive-unverifiable-cost）只在给出原因时生效，
     且豁免项**单独成节披露**，不混入达标项；不给原因直接拒绝。
"""
import io
import json
import os
import shutil
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from tools import check_gates as cg  # noqa: E402
from tools import scale_pair_report as spr  # noqa: E402


def _v2_gates(cost_known):
    note = None if cost_known else "无法判定：费用未知不按零计算"
    cost = (12.5, 13.0) if cost_known else (None, None)
    return [
        {"指标": "最终造型通过（数字可拼装 ∧ 部位/几何）", "门槛": "≥34/40 且不低于同期旧版",
         "旧版": 34, "新版": 35, "达成": True},
        {"指标": "完整需求通过（历史 B/N ≥ 0.5 口径）", "门槛": "≥28/40",
         "旧版": 28, "新版": 30, "达成": True},
        {"指标": "数字可拼装", "门槛": "≥37/40 且不低于同期旧版",
         "旧版": 37, "新版": 38, "达成": True},
        {"指标": "目标块数命中（已交付且 0.70 ≤ B/N ≤ 1.30）", "门槛": "≥28/40",
         "旧版": 28, "新版": 30, "达成": True},
        {"指标": "最终造型 ∧ 目标块数同时通过", "门槛": "≥28/40，复杂题 ≥12/20",
         "旧版": 28, "新版": 30, "达成": True},
        {"指标": "端到端 P50 耗时（快速 ≤115%）", "门槛": "≤旧版 115%",
         "旧版": 100.0, "新版": 110.0, "达成": True},
        {"指标": "端到端 P50 耗时（高保真 ≤115%）", "门槛": "≤旧版 115%",
         "旧版": 200.0, "新版": 220.0, "达成": True},
        {"指标": "总费用（快速 ≤115%）", "门槛": "≤旧版 115%",
         "旧版": cost[0], "新版": cost[1], "达成": bool(cost_known), "备注": note},
        {"指标": "总费用（高保真 ≤115%）", "门槛": "≤旧版 115%",
         "旧版": cost[0], "新版": cost[1], "达成": bool(cost_known), "备注": note},
    ]


def _legacy_gates(cost_legacy_ok):
    """旧口径列表：费用行按「缺失按 0 算」的 buggy 语义构造（达成=True）。"""
    return [
        {"指标": "最终造型通过（数字可拼装 ∧ 部位/几何）", "门槛": "≥34/40 且不低于同期旧版",
         "旧版": 34, "新版": 35, "达成": True},
        {"指标": "完整需求通过（历史 B/N ≥ 0.5 口径）", "门槛": "≥28/40",
         "旧版": 28, "新版": 30, "达成": True},
        {"指标": "数字可拼装", "门槛": "≥37/40 且不低于同期旧版",
         "旧版": 37, "新版": 38, "达成": True},
        {"指标": "目标块数命中（0.70 ≤ B/N ≤ 1.30）", "门槛": "≥28/40",
         "旧版": 28, "新版": 30, "达成": True},
        {"指标": "最终造型 ∧ 目标块数同时通过", "门槛": "≥28/40，复杂题 ≥12/20",
         "旧版": 28, "新版": 30, "达成": True},
        {"指标": "端到端 P50 耗时（快速 ≤115%）", "门槛": "≤旧版 115%",
         "旧版": 100.0, "新版": 110.0, "达成": True},
        {"指标": "端到端 P50 耗时（高保真 ≤115%）", "门槛": "≤旧版 115%",
         "旧版": 200.0, "新版": 220.0, "达成": True},
        {"指标": "总费用（≤115%）", "门槛": "≤旧版 115%",
         "旧版": None, "新版": None, "达成": bool(cost_legacy_ok)},
    ]


def _half_compare():
    return {"verdict": {"每种模式至少两题": True, "可比较对数": 3,
                        "快速高目标用更多零件": 2, "高保真高目标用更多零件": 2}}


def _review_split():
    return {"baselines": {"AI代评": {"已答": 32, "胜率_平局计入分母": 0.72},
                          "真人评审": {"已答": 0, "胜率_平局计入分母": None}}}


def _mode_fixtures():
    manifest = {"pairs": [{"pairId": "p%d" % i, "case": "M%02d" % i, "comparable": True}
                          for i in range(1, 6)]}
    split = {"pairs": [{"pairId": "p%d" % i, "tier": "复杂",
                         "ai": {"状态": "已评审", "胜方版本": "fidelity"}}
                        for i in range(1, 6)]}
    return manifest, split


class CostGateNoFalsePassTest(unittest.TestCase):
    """费用不可核验时不得假通过。"""

    def test_legacy_gates_do_not_pass_on_missing_cost(self):
        summary = {
            "old": {"finalWorkOk": 34, "requirementOk": 28, "digitalOk": 37,
                    "bandOk": 28, "finalWorkAndBand": 28, "costSum": None},
            "new": {"finalWorkOk": 35, "requirementOk": 30, "digitalOk": 38,
                    "bandOk": 30, "finalWorkAndBand": 30, "costSum": None},
            "newComplex": {"finalWorkAndBand": 13},
            "oldByMode": [{"p50S": 100.0}, {"p50S": 200.0}],
            "newByMode": [{"p50S": 110.0}, {"p50S": 220.0}],
        }
        elapsed = {"fast": {"verdict": True, "note": None},
                   "fidelity": {"verdict": True, "note": None}}
        cost = {"fast": {"verdict": False, "note": "无法判定"},
                "fidelity": {"verdict": False, "note": "无法判定"}}
        gates = spr._legacy_gates(summary, elapsed, cost)
        cost_rows = [g for g in gates if "总费用" in g["指标"]]
        self.assertEqual(len(cost_rows), 1)
        self.assertFalse(cost_rows[0]["达成"],
                         "费用缺失时判达成 = 0 ≤ 0 的假通过，必须判「无法判定」")
        self.assertIn("无法判定", cost_rows[0]["备注"])

    def test_check_gates_prefers_caliber_v2_over_legacy(self):
        """旧口径里的假通过不得被采信（闸门必须按新口径判）。"""
        tmp = tempfile.mkdtemp(prefix="mcode-gates-")
        try:
            pair = os.path.join(tmp, "pair.json")
            with io.open(pair, "w", encoding="utf-8") as fh:
                json.dump({"gates": _legacy_gates(True),
                           "caliberV2": {"gates": _v2_gates(False)}}, fh)
            rows = cg.section_42(json.load(io.open(pair, encoding="utf-8")))
            cost_rows = [r for r in rows if "总费用" in r["项"]]
            self.assertTrue(cost_rows)
            for row in cost_rows:
                self.assertFalse(row["达成"], "费用不可核验时必须判未达成")
                self.assertTrue(row["可豁免"], "费用且无法判定的行应标记为可豁免")
        finally:
            shutil.rmtree(tmp, ignore_errors=True)


class WaiverChannelTest(unittest.TestCase):
    """需求方显式豁免通道。"""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="mcode-gates-")
        self.pair = os.path.join(self.tmp, "pair.json")
        self.half = os.path.join(self.tmp, "half.json")
        self.review = os.path.join(self.tmp, "review.json")
        self.mode_manifest = os.path.join(self.tmp, "mode-manifest.json")
        self.mode_split = os.path.join(self.tmp, "mode-split.json")
        self.gates_json = os.path.join(self.tmp, "gates.json")
        self.gates_md = os.path.join(self.tmp, "gates.md")
        with io.open(self.pair, "w", encoding="utf-8") as fh:
            json.dump({"gates": _legacy_gates(True),
                       "caliberV2": {"gates": _v2_gates(False)}}, fh)
        with io.open(self.half, "w", encoding="utf-8") as fh:
            json.dump(_half_compare(), fh)
        with io.open(self.review, "w", encoding="utf-8") as fh:
            json.dump(_review_split(), fh)
        manifest, split = _mode_fixtures()
        with io.open(self.mode_manifest, "w", encoding="utf-8") as fh:
            json.dump(manifest, fh)
        with io.open(self.mode_split, "w", encoding="utf-8") as fh:
            json.dump(split, fh)

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _args(self):
        return ["--pair-report", self.pair, "--half-compare", self.half,
                "--review-split", self.review, "--mode-manifest", self.mode_manifest,
                "--mode-review-split", self.mode_split,
                "--json", self.gates_json, "--md", self.gates_md]

    def test_without_waiver_cost_blocks(self):
        code = cg.main(self._args())
        self.assertEqual(code, 1, "费用不可核验且未豁免时不得放行默认启用")
        data = json.load(io.open(self.gates_json, encoding="utf-8"))
        self.assertFalse(data["allowDefaultEnable"])
        self.assertTrue(any("总费用" in b for b in data["blockers"]),
                        "费用项必须出现在阻塞项里：%s" % data["blockers"])

    def test_waiver_requires_reason(self):
        code = cg.main(self._args() + ["--waive-unverifiable-cost"])
        self.assertEqual(code, 2, "豁免必须给出原因，否则拒绝执行")
        self.assertFalse(os.path.isfile(self.gates_json), "拒绝时不应落盘判定结果")

    def test_waiver_moves_cost_to_disclosed_section(self):
        reason = "需求方指示：费用不可核验，本项不计入门槛判定"
        code = cg.main(self._args() + ["--waive-unverifiable-cost",
                                       "--waive-reason", reason])
        self.assertEqual(code, 0, "豁免后其余门槛全达成时应放行")
        data = json.load(io.open(self.gates_json, encoding="utf-8"))
        self.assertTrue(data["allowDefaultEnable"])
        self.assertIsNotNone(data.get("waiver"), "豁免必须单独留痕")
        self.assertEqual(data["waiver"]["reason"], reason)
        waived = data["waiver"]["items"]
        self.assertTrue(waived and all("总费用" in w["项"] for w in waived))
        for w in waived:
            self.assertFalse(w["原达成"], "豁免项原判定仍是未达成（不得伪装成达标）")
        # 豁免项不得留在必过项里
        required = [row for sec in data["sections"] for row in sec["项"] if row.get("必过")]
        self.assertFalse(any("总费用" in r["项"] for r in required))
        md = io.open(self.gates_md, encoding="utf-8").read()
        self.assertIn(reason, md, "Markdown 必须披露豁免原因")
        self.assertIn("豁免", md)


if __name__ == "__main__":
    unittest.main()
