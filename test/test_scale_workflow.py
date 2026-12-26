# -*- coding: utf-8 -*-
"""目标规模功能的主链接线回归测试（开关开/关）。

不调用真实模型：chat_fn / solve_fn 全部注入；求解走真实 tiler。

覆盖需求 §五「完成条件」里的两条：
  * 「未指定目标的旧任务与已有产物保持兼容」——开关关闭时行为与旧版逐字一致；
  * 「补齐块数边界、无目标、超出容量、禁止凑数、候选超时回退及遗留失败的回归测试」
    ——开关开启时规划与画稿的规模校验真实生效（打回进草稿纠错循环）。
"""
import os
import sys
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "test"))

from _helpers import IsolatedArtifactsTest, Script, real_solve, resp  # noqa: E402
from legogod.workflow import run_generation  # noqa: E402

# 带目标块数的需求（35 块 → 细砖口径规划体量约 140 格；规划网格 8x8x2=128 装不下，
# 8x8x6=384 装得下）
DESC_TARGET = ("一座测试高塔：塔身完整不能拆，旁边有小旗杆不能删，"
               "目标约 35 块积木")
# 未指定目标的旧需求
DESC_PLAIN = "一座测试高塔：塔身完整不能拆，旁边有小旗杆不能删"

GRID = {"w": 8, "d": 8}
LAYERS = 6

PARTS = [
    {"id": "tower", "name": "塔身", "required": True, "source": "塔身完整"},
    {"id": "flag", "name": "旗杆", "required": True, "source": "小旗杆"},
]
SUBJECT = {"mainParts": ["tower"], "attachments": ["flag"], "shape": "tall"}

# 规划网格太小（容量 8x8x2=128 < 目标 35 块按细砖口径标定的规划体量 140）→ 规模校验应当拒绝
PLAN_TOO_SMALL = {"thought": "", "action": "plan_design", "args": {
    "features": ["塔身方形"], "structure": "实心塔", "grid": dict(GRID),
    "layers": 2, "estimatedVoxels": 60, "targetBlocks": 35, "estimatedParts": 35,
    "parts": PARTS, "subject": SUBJECT,
}}
# 规划自报的目标块数与需求原文不一致 → 应当拒绝（原文是权威）
PLAN_TARGET_MISMATCH = {"thought": "", "action": "plan_design", "args": {
    "features": ["塔身方形"], "structure": "实心塔", "grid": dict(GRID),
    "layers": LAYERS, "estimatedVoxels": 140, "targetBlocks": 8, "estimatedParts": 35,
    "parts": PARTS, "subject": SUBJECT,
}}
# 规划体量落在规划口径内（规模校验应当放行）
PLAN_OK = {"thought": "", "action": "plan_design", "args": {
    "features": ["塔身方形"], "structure": "实心塔", "grid": dict(GRID),
    "layers": LAYERS, "estimatedVoxels": 140, "targetBlocks": 35, "estimatedParts": 35,
    "parts": PARTS, "subject": SUBJECT,
}}


def _save(rows_per_layer, slug="chain-tower", layers=None):
    """按网格逐层构造画稿；rows_per_layer 为每层的行列表。"""
    return {"thought": "", "action": "save_design", "args": {
        "name": "测试塔", "slug": slug, "notes": "", "features": ["塔身方形"],
        "defaultPart": "tower",
        "partPatches": [{"id": "flag", "cells": [[2, 0, 2]]}],
        "layers": [{"module": "层", "color": "浅灰", "rows": list(rows_per_layer)}
                   for _ in range(layers or LAYERS)],
    }}


def _blank_grid():
    return ["........", "........", "........", "........",
            "........", "........", "........", "........"]


def _block(x0, x1, z0, z1):
    """在 8x8 网格里画一个实心块（行索引 = z，列索引 = x）。"""
    rows = list(_blank_grid())
    for z in range(z0, z1):
        row = list(rows[z])
        for x in range(x0, x1):
            row[x] = "#"
        rows[z] = "".join(row)
    return rows


# 体量不足的画稿：每层只有 4x4 实体（总 96 体素）
SAVE_TINY = _save(_block(2, 6, 2, 6))
# 体量在规划口径内且填充率合理的画稿：每层 5x5 实体（总 150 体素）
SAVE_BIG = _save(_block(1, 6, 1, 6))
# 几乎实心的画稿：每层铺满 8x8（总 384 体素）→ 触发「实心盒子」检查
SAVE_SOLID = _save(_block(0, 8, 0, 8))
# 只有 2 层的画稿：与「网格太小」的规划保持一致（网格/层数不一致会被先打回）
SAVE_THIN = _save(_block(1, 7, 1, 7), layers=2)


class ScaleWorkflowTest(IsolatedArtifactsTest):
    def _run(self, script, desc=DESC_TARGET, **kw):
        kw.setdefault("solve_fn", real_solve)
        return run_generation(desc, chat_fn=script, **kw)

    # ---------------- 开关关闭：旧行为不变 ----------------

    @mock.patch.dict(os.environ, LEGOGOD_SCALE_DETAIL="off")
    def test_disabled_plan_is_not_rejected_for_scale(self):
        """开关关闭：网格/体量与目标不自洽也照旧接受（规划阶段不打回、不重规划）。"""
        script = Script(resp(PLAN_TOO_SMALL), resp(SAVE_THIN))
        self._run(script)
        # 第 2 次模型调用已经是画稿阶段（说明第 1 次规划被直接接受）
        self.assertEqual(len(script.calls), 2)
        self.assertIn("阶段：造型", script.snapshots[1][-1])
        self.assertNotIn("容量", script.snapshots[1][-1])

    @mock.patch.dict(os.environ, LEGOGOD_SCALE_DETAIL="off")
    def test_disabled_no_scale_failure_is_recorded(self):
        """开关关闭：运行记录里没有规模失败项（与旧版一致）。"""
        script = Script(resp(PLAN_TOO_SMALL), resp(SAVE_TINY))
        result = self._run(script)
        self.assertFalse(any(f.get("kind") == "scale" for f in (result.get("failures") or [])))

    def test_disabled_no_target_task_is_unchanged(self):
        """开关关闭且需求无目标：行为与开启时一致，不产生规模失败项。"""
        os.environ.pop("LEGOGOD_SCALE_DETAIL", None)
        script = Script(resp(PLAN_OK), resp(SAVE_BIG))
        result = self._run(script, desc=DESC_PLAIN)
        self.assertFalse(any(f.get("kind") == "scale" for f in (result.get("failures") or [])))

    # ---------------- 开关开启：规模校验真实生效 ----------------

    def test_enabled_plan_guidance_is_injected(self):
        """开关开启：规划阶段拿到目标块数反推的体素量级与网格分配引导。"""
        os.environ["LEGOGOD_SCALE_DETAIL"] = "1"
        try:
            script = Script(resp(PLAN_OK), resp(SAVE_BIG))
            self._run(script)
            plan_prompt = script.snapshots[0][-1]
            self.assertIn("目标规模规划", plan_prompt)
            self.assertIn("35", plan_prompt)
            self.assertIn("体量参考", plan_prompt)
            self.assertIn("网格", plan_prompt)
            # 需求 §三.1：规划必须明确关键部位的空间需求
            self.assertIn("关键部位", plan_prompt)
        finally:
            os.environ.pop("LEGOGOD_SCALE_DETAIL", None)

    def test_enabled_plan_grid_too_small_is_rejected_and_replanned(self):
        """开关开启：网格容量装不下目标体素量级时打回并要求重规划。"""
        os.environ["LEGOGOD_SCALE_DETAIL"] = "1"
        try:
            script = Script(resp(PLAN_TOO_SMALL), resp(PLAN_OK), resp(SAVE_BIG))
            self._run(script)
            self.assertGreaterEqual(len(script.calls), 2)
            retry_prompt = script.snapshots[1][-1]
            self.assertIn("容量", retry_prompt)
            self.assertNotIn("阶段：造型", retry_prompt)
        finally:
            os.environ.pop("LEGOGOD_SCALE_DETAIL", None)

    def test_enabled_plan_target_must_match_desc(self):
        """需求 §三.1：模型自报的目标块数与原文不一致时必须打回。"""
        os.environ["LEGOGOD_SCALE_DETAIL"] = "1"
        try:
            script = Script(resp(PLAN_TARGET_MISMATCH), resp(PLAN_OK), resp(SAVE_BIG))
            self._run(script)
            self.assertGreaterEqual(len(script.calls), 2)
            self.assertIn("与需求原文目标块数", script.snapshots[1][-1])
        finally:
            os.environ.pop("LEGOGOD_SCALE_DETAIL", None)

    def test_enabled_small_draw_is_not_rejected_by_volume_floor(self):
        """需求 §三.3：体量偏小不再用「体素总数下限」打回（避免把造型撑成实心块）。"""
        os.environ["LEGOGOD_SCALE_DETAIL"] = "1"
        try:
            script = Script(resp(PLAN_OK), resp(SAVE_TINY))
            result = self._run(script)
            failures = result.get("failures") or []
            self.assertFalse(any(f.get("kind") == "scale" for f in failures), failures)
        finally:
            os.environ.pop("LEGOGOD_SCALE_DETAIL", None)

    def test_enabled_solid_draw_is_rejected_into_draft(self):
        """开关开启：实心盒子式画稿被打回存草稿（记录 scale 失败项），不静默放行。"""
        os.environ["LEGOGOD_SCALE_DETAIL"] = "1"
        try:
            script = Script(resp(PLAN_OK), resp(SAVE_SOLID), resp(SAVE_SOLID),
                            resp(SAVE_SOLID), resp(SAVE_SOLID))
            result = self._run(script)
            failures = result.get("failures") or []
            self.assertTrue(any(f.get("kind") == "scale" for f in failures), failures)
            draw_prompt = script.snapshots[2][-1]
            self.assertIn("目标规模/比例未达标", draw_prompt)
        finally:
            os.environ.pop("LEGOGOD_SCALE_DETAIL", None)

    def test_enabled_metrics_record_band_status(self):
        """开关开启：运行记录里有区间命中、1x1 占比与实际块数（可核验）。"""
        os.environ["LEGOGOD_SCALE_DETAIL"] = "1"
        try:
            script = Script(resp(PLAN_OK), resp(SAVE_BIG))
            result = self._run(script)
            scale = result.get("scaleMetrics")
            self.assertIsInstance(scale, dict)
            self.assertEqual(scale.get("targetBlocks"), 35)
            self.assertIsNotNone(scale.get("actualParts"))
            self.assertIn(scale.get("targetBlocksStatus"), ("under", "hit", "over"))
            self.assertIsNotNone(scale.get("solidFillRatio"))
        finally:
            os.environ.pop("LEGOGOD_SCALE_DETAIL", None)

    def test_enabled_does_not_change_mode_or_retry_rules(self):
        """开关开启不改变模式与重试规则：同一脚本的模型调用次数与关闭时一致。"""
        off = Script(resp(PLAN_OK), resp(SAVE_BIG))
        with mock.patch.dict(os.environ, LEGOGOD_SCALE_DETAIL="off"):
            self._run(off)
        off_calls = len(off.calls)
        os.environ["LEGOGOD_SCALE_DETAIL"] = "1"
        try:
            on = Script(resp(PLAN_OK), resp(SAVE_BIG))
            self._run(on)
            self.assertEqual(len(on.calls), off_calls)
        finally:
            os.environ.pop("LEGOGOD_SCALE_DETAIL", None)


if __name__ == "__main__":
    unittest.main()
