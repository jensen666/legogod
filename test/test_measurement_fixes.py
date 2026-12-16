# -*- coding: utf-8 -*-
"""M 组断言测量修正的正反样例回归测试（测量误判 vs 真实造型失败）。

覆盖本轮有反例证明的测量误判修正，每项都给出「应通过」与「应失败」成对样例：
  1) crenellated_top_min：独立垛口部位并入 + 顶面凸起组判据（M05/M11），
     平顶/整圈女儿墙/悬空垛口/异色垛口仍失败；
  2) g_legs_separate_min：落地层独立墩脚 + 共用底板剥离（M13-fidelity），
     实心墙/两条腿合并/底板+实心墙/悬空腿仍失败；
  3) thin_plate_min：多片独立薄帆逐块判定（M12），厚帆/细条/过短薄片仍失败；
  4) cigar_taper_min：端部独立尖艏/尖艉部位并入（M12），方头船身仍失败；
  5) M14 删除原文未要求的白色涂装占比断言（红色车身断言保留）；
  6) M02 鼻子关键词收窄（避免「口鼻」误命中）与 body/torso 别名；
  7) part_below_ref：L 形长鼻底部下垂备选判据（M15-fidelity），上翘耳仍失败。
所有断言都基于真实几何/配色计算，不 mock 检查器。
"""
import unittest

from tools.e2e_assert_mode20 import M_CHECKS, resolve_check
from tools.e2e_cases_mode20 import find_m_case

from tools.e2e_assert import _colored_cells
from tools.e2e_assert_20 import _part_counts, _solid


# ---------------------------------------------------------------- 合成模型工具
def cells_to_boxes(cells):
    """把 3D 格集合按 (y,z) 的 x 连续段合成 boxes（可从 boxes 精确还原几何）。"""
    groups = {}
    for (x, y, z) in cells:
        groups.setdefault((y, z), []).append(x)
    boxes = []
    for (y, z), xs in groups.items():
        xs.sort()
        run_start = prev = xs[0]
        for value in xs[1:]:
            if value == prev + 1:
                prev = value
                continue
            boxes.append({"x1": run_start, "x2": prev, "z1": z, "z2": z,
                          "y1": y, "y2": y})
            run_start = prev = value
        boxes.append({"x1": run_start, "x2": prev, "z1": z, "z2": z, "y1": y, "y2": y})
    return boxes


def make_part(pid, name, cells, role="solid"):
    cells = set(cells)
    return {"id": pid, "name": name, "role": role, "voxels": len(cells),
            "boxes": cells_to_boxes(cells)}


def model_from_cells(cells, w, d, h=None, parts=None, colors=None):
    """由 3D 格集合生成 model（layers/colorRows/parts 与实体几何一致）。"""
    cells = set(cells)
    colors = colors or {}
    ys = sorted({c[1] for c in cells}) or [0]
    h = h or (max(ys) + 1)
    layers = []
    for y in range(h):
        plane = {(x, z) for (x, _yy, z) in cells if _yy == y}
        rows = ["".join("#" if (x, z) in plane else "."
                        for x in range(w)) for z in range(d)]
        color_rows = ["".join(colors.get((x, y, z), "W") if (x, z) in plane else "."
                              for x in range(w)) for z in range(d)]
        layers.append({"y": y, "rows": rows, "cells": [[x, z] for (x, z) in sorted(plane)],
                       "module": ["m"], "color": None, "colorRows": color_rows,
                       "count": len(plane)})
    return {"name": "测试M", "grid": {"w": w, "d": d}, "totalVoxels": len(cells),
            "slopeVoxels": 0, "layers": layers, "parts": parts or [],
            "ops": [], "track": "ops"}


def ctx_of(model):
    return {"model": model, "solution": {}, "counts": _part_counts(model),
            "colored": _colored_cells(model), "solid": _solid(model)}


def check(name, model, *args):
    return list(resolve_check(name)(ctx_of(model), *args) or [])


def _union(*groups):
    out = set()
    for group in groups:
        out |= set(group)
    return out


# ---------------------------------------------------------------- 1. 垛口：独立部位并入
class CrenellatedMeasurementFixTest(unittest.TestCase):
    """M05/M11 类：垛口在独立部位时不得只看塔身/城墙顶部一维剖面。"""

    TOWER_PATTERNS = ("塔身", "塔", "tower")

    def _tower_model(self, merlon_cells=None, merlon_name="顶部垛口",
                     merlon_color="L", tower_color="L", extra=None):
        tower = {(x, y, z) for x in range(5) for y in range(2) for z in range(5)}
        parts = [make_part("tower_body", "灰色塔身", tower)]
        cells = set(tower)
        colors = {c: tower_color for c in tower}
        if merlon_cells:
            parts.append(make_part("battlements", merlon_name, merlon_cells))
            cells |= set(merlon_cells)
            colors.update({c: merlon_color for c in merlon_cells})
        if extra:
            parts.append(make_part("extra", extra[0], extra[1]))
            cells |= set(extra[1])
            colors.update({c: extra[2] for c in extra[1]})
        return model_from_cells(cells, 6, 6, parts=parts, colors=colors)

    def test_independent_merlons_pass(self):
        """塔身平顶 + 独立垛口部位（相接、同色、顶面多齿）→ 通过。"""
        merlons = {(0, 2, 0), (2, 2, 0), (4, 2, 0)}
        model = self._tower_model(merlon_cells=merlons)
        self.assertEqual(check("crenellated_top_min", model, self.TOWER_PATTERNS, 2), [])

    def test_flat_tower_without_merlons_fails(self):
        """普通平顶塔身（无任何垛口）仍失败。"""
        model = self._tower_model()
        self.assertTrue(check("crenellated_top_min", model, self.TOWER_PATTERNS, 2))

    def test_flat_roof_attachment_does_not_pass(self):
        """顶部附加整圈同色平层（女儿墙）不是垛口，仍失败。"""
        flat_cap = {(x, 2, z) for x in range(5) for z in range(5)}
        model = self._tower_model(merlon_cells=flat_cap, merlon_name="女儿墙")
        self.assertTrue(check("crenellated_top_min", model, self.TOWER_PATTERNS, 2))

    def test_detached_merlons_fail(self):
        """垛口部位悬空（与塔身不相接）不计入，仍失败。"""
        merlons = {(0, 4, 0), (2, 4, 0), (4, 4, 0)}  # 塔身顶 y=1，垛口在 y=4 悬空
        model = self._tower_model(merlon_cells=merlons)
        self.assertTrue(check("crenellated_top_min", model, self.TOWER_PATTERNS, 2))

    def test_different_color_attachment_ignored(self):
        """与塔身颜色不兼容的顶部部件不并入，仍失败。"""
        merlons = {(0, 2, 0), (2, 2, 0), (4, 2, 0)}
        model = self._tower_model(merlon_cells=merlons, merlon_color="B")
        self.assertTrue(check("crenellated_top_min", model, self.TOWER_PATTERNS, 2))

    def test_body_spanning_attachment_not_merged(self):
        """贯穿主体（最低层低于塔顶）的高大部位不并入，不能伪造顶部凹凸。"""
        tall = {(0, y, 0) for y in range(0, 4)} | {(2, 3, 0), (4, 3, 0)}
        model = self._tower_model(extra=("角楼", tall, "L"))
        self.assertTrue(check("crenellated_top_min", model, self.TOWER_PATTERNS, 2))


# ---------------------------------------------------------------- 2. 分立足：落地层独立墩脚
class LegsSeparateMeasurementFixTest(unittest.TestCase):
    """M13 类：桥墩部位含共用底板/顶部连梁时按落地层独立墩脚统计。"""

    PATTERNS = ("桥墩", "桥台", "pier", "abutment")

    def _single_part_model(self, cells):
        part = make_part("pier", "四组桥墩", cells)
        return model_from_cells(cells, 12, 7, parts=[part])

    def test_shared_base_with_four_piers_pass(self):
        """共用 y=0 整层底板 + 四根独立墩柱：剥离底板后 4 个墩脚 → 通过。"""
        base = {(x, 0, z) for x in range(6) for z in range(6)}
        piers = set()
        for (x0, z0) in ((0, 0), (4, 0), (0, 4), (4, 4)):
            piers |= {(x, y, z) for x in range(x0, x0 + 2) for z in range(z0, z0 + 2)
                      for y in range(1, 4)}
        model = self._single_part_model(base | piers)
        self.assertEqual(check("g_legs_separate_min", model, self.PATTERNS, 4), [])

    def test_top_beams_connected_piers_pass(self):
        """四根墩柱被顶部连梁连成一体（整体 xz 投影 1 块），落地层仍 4 墩 → 通过。"""
        cells = set()
        for x0 in (0, 3, 6, 9):
            cells |= {(x, y, z) for x in range(x0, x0 + 2) for y in range(3)
                      for z in range(6)}
        beams = {(x, 3, z) for x in range(11) for z in (0, 5)}
        model = self._single_part_model(cells | beams)
        self.assertEqual(check("g_legs_separate_min", model, self.PATTERNS, 4), [])

    def test_solid_wall_fails(self):
        """实心墙/实心底座（落地层 1 块）仍失败，不能被当成四组桥墩。"""
        wall = {(x, y, z) for x in range(4) for y in range(3) for z in range(4)}
        model = self._single_part_model(wall)
        self.assertTrue(check("g_legs_separate_min", model, self.PATTERNS, 4))

    def test_shared_base_with_solid_wall_fails(self):
        """共用底板 + 上方实心墙：剥离底板后仍是 1 块 → 仍失败。"""
        base = {(x, 0, z) for x in range(6) for z in range(6)}
        wall = {(x, y, z) for x in range(2, 4) for y in range(1, 4) for z in range(2, 4)}
        model = self._single_part_model(base | wall)
        self.assertTrue(check("g_legs_separate_min", model, self.PATTERNS, 4))

    def test_two_merged_legs_fail(self):
        """两条腿贴成一块（落地层 2 块 < 4）仍失败。"""
        left = {(x, y, 0) for x in range(2) for y in range(3)}
        right = {(x, y, 0) for x in range(3, 5) for y in range(3)}
        model = self._single_part_model(left | right)
        self.assertTrue(check("g_legs_separate_min", model, self.PATTERNS, 4))

    def test_floating_legs_fail(self):
        """四根腿整体悬空（最低层不是 y=0）仍失败。"""
        cells = set()
        for x0 in (0, 3, 6, 9):
            cells |= {(x, y, 0) for x in range(x0, x0 + 2) for y in range(1, 4)}
        part = make_part("pier", "四组桥墩", cells)
        model = model_from_cells(cells, 12, 1, parts=[part])
        self.assertTrue(check("g_legs_separate_min", model, self.PATTERNS, 4))


# ---------------------------------------------------------------- 3. 薄帆：多片逐块判定
class ThinPlateMeasurementFixTest(unittest.TestCase):
    """M12 类：多片独立薄帆的并集包围盒不应把 1 格厚帆判成 8 格厚实心块。"""

    PATTERNS = ("船帆", "帆", "sail")

    def _model(self, parts):
        cells = _union(*(p["_cells"] for p in parts))
        return model_from_cells(
            cells, 8, 8, parts=[make_part(p["id"], p["name"], p["_cells"])
                               for p in parts])

    def test_three_thin_sails_pass(self):
        """三片各自 1 格厚的独立白帆 → 通过（整体并集包围盒会被误判厚块）。"""
        sails = []
        for idx, z in enumerate((0, 2, 4)):
            cells = {(x, y, z) for x in range(4) for y in range(3)}
            sails.append({"id": f"sail_{idx}", "name": f"第{idx + 1}白帆", "_cells": cells})
        model = self._model(sails)
        self.assertEqual(check("thin_plate_min", model, self.PATTERNS, 3, 2), [])

    def test_one_thick_sail_fails(self):
        """其中一片改成 3 格厚实心块 → 仍失败（不能靠其他薄片蒙混）。"""
        sails = []
        for idx, z in enumerate((0, 2)):
            cells = {(x, y, z) for x in range(4) for y in range(3)}
            sails.append({"id": f"sail_{idx}", "name": f"第{idx + 1}白帆", "_cells": cells})
        thick = {(x, y, z) for x in range(4) for y in range(3) for z in range(4, 7)}
        sails.append({"id": "sail_thick", "name": "厚帆", "_cells": thick})
        model = self._model(sails)
        self.assertTrue(check("thin_plate_min", model, self.PATTERNS, 3, 2))

    def test_single_thick_block_fails(self):
        """单片厚实心块（4×3×4）仍失败。"""
        block = {(x, y, z) for x in range(4) for y in range(3) for z in range(4)}
        model = self._model([{"id": "sail", "name": "厚帆", "_cells": block}])
        self.assertTrue(check("thin_plate_min", model, self.PATTERNS, 3, 2))

    def test_thin_strip_fails(self):
        """细条（1×1×10）第二跨度不足，仍失败。"""
        strip = {(0, y, 0) for y in range(10)}
        model = self._model([{"id": "sail", "name": "细条帆", "_cells": strip}])
        self.assertTrue(check("thin_plate_min", model, self.PATTERNS, 3, 2))

    def test_too_short_plate_fails(self):
        """尺寸不足的薄片（2×2×1）仍失败。"""
        plate = {(x, y, 0) for x in range(2) for y in range(2)}
        model = self._model([{"id": "sail", "name": "小薄片", "_cells": plate}])
        self.assertTrue(check("thin_plate_min", model, self.PATTERNS, 3, 2))


# ---------------------------------------------------------------- 4. 尖艏尖艉：端部独立部位并入
class CigarTaperEndPartsMeasurementFixTest(unittest.TestCase):
    """M12 类：尖艏/尖艉是独立部位时，cigar_taper 不能只看船身主体的方头包围盒。"""

    PATTERNS = ("船身", "船体", "hull")

    def _model(self, parts):
        cells = _union(*(p["_cells"] for p in parts))
        return model_from_cells(
            cells, 8, 14, parts=[make_part(p["id"], p["name"], p["_cells"])
                                for p in parts])

    def test_sharp_bow_stern_pass(self):
        """方体船身 + 两端独立尖艏尖艉（端面收小）→ 通过。"""
        hull = {(x, y, z) for x in range(5) for y in range(2) for z in range(2, 8)}
        bow = ({(x, y, 1) for x in range(5) for y in range(2)}
               | {(2, y, 0) for y in range(2)})
        stern = ({(x, y, 8) for x in range(5) for y in range(2)}
                 | {(2, y, 9) for y in range(2)})
        model = self._model([
            {"id": "hull", "name": "船体", "_cells": hull},
            {"id": "bow", "name": "尖艏", "_cells": bow},
            {"id": "stern", "name": "尖艉", "_cells": stern},
        ])
        self.assertEqual(check("cigar_taper_min", model, self.PATTERNS, 8, 1.8, 0.75), [])

    def test_square_hull_without_endparts_fails(self):
        """方头长条（无尖艏尖艉）：端面等于最大截面，仍失败。"""
        hull = {(x, y, z) for x in range(5) for y in range(2) for z in range(10)}
        model = self._model([{"id": "hull", "name": "船体", "_cells": hull}])
        self.assertTrue(check("cigar_taper_min", model, self.PATTERNS, 8, 1.8, 0.75))

    def test_square_endparts_still_fail(self):
        """端部部件与船身等宽的方头（并入后仍不收分）→ 仍失败。"""
        hull = {(x, y, z) for x in range(5) for y in range(2) for z in range(2, 8)}
        squarish = {(x, y, z) for x in range(5) for y in range(2) for z in (0, 1, 8, 9)}
        model = self._model([
            {"id": "hull", "name": "船体", "_cells": hull},
            {"id": "bow", "name": "艏部", "_cells": squarish},
        ])
        self.assertTrue(check("cigar_taper_min", model, self.PATTERNS, 8, 1.8, 0.75))


# ---------------------------------------------------------------- 5. M14 白色涂装超原文口径
class M14WhitePaintRequirementTest(unittest.TestCase):
    """M14 需求原文只要求红色车身，不得强制白色涂装占比；红色车身断言保留。"""

    def _body_model(self, colors):
        body = {(x, 0, z) for x in range(4) for z in range(2)}
        return model_from_cells(body, 4, 2, parts=[make_part("body", "红色车身", body)],
                                colors=colors)

    def test_m14_checks_do_not_force_white_ratio(self):
        m14 = find_m_case("M14")
        names = [spec[0] for spec in m14["checks"]]
        self.assertNotIn("color_ratio_min", names)
        self.assertIn("红色车身", m14["notes"])
        self.assertIn("未要求白色涂装", m14["notes"])

    def test_white_ratio_check_itself_still_works(self):
        """color_ratio_min 检查器仍有效（无白模型报错、有白模型通过），只是不再强制。"""
        no_white = self._body_model({c: "R" for c in {(x, 0, z)
                                                      for x in range(4) for z in range(2)}})
        self.assertTrue(check("color_ratio_min", no_white, "WM", 0.05))
        white = self._body_model({(x, 0, z): ("W" if x == 0 else "R")
                                  for x in range(4) for z in range(2)})
        self.assertEqual(check("color_ratio_min", white, "WM", 0.05), [])

    def test_red_body_assertion_kept(self):
        """无红色车身仍失败（原作者要求保留）。"""
        blue = self._body_model({(x, 0, z): "B" for x in range(4) for z in range(2)})
        self.assertTrue(check("part_color_ratio_min", blue,
                              ("车身", "车体", "body"), "R", 0.35))
        red = self._body_model({(x, 0, z): "R" for x in range(4) for z in range(2)})
        self.assertEqual(check("part_color_ratio_min", red,
                               ("车身", "车体", "body"), "R", 0.35), [])


# ---------------------------------------------------------------- 6. M02 鼻子关键词与 body 别名
class NosePatternAndBodyAliasTest(unittest.TestCase):
    """M02：单字「鼻」会把「头部与口鼻」误当鼻子部位；body/torso 需按别名匹配。"""

    def _dog_model(self, head_name="头部与口鼻", with_nose=True):
        head = {(x, y, z) for x in range(3) for y in range(3) for z in range(2)}
        cells = set(head)
        colors = {c: "L" for c in head}
        parts = [make_part("head", head_name, head)]
        if with_nose:
            nose = {(0, 3, 0), (1, 3, 0)}
            parts.append(make_part("nose", "黑鼻子", nose, "surface"))
            cells |= nose
            colors.update({c: "K" for c in nose})
        return model_from_cells(cells, 4, 2, parts=parts, colors=colors)

    def test_narrow_nose_pattern_skips_mouth_part(self):
        """收窄为「鼻子/nose」后只命中鼻子部位：黑色占比 100% 通过。"""
        model = self._dog_model()
        self.assertEqual(check("part_color_ratio_min", model, ("鼻子", "nose"), "K", 0.5), [])

    def test_old_single_char_pattern_misjudges(self):
        """旧关键字「鼻」会命中「头部与口鼻」，分母被头部稀释 → 误判失败。"""
        model = self._dog_model()
        self.assertTrue(check("part_color_ratio_min", model,
                              ("鼻子", "鼻", "nose"), "K", 0.5))

    def test_missing_nose_part_still_fails(self):
        """只有「头部与口鼻」、没有独立鼻子部位 → 仍失败（不得把口鼻当鼻子）。"""
        model = self._dog_model(with_nose=False)
        self.assertTrue(check("part_color_ratio_min", model, ("鼻子", "nose"), "K", 0.5))

    def test_body_alias_matches_torso(self):
        """身体部位命名为躯干/torso 时邻接检查应命中；旧关键字漏配失败。"""
        body = {(x, 0, 0) for x in range(3)}
        tail = {(3, 0, 0)}
        cells = body | tail
        model = model_from_cells(cells, 4, 1,
                                 parts=[make_part("torso", "躯干", body),
                                        make_part("tail", "短尾巴", tail)])
        self.assertEqual(check("parts_adjacent_min", model,
                               ("尾巴", "尾", "tail"),
                               ("身体", "body", "躯干", "torso"), 1), [])
        self.assertTrue(check("parts_adjacent_min", model,
                              ("尾巴", "尾", "tail"), ("身体", "body"), 1))

    def test_body_alias_does_not_pass_separated_tail(self):
        """补别名不放宽空间关系：尾与躯干不相邻仍失败。"""
        body = {(x, 0, 0) for x in range(3)}
        tail = {(6, 0, 0)}
        cells = body | tail
        model = model_from_cells(cells, 8, 1,
                                 parts=[make_part("torso", "躯干", body),
                                        make_part("tail", "短尾巴", tail)])
        self.assertTrue(check("parts_adjacent_min", model,
                              ("尾巴", "尾", "tail"),
                              ("身体", "body", "躯干", "torso"), 1))

    def test_m02_case_patterns_updated(self):
        """M02/M08 案例的鼻子关键词与身体别名已同步（防单源回退）。"""
        m02 = find_m_case("M02")
        self.assertEqual(dict(m02["require_parts"])["鼻子"], ("鼻子", "nose"))
        m02_checks = [spec for spec in m02["checks"] if spec[0] == "part_color_ratio_min"]
        self.assertTrue(any(spec[1] == ("鼻子", "nose") for spec in m02_checks))
        for case in (find_m_case("M02"), find_m_case("M08")):
            body_specs = [spec for spec in case["checks"]
                          if spec[0] in ("parts_adjacent_min", "exposed_color_min")
                          and "身体" in str(spec)]
            self.assertTrue(body_specs, case["id"])
            for spec in body_specs:
                self.assertIn("躯干", str(spec), case["id"])
                self.assertIn("torso", str(spec), case["id"])


# ---------------------------------------------------------------- 7. part_below_ref：L 形长鼻
class PartBelowRefBottomMeasurementFixTest(unittest.TestCase):
    """M15：长鼻子从头部前上方伸出再向下垂，质心与头同高但鼻尖真实下垂数层。"""

    def _elephant_model(self, trunk_cells, trunk_name="下垂的长鼻子"):
        head = {(x, y, 20) for x in range(8) for y in range(5, 10)}
        cells = head | set(trunk_cells)
        parts = [make_part("head", "头部", head),
                 make_part("trunk", trunk_name, trunk_cells)]
        return model_from_cells(cells, 20, 21, parts=parts)

    def test_drooping_trunk_passes(self):
        """质心与头同高、但最低层比头底低 4 层的 L 形长鼻 → 通过。"""
        trunk = ({(0, y, 0) for y in range(1, 5)}
                 | {(x, y, 0) for x in range(8) for y in range(5, 11)})
        model = self._elephant_model(trunk)
        self.assertEqual(check("part_below_ref", model,
                               ("长鼻", "鼻", "trunk", "nose"),
                               ("头", "头部", "head"), 1), [])

    def test_upturned_ear_still_fails(self):
        """整体上翘、只比头底低 1 层的耳朵 → 仍失败（不能靠底部差 1 层放宽）。"""
        head = {(x, y, 0) for x in range(8) for y in range(6, 8)}
        ear = {(0, 5, 0), (1, 6, 0), (2, 6, 0), (3, 6, 0),
               (0, 7, 0), (1, 7, 0), (2, 7, 0), (0, 8, 0), (1, 8, 0), (2, 8, 0)}
        cells = head | ear
        model = model_from_cells(cells, 10, 1,
                                 parts=[make_part("head", "头部", head),
                                        make_part("ear", "垂耳", ear)])
        self.assertTrue(check("part_below_ref", model, ("耳", "耳朵", "ear"),
                              ("头", "头部", "head"), 0.5))

    def test_same_height_ear_fails(self):
        """耳朵与头同层（底部差 0）→ 仍失败。"""
        head = {(x, y, 0) for x in range(6) for y in range(5, 9)}
        ear = {(x, y, 0) for x in range(2) for y in range(5, 9)}
        cells = head | ear
        model = model_from_cells(cells, 8, 1,
                                 parts=[make_part("head", "头部", head),
                                        make_part("ear", "垂耳", ear)])
        self.assertTrue(check("part_below_ref", model, ("耳", "耳朵", "ear"),
                              ("头", "头部", "head"), 0.5))


# ---------------------------------------------------------------- 8. 修正未放宽真实失败
class RealFailuresStillRejectedTest(unittest.TestCase):
    """汇总证明：以上测量修正只改「测量口径」，真实造型失败仍全部被拒。"""

    def test_solid_block_without_legs_fails(self):
        block = {(x, y, z) for x in range(4) for y in range(3) for z in range(4)}
        model = model_from_cells(block, 4, 4,
                                 parts=[make_part("legs", "四条腿", block)])
        self.assertTrue(check("g_legs_separate_min", model, ("腿", "leg"), 4))

    def test_flat_crenel_fails(self):
        flat = {(x, y, z) for x in range(5) for y in range(2) for z in range(5)}
        model = model_from_cells(flat, 5, 5,
                                 parts=[make_part("tower", "塔身", flat)])
        self.assertTrue(check("crenellated_top_min", model, ("塔身", "tower"), 2))

    def test_thick_sail_fails(self):
        thick = {(x, y, z) for x in range(4) for y in range(4) for z in range(4)}
        model = model_from_cells(thick, 4, 4,
                                 parts=[make_part("sail", "船帆", thick)])
        self.assertTrue(check("thin_plate_min", model, ("船帆", "sail"), 3, 2))


if __name__ == "__main__":
    unittest.main()
