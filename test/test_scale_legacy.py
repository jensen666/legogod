# -*- coding: utf-8 -*-
"""需求 §4.5 三例遗留问题的确定性回归测试（原始证据复现 → 修复 → 确定性回归）。

三例各自的原始证据与对应修复：

  * M05 高保真：上一轮旧臂因 part_gate 先失败 → ``shapeImprove.checks=[]``，
    门洞/垛口等义务**从未被检查**，无法判断「支撑修订后的门洞、垛口」是否达标。
    修复：义务检查前移到门禁打回之前并留证（拒绝顺序不变）。
  * M09 快速：上一轮 ``y=1 层无法铺满（128 体素）…rounds=6, budget_exhausted``。
    根因之一是逐层时间预算几何递减（每层拿剩余时间的一半），层数一多末层必然饿死。
    修复：逐层预算按剩余层数均分；同时定向重铺不得延长 deadline、合格解必须保留。
  * M12 高保真：上一轮视觉回滚后交付版本与被评审版本不一致（串版本）。
    修复：产物记录写入 deliveredReviewLink（交付版本 vs 被评审版本同域哈希比对）。

每条用例在对应修复被回退时都会变红：
  * M05：义务检查移回门禁之后 → 记录里 shapeImprove.checks 为空；
  * M09：逐层预算改回「每层拿剩余时间的一半」→ 末层预算几何递减到 0；
  * M12：去掉 delivered_review_link → 没有版本一致性证据。
"""
import json
import os
import sys
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "test"))

from _helpers import IsolatedArtifactsTest, Script, real_solve, resp  # noqa: E402
from legogod import tiler, workflow_ops as wops  # noqa: E402
from legogod import workflow_artifacts as wa  # noqa: E402
from legogod.workflow import run_generation  # noqa: E402


# ============================================================ M05
# 需求原文含门洞与垛口 → 义务编译器会产出 opening_through / crenellated_top 硬义务。
DESC_TOWER = ("一座两层小塔楼：塔身完整不能拆，正面有一个门洞，顶部有垛口，"
              "目标约 30 块积木")

PLAN_TOWER = {"thought": "", "action": "plan_design", "args": {
    "features": ["塔身"], "structure": "塔楼",
    "grid": {"w": 6, "d": 6}, "layers": 6,
    "targetBlocks": 30, "estimatedVoxels": 120, "estimatedParts": 30,
    "subject": {"shape": "compact", "mainParts": ["tower"], "attachments": []},
    "parts": [
        {"id": "tower", "name": "塔身", "required": True, "source": "塔身完整"},
    ],
}}


def _save_tower():
    """塔楼画稿（三维算子路径，与生产主链一致）：塔身实体 + 顶部垛口标注。"""
    return {"thought": "", "action": "save_design3", "args": {
        "name": "测试塔楼", "slug": "legacy-m05-tower", "notes": "",
        "features": ["塔身"], "defaultPart": "tower",
        "ops": [{"op": "box", "x": 0, "y": 0, "z": 0, "w": 6, "d": 6, "h": 6,
                 "part": "tower", "color": "浅灰"}],
    }}


class _FakeChain:
    """最小可用的 chain 替身：只提供义务检查与门禁打回路径用到的接口。"""

    def __init__(self):
        self.failures = []
        self.rejections = []
        self.messages = []
        self.redraws = 0
        self.revision = 0
        self.improve_shape = True
        self.shape_obligations = [
            {"id": "ob_door", "kind": "opening_through", "label": "门洞贯通", "hard": True},
            {"id": "ob_crenel", "kind": "crenellated_top", "label": "顶部垛口", "hard": True},
        ]
        self.obligation_checks = []

    def record_rejection(self, kind, message, part_ids=None):
        self.rejections.append({"kind": kind, "message": message})

    def observe(self, text):
        self.messages.append(text)

    def emit(self, kind, text, data=None):
        self.messages.append(text)


class M05ObligationEvidenceTest(unittest.TestCase):
    """M05：门禁先失败时，需求几何义务的检查证据仍必须留下。"""

    def test_obligation_check_runs_before_gate_rejection(self):
        """顺序回归：义务检查必须先于门禁打回执行（否则门洞/垛口永远没被检查）。"""
        chain = _FakeChain()
        bundle = {
            "model": {"layers": [{"y": 0, "rows": ["##"]}], "totalVoxels": 2},
            "assign": {}, "bound": {"parts": []}, "ops": [],
            "gate_errs": ["表面涂装部位与主体同色"], "bad_part_ids": ["paint"],
        }
        calls = []

        def _fake_eval(_chain, model, assignment=None, parts=None, *, stage="draw",
                       revision=None, record=True):
            calls.append(stage)
            result = {"ok": False, "passed": 0, "total": 2, "results": [],
                      "failed_ids": ["ob_door", "ob_crenel"]}
            _chain.obligation_checks.append({"stage": stage, "ok": False,
                                              "passed": 0, "total": 2})
            return result, [{"id": "ob_door", "kind": "opening_through",
                             "label": "门洞贯通", "hard": True,
                             "errors": ["门洞未贯通"]}]

        with mock.patch.object(wops, "validate_ops_candidate",
                               return_value=([], "draw", bundle)), \
             mock.patch.object(wops.shape_improve, "evaluate_candidate",
                               side_effect=_fake_eval), \
             mock.patch.object(wops, "save_draw_draft",
                               return_value={"args": {}, "revision": 0}), \
             mock.patch.object(wops, "_draft_gate_feedback", return_value=None):
            ok = wops.accept_design3(chain, {"ops": [], "name": "塔楼"}, max_redraws=1)
        self.assertFalse(ok, "门禁未过时不得晋升候选")
        self.assertTrue(calls, "门禁打回前必须先执行需求几何义务检查并留证")
        self.assertTrue(chain.obligation_checks, "义务检查证据必须落在 chain 上")
        self.assertTrue(chain.rejections, "门禁打回仍然记录拒绝（拒绝语义不变）")
        self.assertEqual(chain.rejections[0]["kind"], "gate")

    def test_run_record_keeps_obligation_evidence(self):
        """真实主链：运行记录里必须留下 shapeImprove.checks（可核验的门洞/垛口证据）。"""
        class _Case(IsolatedArtifactsTest):
            def runTest(self):  # noqa: N802 - unittest 入口
                pass

        case = _Case()
        case.setUp()
        prev = os.environ.get("LEGOGOD_SHAPE_IMPROVE")
        os.environ["LEGOGOD_SHAPE_IMPROVE"] = "on"
        try:
            script = Script(resp(PLAN_TOWER), resp(_save_tower()), resp(_save_tower()),
                            resp(_save_tower()))
            run_generation(DESC_TOWER, chat_fn=script, solve_fn=real_solve)
            records = [f for f in os.listdir(case.tmp) if f.startswith("run_")]
            self.assertTrue(records, "应落盘运行记录")
            with open(os.path.join(case.tmp, records[0]), encoding="utf-8") as fh:
                record = json.load(fh)
        finally:
            if prev is None:
                os.environ.pop("LEGOGOD_SHAPE_IMPROVE", None)
            else:
                os.environ["LEGOGOD_SHAPE_IMPROVE"] = prev
            case.doCleanups()
        shape = record.get("shapeImprove") or {}
        self.assertTrue(shape.get("obligations"), "需求原文应编译出门洞/垛口义务")
        kinds = {o.get("kind") for o in shape.get("obligations") or []}
        self.assertTrue(kinds & {"opening_through", "crenellated_top"}, kinds)
        self.assertTrue(shape.get("checks"), "义务检查证据不得为空（§4.5 M05）")


# ============================================================ M09


class M09SolveBudgetTest(unittest.TestCase):
    """M09：铺砖覆盖失败、求解预算与合格解保留。"""

    def test_layer_budget_is_evenly_split(self):
        """逐层预算按剩余层数均分：14 层时每层拿到约 1/14，不是几何递减。"""
        now = 1000.0
        deadline = now + 25.0
        budgets = []
        for idx in range(14):
            dl = tiler._layer_budget(deadline, 14 - idx, now=now)
            budgets.append(dl - now)
            now = dl  # 该层用完自己的预算后再排下一层
        # 均分：每层 ≈ 25/14 秒；旧的「每层拿剩余一半」会让第 14 层拿到 ~0
        for i, b in enumerate(budgets):
            self.assertAlmostEqual(b, 25.0 / 14.0, places=6,
                                   msg=f"第 {i + 1} 层预算不是均分值：{b}")
        # 末层拿到的是最后剩下的全部（不少于下限）
        self.assertGreaterEqual(budgets[-1], 0.5)
        # 合计不得超出总预算
        self.assertLessEqual(sum(budgets), 25.0 + 1e-6)

    def test_old_geometric_budget_would_starve_last_layer(self):
        """对照：旧公式（每层拿剩余时间一半）在 14 层时末层预算趋近 0。"""
        rem = 25.0
        old = []
        for _ in range(14):
            old.append(max(0.5, rem * 0.5))
            rem = max(0.0, rem - old[-1])
        self.assertLess(old[-1], 0.6, "旧公式下末层预算确实被饿死")

    def test_first_valid_solution_is_kept(self):
        """已通过统一校验的合格解必须保留：后续轮次失败不得丢掉可交付方案。"""
        model = {"grid": {"w": 6, "d": 6}, "totalVoxels": 108,
                 "layers": [{"y": i, "rows": ["#" * 6 for _ in range(6)]}
                            for i in range(3)]}
        calls = {"n": 0}

        def _validate(_house, _sol):
            calls["n"] += 1
            # 第一轮合格但块数远离目标；后续轮次全部不合格
            if calls["n"] == 1:
                return {"ok": True}
            return {"ok": False, "errors": ["后续候选不合格"]}

        sol, fail = tiler.solve_with_budget(
            model, model["layers"], rounds=3, validate_fn=_validate,
            target_blocks=1000, log=lambda s: None)
        self.assertIsNotNone(sol, fail)
        self.assertTrue(sol.get("validation", {}).get("ok"))
        self.assertTrue(sol.get("steps"))
        self.assertGreater(calls["n"], 1, "后续轮次仍应继续找更接近的候选")
        # 返回的是第一轮就通过统一校验的那个方案（未被后续失败丢弃）
        self.assertIsNone(fail, "后续轮次失败时不得丢掉已通过的合格解")

    def test_targeted_retiling_never_extends_deadline(self):
        """定向重铺不得延长原 deadline（保护求解预算）。"""
        import time

        model = {"grid": {"w": 6, "d": 6}, "totalVoxels": 108,
                 "layers": [{"y": i, "rows": ["#" * 6 for _ in range(6)]}
                            for i in range(3)]}
        deadline = time.monotonic() + 6.0
        tiler.solve_with_budget(model, model["layers"], rounds=4,
                                 deadline=deadline, target_blocks=500,
                                 log=lambda s: None)
        self.assertLessEqual(time.monotonic(), deadline + 0.5,
                              "定向重铺不得超出原 deadline")


# ============================================================ M12


class _ReviewChain:
    """最小 chain：只提供交付/评审哈希比对所需字段。"""

    def __init__(self, model=None, reviewed=None, revision=2):
        self.model = model
        self.reviewed_model_hash = reviewed
        self.review_state = {"ok": True, "modelHash": reviewed} if reviewed else None
        self.revision = revision


class M12DeliveredReviewLinkTest(unittest.TestCase):
    """M12：实际交付版本与被评审版本必须可核对为同一稿。"""

    def _model(self, tag):
        return {"slug": "boat", "totalVoxels": 10,
                "layers": [{"y": 0, "rows": ["##" + tag]}]}

    def test_link_matches_same_model(self):
        from legogod.workflow_artifacts import model_hash

        model = self._model("##")
        chain = _ReviewChain(model=model, reviewed=model_hash(model))
        link = wa.delivered_review_link(chain, "r002")
        self.assertTrue(link["matched"], link)
        self.assertEqual(link["revision"], "r002")

    def test_link_detects_rollback_mismatch(self):
        """视觉回滚后另发版本：交付版本与被评审版本必须被判定为不同。"""
        from legogod.workflow_artifacts import model_hash

        reviewed_model = self._model("##")
        delivered_model = self._model("..")
        chain = _ReviewChain(model=delivered_model,
                             reviewed=model_hash(reviewed_model))
        link = wa.delivered_review_link(chain, "r003")
        self.assertFalse(link["matched"], link)
        self.assertIn("不同", link["reason"])

    def test_link_reports_missing_evidence(self):
        chain = _ReviewChain(model=self._model("##"), reviewed=None)
        link = wa.delivered_review_link(chain, "r001")
        self.assertIsNone(link["matched"], link)
        self.assertIn("评审", link["reason"])


if __name__ == "__main__":
    unittest.main()
