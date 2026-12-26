# -*- coding: utf-8 -*-
"""初稿造型质量提升的集成测试（不调用真实模型；求解走真实 tiler）。

覆盖：
  1. 首次画稿只读取证（run.firstDraw + first_draw_*.json）：首次请求就通过、门禁失败、
     编译失败、协议失败四类；首次画稿必须在任何反馈/重画/修订之前落盘，不被后续成功倒填；
  2. 回退开关 LEGOGOD_SHAPE_IMPROVE=off：提示词与旧行为一致、记录不启用义务检查；
  3. 需求几何义务接入（启用时）：首次画稿义务未过 → 草稿 r000 + 结构化反馈 →
     revise_ops(r000) 修正后晋升；修订抹掉已通过义务被拒绝（特征保留）。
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
from legogod import shape_improve, workflow  # noqa: E402
from legogod.workflow import run_generation  # noqa: E402

DESC_SHIP = "一艘测试大船，带桅杆、船帆、旗杆、船尾舵，船舷有灯、舷窗和水线涂装"

PLAN_SHIP = {"thought": "", "action": "plan_design", "args": {
    "features": ["船体", "桅杆", "船帆", "旗杆", "船尾舵", "灯", "舷窗", "水线"],
    "structure": "测试船", "grid": {"w": 8, "d": 4}, "layers": 4,
    "targetBlocks": 20, "estimatedVoxels": 61, "estimatedParts": 12,
    "parts": [
        {"id": "hull", "name": "船体", "required": True, "source": "测试大船"},
        {"id": "mast", "name": "桅杆", "required": True, "source": "桅杆"},
        {"id": "sail", "name": "船帆", "required": True, "source": "船帆"},
        {"id": "flag_pole", "name": "旗杆", "required": True, "source": "旗杆"},
        {"id": "rudder", "name": "船尾舵", "required": True, "source": "船尾舵"},
        {"id": "lantern", "name": "灯", "required": True, "source": "灯", "role": "surface"},
        {"id": "porthole", "name": "舷窗", "required": True, "source": "舷窗", "role": "surface"},
        {"id": "stripe", "name": "水线", "required": True, "source": "水线", "role": "surface"},
    ],
}}


def _ship_ops(lantern="黄色", porthole="黑色", stripe="红色"):
    """8 部位测试船：5 个立体部位自甲板真实凸出 + 3 个表面涂装部位外露异色。"""
    return [
        {"op": "box", "x": 0, "y": 0, "z": 0, "w": 6, "d": 4, "h": 2, "part": "hull", "color": "浅灰"},
        {"op": "box", "x": 1, "y": 2, "z": 1, "w": 1, "d": 1, "h": 2, "part": "mast", "color": "浅灰"},
        {"op": "box", "x": 3, "y": 2, "z": 1, "w": 1, "d": 1, "h": 2, "part": "sail", "color": "浅灰"},
        {"op": "box", "x": 5, "y": 2, "z": 1, "w": 1, "d": 1, "h": 2, "part": "rudder", "color": "浅灰"},
        {"op": "box", "x": 5, "y": 2, "z": 3, "w": 1, "d": 1, "h": 2, "part": "flag_pole", "color": "浅灰"},
        {"op": "box", "x": 0, "y": 2, "z": 0, "w": 2, "d": 1, "h": 1, "part": "stripe", "color": stripe},
        {"op": "box", "x": 3, "y": 2, "z": 0, "w": 1, "d": 1, "h": 1, "part": "lantern", "color": lantern},
        {"op": "box", "x": 5, "y": 2, "z": 2, "w": 1, "d": 1, "h": 1, "part": "porthole", "color": porthole},
    ]


def _save3(ops, slug="shape-improve-ship"):
    return {"thought": "", "action": "save_design3", "args": {
        "name": "测试船", "slug": slug, "notes": "", "features": PLAN_SHIP["args"]["features"],
        "defaultPart": "hull", "ops": ops,
    }}


SAVE_GOOD = _save3(_ship_ops())
SAVE_GATE1 = _save3(_ship_ops(lantern="浅灰"))
REVISE_FIX_LANTERN = {"thought": "", "action": "revise_ops", "args": {
    "baseRevision": "r000", "ops": _ship_ops()}}
BAD_PAINT = {"thought": "", "action": "save_design3", "args": {
    "name": "测试船", "slug": "shape-improve-ship", "notes": "",
    "features": PLAN_SHIP["args"]["features"], "defaultPart": "hull",
    "ops": _ship_ops() + [{"op": "paint", "color": "黑色", "cells": [[7, 2, 2]]}],
}}
BAD_JSON = {"content": "这不是 JSON", "reasoning_content": "", "finish": "stop", "requests": 1}


class FirstDrawRecordingTest(IsolatedArtifactsTest):
    """首次画稿只读取证：不受改进开关影响，旧行为也必须具备相同取证能力。"""

    def _run(self, script, **kw):
        kw.setdefault("solve_fn", real_solve)
        with mock.patch.dict(os.environ, {shape_improve.ENV_IMPROVE: "off"}):
            return run_generation(DESC_SHIP, chat_fn=script, **kw)

    def _evidence(self, record):
        meta = record["firstDraw"]
        self.assertEqual(meta["status"], "recorded")
        path = self._art(meta["evidence"])
        self.assertTrue(os.path.isfile(path), path)
        with open(path, encoding="utf-8") as f:
            payload = json.load(f)
        return meta, payload

    def test_first_draw_recorded_when_first_request_accepted(self):
        script = Script(resp(PLAN_SHIP), resp(SAVE_GOOD))
        result = self._run(script)
        self.assertTrue(result["ok"], result.get("error"))
        record = result["run_record"]
        meta, payload = self._evidence(record)
        self.assertEqual(meta["request"], 1)
        self.assertEqual(meta["attempt"], 1)
        self.assertEqual(meta["outcome"], "accepted")
        self.assertTrue(meta["compiled"])
        self.assertFalse(meta["gateFailed"])
        self.assertEqual(meta["gateErrorCount"], 0)
        self.assertTrue(meta["modelHash"])
        # 几何数据完整：模型层、部位（含 boxes/coreCells）、逐格归属、算子
        self.assertEqual(payload["kind"], "firstDraw")
        self.assertEqual(payload["runId"], result["run_id"])
        self.assertEqual(payload["action"], "save_design3")
        self.assertIn("layers", payload["model"])
        self.assertEqual(len(payload["model"]["parts"]), 8)
        self.assertTrue(all("boxes" in p for p in payload["model"]["parts"]))
        self.assertTrue(payload["assignment"], "逐格归属应随首次画稿落盘")
        self.assertEqual(payload["ops"], SAVE_GOOD["args"]["ops"])
        # 取证不增加模型调用
        self.assertEqual(len(script.calls), 2)

    def test_first_draw_not_backfilled_by_later_success(self):
        """首次请求门禁失败：首次画稿记录为 draft（带门禁错误与几何），不能被后续 r001 倒填。"""
        script = Script(resp(PLAN_SHIP), resp(SAVE_GATE1), resp(REVISE_FIX_LANTERN))
        result = self._run(script)
        self.assertTrue(result["ok"], result.get("error"))
        record = result["run_record"]
        meta, payload = self._evidence(record)
        self.assertEqual(meta["request"], 1)
        self.assertEqual(meta["outcome"], "draft")
        self.assertTrue(meta["gateFailed"])
        self.assertGreater(meta["gateErrorCount"], 0)
        self.assertTrue(meta["modelHash"])
        self.assertIsNotNone(payload["model"], "门禁失败也应保留可得几何用于特征复算")
        self.assertTrue(payload["gateErrors"])
        # 正式版本 r001 是修正后的稿：与首次草稿模型哈希不同
        with open(self._art(result["model_path"]), encoding="utf-8") as f:
            final_model = json.load(f)
        from legogod.workflow_artifacts import model_hash
        self.assertNotEqual(meta["modelHash"], model_hash(final_model))

    def test_first_draw_records_compile_failure(self):
        script = Script(resp(PLAN_SHIP), resp(BAD_PAINT), resp(SAVE_GOOD))
        result = self._run(script)
        self.assertTrue(result["ok"], result.get("error"))
        meta, payload = self._evidence(result["run_record"])
        self.assertEqual(meta["request"], 1)
        self.assertEqual(meta["outcome"], "compile_failed")
        self.assertFalse(meta["compiled"])
        self.assertIsNone(payload["model"])
        self.assertTrue(payload["errors"])

    def test_first_draw_records_protocol_failure(self):
        script = Script(resp(PLAN_SHIP), BAD_JSON, resp(SAVE_GOOD))
        result = self._run(script)
        self.assertTrue(result["ok"], result.get("error"))
        meta, payload = self._evidence(result["run_record"])
        self.assertEqual(meta["request"], 1)
        self.assertEqual(meta["outcome"], "protocol_failed")
        self.assertFalse(meta["compiled"])
        self.assertIsNone(payload["model"])

    def test_first_draw_missing_when_draw_never_reached(self):
        # 规划阶段两次都输出非法结构 → 任务失败且未进入 draw；记录标明未进入造型阶段
        bad_plan = {"thought": "", "action": "plan_design", "args": {"features": []}}
        script = Script(resp(bad_plan), resp(bad_plan))
        result = self._run(script)
        self.assertFalse(result["ok"])
        meta = result["run_record"]["firstDraw"]
        self.assertEqual(meta["status"], "missing")
        self.assertEqual(meta["reason"], "draw_not_reached")


DESC_TOWER = "一座灰色小塔楼，正面门洞贯通，目标约 15 块积木"
PLAN_TOWER = {"thought": "", "action": "plan_design", "args": {
    "features": ["塔楼", "门洞贯通"], "structure": "空心塔楼", "grid": {"w": 6, "d": 6},
    "layers": 3, "targetBlocks": 15, "estimatedVoxels": 80, "estimatedParts": 10,
    "subject": {"shape": "compact", "mainParts": ["tower"], "attachments": []},
    "parts": [{"id": "tower", "name": "塔楼", "required": True, "source": "小塔楼"}],
}}
TOWER_SOLID_OPS = [{"op": "box", "x": 0, "y": 0, "z": 0, "w": 6, "d": 6, "h": 3,
                    "part": "tower", "color": "浅灰"}]
# 真实门洞 + 中空 + 顶部围合：y0/y1 正面开门、内部中空，y2 顶部围合留空
TOWER_DOOR_OPS = TOWER_SOLID_OPS + [
    {"op": "hollow", "x": 1, "y": 0, "z": 1, "w": 4, "d": 4, "h": 2},
    {"op": "hollow", "x": 2, "y": 0, "z": 0, "w": 2, "d": 1, "h": 2},
    {"op": "hollow", "x": 1, "y": 2, "z": 1, "w": 4, "d": 4, "h": 1},
]


def _tower_save3(ops, slug="shape-improve-tower"):
    return {"thought": "", "action": "save_design3", "args": {
        "name": "门洞塔楼", "slug": slug, "notes": "", "features": ["塔楼", "门洞贯通"],
        "defaultPart": "tower", "ops": ops,
    }}


class ShapeObligationFlowTest(IsolatedArtifactsTest):
    """启用改进时：首次画稿义务未过 → 草稿 r000 + 结构化反馈 → revise_ops(r000) 修正后晋升。"""

    def test_obligation_fail_creates_draft_then_revision_passes(self):
        revise = {"thought": "", "action": "revise_ops", "args": {
            "baseRevision": "r000", "ops": TOWER_DOOR_OPS}}
        script = Script(resp(PLAN_TOWER), resp(_tower_save3(TOWER_SOLID_OPS)), resp(revise))
        with mock.patch.dict(os.environ, {shape_improve.ENV_IMPROVE: "on"}):
            result = run_generation(DESC_TOWER, chat_fn=script, solve_fn=real_solve)
        # 第一次画稿：门禁干净但门洞义务未过 → 记录 draft，且反馈进入下一轮消息
        self.assertEqual(len(script.calls), 3, "规划 + 首次画稿 + 1 次草稿修订")
        second_msgs = "\n".join(script.snapshots[2])
        self.assertIn("需求几何义务未通过", second_msgs)
        self.assertIn("门洞贯通", second_msgs)
        self.assertIn("revise_ops", second_msgs)
        record = result["run_record"]
        self.assertEqual(record["firstDraw"]["outcome"], "draft")
        self.assertFalse(record["firstDraw"]["gateFailed"], "本次是义务未过而非门禁失败")
        self.assertEqual(record["firstDraw"]["obligationFailed"], ["ob1"])
        self.assertTrue(any(f.get("kind") == "shape" for f in record["failures"]))
        self.assertEqual([a["outcome"] for a in record["drawAttempts"]], ["draft", "accepted"])
        self.assertEqual(record["revision"], 1, "草稿不递增正式版本；修订通过后才 r001")
        self.assertTrue(any(c["stage"] == "draw" and c["failedIds"] for c in
                            record["shapeImprove"]["checks"]))
        # 第二稿门洞真实贯通：最终模型保留门洞与中空
        if result.get("ok"):
            with open(self._art(result["model_path"]), encoding="utf-8") as f:
                model = json.load(f)
            self.assertFalse(model["layers"][0]["rows"][0][2] == "#",
                             "正面底层门洞应为空")
            self.assertTrue(model["parts"][0]["boxes"])

    def test_revision_must_retain_passed_features(self):
        """已通过義務不得被后续修订抹掉：把门洞改回实心盒的 revise_ops 被拒绝。"""
        from legogod import design_contract as dc
        from legogod import requirement_shape as rs
        from legogod import workflow_ops as wops
        from legogod.workflow import _Chain
        chain = _Chain(DESC_TOWER, mode="fast", chat_fn=Script())
        chain.improve_shape = True
        chain.shape_obligations = rs.compile_obligations(DESC_TOWER)
        perrs, parts_norm = dc.parse_parts_decl(PLAN_TOWER["args"]["parts"], DESC_TOWER)
        self.assertEqual(perrs, [])
        chain.plan = {"grid": {"w": 6, "d": 6}, "layers": 3}
        chain.parts_norm = parts_norm
        errs, stage, bundle = wops.validate_ops_candidate(
            chain, TOWER_DOOR_OPS, name="门洞塔楼", slug="tower", features=["塔楼"],
            notes="", default_part="tower")
        self.assertEqual(errs, [], stage)
        self.assertFalse(bundle["gate_errs"])
        chain.track, chain.ops, chain.default_part = "ops", bundle["ops"], "tower"
        chain.model, chain.parts_norm = bundle["model"], bundle["bound"]["parts"]
        chain.assignment = bundle["assign"]
        chain.revision = 1
        chain.cores_frozen = False
        chain.frozen_cells = set()
        chain._record_parts()
        before_hash = json.dumps(chain.model["layers"], sort_keys=True)
        ok = wops.apply_ops_revision(
            chain, {"baseRevision": "r001", "ops": TOWER_SOLID_OPS}, 8, 16)
        self.assertFalse(ok, "抹掉门洞的修订必须被拒绝")
        self.assertEqual(json.dumps(chain.model["layers"], sort_keys=True), before_hash,
                         "被拒修订不得改变当前有效版本")
        self.assertEqual(chain.revision, 1)
        tail = "\n".join(str(m.get("content")) for m in chain.messages[-3:])
        self.assertIn("抹掉已通过的需求特征", tail)
        self.assertTrue(any(r.get("kind") == "shape_retention" for r in chain.rejections))


class ShapeImproveSwitchTest(IsolatedArtifactsTest):
    """回退开关：关闭时保留旧提示文本/旧行为；记录不出现义务字段。"""

    def test_switch_off_preserves_legacy_prompt_and_skips_obligations(self):
        script = Script(resp(PLAN_SHIP), resp(SAVE_GOOD))
        with mock.patch.dict(os.environ, {shape_improve.ENV_IMPROVE: "off"}):
            result = run_generation(DESC_SHIP, chat_fn=script, solve_fn=real_solve)
        self.assertTrue(result["ok"], result.get("error"))
        record = result["run_record"]
        self.assertEqual(record["firstDraw"]["outcome"], "accepted")
        self.assertNotIn("shapeImprove", record)
        # 旧提示词：不含需求几何义务清单标记
        plan_msgs = "\n".join(script.snapshots[0])
        draw_msgs = "\n".join(script.snapshots[1])
        self.assertNotIn("需求几何义务", plan_msgs)
        self.assertNotIn("需求几何义务", draw_msgs)

    def test_enabled_default(self):
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop(shape_improve.ENV_IMPROVE, None)
            self.assertTrue(shape_improve.enabled())
        for value in ("off", "0", "false", "no", "OFF"):
            with mock.patch.dict(os.environ, {shape_improve.ENV_IMPROVE: value}):
                self.assertFalse(shape_improve.enabled(), value)
        with mock.patch.dict(os.environ, {shape_improve.ENV_IMPROVE: "on"}):
            self.assertTrue(shape_improve.enabled())


if __name__ == "__main__":
    unittest.main()
