"""件级成品渲染：按最终 solution 的实际零件位置、方向与颜色渲染正/侧/顶/等轴图。

用途（依据 2026-12-17 规模精细化需求 §4.3）：
需求要求「用最终 solution 中的实际零件位置、方向和颜色生成同规格正、侧、顶、等轴图」，
并明确「仅有体素预览不能替代成品图」。本模块与 legogod/render.py 的体素渲染的区别：

- 几何来自 **solution 的零件摆放**（砖的实际尺寸与旋转），不是模型的体素行；
- 颜色来自 **零件本身的颜色**（PART_MAP），不是模型 colorRows——铺砖时可能因库存
  兜底换色（solution.colorFallbacks），体素预览看不到这个差异；
- 矩形砖按整块绘制并保留砖缝，观感上是一份「拼好的成品」，而不是一堆方块。

斜面砖（正/反斜坡）沿用模型体素的坡向几何（render.py 的面片算法），颜色取零件色。
纯程序化正交投影 + 简单明暗，不依赖 GPU / WebGL。
"""
import math
import os

from PIL import Image, ImageDraw

from .parts_library import PART_MAP
from .render import (_BG, INV_SLOPE_CHARS, SLOPE_CHARS, _inv_slope_faces, _shade,
                     _slope_faces, vox_types)

# 砖缝颜色系数：在砖面明暗的基础上再压暗一点，作为边界线。
_SEAM_FACTOR = 0.62
# 砖缝线宽（像素）：按 scale 缩放，最小 1。
_SEAM_MIN_PX = 1


def _brick_footprint(step, part):
    """砖在 x/z 方向的实际占位 (x0, x1, z0, z1)。

    solution.steps 里的 w/d 已是旋转后的占位（tiler._finalize 里按 rot 换算过），
    这里以它为准，避免再次旋转导致占位错位。
    """
    x = int(step.get("x") or 0)
    z = int(step.get("z") or 0)
    w = int(step.get("w") or part.get("w") or 1)
    d = int(step.get("d") or part.get("d") or 1)
    return x, x + max(1, w), z, z + max(1, d)


def _is_slope(part):
    return bool(part.get("slope")) or "slope" in str(part.get("id", "")).lower()


def piece_records(solution, model=None):
    """把 solution.steps 解析成砖级记录列表（含占位与颜色）。

    返回 [{index, part, x0, x1, z0, z1, layer, color, slope}]；非法记录跳过。
    """
    out = []
    for idx, step in enumerate((solution or {}).get("steps") or []):
        if not isinstance(step, dict):
            continue
        part = PART_MAP.get(step.get("piece"))
        if part is None:
            continue
        layer = step.get("layer")
        if layer is None:
            continue
        x0, x1, z0, z1 = _brick_footprint(step, part)
        out.append({
            "index": idx,
            "part": part,
            "layer": int(layer),
            "x0": x0, "x1": x1, "z0": z0, "z1": z1,
            "color": part.get("color"),
            "colorName": part.get("colorName"),
            "slope": _is_slope(part),
        })
    return out


def piece_voxels(solution, model=None):
    """件级体素图 {(x, y, z): "#RRGGBB"}：由零件实际占位铺出来。"""
    vox = {}
    for b in piece_records(solution, model):
        color = b["color"]
        if not color:
            continue
        for x in range(b["x0"], b["x1"]):
            for z in range(b["z0"], b["z1"]):
                vox[(x, b["layer"], z)] = color
    return vox


def _slope_voxels(model, bricks):
    """斜面砖的体素集合（用模型的坡向字符识别，颜色取零件色）。"""
    types = vox_types(model or {})
    out = {}
    for b in bricks:
        if not b["slope"]:
            continue
        for x in range(b["x0"], b["x1"]):
            for z in range(b["z0"], b["z1"]):
                ch = types.get((x, b["layer"], z))
                if ch and ch != ".":
                    out[(x, b["layer"], z)] = (ch, b["color"])
    return out


def _orthographic_pieces(bricks, slope_vox, grid_w, grid_d, height, scale, light, axis,
                         reverse):
    """件级正交投影：矩形砖整块绘制（带砖缝），斜面砖按体素绘制。"""
    if axis == "y":
        w_px, h_px = grid_w, grid_d
    elif axis == "x":
        w_px, h_px = grid_d, height
    else:
        w_px, h_px = grid_w, height
    img = Image.new("RGB", (w_px * scale + 2, h_px * scale + 2), _BG)
    draw = ImageDraw.Draw(img)
    seam_px = max(_SEAM_MIN_PX, scale // 9)

    def hp(g):
        return g * scale + 1

    def vp(g):
        if axis == "y":
            return g * scale + 1
        return (height - g) * scale + 1

    def rect_cells(u0, u1, v0, v1, color, factor, seam=True):
        ya, yb = vp(v0), vp(v1)
        if ya > yb:
            ya, yb = yb, ya
        x0, x1 = hp(u0), hp(u1) - 1
        y0, y1 = ya, yb - 1
        if x1 < x0:
            x0, x1 = x1, x0
        if y1 < y0:
            y0, y1 = y1, y0
        draw.rectangle([x0, y0, x1, y1], fill=_shade(color, factor))
        if seam and (x1 > x0 or y1 > y0):
            draw.rectangle([x0, y0, x1, y1], outline=_shade(color, _SEAM_FACTOR),
                           width=seam_px)

    def poly(pts, color, factor):
        draw.polygon([(hp(a), vp(b)) for (a, b) in pts], fill=_shade(color, factor))

    # ---- 斜面砖：按体素绘制（坡向几何来自模型） ----
    for (x, y, z), (ch, color) in slope_vox.items():
        if axis == "y":
            continue
        if axis == "z":
            if ch == "/":
                poly([(x, y), (x + 1, y), (x + 1, y + 1)], color, light)
            elif ch == "\\":
                poly([(x, y), (x + 1, y), (x, y + 1)], color, light)
            else:
                rect_cells(x, x + 1, y, y + 1, color, light, seam=False)
        else:
            if ch == "^":
                poly([(x, y), (x + 1, y), (x, y + 1)], color, light)
            elif ch == "v":
                poly([(x, y), (x + 1, y), (x + 1, y + 1)], color, light)
            else:
                rect_cells(x, x + 1, y, y + 1, color, light, seam=False)

    # ---- 矩形砖：整块绘制，先远后近 ----
    ordered = sorted(bricks, key=lambda b: (b["layer"], -b["z1"] if axis == "z" else
                                            -b["x1"] if axis == "x" else -b["layer"]))
    for b in ordered:
        if b["slope"] or not b["color"]:
            continue
        x0, x1, z0, z1 = b["x0"], b["x1"], b["z0"], b["z1"]
        y0, y1 = b["layer"], b["layer"] + 1
        if axis == "y":
            # 顶视：按 y 从高到低画，近（高）覆盖远（低）
            rect_cells(x0, x1, z0, z1, b["color"], light)
        elif axis == "z":
            rect_cells(x0, x1, y0, y1, b["color"], light)
        else:
            rect_cells(z0, z1, y0, y1, b["color"], light)
    return img


def _iso_pieces(bricks, slope_vox, grid_w, grid_d, height, scale):
    """件级等轴测：矩形砖按整块立方体绘制（顶面 + 左面 + 右面 + 砖缝）。"""
    cos30, sin30 = math.cos(math.pi / 6), math.sin(math.pi / 6)
    width_units = (grid_w + grid_d) * cos30 + 2
    height_units = (grid_w + grid_d) * sin30 + height + 2
    img = Image.new("RGB", (int(width_units * scale), int(height_units * scale)), _BG)
    draw = ImageDraw.Draw(img)
    ox = (grid_d * cos30 + 1) * scale
    oy = (height + 1) * scale
    seam_px = max(_SEAM_MIN_PX, scale // 9)

    def project(x, y, z):
        sx = (x - z) * cos30 * scale + ox
        sy = (x + z) * sin30 * scale - y * scale + oy
        return sx, sy

    def box(x0, x1, y0, y1, z0, z1, color):
        top = [project(x0, y1, z0), project(x1, y1, z0),
               project(x1, y1, z1), project(x0, y1, z1)]
        left = [project(x0, y0, z1), project(x1, y0, z1),
                project(x1, y1, z1), project(x0, y1, z1)]
        right = [project(x1, y0, z0), project(x1, y1, z0),
                 project(x1, y1, z1), project(x1, y0, z1)]
        draw.polygon(left, fill=_shade(color, 0.86))
        draw.polygon(right, fill=_shade(color, 0.74))
        draw.polygon(top, fill=_shade(color, 1.08))
        for face in (top, left, right):
            draw.line(list(face) + [face[0]], fill=_shade(color, _SEAM_FACTOR), width=seam_px)

    ordered = sorted(bricks, key=lambda b: (b["layer"], b["x0"] + b["z0"]))
    for b in ordered:
        if b["slope"] or not b["color"]:
            continue
        box(b["x0"], b["x1"], b["layer"], b["layer"] + 1, b["z0"], b["z1"], b["color"])

    # 斜面砖：按体素画坡面
    for (x, y, z), (ch, color) in sorted(slope_vox.items(),
                                         key=lambda p: (p[0][0] + p[0][1] + p[0][2])):
        if ch in SLOPE_CHARS:
            for pts, factor in _slope_faces(ch, x, y, z):
                draw.polygon([project(*p) for p in pts], fill=_shade(color, factor))
        elif ch in INV_SLOPE_CHARS:
            for pts, factor in _inv_slope_faces(ch, x, y, z):
                draw.polygon([project(*p) for p in pts], fill=_shade(color, factor))
    return img


def render_views_pieces(model, solution=None, out_dir=None, scale=14, name_prefix="pieces"):
    """按最终方案渲染 4 个视角（成品图），返回 {view: png_path}。

    没有 solution 时退回体素渲染（没有方案就没有成品可言）。
    """
    out_dir = out_dir or os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                                      "artifacts", "views")
    os.makedirs(out_dir, exist_ok=True)
    model = model if isinstance(model, dict) else {}
    bricks = piece_records(solution, model)
    if not bricks:
        from .render import render_views
        return render_views(model, solution, out_dir=out_dir, scale=scale,
                            name_prefix=name_prefix)
    slope_vox = _slope_voxels(model, bricks)
    grid_w = int((model.get("grid") or {}).get("w") or 1)
    grid_d = int((model.get("grid") or {}).get("d") or 1)
    height = max((b["layer"] for b in bricks), default=0) + 1
    paths = {}
    views = {
        "front": _orthographic_pieces(bricks, slope_vox, grid_w, grid_d, height, scale, 1.0,
                                      "z", False),
        "side": _orthographic_pieces(bricks, slope_vox, grid_w, grid_d, height, scale, 0.90,
                                     "x", True),
        "top": _orthographic_pieces(bricks, slope_vox, grid_w, grid_d, height, scale, 1.08,
                                    "y", True),
        "iso": _iso_pieces(bricks, slope_vox, grid_w, grid_d, height, scale),
    }
    for key, img in views.items():
        path = os.path.join(out_dir, f"{name_prefix}_{key}.png")
        img.save(path)
        paths[key] = path
    return paths
