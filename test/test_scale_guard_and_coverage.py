# -*- coding: utf-8 -*-
"""两处真实 E2E 缺陷的确定性回归测试。

缺陷 1（规模护栏缺口）：结构候选提交路径（structure_candidates）与算子级修订路径
（workflow_ops.apply_ops_revision）都**没有**调用目标规模校验，于是结构补丁/高保真
修订可以把体量撑出目标规模上限。真实证据：20261219b 新臂 M01 高保真交付 635 体素
（上限 594）、142 块（比值 1.42），revisionChain 显示来源是
「结构候选（模型空间 + 真实求解，统一校验通过）」。

缺陷 2（coverage 误报）：层预算被启发式回溯吃光后，精确求解器被 `_time_left()`
跳过，于是「预算饥饿」被报成「无法铺满」。真实证据：20261219b 半目标 S16 快速
报 y=3 层无法铺满（24 体素），同一层用精确求解器 0.02 秒即可铺出。

两个测试都要求：先复现旧行为（变异检查），再确认修复后行为正确。
"""
import json
import os
import sys
import time
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from legogod import scale_detail, scale_plan, structure_candidates as sc, tiler  # noqa: E402
from legogod.parts_library import PART_MAP  # noqa: E402


def _cells(s):
    out = set()
    for item in s or []:
        x, z = item.split(",")
        out.add((int(x), int(z)))
    return out


# ---------------------------------------------------------------- 缺陷 1

class _Chain:
    """最小链替身：结构候选/规模校验需要的状态与钩子。"""

    def __init__(self, desc="一座小型两层房：两层四壁，底层一扇门、两扇窗，红色坡屋顶，目标约 100 块积木"):
        self.desc = desc
        self.model = None
        self.parts_norm = []
        self.assignment = {}
        self.default_part = "body"
        self.frozen_cells = set()
        self.cores_frozen = False
        self.track = "ops"
        self.ops = []
        self.revision = 0
        self.artifacts = {}
        self.logs = []
        self.scale_target = None
        self.scale_checks = []
        self.scale_quotas = []
        self.plan = None
        self.failures = []
        self.rejections = []

    def emit(self, kind, text, meta=None):
        self.logs.append((kind, text))

    def observe(self, text):
        self.logs.append(("observe", text))

    def record_rejection(self, kind, message, part_ids=None):
        self.rejections.append((kind, message))

    def check_cancel(self):
        pass

    def _record_parts(self):
        pass

    def _version_design(self, note=""):
        self.revision += 1


def _house_with_voxels(voxels):
    """构造一个体素数可控的最小模型（单层矩形），用于规模上限判定。"""
    w = 24
    rows = []
    remaining = voxels
    while remaining > 0:
        row = []
        for x in range(w):
            if remaining <= 0:
                row.append(".")
            else:
                row.append("#")
                remaining -= 1
        rows.append("".join(row))
    total = sum(r.count("#") for r in rows)
    return {"grid": {"w": w, "d": len(rows)},
            "layers": [{"y": 0, "rows": rows, "color": None, "colorRows": None}],
            "totalVoxels": total}


class ScaleGuardOnCandidatePathTest(unittest.TestCase):
    """缺陷 1：提交路径必须做规模校验。"""

    def setUp(self):
        self._old = os.environ.get("LEGOGOD_SCALE_DETAIL")
        os.environ["LEGOGOD_SCALE_DETAIL"] = "1"

    def tearDown(self):
        if self._old is None:
            os.environ.pop("LEGOGOD_SCALE_DETAIL", None)
        else:
            os.environ["LEGOGOD_SCALE_DETAIL"] = self._old

    def test_violation_is_detected_on_candidate_model(self):
        """635 体素（M01 高保真真实值）必须被判超上限（594）。"""
        model = _house_with_voxels(635)
        desc = "一座小型两层房：两层四壁，底层一扇门、两扇窗，红色坡屋顶，目标约 100 块积木"
        violations = scale_plan.draw_violations(model, None, desc)
        kinds = {v.get("kind") for v in violations}
        self.assertIn("scale_large", kinds, violations)

    def test_structure_candidate_commit_is_blocked_by_scale_guard(self):
        """结构候选把体量撑出上限时必须被拒，不得提交为正式版本。"""
        chain = _Chain()
        over = _house_with_voxels(635)
        chain.model = over
        chain.parts_norm = [{"id": "body", "name": "主体", "required": True,
                             "source": "需求", "cells": [], "core_cells": set()}]
        built = {"model": over, "assignment": {}, "parts": chain.parts_norm}
        # 规模校验必须能识别该候选超限
        violations, checked = sc._scale_violations(chain, over)
        self.assertTrue(checked, "开关开启时必须真的做规模判定")
        self.assertTrue(violations, violations)
        kinds = {v.get("kind") for v in violations}
        self.assertIn("scale_large", kinds, violations)

    def test_structure_candidate_path_rejects_oversized_candidate(self):
        """端到端：结构候选提交路径遇到超限候选必须拒绝（不提交、不递增版本）。"""
        from legogod import workflow_phases as wph
        from legogod import part_binding as pb
        from legogod.agent import precheck_details, validate_design_syntax
        from legogod.geometry import solid_cells_of_model

        desc = "一座小型两层房：两层四壁，底层一扇门、两扇窗，红色坡屋顶，目标约 100 块积木"
        # 基线模型：y=1 出檐导致支撑预检失败 → 正好生成「support_column」候选
        plan = {"name": "规模护栏测试", "slug": "scale-guard", "features": ["测试"],
                "layers": [{"module": "层0", "color": "浅灰", "rows": ["#........."]},
                           {"module": "层1", "color": "浅灰", "rows": ["##########"]}]}
        errs, model, _warns = validate_design_syntax(plan)
        self.assertFalse(errs, errs)
        assign = {tuple(c): "body" for c in solid_cells_of_model(model)}
        decl = [{"id": "body", "name": "主体", "required": True, "source": "需求"}]
        errs, bound = pb.rebuild_parts(decl, assign, model)
        self.assertFalse(errs, errs)
        parts = bound["parts"]
        detail = precheck_details(model)
        self.assertTrue(detail["errors"], "基线模型应当有支撑预检错误")

        class _C(_Chain):
            def __init__(self):
                super().__init__(desc)
                self.model = model
                self.parts_norm = parts
                self.assignment = assign
                self.default_part = "body"
                self.frozen_cells = set()
                self.cores_frozen = False
                self.track = "ops"
                self.revision = 0
                self.hard_deadline = time.monotonic() + 600.0

        chain = _C()
        over_model = _house_with_voxels(635)
        over_model["parts"] = model.get("parts") or []
        real_eval = sc.evaluate_model_candidate

        def eval_over(model_arg, parts_arg, assign_arg, default_part, frozen, candidate, base):
            built, reasons = real_eval(model_arg, parts_arg, assign_arg, default_part,
                                       frozen, candidate, base)
            if built is None:
                return built, reasons
            built = dict(built)
            built["model"] = over_model
            return built, reasons

        failure = {"kind": "support", "message": detail["errors"][0],
                   "cells": detail["error_cells"], "window_cells": detail["error_cells"],
                   "layer": None, "info": {"supportReasons": detail["support_reasons"]}}
        with mock.patch.object(sc, "evaluate_model_candidate", side_effect=eval_over):
            out = wph.try_structural_candidates(chain, "class1", failure)
        self.assertFalse(out, "超限候选不得被接受")
        self.assertEqual(chain.revision, 0, "超限候选不得递增正式版本")
        state = chain.structural_candidates
        self.assertIsNotNone(state)
        self.assertEqual(state["accepted"], 0)
        self.assertTrue(state["rejected"] >= 1)
        reasons = [r.get("reason") or "" for r in state["results"]]
        self.assertTrue(any("scale_violated" in r for r in reasons), reasons)

    def test_scale_guard_does_not_block_when_switch_off(self):
        """开关关闭时不做规模判定（保持旧臂行为一致）。"""
        old = os.environ.get("LEGOGOD_SCALE_DETAIL")
        os.environ["LEGOGOD_SCALE_DETAIL"] = "0"
        try:
            chain = _Chain()
            over = _house_with_voxels(635)
            violations, checked = sc._scale_violations(chain, over)
            self.assertFalse(checked)
            self.assertEqual(violations, [])
        finally:
            if old is None:
                os.environ.pop("LEGOGOD_SCALE_DETAIL", None)
            else:
                os.environ["LEGOGOD_SCALE_DETAIL"] = old

    def test_scale_check_error_is_fail_closed(self):
        """校验器自身异常时必须 fail-closed：不得当作「通过」放行候选。

        旧行为是 `except: return None, None`（按通过处理），等价于校验器一坏
        就静默放行超限候选——那正是需求 §三.1/§三.3 要防的「放大体量凑块数」。
        """
        chain = _Chain()
        model = _house_with_voxels(400)
        with mock.patch.object(scale_detail, "focus_quotas_for",
                               side_effect=RuntimeError("boom")):
            violations, result = scale_detail.evaluate_candidate(chain, model)
        self.assertIsNotNone(violations, "校验异常时必须返回违规（fail-closed）")
        self.assertTrue(violations, violations)
        self.assertEqual(violations[0].get("kind"), "scale_error", violations)
        self.assertFalse((result or {}).get("ok"), result)
        self.assertTrue(chain.scale_checks, "校验异常也必须留证")

    def test_structure_candidate_not_admitted_when_scale_check_errors(self):
        """端到端：规模校验自身报错时，结构候选不得被接受（不得递增正式版本）。"""
        from legogod import workflow_phases as wph
        from legogod import part_binding as pb
        from legogod.agent import precheck_details, validate_design_syntax
        from legogod.geometry import solid_cells_of_model

        desc = "一座小型两层房：两层四壁，底层一扇门、两扇窗，红色坡屋顶，目标约 100 块积木"
        plan = {"name": "规模护栏测试", "slug": "scale-guard", "features": ["测试"],
                "layers": [{"module": "层0", "color": "浅灰", "rows": ["#........."]},
                           {"module": "层1", "color": "浅灰", "rows": ["##########"]}]}
        errs, model, _warns = validate_design_syntax(plan)
        self.assertFalse(errs, errs)
        assign = {tuple(c): "body" for c in solid_cells_of_model(model)}
        decl = [{"id": "body", "name": "主体", "required": True, "source": "需求"}]
        errs, bound = pb.rebuild_parts(decl, assign, model)
        self.assertFalse(errs, errs)
        parts = bound["parts"]
        detail = precheck_details(model)
        self.assertTrue(detail["errors"], "基线模型应当有支撑预检错误")

        class _C(_Chain):
            def __init__(self):
                super().__init__(desc)
                self.model = model
                self.parts_norm = parts
                self.assignment = assign
                self.default_part = "body"
                self.frozen_cells = set()
                self.cores_frozen = False
                self.track = "ops"
                self.revision = 0
                self.hard_deadline = time.monotonic() + 600.0

        chain = _C()
        failure = {"kind": "support", "message": detail["errors"][0],
                   "cells": detail["error_cells"], "window_cells": detail["error_cells"],
                   "layer": None, "info": {"supportReasons": detail["support_reasons"]}}
        with mock.patch.object(scale_detail, "focus_quotas_for",
                               side_effect=RuntimeError("boom")):
            out = wph.try_structural_candidates(chain, "class1", failure)
        self.assertFalse(out, "校验不可用时不得接受候选")
        self.assertEqual(chain.revision, 0, "校验不可用时不得递增正式版本")
        state = chain.structural_candidates
        self.assertIsNotNone(state)
        self.assertEqual(state["accepted"], 0)
        reasons = [r.get("reason") or "" for r in state["results"]]
        self.assertTrue(any("scale" in r for r in reasons), reasons)

    def test_structure_candidate_not_admitted_when_evaluator_raises(self):
        """规模校验入口本身抛异常时，结构候选也不得被放行（fail-closed）。

        与上一条区分：上一条 mock 的是校验器内部（focus_quotas_for），异常被
        evaluate_candidate 自己吞掉；本条 mock 的是 evaluate_candidate 入口，
        覆盖 structure_candidates._scale_violations 自身的异常兜底分支。
        """
        from legogod import workflow_phases as wph
        from legogod import part_binding as pb
        from legogod.agent import precheck_details, validate_design_syntax
        from legogod.geometry import solid_cells_of_model

        desc = "一座小型两层房：两层四壁，底层一扇门、两扇窗，红色坡屋顶，目标约 100 块积木"
        plan = {"name": "规模护栏测试", "slug": "scale-guard", "features": ["测试"],
                "layers": [{"module": "层0", "color": "浅灰", "rows": ["#........."]},
                           {"module": "层1", "color": "浅灰", "rows": ["##########"]}]}
        errs, model, _warns = validate_design_syntax(plan)
        self.assertFalse(errs, errs)
        assign = {tuple(c): "body" for c in solid_cells_of_model(model)}
        decl = [{"id": "body", "name": "主体", "required": True, "source": "需求"}]
        errs, bound = pb.rebuild_parts(decl, assign, model)
        self.assertFalse(errs, errs)
        parts = bound["parts"]
        detail = precheck_details(model)
        self.assertTrue(detail["errors"], "基线模型应当有支撑预检错误")

        class _C(_Chain):
            def __init__(self):
                super().__init__(desc)
                self.model = model
                self.parts_norm = parts
                self.assignment = assign
                self.default_part = "body"
                self.frozen_cells = set()
                self.cores_frozen = False
                self.track = "ops"
                self.revision = 0
                self.hard_deadline = time.monotonic() + 600.0

        chain = _C()
        failure = {"kind": "support", "message": detail["errors"][0],
                   "cells": detail["error_cells"], "window_cells": detail["error_cells"],
                   "layer": None, "info": {"supportReasons": detail["support_reasons"]}}
        with mock.patch.object(scale_detail, "evaluate_candidate",
                               side_effect=RuntimeError("boom")):
            out = wph.try_structural_candidates(chain, "class1", failure)
        self.assertFalse(out, "校验入口异常时不得接受候选")
        self.assertEqual(chain.revision, 0, "校验入口异常时不得递增正式版本")
        state = chain.structural_candidates
        self.assertIsNotNone(state)
        self.assertEqual(state["accepted"], 0)
        reasons = [r.get("reason") or "" for r in state["results"]]
        self.assertTrue(any("scale" in r for r in reasons), reasons)

    def test_ops_revision_path_calls_scale_check(self):
        """算子级修订路径必须调用规模校验（否则高保真修订可无限制放大体量）。"""
        src = open(os.path.join(ROOT, "legogod", "workflow_ops.py"), encoding="utf-8").read()
        i = src.index("def apply_ops_revision(")
        body = src[i:]
        self.assertIn("scale_detail.evaluate_candidate", body,
                      "apply_ops_revision 必须做规模校验")


# ---------------------------------------------------------------- 缺陷 2

# 真实失败层（S16 半目标 y=7）：79 体素、逐体素配色（棕色/深棕）、部分格无支撑。
# 启发式回溯在该层失败，精确求解器（MRV 完整覆盖）0.02 秒即可铺满。
_FIXTURE = os.path.join(ROOT, "test", "fixtures", "coverage_starved_layer.json")


class CoverageBudgetTest(unittest.TestCase):
    """缺陷 2：层预算被启发式吃光时，仍要给精确求解器机会。"""

    def _load(self):
        """读入真实失败层夹具（三层：下层实体/失败层/上层实体，含逐体素配色）。"""
        with open(_FIXTURE, encoding="utf-8") as fh:
            data = json.load(fh)
        from legogod.geometry import interior_cells
        from legogod.parts_library import voxel_color_map
        layers = []
        for L in data["layers"]:
            layers.append({"y": L["y"], "rows": list(L["rows"]),
                           "color": None, "colorRows": list(L["colorRows"] or [])})
        house = {"grid": {"w": len(layers[1]["rows"][0]), "d": len(layers[1]["rows"])},
                 "layers": layers,
                 "totalVoxels": sum(r.count("#") for L in layers for r in L["rows"])}
        # 逐层求解参数（与 tiler._attempt 内部一致）
        cc_map = voxel_color_map(layers[1]["rows"], layers[1]["colorRows"], None)
        interior = interior_cells(house)
        for (x, y, z) in interior:
            if y == layers[1]["y"]:
                cc_map[(x, z)] = None
        typed = {(x, z): "#" for z, r in enumerate(layers[1]["rows"])
                 for x, ch in enumerate(r) if ch != "."}
        return house, layers, typed, cc_map

    def test_exact_solver_solves_layer_that_heuristic_cannot(self):
        """前提：同一层上启发式失败、精确求解成功（否则本测试无意义）。"""
        import random
        house, layers, typed, cc = self._load()
        below_solid = {(x, z) for z, r in enumerate(layers[0]["rows"])
                       for x, ch in enumerate(r) if ch != "."}
        above_solid = {(x, z) for z, r in enumerate(layers[2]["rows"])
                       for x, ch in enumerate(r) if ch != "."}
        hang = {c for c in typed if c not in below_solid and c in above_solid}
        inv = {pid: 10 ** 9 for pid in PART_MAP}
        heur = tiler.solve_layer(typed, below_solid, dict(inv), random.Random(0),
                                 target_color=None, allow_fallback=True, cell_color=cc,
                                 hang_ok=hang, default_color="棕色",
                                 deadline=time.monotonic() + 1.5)
        self.assertIsNone(heur, "夹具前提：启发式应失败")
        exact = tiler.solve_layer_exact(typed, below_solid, dict(inv), target_color=None,
                                        allow_fallback=True, cell_color=cc, hang_ok=hang,
                                        default_color="棕色")
        self.assertIsNotNone(exact, "夹具前提：精确求解应成功")

    def test_attempt_uses_exact_solver_when_layer_budget_is_gone(self):
        """层预算被吃光时，_attempt 仍须尝试精确求解并铺出该层。

        复现方式：把失败层的层预算压到极小（真实场景是启发式回溯吃光层预算），
        此时 `_time_left()` 为假——旧行为会直接跳过精确求解器并报「无法铺满」，
        修复后必须仍尝试精确求解（本层 0.02 秒即可铺满）。
        """
        house, layers, typed, cc = self._load()
        target_n = len(typed)
        deadline = time.monotonic() + 30.0
        exact_results = []

        real_budget = tiler._layer_budget
        real_exact = tiler.solve_layer_exact

        def starve_budget(dl, layers_left, now=None):
            # 失败层的层预算被压到极小：模拟启发式回溯吃光层预算
            if layers_left == 2:
                base = time.monotonic() if now is None else now
                return base + 0.01
            return real_budget(dl, layers_left, now)

        def spy_exact(typed_arg, below, inventory, *a, **kw):
            res = real_exact(typed_arg, below, inventory, *a, **kw)
            exact_results.append((len(typed_arg), res is not None))
            return res

        with mock.patch.object(tiler, "_layer_budget", side_effect=starve_budget), \
                mock.patch.object(tiler, "solve_layer_exact", side_effect=spy_exact):
            tiler._attempt(house, layers, seed=0, deadline=deadline, log=lambda s: None)

        target_calls = [ok for n, ok in exact_results if n == target_n]
        self.assertTrue(target_calls,
                        "层预算耗尽时仍必须尝试精确求解（否则预算饥饿被误报成铺不满）")
        self.assertTrue(any(target_calls),
                        "精确求解必须在该层成功铺出（同一层启发式失败、精确 0.02 秒可解）")

    def test_exact_reserve_never_extends_global_deadline(self):
        """保留窗口必须取自全局预算：不得延长全局截止时间。"""
        self.assertGreater(tiler.EXACT_RESERVE_S, 0)
        deadline = time.monotonic() + 0.5
        sol, fail = tiler.solve_with_budget(
            {"grid": {"w": 4, "d": 1},
             "layers": [{"y": 0, "rows": ["####"], "color": None, "colorRows": None}],
             "totalVoxels": 4},
            [{"y": 0, "rows": ["####"], "color": None, "colorRows": None}],
            deadline=deadline, log=lambda s: None)
        self.assertLessEqual(time.monotonic(), deadline + 1.0,
                             "保留窗口不得把全局截止时间拖后太多")


def _rows_from_cells(cells):
    cells = set(cells)
    w = max(x for x, _ in cells) + 1
    d = max(z for _, z in cells) + 1
    rows = []
    for z in range(d):
        row = []
        for x in range(w):
            row.append("#" if (x, z) in cells else ".")
        rows.append("".join(row))
    return rows


if __name__ == "__main__":
    unittest.main()
