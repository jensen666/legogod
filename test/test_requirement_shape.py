# -*- coding: utf-8 -*-
"""需求几何义务模块测试（纯离线，不调用真实模型）。

覆盖：编译通用性（含非 M 描述）、各类义务的应通过/应失败成对模型、
颜色外露、中空/垛口/开口/桥洞/薄面/收尖/外张/分层/周向分布、保留检查与反馈。
模型用真实 model 结构（layers/rows/colorRows + parts boxes/cells）构造。
"""
import os
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from legogod import requirement_shape as rs  # noqa: E402
from legogod.parts_library import COLOR_CHARS  # noqa: E402


def box(x0, x1, y0, y1, z0, z1):
    """闭区间盒体素集合。"""
    return {(x, y, z) for x in range(x0, x1 + 1) for y in range(y0, y1 + 1)
            for z in range(z0, z1 + 1)}


def make_model(groups, grid=(12, 12), layers=10, default_color="浅灰", colors=None):
    """按 {part_id: {"name":..., "cells":set, "role":...}} 构造 model（含 boxes/rows/colorRows）。"""
    cells_all = set()
    for info in groups.values():
        cells_all |= set(info["cells"])
    w, d = grid
    n_layers = max(layers, (max(c[1] for c in cells_all) + 1) if cells_all else 1)
    rows = [[["."] * w for _ in range(d)] for _ in range(n_layers)]
    crows = [[["."] * w for _ in range(d)] for _ in range(n_layers)]
    char = COLOR_CHARS.get(default_color, "L")
    for (x, y, z) in cells_all:
        rows[y][z][x] = "#"
        crows[y][z][x] = char
    for (x, y, z), col in (colors or {}).items():
        crows[y][z][x] = COLOR_CHARS.get(col, col)
    parts = []
    for pid, info in groups.items():
        cs = sorted(set(info["cells"]))
        if not cs:
            continue
        parts.append({
            "id": pid, "name": info.get("name", pid), "role": info.get("role", "solid"),
            "voxels": len(cs),
            "boxes": [{"x1": x, "x2": x, "y1": y, "y2": y, "z1": z, "z2": z} for (x, y, z) in cs],
            "cells": [list(c) for c in cs],
        })
    layer_list = [{
        "y": y, "rows": ["".join(r) for r in rows[y]],
        "colorRows": ["".join(r) for r in crows[y]],
        "color": default_color, "count": sum(1 for r in rows[y] for ch in r if ch != "."),
    } for y in range(n_layers)]
    return {"name": "t", "slug": "t", "grid": {"w": w, "d": d}, "layers": layer_list,
            "totalVoxels": len(cells_all), "parts": parts}


def check(desc, model, only_kind=None):
    obs = rs.compile_obligations(desc)
    if only_kind:
        obs = [o for o in obs if o["kind"] == only_kind]
    return rs.check_obligations(model, None, model.get("parts"), obs), obs


def wall_ring(x0, x1, y0, y1, z0, z1, thick=1):
    """空心矩形墙圈（四壁厚 thick，内部留空，上下无封顶）。"""
    outer = box(x0, x1, y0, y1, z0, z1)
    inner = box(x0 + thick, x1 - thick, y0, y1, z0 + thick, z1 - thick)
    return outer - inner


class CompileTest(unittest.TestCase):
    def test_empty_desc_returns_empty(self):
        self.assertEqual(rs.compile_obligations(""), [])
        self.assertEqual(rs.compile_obligations("   "), [])

    def test_general_nan_m_descriptions(self):
        """非 M 描述也能编译：教堂坡屋顶+三扇窗；三孔桥+两侧护栏。"""
        obs = rs.compile_obligations("一座带坡屋顶和三扇窗的小教堂，目标约 120 块积木")
        kinds = {o["kind"] for o in obs}
        self.assertIn("sloped_roof", kinds)
        self.assertIn("window_evidence", kinds)
        self.assertEqual([o["params"]["count"] for o in obs if o["kind"] == "window_evidence"], [3])
        obs2 = rs.compile_obligations("一座三孔石拱桥，桥面两侧有护栏")
        kinds2 = {o["kind"] for o in obs2}
        self.assertIn("passages", kinds2)
        self.assertIn("paired_sides", kinds2)
        self.assertEqual([o["params"]["count"] for o in obs2 if o["kind"] == "passages"], [3])

    def test_m_castle_obligations(self):
        obs = rs.compile_obligations("一座中世纪城堡：四座角楼、城墙带垛口、正面大门、围合内院，目标约 300 块积木")
        kinds = [o["kind"] for o in obs]
        self.assertIn("separate_count", kinds)
        self.assertIn("crenellated_top", kinds)
        self.assertIn("opening_through", kinds)
        self.assertIn("interior_void", kinds)
        cre = next(o for o in obs if o["kind"] == "crenellated_top")
        self.assertIn("城墙", cre["part_hints"])
        count = next(o for o in obs if o["kind"] == "separate_count")
        self.assertEqual(count["params"]["count"], 4)
        self.assertIn("角楼", count["part_hints"])

    def test_guidance_and_plan_gaps(self):
        obs = rs.compile_obligations("一座三孔石拱桥：三个贯通拱洞、四组桥墩")
        plan = {"parts": [{"id": "bridge", "name": "桥墩", "required": True, "source": "桥墩"}]}
        gaps = rs.plan_gaps(plan, obs)
        self.assertTrue(any("引桥" in g or "桥" in g for g in gaps) or not gaps)
        text = rs.draw_guidance("desc", obs, {"parts": plan["parts"]}, plan["parts"])
        self.assertIn("需求几何义务", text)
        self.assertIn("桥墩", text)
        self.assertIn("修正方向", rs.feedback_text({"results": [
            {"label": "x", "ok": False, "errors": ["差 1"], "instruction": "补上", "hard": True}],
            "hard_failed_ids": ["ob1"]}))


class PairSampleTest(unittest.TestCase):
    """每类义务：应通过样例与应失败样例（成对）。"""

    def test_opening_through(self):
        desc = "一座小塔楼，正面门洞贯通"
        # 正例：6x6x3 墙体，正面底部开 2 层高门洞，顶部围合恢复
        ring = wall_ring(0, 5, 0, 2, 0, 5)
        ring -= box(2, 3, 0, 1, 0, 0)          # 正面门洞（高 2 层）
        roof_ring = wall_ring(0, 5, 2, 2, 0, 5)  # y=2 恢复围合、内院留空
        good = make_model({"tower": {"name": "塔身", "cells": ring | roof_ring}})
        res, _ = check(desc, good, "opening_through")
        self.assertTrue(res["ok"], res["results"])
        # 反例 1：实心方盒，门只在表面（无贯通）
        bad_solid = make_model({"tower": {"name": "塔身", "cells": box(0, 5, 0, 2, 0, 5)}})
        res, _ = check(desc, bad_solid, "opening_through")
        self.assertFalse(res["ok"])
        # 反例 2：单层浅洞（高度不足 2）
        shallow = wall_ring(0, 5, 0, 2, 0, 5)
        shallow -= box(2, 3, 0, 0, 0, 0)
        bad_shallow = make_model({"tower": {"name": "塔身", "cells": shallow | roof_ring}})
        res, _ = check(desc, bad_shallow, "opening_through")
        self.assertFalse(res["ok"])

    def test_interior_void(self):
        desc = "一座围合内院的城堡"
        good = make_model({"wall": {"name": "城墙", "cells": wall_ring(0, 7, 0, 2, 0, 7)}})
        res, _ = check(desc, good, "interior_void")
        self.assertTrue(res["ok"], res["results"])
        bad = make_model({"wall": {"name": "城墙", "cells": box(0, 7, 0, 2, 0, 7)}})
        res, _ = check(desc, bad, "interior_void")
        self.assertFalse(res["ok"], "内院填实应失败")

    def test_crenellated_top(self):
        desc = "一座城墙带垛口的小堡"
        base = wall_ring(0, 7, 0, 2, 0, 7)
        # 正例：墙顶 4 个独立垛齿（part battlements）高出墙顶 1 格、彼此留空
        crenels = set()
        for x in (0, 2, 4, 6):
            crenels |= {(x, 3, 0), (x, 3, 1), (x, 3, 6), (x, 3, 7)}
            crenels |= {(0, 3, 2 + i) for i in (0,)} | {(7, 3, 2 + i) for i in (0,)}
        crenels |= {(x, 3, 7) for x in (0, 2, 4, 6)} | {(x, 3, 0) for x in (0, 2, 4, 6)}
        good = make_model({
            "wall": {"name": "城墙", "cells": base},
            "battlements": {"name": "垛口", "cells": crenels},
        })
        res, obs = check(desc, good, "crenellated_top")
        self.assertTrue(obs, "应编译出垛口义务")
        self.assertTrue(res["ok"], res["results"])
        # 反例 1：平顶
        flat = make_model({"wall": {"name": "城墙", "cells": base}})
        res, _ = check(desc, flat, "crenellated_top")
        self.assertFalse(res["ok"])
        # 反例 2：整圈不加高的女儿墙（顶面仍平，无凹凸）
        parapet = base | wall_ring(0, 7, 3, 3, 0, 7)
        ring = make_model({"wall": {"name": "城墙", "cells": parapet}})
        res, _ = check(desc, ring, "crenellated_top")
        self.assertFalse(res["ok"])

    def test_passages_bridge(self):
        desc = "一座三孔石拱桥：三个贯通拱洞、四组桥墩"
        # 正例：4 组桥墩（沿 x 各 2 宽、z 向通长 0..5），桥面 y=4 覆盖；3 个桥洞沿 x 之间贯通
        piers = set()
        for x0 in (0, 4, 8, 12):
            piers |= box(x0, x0 + 1, 0, 3, 0, 5)
        deck = box(0, 13, 4, 4, 0, 5)
        good = make_model({"pier": {"name": "桥墩", "cells": piers},
                           "deck": {"name": "桥面", "cells": deck}},
                          grid=(16, 8), layers=6)
        res, _ = check(desc, good, "passages")
        self.assertTrue(res["ok"], res["results"])
        pillars = set()
        for x0 in (0, 4, 8, 12):
            pillars |= box(x0, x0 + 1, 0, 1, 0, 5)
        bad = make_model({"pier": {"name": "桥墩", "cells": pillars},
                          "deck": {"name": "桥面", "cells": deck}},
                         grid=(16, 8), layers=6)
        res, _ = check(desc, bad, "passages")
        self.assertFalse(res["ok"], "拱洞高度不足/填实应失败")

    def test_separate_count_legs_and_shared_base(self):
        desc = "四条腿站立的小狗，桥墩有四组"
        legs = set()
        for (x, z) in ((1, 1), (1, 8), (8, 1), (8, 8)):
            legs |= box(x, x, 0, 2, z, z)
        good = make_model({"leg": {"name": "腿", "cells": legs}}, layers=4)
        res, _ = check(desc, good, "separate_count")
        self.assertTrue(res["ok"], res["results"])
        # 四腿贴成整块 → 失败
        merged = make_model({"leg": {"name": "腿", "cells": box(1, 8, 0, 2, 1, 8)}}, layers=4)
        res, _ = check(desc, merged, "separate_count")
        self.assertFalse(res["ok"])
        # 共用落地底板 + 4 组桥墩 → 应通过（按落地层墩脚）
        piers = box(0, 11, 0, 0, 0, 5)
        for x0 in (0, 3, 6, 9):
            piers |= box(x0, x0 + 1, 1, 4, 0, 5)
        good_bridge = make_model({"pier": {"name": "桥墩", "cells": piers}},
                                 grid=(14, 8), layers=6)
        res, _ = check("四组桥墩的三孔桥", good_bridge, "separate_count")
        self.assertTrue(res["ok"], res["results"])
        # 实心墙 → 失败
        wall = make_model({"pier": {"name": "桥墩", "cells": box(0, 11, 0, 4, 0, 5)}},
                          grid=(14, 8), layers=6)
        res, _ = check("四组桥墩的三孔桥", wall, "separate_count")
        self.assertFalse(res["ok"])

    def test_below_and_raised(self):
        desc = "一头大象：长鼻子向下垂、两只大耳朵；塔顶有天线高于平台"
        head = box(3, 6, 4, 6, 3, 6)
        trunk = box(4, 5, 2, 4, 2, 3)       # 底端 y=2，低于头底 y=4，质心也更低
        ear = box(1, 2, 3, 5, 4, 5)
        good = make_model({"head": {"name": "头部", "cells": head},
                           "trunk": {"name": "长鼻", "cells": trunk},
                           "ear": {"name": "耳朵", "cells": ear}}, layers=8)
        res, _ = check(desc, good, "below_ref")
        self.assertTrue(res["ok"], res["results"])
        bad = make_model({"head": {"name": "头部", "cells": head},
                          "trunk": {"name": "长鼻", "cells": box(4, 5, 4, 6, 2, 3)}},
                         layers=8)
        res, _ = check(desc, bad, "below_ref")
        self.assertFalse(res["ok"])
        # 天线高于平台
        platform = box(0, 4, 5, 5, 0, 4)
        antenna = box(2, 2, 6, 7, 2, 2)
        good2 = make_model({"platform": {"name": "平台", "cells": platform},
                            "antenna": {"name": "天线", "cells": antenna}}, layers=9)
        res, _ = check(desc, good2, "raised_above")
        self.assertTrue(res["ok"], res["results"])
        same = make_model({"platform": {"name": "平台", "cells": platform},
                           "antenna": {"name": "天线", "cells": box(2, 2, 5, 5, 2, 2)}},
                          layers=9)
        res, _ = check(desc, same, "raised_above")
        self.assertFalse(res["ok"], "天线与平台同层应失败")

    def test_extends_beyond_and_span(self):
        desc = "一辆消防车：顶部伸缩云梯，云梯伸出车身"
        body = box(0, 6, 0, 2, 0, 4)
        ladder_in = box(2, 4, 3, 3, 2, 2)
        good = make_model({"body": {"name": "车身", "cells": body},
                           "ladder": {"name": "云梯", "cells": box(2, 9, 3, 3, 2, 2)}},
                          grid=(12, 8), layers=5)
        res, _ = check(desc, good, "extends_beyond")
        self.assertTrue(res["ok"], res["results"])
        bad = make_model({"body": {"name": "车身", "cells": body},
                          "ladder": {"name": "云梯", "cells": ladder_in}},
                         grid=(12, 8), layers=5)
        res, _ = check(desc, bad, "extends_beyond")
        self.assertFalse(res["ok"])

    def test_splay_and_levels(self):
        desc = "四条向外张开的塔腿，三层观景平台"
        legs = set()
        for (x, z) in ((2, 2), (7, 2), (2, 7), (7, 7)):
            legs |= box(x, x, 0, 2, z, z)
        splayed = set()
        for (x, z) in ((1, 1), (8, 1), (1, 8), (8, 8)):
            splayed |= {(x, 0, z)}
        for (x, z) in ((2, 1), (7, 1), (2, 8), (7, 8)):
            splayed |= {(x, 1, z), (x, 2, z)}
        good = make_model({"leg": {"name": "塔腿", "cells": splayed}}, grid=(12, 12), layers=4)
        res, _ = check(desc, good, "splay")
        self.assertTrue(res["ok"], res["results"])
        straight = make_model({"leg": {"name": "塔腿", "cells": legs}}, grid=(12, 12), layers=4)
        res, _ = check(desc, straight, "splay")
        self.assertFalse(res["ok"], "直立等宽腿应失败")
        plats = set()
        for y in (2, 5, 8):
            plats |= box(1, 5, y, y, 1, 5)
        good_lv = make_model({"platform": {"name": "平台", "cells": plats}}, grid=(8, 8), layers=10)
        res, _ = check(desc, good_lv, "levels")
        self.assertTrue(res["ok"], res["results"])
        two = make_model({"platform": {"name": "平台",
                                       "cells": box(1, 5, 2, 3, 1, 5) | box(1, 5, 6, 7, 1, 5)}},
                         grid=(8, 8), layers=10)
        res, _ = check(desc, two, "levels")
        self.assertFalse(res["ok"])

    def test_thin_plate_and_taper(self):
        desc = "三桅大帆船：尖艏尖艉、三根桅杆挂白帆"
        hull = box(4, 7, 0, 3, 3, 16)
        bow = box(5, 6, 0, 2, 0, 2)     # 尖艏：端面 6 格 < 中部 16 格
        stern = box(5, 6, 0, 2, 17, 20)  # 尖艉
        sail1 = box(2, 9, 4, 10, 3, 3)
        sail2 = box(2, 9, 4, 10, 8, 8)
        good = make_model({
            "hull": {"name": "船身", "cells": hull},
            "bow": {"name": "尖艏", "cells": bow},
            "stern": {"name": "尖艉", "cells": stern},
            "sail": {"name": "船帆", "cells": sail1 | sail2},
        }, grid=(12, 24), layers=12)
        res, _ = check(desc, good, "taper")
        self.assertTrue(res["ok"], res["results"])
        res, _ = check(desc, good, "thin_plate")
        self.assertTrue(res["ok"], res["results"])
        thick = make_model({
            "hull": {"name": "船身", "cells": hull | bow | stern},
            "sail": {"name": "船帆", "cells": box(2, 9, 4, 10, 3, 10)},
        }, grid=(12, 24), layers=12)
        res, _ = check(desc, thick, "thin_plate")
        self.assertFalse(res["ok"], "厚实心帆应失败")
        straight = make_model({"hull": {"name": "船身", "cells": box(4, 7, 0, 3, 0, 15)}},
                              grid=(12, 24), layers=12)
        res, _ = check("尖艏尖艉的大帆船", straight, "taper")
        self.assertFalse(res["ok"], "方头船身应失败")

    def test_perimeter_objects(self):
        import math
        desc = "圆形轮缘、八个吊舱的摩天轮"
        rim = set()
        cx, cy, r = 10, 10, 6
        for x in range(0, 21):
            for y in range(0, 21):
                d = math.hypot(x - cx, y - cy)
                if abs(d - r) < 0.8:
                    rim.add((x, y, 5))
        good_gondolas, bad_gondolas = set(), set()
        for i in range(8):
            ang = i * math.pi / 4
            gx, gy = round(cx + (r + 1.5) * math.cos(ang)), round(cy + (r + 1.5) * math.sin(ang))
            good_gondolas |= box(gx, gx, gy, gy, 4, 6)
        for i in range(6):
            ang = i * math.pi / 3
            gx, gy = round(cx + (r + 1.5) * math.cos(ang)), round(cy + (r + 1.5) * math.sin(ang))
            bad_gondolas |= box(gx, gx, gy, gy, 4, 6)
        good = make_model({"rim": {"name": "轮缘", "cells": rim},
                           "gondola": {"name": "吊舱", "cells": good_gondolas}},
                          grid=(24, 24), layers=14)
        res, _ = check(desc, good)
        self.assertTrue(res["ok"], res["results"])
        bad = make_model({"rim": {"name": "轮缘", "cells": rim},
                          "gondola": {"name": "吊舱", "cells": bad_gondolas}},
                         grid=(24, 24), layers=14)
        res, _ = check(desc, bad)
        self.assertFalse(res["ok"], "只有 6 个吊舱/角向覆盖不足应失败")

    def test_color_region_and_retention(self):
        desc = "一辆红色车身的小汽车，红色车身、四个车轮"
        body = box(0, 5, 0, 2, 0, 3)
        red = {(x, y, z): "红色" for (x, y, z) in body
               if any(_x == x for _x in range(0, 6)) and y == 2}
        good = make_model({"body": {"name": "车身", "cells": body}}, colors=red)
        res, _ = check(desc, good, "color_region")
        # 红色只占顶层外露的一部分，可能不足 35%；构造整身红色以确定性通过
        all_red = {(x, y, z): "红色" for (x, y, z) in body}
        good2 = make_model({"body": {"name": "车身", "cells": body}}, colors=all_red)
        res2, obs2 = check(desc, good2, "color_region")
        self.assertTrue(res2["ok"], res2["results"])
        gray = make_model({"body": {"name": "车身", "cells": body}})
        res3, _ = check(desc, gray, "color_region")
        self.assertFalse(res3["ok"], "无红色车身应失败")
        # 保留检查：之前通过、之后失败 → 违规
        before = {"results": [{"id": "ob1", "ok": True}]}
        after = {"results": [{"id": "ob1", "ok": False, "errors": ["x"]}]}
        self.assertEqual(len(rs.retention_violations(before, after)), 1)
        after["results"][0]["ok"] = True
        self.assertEqual(rs.retention_violations(before, after), [])


class TestRound4GeometryMetrics(unittest.TestCase):
    """第四轮几何度量修正：中心词匹配、收尖与比例分离、可吊挂锚点。"""

    def test_head_noun_matching_excludes_modifier_parts(self):
        """「前桅白帆」「塔腿外张桁架带」是修饰语命中，不得算进独立桅杆/塔腿。"""
        from legogod.requirement_predicates import match_parts
        masts = [
            {"id": "fore_mast", "name": "前桅杆", "role": "solid"},
            {"id": "main_mast", "name": "主桅杆", "role": "solid"},
            {"id": "mizzen_mast", "name": "后桅杆", "role": "solid"},
            {"id": "fore_sail", "name": "前桅白帆", "role": "solid"},
            {"id": "main_sail", "name": "主桅白帆", "role": "solid"},
            {"id": "mizzen_sail", "name": "后桅白帆", "role": "solid"},
        ]
        hits = match_parts(masts, ["桅杆", "桅", "mast"])
        self.assertEqual(sorted(p["id"] for p in hits),
                         ["fore_mast", "main_mast", "mizzen_mast"])
        legs = [
            {"id": "leg_nw", "name": "西北外张塔腿"},
            {"id": "leg_ne", "name": "东北外张塔腿"},
            {"id": "leg_sw", "name": "西南外张塔腿"},
            {"id": "leg_se", "name": "东南外张塔腿"},
            {"id": "splay_truss", "name": "塔腿外张桁架带"},
        ]
        hits = match_parts(legs, ["塔腿", "腿", "leg"])
        self.assertEqual(sorted(p["id"] for p in hits),
                         ["leg_ne", "leg_nw", "leg_se", "leg_sw"])

    def test_taper_measures_end_shrink_not_global_elongation(self):
        """M12 船体 15×9（长宽比 1.67<1.8）两端 4/36 收尖：收尖应通过；等宽方头应失败。"""
        hull = set()
        for x, width in enumerate([1, 2, 3, 4, 4, 4, 4, 4, 4, 4, 4, 4, 4, 3, 2, 1]):
            if x >= 15:
                break
            half = width // 2
            for y in range(4):
                for z in range(5 - half, 5 + half + 1):
                    hull.add((x, y, z))
        ok, msg = rs.taper_status(hull, min_length=8, min_elongation=1.8,
                                  max_end_ratio=0.75)
        self.assertTrue(ok, msg)
        straight = {(x, y, z) for x in range(16) for y in range(4)
                    for z in range(3, 8)}
        ok2, msg2 = rs.taper_status(straight, min_length=8, min_elongation=1.8,
                                    max_end_ratio=0.75)
        self.assertFalse(ok2, "等宽方头不应通过收尖检查")
        self.assertIn("两端未收分", msg2)

    def test_hang_anchor_is_not_reported_as_unsupported(self):
        """正下方为空但正上方有实体的格可按跨层吊挂锚点铺砖（与求解器 hang_ok 同口径）。"""
        from legogod.support_reasons import find_unsupported_coded, REASON_BRICK
        typed0 = {(0, 0): "#"}
        # x=2 与受支撑的 x=0 之间隔一个空格：没有任何实心砖能同时覆盖 x=0 与 x=2
        typed1 = {(0, 0): "#", (2, 0): "#"}
        typed2 = {(2, 0): "#"}
        bad = find_unsupported_coded(typed1, {c: "#" for c in typed0}, None,
                                     above=set(typed2))
        codes = {getattr(x, "code", None) for x in bad}
        self.assertNotIn(REASON_BRICK, codes, bad)
        self.assertEqual(bad, [])
        bad2 = find_unsupported_coded(typed1, {c: "#" for c in typed0}, None,
                                      above=set())
        self.assertTrue(bad2)
        self.assertEqual([(x[0], x[1]) for x in bad2], [(2, 0)])
        self.assertIn(getattr(bad2[0], "code", None), (REASON_BRICK, "ground_reachability"))

    def test_radial_spokes_must_reach_rim(self):
        """M18 快速稿辐条只在轮毂附近（半径 1.6–2.1 对轮缘 4.7）必须报几何义务失败。"""
        import math
        from legogod.requirement_compile import compile_obligations
        from legogod.requirement_shape import check_obligations
        desc = "一座游乐摩天轮：圆形轮缘、中心轮轴和辐条、八个吊舱、两侧 A 形支架、底座，目标约 280 块积木"
        ob = [o for o in compile_obligations(desc) if o["kind"] == "radial_spokes"]
        self.assertEqual(len(ob), 1, "含「辐条」的需求应编译出径向辐射义务")
        cx, cy, r = 8, 8, 5
        rim, long_spokes, short_spokes = set(), set(), set()
        for x in range(0, 17):
            for y in range(0, 17):
                if abs(math.hypot(x - cx, y - cy) - r) <= 0.55:
                    rim.add((x, y, 2))
        for dx, dy in ((1, 0), (-1, 0), (0, 1), (0, -1)):
            for s in range(1, 6):
                c = (cx + dx * s, cy + dy * s, 2)
                if c not in rim:
                    long_spokes.add(c)
            for s in range(1, 3):
                c = (cx + dx * s, cy + dy * s, 2)
                if c not in rim:
                    short_spokes.add(c)

        def parts_with(spokes):
            return [{"id": "rim", "name": "圆形轮缘", "role": "solid", "cells": rim},
                    {"id": "spokes", "name": "辐条", "role": "solid", "cells": spokes},
                    {"id": "hub", "name": "中心轮轴", "role": "solid", "cells": {(cx, cy, 2)}}]

        good = check_obligations({}, {}, parts_with(long_spokes), ob)
        self.assertTrue(good["ok"], good["results"])
        bad = check_obligations({}, {}, parts_with(short_spokes), ob)
        self.assertFalse(bad["ok"], "辐条缩在轮毂附近应失败")
        msg = " ".join(bad["results"][0]["errors"])
        self.assertIn("辐条辐射方向", msg)
        self.assertIn("未真实伸到轮缘", msg)


if __name__ == "__main__":
    unittest.main()
