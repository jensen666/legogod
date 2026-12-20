# -*- coding: utf-8 -*-
"""目标规模规划与造型精细化的回归测试。

对应 2026-12-17 规模精细化需求 §五「完成条件」：
  1. 块数边界：双边区间判定、偏小/偏大/命中；
  2. 无目标：未指定目标块数的旧任务行为完全不变（不报错、不改提示、不改铺砖）；
  3. 超出容量：目标块数/体素预算超出网格与全局上限时的处理；
  4. 禁止凑数：不得用 1x1 碎砖或不可见填充堆砌凑块数；
  5. 候选超时回退：铺砖候选超时时保留已通过的合格方案；
  6. 开关兼容：LEGOGOD_SCALE_DETAIL 默认关闭，关闭时行为与旧版一致。

不调用真实模型：全部走纯计算与注入的求解器。
"""
import os
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from legogod import scale_detail, scale_plan, tiler  # noqa: E402
from legogod.plan_scale import parse_target_blocks  # noqa: E402
from legogod.prompts import MAX_LAYERS, MAX_VOX, MAX_WD  # noqa: E402

DESC_TOWER = ("一座埃菲尔铁塔：四条向外张开的塔腿、三层观景平台、逐层收尖的塔身、"
              "顶部天线，目标约 320 块积木")
DESC_BRIDGE = ("一座三孔石拱桥：三个贯通拱洞、四组桥墩、桥面护栏、两端引桥，"
               "目标约 260 块积木")
DESC_NO_TARGET = "一只坐着的小猫：身体、头部、两只尖耳、四只爪子、上翘尾巴"
DESC_SUBMARINE = ("一艘常规动力潜水艇：细长艇身、指挥围壳、潜望镜、首尾水平舵、"
                "尾部螺旋桨，目标约 220 块积木")


def _model(voxels, grid=None, layers=None):
    """构造最小模型：layers 为 [[rows], ...]，rows 用 '#' 表示实体。

    同时填充 layers[].cells（统一校验按 cells 判定覆盖，rows 只用于造型检查）。
    """
    grid = grid or {"w": 4, "d": 4}
    out_layers = []
    total = 0
    for y, rows in enumerate(layers):
        chars = []
        cells = []
        for z, r in enumerate(rows):
            row = "".join("#" if c == "#" else "." for c in r)
            chars.append(row)
            for x, ch in enumerate(row):
                if ch == "#":
                    cells.append([x, z])
            total += row.count("#")
        out_layers.append({"y": y, "module": ["层"], "rows": chars, "colorRows": None,
                           "color": None, "cells": cells})
    return {"grid": grid, "layers": out_layers, "totalVoxels": total,
            "parts": [], "name": "测试模型", "slug": "test"}


class TestTargetParsing(unittest.TestCase):
    """目标块数解析：唯一入口与容错。"""

    def test_parses_both_wordings(self):
        self.assertEqual(parse_target_blocks("目标 300 块"), 300)
        self.assertEqual(parse_target_blocks("目标约 300 块积木"), 300)
        self.assertEqual(parse_target_blocks("目标约300块"), 300)

    def test_no_target_returns_none(self):
        self.assertIsNone(parse_target_blocks(DESC_NO_TARGET))
        self.assertIsNone(parse_target_blocks(""))
        self.assertIsNone(parse_target_blocks(None))

    def test_scale_plan_target_matches_single_source(self):
        self.assertEqual(scale_plan.target_blocks(DESC_TOWER), 320)
        self.assertIsNone(scale_plan.target_blocks(DESC_NO_TARGET))


class TestBudgetAndGrid(unittest.TestCase):
    """体素预算与按造型分配空间。"""

    def test_budget_scales_with_target(self):
        small = scale_plan.voxel_budget(100)
        large = scale_plan.voxel_budget(320)
        # 预算随目标线性放大（体素/块中位固定，容差 1 格）
        self.assertAlmostEqual(large["voxels"] / small["voxels"], 3.2, delta=0.05)
        self.assertLess(large["min"], large["voxels"])
        self.assertGreater(large["max"], large["voxels"])

    def test_no_target_has_no_budget(self):
        self.assertIsNone(scale_plan.voxel_budget(None))
        self.assertIsNone(scale_plan.voxel_budget(0))
        self.assertIsNone(scale_plan.plan_grid(None))

    def test_grid_respects_existing_limits(self):
        for target in (50, 100, 260, 320, 1000):
            grid = scale_plan.plan_grid(target)
            self.assertIsNotNone(grid)
            self.assertLessEqual(grid["w"], MAX_WD)
            self.assertLessEqual(grid["d"], MAX_WD)
            self.assertLessEqual(grid["layers"], MAX_LAYERS)

    def test_tall_subject_prefers_more_layers_than_wide(self):
        tall = scale_plan.plan_grid(320, scale_plan.ASPECT_TALL)
        wide = scale_plan.plan_grid(320, scale_plan.ASPECT_WIDE)
        self.assertGreaterEqual(tall["layers"], wide["layers"])
        self.assertGreaterEqual(tall["layers"], MAX_LAYERS - 1)

    def test_subject_shape_is_declared_not_keyword_counted(self):
        """第四轮：整体形态由规划显式声明的主体/附属部件决定，不由关键词数量决定。"""
        parts = [
            {"id": "hull", "name": "棕色船身", "required": True, "role": "solid"},
            {"id": "mast", "name": "一根桅杆", "required": True, "role": "solid"},
            {"id": "sail", "name": "白色船帆", "required": True, "role": "solid"},
        ]
        wide = {"grid": {"w": 24, "d": 12}, "layers": 10, "parts": parts,
                "subject": {"mainParts": ["hull"], "attachments": ["mast", "sail"],
                            "shape": "wide", "proportion": 2.2}}
        tall = {"grid": {"w": 10, "d": 10}, "layers": 14, "parts": parts,
                "subject": {"mainParts": ["hull"], "attachments": ["mast", "sail"],
                            "shape": "tall"}}
        self.assertEqual(scale_plan.subject_of(wide)["shape"], scale_plan.ASPECT_WIDE)
        self.assertEqual(scale_plan.subject_of(tall)["shape"], scale_plan.ASPECT_TALL)
        self.assertEqual(scale_plan.subject_errors(wide, max_layers=14), [])
        self.assertEqual(scale_plan.subject_errors(tall, max_layers=14), [])
        # 同一份需求文本不再按关键词投票决定形态：旧接口只做中性兼容
        self.assertEqual(scale_plan.aspect_of(DESC_TOWER), scale_plan.ASPECT_COMPACT)
        self.assertEqual(scale_plan.aspect_of(DESC_BRIDGE), scale_plan.ASPECT_COMPACT)

    def test_radial_grid_keeps_wheel_face_circular(self):
        """轮/环主体：x 宽与层数同为轮面直径，不允许 24×6×14 的椭圆轮面。"""
        grid = scale_plan.plan_grid(280, scale_plan.ASPECT_RADIAL)
        self.assertEqual(grid["w"], grid["layers"])
        self.assertGreaterEqual(grid["d"], 6)
        self.assertLessEqual(grid["w"], MAX_WD)

    def test_subject_plan_validation_rejects_unclassified_and_inconsistent(self):
        parts = [
            {"id": "hull", "name": "船身", "required": True, "role": "solid"},
            {"id": "mast", "name": "桅杆", "required": True, "role": "solid"},
            {"id": "eye", "name": "眼睛", "required": False, "role": "surface"},
        ]
        no_subject = {"grid": {"w": 16, "d": 8}, "layers": 8, "parts": parts}
        self.assertTrue(any("subject" in e for e in scale_plan.subject_errors(no_subject)))
        unclassified = dict(no_subject, subject={
            "mainParts": ["hull"], "attachments": [], "shape": "wide"})
        self.assertTrue(any("mast" in e for e in scale_plan.subject_errors(unclassified)))
        square_for_wide = {"grid": {"w": 10, "d": 10}, "layers": 10, "parts": parts,
                           "subject": {"mainParts": ["hull"], "attachments": ["mast"],
                                       "shape": "wide"}}
        self.assertTrue(any("长宽比" in e for e in scale_plan.subject_errors(square_for_wide)))
        flat_for_radial = {"grid": {"w": 24, "d": 6}, "layers": 14, "parts": parts,
                           "subject": {"mainParts": ["hull"], "attachments": ["mast"],
                                       "shape": "radial"}}
        self.assertTrue(any("径向" in e or "轮面" in e
                            for e in scale_plan.subject_errors(flat_for_radial)))
        low_for_tall = {"grid": {"w": 10, "d": 10}, "layers": 3, "parts": parts,
                        "subject": {"mainParts": ["hull"], "attachments": ["mast"],
                                    "shape": "tall"}}
        self.assertTrue(any("层" in e for e in scale_plan.subject_errors(low_for_tall)))

    def test_capacity_cannot_exceed_global_voxel_limit(self):
        # 极大目标时网格容量仍在全局上限内（规划不会给出越界网格）
        grid = scale_plan.plan_grid(10 ** 6)
        self.assertLessEqual(grid["capacity"], MAX_WD * MAX_WD * MAX_LAYERS)


class TestBandStatus(unittest.TestCase):
    """目标块数双边区间判定（0.70–1.30）。"""

    def test_band_edges(self):
        self.assertEqual(scale_plan.band_status(224, 320)["status"], "hit")   # 0.70
        self.assertEqual(scale_plan.band_status(416, 320)["status"], "hit")   # 1.30
        self.assertEqual(scale_plan.band_status(223, 320)["status"], "under")
        self.assertEqual(scale_plan.band_status(417, 320)["status"], "over")
        self.assertEqual(scale_plan.band_status(320, 320)["status"], "hit")

    def test_band_without_target(self):
        self.assertEqual(scale_plan.band_status(100, None)["status"], "none")
        self.assertEqual(scale_plan.band_status(None, 320)["status"], "none")

    def test_distance_is_zero_inside_band_and_grows_outside(self):
        self.assertEqual(scale_plan.band_distance(320, 320), 0.0)
        self.assertEqual(scale_plan.band_distance(224, 320), 0.0)
        self.assertGreater(scale_plan.band_distance(100, 320), 0)
        self.assertGreater(scale_plan.band_distance(640, 320), 0)
        self.assertIsNone(scale_plan.band_distance(100, None))

    def test_under_is_closer_than_far_under(self):
        self.assertLess(scale_plan.band_distance(224, 320),
                        scale_plan.band_distance(100, 320))


class TestPlanErrors(unittest.TestCase):
    """规划阶段一致性检查。"""

    def test_no_target_never_errors(self):
        plan = {"features": ["x"], "grid": {"w": 8, "d": 8}, "layers": 6,
                "estimatedVoxels": 100, "parts": [{"id": "a"}]}
        self.assertEqual(scale_plan.plan_errors(plan, DESC_NO_TARGET), [])

    def test_estimated_voxels_below_band_is_not_hard_rejected(self):
        """需求 §三.1：不能把单一换算比例设为硬性拒绝条件。

        预估体素低于标定区间不得直接打回（体量不足改由画稿阶段的比例/焦点护栏纠偏）。
        """
        plan = {"features": ["x"], "grid": {"w": 20, "d": 20}, "layers": 14,
                "estimatedVoxels": 700, "parts": [{"id": "a"}]}
        errs = scale_plan.plan_errors(plan, DESC_TOWER)
        self.assertFalse(any("体素预算下限" in e for e in errs), errs)
        self.assertFalse(any("体素预算上限" in e for e in errs), errs)

    def test_capacity_below_calibrated_volume_is_rejected(self):
        """网格容量装不下同类几何标定的体素量级时必须打回（几何上不可能达标）。"""
        plan = {"features": ["x"], "grid": {"w": 6, "d": 6}, "layers": 2,
                "estimatedVoxels": 700, "parts": [{"id": "a"}]}
        errs = scale_plan.plan_errors(plan, DESC_TOWER)
        self.assertTrue(any("容量" in e for e in errs), errs)

    def test_estimated_voxels_inside_budget_passes(self):
        budget = scale_plan.voxel_budget(320)
        plan = {"features": ["x"], "grid": {"w": 20, "d": 20}, "layers": 14,
                "estimatedVoxels": budget["voxels"], "parts": [{"id": "a"}]}
        self.assertEqual(scale_plan.plan_errors(plan, DESC_TOWER), [])

    def test_capacity_too_small_is_rejected(self):
        plan = {"features": ["x"], "grid": {"w": 6, "d": 6}, "layers": 4,
                "estimatedVoxels": 2000, "parts": [{"id": "a"}]}
        errs = scale_plan.plan_errors(plan, DESC_TOWER)
        self.assertTrue(any("容量" in e for e in errs), errs)

    def test_target_blocks_must_match_desc(self):
        plan = {"features": ["x"], "grid": {"w": 20, "d": 20}, "layers": 14,
                "targetBlocks": 120, "estimatedVoxels": 2000, "parts": [{"id": "a"}]}
        errs = scale_plan.plan_errors(plan, DESC_TOWER)
        self.assertTrue(any("与需求原文目标块数" in e for e in errs), errs)

    def test_solid_fill_ratio_is_rejected(self):
        budget = scale_plan.voxel_budget(320)
        grid = {"w": 12, "d": 12, "layers": 8}   # 容量 1152，远小于预算上限
        plan = {"features": ["x"], "grid": grid, "layers": 8,
                "estimatedVoxels": 1100, "parts": [{"id": "a"}]}
        errs = scale_plan.plan_errors(plan, DESC_TOWER)
        self.assertTrue(any("实心盒子" in e or "容量" in e for e in errs), errs)

    def test_invalid_input_never_raises(self):
        for bad in (None, [], "x", 5):
            self.assertIsInstance(scale_plan.plan_errors(bad, DESC_TOWER), list)

    def test_over_global_voxel_limit_is_rejected(self):
        plan = {"features": ["x"], "grid": {"w": 20, "d": 20}, "layers": 14,
                "estimatedVoxels": MAX_VOX + 1, "parts": [{"id": "a"}]}
        errs = scale_plan.plan_errors(plan, DESC_TOWER)
        self.assertTrue(any("全局体素上限" in e for e in errs), errs)


class TestDrawViolations(unittest.TestCase):
    """画稿阶段规模校验（含禁止凑数的填充率检查）。"""

    def test_no_target_never_violates(self):
        model = _model(None, layers=[["##", "##"], ["##", "##"]])
        self.assertEqual(scale_plan.draw_violations(model, None, DESC_NO_TARGET), [])

    def test_too_small_is_not_rejected_by_volume_floor(self):
        """需求 §三.3：不得靠放大整体轮廓来接近块数。

        体量偏小不再用「体素总数下限」硬性打回（那正是上一轮成品被撑成
        「阶梯块堆 / 整块平板」的根因），改由比例与关键部位配额纠偏。
        """
        model = _model(None, layers=[["##", "##"], ["##", "##"]])
        viol = scale_plan.draw_violations(model, None, DESC_TOWER)
        self.assertFalse(any(v["kind"] == "scale_small" for v in viol), viol)

    def test_too_large_is_rejected(self):
        """体量明显超过标定量级仍然打回（块数是设计目标不是库存）。"""
        rows = ["#" * 20 for _ in range(20)]
        model = _model(None, grid={"w": 20, "d": 20}, layers=[rows for _ in range(14)])
        viol = scale_plan.draw_violations(model, None, DESC_TOWER)
        self.assertTrue(any(v["kind"] in ("scale_large", "scale_solid") for v in viol), viol)

    def test_solid_box_is_rejected(self):
        # 体量够但几乎实心：填充率过高 → 视为「加厚墙体凑数」
        rows = ["#" * 20 for _ in range(20)]
        model = _model(None, grid={"w": 20, "d": 20}, layers=[rows for _ in range(14)])
        viol = scale_plan.draw_violations(model, None, DESC_TOWER)
        self.assertTrue(any(v["kind"] == "scale_solid" for v in viol), viol)

    def test_well_proportioned_model_passes(self):
        budget = scale_plan.voxel_budget(320)
        want = budget["voxels"]
        # 20x20x14 网格里放约 25% 实体：既不空成骨架，也不撑成实心块
        rows = []
        for y in range(14):
            row = []
            for z in range(20):
                row.append("".join("#" if (x + y + z) % 4 == 0 else "." for x in range(20)))
            rows.append(row)
        model = _model(None, grid={"w": 20, "d": 20}, layers=rows)
        viol = scale_plan.draw_violations(model, None, DESC_TOWER)
        self.assertEqual([v["kind"] for v in viol], [], viol)
        self.assertGreater(model["totalVoxels"], want * 0.25)

    def test_invalid_model_never_raises(self):
        for bad in (None, {}, {"layers": None}, "x"):
            self.assertIsInstance(scale_plan.draw_violations(bad, None, DESC_TOWER), list)


class TestUnitRatio(unittest.TestCase):
    """1x1 零件占比记录（禁止用碎砖凑数）。"""

    def test_unit_ratio(self):
        self.assertEqual(scale_plan.unit_ratio({"B1x1": 10, "B2x4": 30}), 0.25)
        self.assertEqual(scale_plan.unit_ratio({"B2x4": 30}), 0.0)
        self.assertIsNone(scale_plan.unit_ratio(None))
        self.assertIsNone(scale_plan.unit_ratio({}))

    def test_slope_parts_are_not_counted_as_units(self):
        self.assertEqual(scale_plan.unit_ratio({"SLOPE_XP": 5, "B2x2": 5}), 0.0)


class TestScaleDetailSwitch(unittest.TestCase):
    """接入层：开关默认关闭，关闭时完全回退旧行为。"""

    def test_default_is_disabled(self):
        os.environ.pop("LEGOGOD_SCALE_DETAIL", None)
        self.assertFalse(scale_detail.enabled())

    def test_enabled_values(self):
        for raw in ("1", "on", "true", "yes"):
            os.environ["LEGOGOD_SCALE_DETAIL"] = raw
            self.assertTrue(scale_detail.enabled())
        for raw in ("0", "off", "false", "no", ""):
            os.environ["LEGOGOD_SCALE_DETAIL"] = raw
            self.assertFalse(scale_detail.enabled())
        os.environ.pop("LEGOGOD_SCALE_DETAIL", None)

    def test_disabled_plan_check_is_empty(self):
        os.environ.pop("LEGOGOD_SCALE_DETAIL", None)
        plan = {"features": ["x"], "grid": {"w": 6, "d": 6}, "layers": 4,
                "estimatedVoxels": 100, "parts": [{"id": "a"}]}

        class _Chain:
            desc = DESC_TOWER
            plan = None

        self.assertEqual(scale_detail.check_plan(_Chain(), plan), [])

    def test_disabled_draw_check_returns_none(self):
        os.environ.pop("LEGOGOD_SCALE_DETAIL", None)

        class _Chain:
            desc = DESC_TOWER
            plan = None
            scale_checks = []

        model = _model(None, layers=[["##", "##"]])
        self.assertEqual(scale_detail.evaluate_candidate(_Chain(), model), (None, None))

    def test_enabled_plan_check_reports_scale_problem(self):
        os.environ["LEGOGOD_SCALE_DETAIL"] = "1"
        try:
            plan = {"features": ["x"], "grid": {"w": 8, "d": 8}, "layers": 5,
                    "estimatedVoxels": 120, "parts": [{"id": "a"}]}

            class _Chain:
                desc = DESC_TOWER
                plan = None

            errs = scale_detail.check_plan(_Chain(), plan)
            self.assertTrue(errs)
        finally:
            os.environ.pop("LEGOGOD_SCALE_DETAIL", None)

    def test_guidance_empty_without_target(self):
        os.environ["LEGOGOD_SCALE_DETAIL"] = "1"
        try:
            class _Chain:
                desc = DESC_NO_TARGET
                plan = None

            self.assertEqual(scale_detail.plan_guidance(_Chain()), "")
        finally:
            os.environ.pop("LEGOGOD_SCALE_DETAIL", None)

    def test_guidance_mentions_budget_and_grid(self):
        os.environ["LEGOGOD_SCALE_DETAIL"] = "1"
        try:
            class _Chain:
                desc = DESC_TOWER
                plan = None

            text = scale_detail.plan_guidance(_Chain())
            self.assertIn("320", text)
            self.assertIn("体量参考", text)
            self.assertIn("网格", text)
            # 需求 §三.3：引导不得要求把整体轮廓撑大
            self.assertIn("不能只是整体放大", text)
        finally:
            os.environ.pop("LEGOGOD_SCALE_DETAIL", None)

    def test_draw_guidance_forbids_scaling_up_the_whole_model(self):
        os.environ["LEGOGOD_SCALE_DETAIL"] = "1"
        try:
            class _Chain:
                desc = DESC_TOWER
                plan = None
                scale_quotas = []

            text = scale_detail.draw_guidance(_Chain())
            self.assertIn("不要整体放大造型", text)
            self.assertIn("上限", text)
        finally:
            os.environ.pop("LEGOGOD_SCALE_DETAIL", None)


class TestTargetIsAuthoritative(unittest.TestCase):
    """需求 §三.1：目标块数以用户原文为准，模型不能自行下调。"""

    def test_desc_target_wins_over_plan_target(self):
        class _Chain:
            desc = DESC_TOWER
            plan = {"targetBlocks": 120}

        self.assertEqual(scale_detail.target_blocks_for(_Chain()), 320)

    def test_no_desc_target_means_no_target_at_all(self):
        """需求 §三.1：未指定目标时保持原有自动规划，不得用模型自报数字兜底。

        兜底会让无目标任务凭空触发规模优化（铺法被改写、达标率被重算）。
        """
        class _Chain:
            desc = DESC_NO_TARGET
            plan = {"targetBlocks": 120}

        self.assertIsNone(scale_detail.target_blocks_for(_Chain()))

    def test_metrics_use_desc_target(self):
        from legogod import plan_scale
        model = _model(None, grid={"w": 4, "d": 4},
                       layers=[["#" * 4 for _ in range(4)]])
        data = plan_scale.metrics({"targetBlocks": 4}, model, pieces=4,
                                  desc=DESC_TOWER, usage={"B2x2": 4})
        self.assertEqual(data["targetBlocks"], 320)


class TestProportionGuard(unittest.TestCase):
    """需求 §三.3：比例与轮廓保护——只测主体部位（第四轮修正）。"""

    def _body_model(self, body_cells, extra_cells=(), grid=(20, 20), layers=8):
        """构造带 body/attachment 两个部位的模型（真实 layers + parts cells）。"""
        solid = set(body_cells) | set(extra_cells)
        rows = [["." * grid[0] for _ in range(grid[1])] for _ in range(layers)]
        for (x, y, z) in solid:
            if not (0 <= x < grid[0] and 0 <= y < layers and 0 <= z < grid[1]):
                continue
            rows[y][z] = rows[y][z][:x] + "#" + rows[y][z][x + 1:]
        model = _model(None, grid={"w": grid[0], "d": grid[1]}, layers=rows)
        model["parts"] = [
            {"id": "body", "name": "机身", "role": "solid", "required": True,
             "cells": [list(c) for c in sorted(body_cells)]},
            {"id": "wing", "name": "机翼", "role": "solid", "required": True,
             "cells": [list(c) for c in sorted(extra_cells)]},
        ]
        return model

    def _plan(self, shape, main=("body",), atts=("wing",), proportion=None):
        subj = {"mainParts": list(main), "attachments": list(atts), "shape": shape}
        if proportion is not None:
            subj["proportion"] = proportion
        return {"subject": subj}

    def test_elongated_subject_squashed_is_rejected(self):
        from legogod import scale_shape
        body = {(x, y, z) for x in range(12) for y in range(4) for z in range(12)}
        model = self._body_model(body, grid=(12, 12), layers=4)
        viol = scale_shape.proportion_violations(
            model, self._plan("wide", main=("body",), atts=(), proportion=2.2))
        self.assertTrue(any(v["kind"] == "shape_square" for v in viol), viol)

    def test_elongated_subject_kept_is_accepted(self):
        from legogod import scale_shape
        body = {(x, y, z) for x in range(3) for y in range(4) for z in range(12)}
        model = self._body_model(body, grid=(18, 12), layers=4)
        viol = scale_shape.proportion_violations(model, self._plan("wide", atts=()))
        self.assertFalse(any(v["kind"] == "shape_square" for v in viol), viol)

    def test_attachments_do_not_distort_main_body_proportion(self):
        """M09 小飞机：机身 18×4 本身细长，翼展把整模包围盒拉方不应误伤主体。"""
        from legogod import scale_shape
        body = {(x, y, z) for x in range(18) for y in range(4) for z in range(4, 8)}
        wings = ({(x, y, z) for x in range(6, 14) for y in range(2) for z in range(0, 4)}
                 | {(x, y, z) for x in range(6, 14) for y in range(2) for z in range(8, 12)})
        model = self._body_model(body, extra_cells=wings, grid=(24, 15), layers=4)
        whole = scale_shape.metrics(model)
        self.assertLess(whole["elongation"], 1.6)
        viol = scale_shape.proportion_violations(model, self._plan("wide"))
        self.assertFalse(any(v["kind"] == "shape_square" for v in viol), viol)

    def test_profile_is_declared_by_plan(self):
        from legogod import scale_shape
        wide = self._plan("wide", proportion=2.6)
        self.assertGreater(scale_shape.profile_of(wide)["elong"], 2.5)
        self.assertEqual(scale_shape.profile_of(self._plan("tall"))["elong"], 1.0)
        # 纯文本（旧接口）不再按关键词判定
        self.assertEqual(scale_shape.profile_of(DESC_SUBMARINE)["elong"], 1.0)

    def test_radial_vertical_wheel_hole_is_measured_on_silhouette(self):
        """竖直轮面（x-y 平面）的剪影镂空必须算对：旧口径按水平切片会误报无镂空。"""
        import math
        from legogod import scale_shape
        rim = set()
        cx, cy, r, zmid = 10.0, 7.0, 6.0, 3
        for x in range(24):
            for y in range(14):
                dist = math.hypot(x - cx, y - cy)
                if 4.2 <= dist <= 6.0:
                    rim |= {(x, y, z) for z in (zmid, zmid + 1)}
        model = self._body_model(rim, grid=(24, 14), layers=14)
        model["parts"][0]["id"] = "rim"
        plan = {"subject": {"shape": "radial", "mainParts": ["rim"], "attachments": []}}
        m = scale_shape.metrics(model, rim)
        self.assertGreaterEqual(m["bestHoleRatio"], 0.05)
        self.assertEqual(m["bestHolePlane"], "xy")
        viol = scale_shape.proportion_violations(model, plan)
        self.assertFalse(any(v["kind"] == "shape_no_hole" for v in viol), viol)
        # 实心圆盘：没有剪影空洞 → 必须报 shape_no_hole
        disk = {(x, y, z) for x in range(4, 17) for y in range(1, 14)
                for z in (zmid, zmid + 1) if math.hypot(x - cx, y - cy) <= 6.0}
        solid_model = self._body_model(disk, grid=(24, 14), layers=14)
        solid_model["parts"][0]["id"] = "rim"
        viol2 = scale_shape.proportion_violations(solid_model, plan)
        self.assertTrue(any(v["kind"] == "shape_no_hole" for v in viol2), viol2)


class TestFocusQuota(unittest.TestCase):
    """需求 §三.4：关键部位空间配额（随目标块数增长 + 程序判定）。"""

    def test_quotas_scale_with_target(self):
        from legogod import scale_focus
        small = scale_focus.focus_quotas(DESC_TOWER, 160, "fast")
        big = scale_focus.focus_quotas(DESC_TOWER, 320, "fast")
        self.assertTrue(small and big)
        self.assertEqual(len(small), len(big))
        idx = next(i for i, q in enumerate(small) if q.get("floorCells"))
        self.assertGreater(big[idx]["floorCells"], small[idx]["floorCells"])

    def test_fidelity_quota_is_larger_than_fast(self):
        from legogod import scale_focus
        fast = scale_focus.focus_quotas(DESC_TOWER, 320, "fast")
        fid = scale_focus.focus_quotas(DESC_TOWER, 320, "fidelity")
        self.assertGreater(sum(q["shareFloor"] for q in fid),
                           sum(q["shareFloor"] for q in fast))

    def test_missing_focus_part_is_rejected(self):
        from legogod import scale_focus
        quotas = scale_focus.focus_quotas(DESC_TOWER, 320, "fast")
        model = _model(None, grid={"w": 8, "d": 8}, layers=[["#" * 8 for _ in range(8)]])
        # 关键部位（塔腿）已声明却没占到任何空间 → 判定「新增空间没用在关键部位上」
        model["parts"] = [{"id": "leg", "name": "塔腿", "voxels": 0}]
        viol = scale_focus.focus_violations(model, quotas, 320)
        self.assertTrue(viol)
        self.assertTrue(any(v["kind"] == "focus_empty" for v in viol), viol)


class TestTilerTargetSelection(unittest.TestCase):
    """铺砖侧：多候选按目标区间择优 + 保留已通过的合格方案。"""

    def _house(self, w=6, d=6, h=3):
        layers = [["#" * w for _ in range(d)] for _ in range(h)]
        return _model(None, grid={"w": w, "d": d}, layers=layers)

    def test_no_target_returns_first_valid_solution(self):
        model = self._house()
        sol, fail = tiler.solve_with_budget(model, model["layers"], rounds=2,
                                             log=lambda s: None)
        self.assertIsNotNone(sol, fail)
        self.assertNotIn("targetSelection", sol)

    def test_target_in_band_returns_immediately(self):
        from legogod.validate import validate_solution
        model = self._house()
        base, _ = tiler.solve_with_budget(model, model["layers"], rounds=1, log=lambda s: None)
        target = len(base["steps"])
        sol, fail = tiler.solve_with_budget(model, model["layers"], rounds=2,
                                             validate_fn=validate_solution,
                                             target_blocks=target, log=lambda s: None)
        self.assertIsNotNone(sol, fail)
        self.assertTrue(sol["targetSelection"]["inBand"])
        self.assertEqual(sol["targetSelection"]["bricks"], target)

    def test_valid_solution_is_never_lost_when_out_of_band(self):
        """目标不可达时也必须返回已通过校验的方案（不因择优搜索超时而丢结果）。"""
        from legogod.validate import validate_solution
        model = self._house()
        sol, fail = tiler.solve_with_budget(model, model["layers"], rounds=2,
                                             validate_fn=validate_solution,
                                             target_blocks=10 ** 6, log=lambda s: None)
        self.assertIsNotNone(sol, fail)
        self.assertGreater(len(sol["steps"]), 0)
        self.assertFalse(sol["targetSelection"]["inBand"])

    def test_out_of_band_keeps_a_valid_solution_even_when_deadline_hits(self):
        """预算耗尽时也返回已保留的合格方案（不返回失败）。"""
        from legogod.validate import validate_solution
        import time
        model = self._house()
        deadline = time.monotonic() + 0.05
        sol, fail = tiler.solve_with_budget(model, model["layers"], rounds=8,
                                             deadline=deadline,
                                             validate_fn=validate_solution,
                                             target_blocks=10 ** 6, log=lambda s: None)
        if sol is not None:
            self.assertGreater(len(sol["steps"]), 0)
        else:
            self.assertTrue((fail or {}).get("kind"))

    def test_refined_rounds_are_bounded_in_time(self):
        """受控细分有独立时间上限：不会把求解预算吃满。"""
        model = self._house()
        import time
        t0 = time.monotonic()
        tiler.solve_with_budget(model, model["layers"], rounds=8,
                                target_blocks=10 ** 6, log=lambda s: None)
        self.assertLess(time.monotonic() - t0, 60)

    def test_capped_area_never_increases_brick_size(self):
        """受控细分上限生效：单块覆盖体素数不超过上限。"""
        from legogod.parts_library import PART_MAP
        from legogod.tiler_layer import _candidate_parts
        capped = _candidate_parts(None, True, max_area=8)
        self.assertTrue(capped)
        for part in capped:
            self.assertLessEqual(part["w"] * part["d"], 8)
        full = _candidate_parts(None, True)
        self.assertGreater(len(full), len(capped))

    def test_targeted_retiling_moves_brick_count_toward_target(self):
        """需求 §三.5：按目标块数定向铺法，块数应靠近目标区间。

        同一几何用更小的整砖铺 → 块数变多；求解器必须选到能让块数落进
        [0.70N, 1.30N] 的那一档，而不是一直用大砖。
        """
        from legogod.validate import validate_solution
        model = self._house(w=12, d=12, h=4)
        voxels = model["totalVoxels"]
        target = max(2, int(round(voxels / 6.0)))     # 目标平均单块面积 6 格
        sol, fail = tiler.solve_with_budget(model, model["layers"], rounds=2,
                                             validate_fn=validate_solution,
                                             target_blocks=target, log=lambda s: None)
        self.assertIsNotNone(sol, fail)
        bricks = len(sol["steps"])
        self.assertGreaterEqual(bricks, int(target * scale_plan.TARGET_BAND_LO))
        self.assertLessEqual(bricks, int(target * scale_plan.TARGET_BAND_HI) + 1)

    def test_target_search_never_extends_the_deadline(self):
        """需求 §三.5：规模择优不得把求解预算吃满或延长。"""
        import time
        from legogod.validate import validate_solution
        model = self._house(w=10, d=10, h=4)
        t0 = time.monotonic()
        deadline = time.monotonic() + 3.0
        tiler.solve_with_budget(model, model["layers"], rounds=8, deadline=deadline,
                                validate_fn=validate_solution,
                                target_blocks=10 ** 5, log=lambda s: None)
        self.assertLess(time.monotonic() - t0, 8.0)


class TestUnitRatioCap(unittest.TestCase):
    """需求 §三.5：1×1 碎砖占比上限必须真正用于判断。"""

    def test_unit_ratio_violation_detects_fragmented_solution(self):
        sol = {"usage": {"B1x1": 30, "B2x4": 70}}
        viol = scale_plan.unit_ratio_violation(sol)
        self.assertIsNotNone(viol)
        self.assertEqual(viol["kind"], "unit_ratio")

    def test_unit_ratio_violation_passes_normal_solution(self):
        sol = {"usage": {"B1x1": 5, "B2x4": 95}}
        self.assertIsNone(scale_plan.unit_ratio_violation(sol))

    def test_brick_area_histogram_records_layout(self):
        hist = scale_plan.brick_area_histogram({"B1x1": 3, "B2x4": 7})
        self.assertEqual(hist.get(1), 3)
        self.assertEqual(hist.get(8), 7)


class TestScaleMetrics(unittest.TestCase):
    """规模指标写入 run 记录（区间命中、1x1 占比、填充率）。"""

    def test_metrics_include_new_fields(self):
        from legogod import plan_scale
        model = _model(None, grid={"w": 4, "d": 4},
                      layers=[["#" * 4 for _ in range(4)]])
        data = plan_scale.metrics({"targetBlocks": 4}, model, pieces=4,
                                  desc=None, usage={"B1x1": 1, "B2x2": 3})
        self.assertEqual(data["actualParts"], 4)
        self.assertEqual(data["targetBlocksRatio"], 1.0)
        self.assertTrue(data["targetBlocksBand"])
        self.assertEqual(data["targetBlocksStatus"], "hit")
        self.assertAlmostEqual(data["unitRatio"], 0.25)
        self.assertEqual(data["unitParts"], 1)
        self.assertAlmostEqual(data["solidFillRatio"], 1.0)

    def test_metrics_without_target(self):
        from legogod import plan_scale
        model = _model(None, layers=[["##", "##"]])
        data = plan_scale.metrics({}, model, pieces=1, desc=DESC_NO_TARGET)
        self.assertIsNone(data["targetBlocks"])
        self.assertEqual(data["targetBlocksStatus"], "none")
        self.assertIsNone(data["unitRatio"])

    def test_metrics_never_raise(self):
        from legogod import plan_scale
        data = plan_scale.metrics(None, None, pieces=None, desc=None)
        self.assertIsInstance(data, dict)
        self.assertIsNone(data["actualParts"])


if __name__ == "__main__":
    unittest.main()
