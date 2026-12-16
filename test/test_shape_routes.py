# -*- coding: utf-8 -*-
"""造型路线实验（B 参数化 / C 分部件 / 入口开关）单元与管线测试（不调用真实模型）。

覆盖：
1) B 受限参数化展开（repeat/mirror_pair/嵌套/非法参数）与 C 局部算子平移/布局校验边界；
2) B 路线端到端：plan 共用 → 参数化展开 → 统一编译/部位绑定/门禁/真实求解；
3) B 路线门禁失败 → 反馈重试 → 第二次通过（routeExperiment.attempts 如实记录）；
4) C 路线端到端：布局 → 分部件局部细化 → 平移合并 → 统一门禁/真实求解；
5) 路线未验证（E）明确失败为 route_unverified，不静默退回 A、不伪造成功；
6) 实验关闭时 A 路线运行记录不新增实验字段（生产默认不变）；实验开启时记录路线/用量字段。
"""
import os
import sys
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "test"))

from _helpers import IsolatedArtifactsTest, Script, real_solve, resp  # noqa: E402
from legogod import shape_experiment, shape_ops  # noqa: E402
from legogod.workflow import run_generation  # noqa: E402
from test_draw_retry import DESC_SHIP, PLAN_SHIP, SAVE_GOOD, _ops, _save3  # noqa: E402

EXP_ENV = {"LEGOGOD_SHAPE_EXPERIMENT": "1"}


class ShapeOpsUnitTest(unittest.TestCase):
    """参数化展开与局部算子校验的纯函数边界。"""

    def test_repeat_expands_copies(self):
        ops = [{"op": "repeat", "axis": "x", "count": 3, "step": 2,
                "ops": [{"op": "box", "x": 1, "y": 0, "z": 0, "w": 1, "d": 1, "h": 1,
                         "part": "p", "color": "红色"}]}]
        errs, out, stats = shape_ops.expand_dsl_ops(ops, grid=(8, 4))
        self.assertEqual(errs, [])
        self.assertEqual([o["x"] for o in out], [1, 3, 5])
        self.assertEqual(stats["repeatOps"], 1)
        self.assertEqual(stats["expandedOps"], 3)

    def test_mirror_pair_appends_mirror_copy(self):
        ops = [{"op": "mirror_pair", "axis": "x",
                "ops": [{"op": "box", "x": 0, "y": 0, "z": 0, "w": 1, "d": 1, "h": 1,
                         "part": "p", "color": "红色"}]}]
        errs, out, stats = shape_ops.expand_dsl_ops(ops, grid=(6, 4))
        self.assertEqual(errs, [])
        self.assertEqual(len(out), 2)
        self.assertEqual(out[1]["op"], "mirror")
        self.assertEqual(out[1]["axis"], "x")
        self.assertEqual(stats["mirrorPairOps"], 1)

    def test_nested_repeat_allowed_but_mirror_inside_repeat_rejected(self):
        nested = [{"op": "repeat", "axis": "z", "count": 2, "step": 2, "ops": [
            {"op": "repeat", "axis": "x", "count": 2, "step": 2, "ops": [
                {"op": "box", "x": 0, "y": 0, "z": 0, "w": 1, "d": 1, "h": 1,
                 "part": "p", "color": "红色"}]}]}]
        errs, out, _stats = shape_ops.expand_dsl_ops(nested, grid=(8, 8))
        self.assertEqual(errs, [])
        self.assertEqual(sorted((o["x"], o["z"]) for o in out),
                         [(0, 0), (0, 2), (2, 0), (2, 2)])
        bad = [{"op": "repeat", "axis": "x", "count": 2, "step": 2, "ops": [
            {"op": "mirror", "axis": "x", "ops": [
                {"op": "box", "x": 0, "y": 0, "z": 0, "w": 1, "d": 1, "h": 1,
                 "part": "p", "color": "红色"}]}]}]
        errs, _out, _stats = shape_ops.expand_dsl_ops(bad, grid=(8, 8))
        self.assertTrue(errs)

    def test_repeat_invalid_params(self):
        base = {"op": "repeat", "axis": "x", "count": 2, "step": 1,
                "ops": [{"op": "box", "x": 0, "y": 0, "z": 0, "w": 1, "d": 1, "h": 1,
                         "part": "p", "color": "红色"}]}
        for patch in ({"count": 0}, {"count": 99}, {"step": 0}, {"axis": "q"}, {"ops": []}):
            errs, _out, _stats = shape_ops.expand_dsl_ops([{**base, **patch}], grid=(8, 8))
            self.assertTrue(errs, f"非法 repeat 应报错：{patch}")

    def test_shift_ops_loft_requires_or_materializes_center(self):
        loft = {"op": "loft", "part": "p", "color": "红色", "sections": [
            {"y": 0, "w": 2, "d": 2}, {"y": 1, "w": 2, "d": 2}]}
        errs, _out = shape_ops.shift_ops([loft], 2, 1, 0)
        self.assertTrue(errs, "缺省中心无法平移时必须报错")
        errs, out = shape_ops.shift_ops([loft], 2, 1, 0, implicit_center=(0.5, 0.5))
        self.assertEqual(errs, [])
        self.assertEqual(out[0]["sections"][0]["y"], 1)
        self.assertEqual(out[0]["sections"][0]["cx"], 2.5)
        self.assertEqual(out[0]["sections"][0]["cz"], 0.5)

    def test_validate_local_ops_rejects_mirror_and_foreign_part(self):
        ops = [{"op": "box", "x": 0, "y": 0, "z": 0, "w": 1, "d": 1, "h": 1,
                "part": "a", "color": "红色"}]
        self.assertEqual(shape_ops.validate_local_ops(ops, ["a"], first_part="a"), [])
        self.assertTrue(shape_ops.validate_local_ops(ops, ["b"], first_part="b"))
        self.assertTrue(shape_ops.validate_local_ops(
            [{"op": "mirror", "axis": "x", "ops": ops}], ["a"], first_part="a"))


PLAN_SHIP_PARTS = PLAN_SHIP["args"]["parts"]

LAYOUT_SHIP = {"bbox": {"w": 8, "d": 4, "h": 4}, "defaultPart": "hull", "parts": [
    {"id": "hull", "box": {"x": 0, "y": 0, "z": 0, "w": 6, "d": 4, "h": 2},
     "color": "浅灰", "connect": []},
    {"id": "mast", "box": {"x": 1, "y": 2, "z": 1, "w": 1, "d": 1, "h": 2},
     "color": "浅灰", "connect": ["hull"]},
    {"id": "sail", "box": {"x": 3, "y": 2, "z": 1, "w": 1, "d": 1, "h": 2},
     "color": "浅灰", "connect": ["hull"]},
    {"id": "flag_pole", "box": {"x": 5, "y": 2, "z": 3, "w": 1, "d": 1, "h": 2},
     "color": "浅灰", "connect": ["hull"]},
    {"id": "rudder", "box": {"x": 5, "y": 2, "z": 1, "w": 1, "d": 1, "h": 2},
     "color": "浅灰", "connect": ["hull"]},
    {"id": "lantern", "box": {"x": 3, "y": 2, "z": 0, "w": 1, "d": 1, "h": 1},
     "color": "黄色", "connect": ["hull"]},
    {"id": "porthole", "box": {"x": 5, "y": 2, "z": 2, "w": 1, "d": 1, "h": 1},
     "color": "黑色", "connect": ["hull"]},
    {"id": "stripe", "box": {"x": 0, "y": 2, "z": 0, "w": 2, "d": 1, "h": 1},
     "color": "红色", "connect": ["hull"]},
]}


class LayoutValidationTest(unittest.TestCase):
    """C 路线布局校验：缺部位、越界、悬空无连接、颜色非法、默认部位推导。"""

    def _validate(self, layout):
        return shape_ops.validate_part_layout(layout, PLAN_SHIP_PARTS, (8, 4), 4)

    def test_valid_layout_normalized(self):
        errs, norm = self._validate(LAYOUT_SHIP)
        self.assertEqual(errs, [])
        self.assertEqual(norm["bbox"], {"w": 8, "d": 4, "h": 4})
        self.assertEqual(norm["defaultPart"], "hull")
        self.assertEqual(len(norm["parts"]), 8)

    def test_missing_part_and_oob_and_hanging(self):
        errs, _ = self._validate({"bbox": {"w": 8, "d": 4, "h": 4}, "parts": [
            {"id": "hull", "box": {"x": 0, "y": 0, "z": 0, "w": 6, "d": 4, "h": 2},
             "color": "浅灰", "connect": []}]})
        self.assertTrue(any("缺少规划部位" in e for e in errs))
        bad = {"bbox": {"w": 8, "d": 4, "h": 4}, "parts": [
            {**LAYOUT_SHIP["parts"][0], "box": {"x": 6, "y": 0, "z": 0, "w": 6, "d": 4, "h": 2}}]}
        errs, _ = self._validate(bad)
        self.assertTrue(any("超出网格" in e for e in errs))
        hang = {"bbox": {"w": 8, "d": 4, "h": 4}, "parts": [
            {**p, "connect": []} if p["id"] == "mast" else p for p in LAYOUT_SHIP["parts"]]}
        errs, _ = self._validate(hang)
        self.assertTrue(any("没有 connect" in e for e in errs))

    def test_bad_color_and_default_part_fallback(self):
        bad = {"bbox": {"w": 8, "d": 4, "h": 4}, "parts": [
            {**LAYOUT_SHIP["parts"][0], "color": "荧光粉"}]}
        errs, _ = self._validate(bad)
        self.assertTrue(any("color" in e for e in errs))
        no_default = {k: v for k, v in LAYOUT_SHIP.items() if k != "defaultPart"}
        errs, norm = self._validate(no_default)
        self.assertEqual(errs, [])
        self.assertEqual(norm["defaultPart"], "hull")


class RoutePipelineTest(IsolatedArtifactsTest):
    """B/C 路线走真实主链（真实编译/门禁/求解器），模型响应由脚本注入。"""

    def _b_ops(self):
        ops = _ops()
        # 用 mirror_pair 写船体（等价于原单算子），用 repeat 写船尾舵前一个表面件
        return [
            {"op": "mirror_pair", "axis": "x", "ops": [ops[0]]},
        ] + ops[1:-2] + [
            {"op": "repeat", "axis": "x", "count": 1, "step": 1, "ops": [ops[-2]]},
            ops[-1],
        ]

    def test_route_b_pipeline_accepted(self):
        design = _save3(self._b_ops(), slug="route-b-test")
        chat = Script(resp(PLAN_SHIP), resp(design))
        with mock.patch.dict(os.environ, EXP_ENV, clear=False):
            res = run_generation(DESC_SHIP, chat_fn=chat, solve_fn=real_solve,
                                 mode="fast", shape_route="B")
        self.assertTrue(res.get("ok"), res.get("error"))
        self.assertEqual(len(chat.calls), 2, "B 路线只应有 plan + 一次造型调用")
        rr = res["run_record"]
        self.assertEqual(rr.get("shapeRoute"), "B")
        exp = rr.get("routeExperiment") or {}
        self.assertEqual(exp.get("outcome"), "accepted")
        self.assertEqual(exp["attempts"][-1]["outcome"], "accepted")
        bm = exp["builderMeta"][0]
        self.assertEqual(bm["dsl"]["repeatOps"], 1)
        self.assertEqual(bm["dsl"]["mirrorPairOps"], 1)

    def test_route_b_gate_failure_retries_with_feedback(self):
        bad = _save3(_ops(lantern="浅灰"), slug="route-b-bad")       # 灯与船体同色 → 门禁失败
        good = _save3(self._b_ops(), slug="route-b-good")
        chat = Script(resp(PLAN_SHIP), resp(bad), resp(good))
        with mock.patch.dict(os.environ, EXP_ENV, clear=False):
            res = run_generation(DESC_SHIP, chat_fn=chat, solve_fn=real_solve,
                                 mode="fast", shape_route="B")
        self.assertTrue(res.get("ok"), res.get("error"))
        self.assertEqual(len(chat.calls), 3)
        attempts = res["run_record"]["routeExperiment"]["attempts"]
        self.assertEqual([a["outcome"] for a in attempts], ["rejected", "accepted"])
        # 第二次造型调用的用户消息必须包含上一次门禁失败反馈
        self.assertIn("上次反馈", chat.snapshots[2][-1])
        self.assertIn("门禁", chat.snapshots[2][-1])

    def test_route_c_pipeline_accepted(self):
        plan = resp(PLAN_SHIP)
        layout = resp({"layout": LAYOUT_SHIP})
        b1 = resp({"ops": [
            {"op": "box", "x": 0, "y": 0, "z": 0, "w": 6, "d": 4, "h": 2,
             "part": "hull", "color": "浅灰"},
            {"op": "box", "x": 0, "y": 0, "z": 0, "w": 1, "d": 1, "h": 2,
             "part": "mast", "color": "浅灰"},
            {"op": "box", "x": 0, "y": 0, "z": 0, "w": 1, "d": 1, "h": 2,
             "part": "sail", "color": "浅灰"}]})
        b2 = resp({"ops": [
            {"op": "box", "x": 0, "y": 0, "z": 0, "w": 1, "d": 1, "h": 2,
             "part": "flag_pole", "color": "浅灰"},
            {"op": "box", "x": 0, "y": 0, "z": 0, "w": 1, "d": 1, "h": 2,
             "part": "rudder", "color": "浅灰"},
            {"op": "box", "x": 0, "y": 0, "z": 0, "w": 1, "d": 1, "h": 1,
             "part": "lantern", "color": "黄色"}]})
        b3 = resp({"ops": [
            {"op": "box", "x": 0, "y": 0, "z": 0, "w": 1, "d": 1, "h": 1,
             "part": "porthole", "color": "黑色"},
            {"op": "box", "x": 0, "y": 0, "z": 0, "w": 2, "d": 1, "h": 1,
             "part": "stripe", "color": "红色"}]})
        chat = Script(plan, layout, b1, b2, b3)
        with mock.patch.dict(os.environ, EXP_ENV, clear=False):
            res = run_generation(DESC_SHIP, chat_fn=chat, solve_fn=real_solve,
                                 mode="fast", shape_route="C")
        self.assertTrue(res.get("ok"), res.get("error"))
        self.assertEqual(len(chat.calls), 5, "C = plan + layout + 3 批细化")
        exp = res["run_record"]["routeExperiment"]
        self.assertEqual(exp.get("outcome"), "accepted")
        bm = exp["builderMeta"][0]
        self.assertEqual(bm["calls"], 4)
        self.assertEqual(len(bm["batches"]), 3)
        self.assertTrue(all(b["outcome"] == "ok" for b in bm["batches"]))
        refine_text = chat.snapshots[2][-1]
        self.assertIn("局部坐标", refine_text)
        self.assertIn("整体布局", refine_text)

    def test_unverified_route_fails_explicitly(self):
        with mock.patch.dict(os.environ, EXP_ENV, clear=False), \
                mock.patch.object(shape_experiment, "route_status", return_value="unverified"), \
                mock.patch.object(shape_experiment, "route_notes", return_value="缺少文本→3D 网格服务"):
            chat = Script()
            res = run_generation(DESC_SHIP, chat_fn=chat, solve_fn=real_solve,
                                 mode="fast", shape_route="E")
        self.assertFalse(res.get("ok"))
        self.assertEqual((res.get("failure") or {}).get("kind"), "route_unverified")
        self.assertIn("未验证", res.get("error") or "")
        self.assertEqual(len(chat.calls), 0, "未验证路线不得发起模型调用或伪装成 A")

    def test_experiment_off_keeps_record_unchanged(self):
        env = {k: v for k, v in os.environ.items() if k != "LEGOGOD_SHAPE_EXPERIMENT"}
        with mock.patch.dict(os.environ, env, clear=True):
            res = run_generation(DESC_SHIP, chat_fn=Script(resp(PLAN_SHIP), resp(SAVE_GOOD)),
                                 solve_fn=real_solve, mode="fast")
        self.assertTrue(res.get("ok"), res.get("error"))
        rr = res["run_record"]
        for key in ("shapeRoute", "routeExperiment", "llmCalls", "usage", "sampling"):
            self.assertNotIn(key, rr, f"实验关闭时生产 run 记录不应新增 {key}")

    def test_route_a_with_experiment_records_route_and_usage_fields(self):
        with mock.patch.dict(os.environ, EXP_ENV, clear=False):
            res = run_generation(DESC_SHIP, chat_fn=Script(resp(PLAN_SHIP), resp(SAVE_GOOD)),
                                 solve_fn=real_solve, mode="fast", shape_route="A")
        self.assertTrue(res.get("ok"), res.get("error"))
        rr = res["run_record"]
        self.assertEqual(rr.get("shapeRoute"), "A")
        self.assertEqual((rr.get("routeExperiment") or {}).get("route"), "A")
        self.assertIn("usage", rr)
        self.assertIn("llmCalls", rr)
        self.assertFalse(rr["usage"]["known"], "脚本 chat_fn 未产生真实 usage，应标未知而非伪造")


if __name__ == "__main__":
    unittest.main()
