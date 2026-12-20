# -*- coding: utf-8 -*-
"""等尺寸轮廓对照材料生成器（需求 §4.3 新旧对照 / §4.1 规模对照）。

需求 §4.3 原文：
  「对所有双侧交付任务，用最终 solution 中的实际零件位置、方向和颜色生成同规格正、侧、
    顶、等轴图。每对固定视角、比例尺和背景，匿名随机交换左右；另附等尺寸轮廓对照，
    避免把画面占比当成精细度。」

本工具生成两类匿名对照材料（同一套匿名与口径）：
  * pairing=version：同题同模式的新旧版本对照（§4.3 视觉胜率）；
  * pairing=size   ：同题同模式的半目标/原目标对照（§4.1 规模对照）。

「等尺寸」口径（本工具的核心，避免把画面占比当成精细度）：
  * 两侧剪影用**同一 px/体素 比例**渲染（同一 scale 参数，全程不做自动缩放）；
  * 两侧剪影落在**同一张画布**（按两侧包围盒并集），底部对齐；
  * 画布底部附**比例尺**（标出 10 个体素宽度对应的像素长度），并把 px/体素 写进 manifest；
  * 剪影只保留外形（纯黑剪影，不显示颜色与砖缝），比的是轮廓、收分与层次；
  * 另附**叠加图**：左半灰填充 + 右半深色描边，直观看出轮廓差异处。
  * 颜色成品图仍按各自包围盒渲染（细节可辨），材料里明确写明：判断精细度看等尺寸轮廓图，
    不要按画面占比判断。

匿名口径：
  * 左右按 sha256(seed|case|mode|pairing) 最低位随机，同种子可复现；
  * 评审材料（review/）只含需求原文与匿名图，不含版本、模式、块数、评分；
  * 左右↔版本映射只写在 views/manifest.json（勿发给评审人）。

用法：
    # §4.3 新旧版本对照
    python -m tools.scale_outline --pairing version \
        --old-round artifacts/e2e-20/20261219-scale-old \
        --new-round artifacts/e2e-20/20261219-scale-new \
        --cases M01-M20 --modes fast,fidelity \
        --out artifacts/e2e-20/20261219-scale-accept-version --seed 20261219

    # §4.1 规模对照（半目标 vs 原目标）
    python -m tools.scale_outline --pairing size \
        --full-round artifacts/e2e-20/20261219-scale-new \
        --half-round artifacts/e2e-20/20261219-scale-half \
        --out artifacts/e2e-20/20261219-scale-accept-size --seed 20261219
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from tools import shape_views as sv  # noqa: E402

SCHEMA = "scale-outline-views/1"
DEFAULT_SEED = 20261219
VIEW_ORDER = ("front", "side", "top", "iso")
VIEW_LABEL = {"front": "front", "side": "side", "top": "top", "iso": "iso"}

BG = (255, 255, 255)
INK = (24, 24, 24)
GRID = (170, 170, 170)
FILL = (205, 205, 205)
BAR_VOXELS = 10


def material_layout(out_dir):
    """匿名对照材料的产物布局（**唯一真源**）。

    tools/scale_outline 与 tools/scale_mode_views 都按这份布局写盘；
    tools/run_round3_analysis 按同一份布局读盘（manifest / 评审表）。
    读写共用一个函数，避免「写盘路径与读盘路径不一致 → 步骤被静默跳过」。
    """
    out_dir = _abs(out_dir)
    views_dir = os.path.join(out_dir, "views")
    return {
        "outDir": out_dir,
        "viewsDir": views_dir,
        "manifest": os.path.join(views_dir, "manifest.json"),
        "anonDir": os.path.join(views_dir, "_anon"),
        "outlineDir": os.path.join(views_dir, "_anon", "outline"),
        "reviewDir": os.path.join(views_dir, "review"),
        "reviewSheet": os.path.join(views_dir, "review", "review-sheet.json"),
        "reviewSheetMd": os.path.join(views_dir, "review", "review-sheet.md"),
        "reviewTemplate": os.path.join(views_dir, "review", "review-template.json"),
        "workDir": os.path.join(views_dir, ".work"),
    }


# ================================================================ 基础工具
def _now_iso():
    import datetime
    return datetime.datetime.now().replace(microsecond=0).isoformat()


def _rel(path):
    try:
        return os.path.relpath(path, ROOT).replace(os.sep, "/")
    except ValueError:
        return str(path)


def _abs(path):
    return path if os.path.isabs(path) else os.path.join(ROOT, path)


def _write_json(path, data):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(data, fh, ensure_ascii=False, indent=1)


def _write_text(path, text):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(text)


def _sha256_file(path):
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 16), b""):
            h.update(chunk)
    return h.hexdigest()


def _reset_dir(path):
    if os.path.isdir(path):
        shutil.rmtree(path)
    os.makedirs(path, exist_ok=True)


def _side_mapping(seed, case, mode, pairing):
    """匿名左右映射：sha256(seed|case|mode|pairing) 最低位，0→A 在左、1→B 在左。"""
    digest = hashlib.sha256(f"{seed}|{case}|{mode}|{pairing}".encode("utf-8")).digest()
    return "A" if (digest[0] & 1) == 0 else "B"


def _parse_cases(spec):
    """题号列表/区间（复用跑批器口径：M01-M20、M01,M03、all）。"""
    try:
        from tools.e2e_browser_20 import parse_cases as _parse
        out = []
        seen = set()
        for item in _parse(spec):
            case = item.get("case") if isinstance(item, dict) else getattr(item, "case", None)
            if not case and isinstance(item, dict):
                case = item.get("id") or item.get("name")
            if case and str(case) not in seen:
                seen.add(str(case))
                out.append(str(case))
        if out:
            return out
    except Exception:  # noqa: BLE001 - 解析失败回退到逗号分隔
        pass
    return [c.strip() for c in str(spec).split(",") if c.strip()]


# ================================================================ 剪影渲染
def black_occupancy(model, solution):
    """最终交付方案的体素占位（件级优先，缺方案时退回模型体素）。"""
    vox = {}
    try:
        from legogod.render_pieces import piece_voxels
        vox = piece_voxels(solution or {}, model)
    except Exception:  # noqa: BLE001 - 渲染依赖缺失时退回体素
        vox = {}
    if not vox:
        try:
            from legogod.render import voxel_colors
            vox = voxel_colors(model, solution)
        except Exception:  # noqa: BLE001
            vox = {}
    return {k: "#000000" for k in vox}


def silhouette_masks(model, solution, scale):
    """四个视角的剪影掩码：实体=255（不透明），背景=0（透明）。"""
    from PIL import Image, ImageOps

    from legogod import render as R

    vox = black_occupancy(model, solution)
    if not vox:
        return {}
    grid_w = int((model.get("grid") or {}).get("w") or 1)
    grid_d = int((model.get("grid") or {}).get("d") or 1)
    height = max(p[1] for p in vox) + 1
    vtypes = R.vox_types(model)
    raw = {
        "front": R._orthographic(vox, "z", False, grid_w, grid_d, height, scale, 1.0, vtypes),
        "side": R._orthographic(vox, "x", True, grid_w, grid_d, height, scale, 1.0, vtypes),
        "top": R._orthographic(vox, "y", True, grid_w, grid_d, height, scale, 1.0, vtypes),
        "iso": R._iso(vox, grid_w, grid_d, height, scale, vtypes),
    }
    masks = {}
    for key, img in raw.items():
        gray = img.convert("L")
        # 背景=250（浅），实体=0（黑）：反转成「实体=255」的二值掩码
        binary = gray.point(lambda p: 0 if p < 200 else 255)
        masks[key] = ImageOps.invert(binary)
    return masks


def _bbox(mask):
    """掩码实体区域的包围盒（左上右下，右开）；空掩码返回 None。"""
    return mask.getbbox()


def _layer(layer, mask, ink):
    """把掩码染成半透明色层（实体=ink，背景透明）。"""
    from PIL import Image

    out = Image.new("RGBA", mask.size, ink + (0,))
    alpha = mask.convert("L")
    out.putalpha(alpha)
    return out


def _edge(mask):
    """掩码的轮廓边（实体边界一圈）；用于叠加图里描出另一侧外形。"""
    from PIL import ImageChops, ImageFilter

    eroded = mask.convert("L").filter(ImageFilter.MinFilter(3))
    return ImageChops.subtract(mask.convert("L"), eroded)


def _paste_mask(canvas, mask, bbox, anchor_x, baseline_y):
    """按包围盒裁剪剪影并贴到画布（实体不透明，背景透明）。"""
    from PIL import Image

    crop = mask.crop(bbox)
    x = anchor_x - bbox[0]
    y = baseline_y - (bbox[3] - bbox[1]) - bbox[1]
    canvas.alpha_composite(_layer(crop, crop, INK), (int(x), int(y)))


def _draw_scale_bar(draw, x, y, px_per_voxel, text=True):
    """比例尺：一条长度 = BAR_VOXELS 个体素的黑条 + 文字说明。"""
    length = BAR_VOXELS * px_per_voxel
    draw.rectangle([x, y, x + length, y + max(3, px_per_voxel // 3)], fill=INK)
    if text:
        draw.text((x + length + 8, y - 2), f"{BAR_VOXELS} voxels", fill=INK)


def compose_equal_size(left_masks, right_masks, scale, label_left="L", label_right="R"):
    """等尺寸轮廓对照图：同一比例尺、同一画布、底部对齐的左右剪影 + 比例尺。

    返回 (PIL.Image, meta)。meta 记录两侧剪影的像素/体素尺寸与画布尺寸，便于核验。
    """
    from PIL import Image, ImageDraw

    gap = scale * 2
    pad = scale
    bar_h = scale * 2
    rows = []
    meta = {"pxPerVoxel": scale, "views": {}}
    for view in VIEW_ORDER:
        lm, rm = left_masks.get(view), right_masks.get(view)
        if lm is None or rm is None:
            continue
        lb, rb = _bbox(lm), _bbox(rm)
        if not lb or not rb:
            continue
        lw, lh = lb[2] - lb[0], lb[3] - lb[1]
        rw, rh = rb[2] - rb[0], rb[3] - rb[1]
        row_w = pad + lw + gap + rw + pad
        row_h = pad + max(lh, rh) + pad
        row = Image.new("RGBA", (row_w, row_h), BG + (255,))
        _paste_mask(row, lm, lb, pad, row_h - pad)
        _paste_mask(row, rm, rb, pad + lw + gap, row_h - pad)
        draw = ImageDraw.Draw(row)
        draw.line([pad, row_h - pad, row_w - pad, row_h - pad], fill=GRID, width=1)
        draw.text((pad, 2), f"{VIEW_LABEL.get(view, view)}  L", fill=INK)
        draw.text((pad + lw + gap, 2), f"{VIEW_LABEL.get(view, view)}  R", fill=INK)
        rows.append(row)
        meta["views"][view] = {
            "leftBoxPx": [lb[0], lb[1], lb[2], lb[3]],
            "rightBoxPx": [rb[0], rb[1], rb[2], rb[3]],
            "leftSizeVox": [round(lw / float(scale), 2), round(lh / float(scale), 2)],
            "rightSizeVox": [round(rw / float(scale), 2), round(rh / float(scale), 2)],
        }
    if not rows:
        return None, meta
    width = max(r.width for r in rows)
    height = sum(r.height for r in rows) + gap * (len(rows) - 1) + bar_h + pad
    sheet = Image.new("RGBA", (width + 2 * pad, height), BG + (255,))
    y = pad
    for row in rows:
        sheet.alpha_composite(row, (pad, y))
        y += row.height + gap
    draw = ImageDraw.Draw(sheet)
    _draw_scale_bar(draw, pad, y - gap + 4, scale)
    meta["canvasPx"] = [sheet.width, sheet.height]
    meta["barVoxels"] = BAR_VOXELS
    return sheet.convert("RGB"), meta


def compose_overlay(left_masks, right_masks, scale):
    """叠加轮廓对照：两侧剪影落在同一画布（底部居中对齐），左灰填充、右深色描边。"""
    from PIL import Image, ImageDraw, ImageChops

    pad = scale
    bar_h = scale * 2
    rows = []
    meta = {"pxPerVoxel": scale, "views": {}}
    for view in VIEW_ORDER:
        lm, rm = left_masks.get(view), right_masks.get(view)
        if lm is None or rm is None:
            continue
        lb, rb = _bbox(lm), _bbox(rm)
        if not lb or not rb:
            continue
        x0 = min(lb[0], rb[0]) - pad
        x1 = max(lb[2], rb[2]) + pad
        y0 = min(lb[1], rb[1]) - pad
        y1 = max(lb[3], rb[3]) + pad
        canvas = Image.new("RGBA", (x1 - x0, y1 - y0), BG + (255,))
        # 左侧：灰填充；右侧：深色描边（只画边界，露出被覆盖部分）
        left_crop = lm.crop(lb)
        canvas.alpha_composite(_layer(left_crop, left_crop, FILL),
                               (lb[0] - x0, lb[1] - y0))
        right_crop = rm.crop(rb)
        edge = _edge(right_crop)
        canvas.alpha_composite(_layer(right_crop, edge, INK), (rb[0] - x0, rb[1] - y0))
        draw = ImageDraw.Draw(canvas)
        draw.text((4, 2), f"{VIEW_LABEL.get(view, view)}  L(fill) / R(edge)", fill=INK)
        rows.append(canvas)
        meta["views"][view] = {
            "leftBoxPx": [lb[0], lb[1], lb[2], lb[3]],
            "rightBoxPx": [rb[0], rb[1], rb[2], rb[3]],
            "leftSizeVox": [round((lb[2] - lb[0]) / float(scale), 2),
                            round((lb[3] - lb[1]) / float(scale), 2)],
            "rightSizeVox": [round((rb[2] - rb[0]) / float(scale), 2),
                             round((rb[3] - rb[1]) / float(scale), 2)],
        }
    if not rows:
        return None, meta
    gap = scale * 2
    width = max(r.width for r in rows)
    height = sum(r.height for r in rows) + gap * (len(rows) - 1) + bar_h + pad
    sheet = Image.new("RGBA", (width + 2 * pad, height), BG + (255,))
    y = pad
    for row in rows:
        sheet.alpha_composite(row, (pad, y))
        y += row.height + gap
    draw = ImageDraw.Draw(sheet)
    _draw_scale_bar(draw, pad, y - gap + 4, scale)
    meta["canvasPx"] = [sheet.width, sheet.height]
    meta["barVoxels"] = BAR_VOXELS
    return sheet.convert("RGB"), meta


# ================================================================ 交付物读取
def _load_model_solution(round_dir, case, arm):
    """按严格口径取交付版本（model 与 solution 必须同一 run）；失败返回 (None, reason)。"""
    delivered = sv.find_delivered_version(round_dir, case, arm)
    if not delivered.delivered:
        return None, delivered.reason
    try:
        with open(delivered.model_path, encoding="utf-8") as fh:
            model = json.load(fh)
    except Exception as exc:  # noqa: BLE001
        return None, f"model 读取失败：{type(exc).__name__}: {exc}"
    solution = None
    try:
        with open(delivered.solution_path, encoding="utf-8") as fh:
            solution = json.load(fh)
    except Exception as exc:  # noqa: BLE001
        return None, f"solution 读取失败：{type(exc).__name__}: {exc}"
    return {"model": model, "solution": solution,
            "modelPath": delivered.model_path, "solutionPath": delivered.solution_path,
            "revision": delivered.revision, "runId": delivered.run_id}, None


def _voxel_size(model):
    """模型的体素包围盒尺寸（x, y, z）。"""
    xs, ys, zs = [], [], []
    for layer in model.get("layers") or []:
        y = layer.get("y")
        for z, row in enumerate(layer.get("rows") or []):
            for x, ch in enumerate(row):
                if ch != ".":
                    xs.append(x)
                    ys.append(y)
                    zs.append(z)
    if not xs:
        return None
    return [max(xs) - min(xs) + 1, max(ys) - min(ys) + 1, max(zs) - min(zs) + 1]


def _m_desc(case):
    try:
        from tools.e2e_cases_mode20 import find_m_case
        spec = find_m_case(case) or {}
        return spec.get("desc") or ""
    except Exception:  # noqa: BLE001
        return ""


def _s_desc(case):
    try:
        from tools.e2e_cases_scale import find_scale_case
        spec = find_scale_case(case) or {}
        return spec.get("desc") or ""
    except Exception:  # noqa: BLE001
        return ""


# ================================================================ 材料生成
def _render_side(item, work_root, scale, prefix):
    """渲染单侧：颜色成品四视图 + 等尺寸剪影掩码。"""
    from legogod.render import compose_sheet
    from legogod.render_pieces import render_views_pieces

    model, solution = item["model"], item["solution"]
    work = os.path.join(work_root, prefix)
    os.makedirs(work, exist_ok=True)
    views = render_views_pieces(model, solution, out_dir=work, scale=scale, name_prefix=prefix)
    sheet = compose_sheet(list(views.values()), os.path.join(work, f"{prefix}_sheet.png"))
    masks = silhouette_masks(model, solution, scale)
    return {"sheet": sheet, "views": views, "masks": masks}


def _copy_sheet(entry, anon_dir, label):
    """复制成品拼图与四视图为匿名文件名。"""
    sheet = entry["sheet"]
    ext = os.path.splitext(sheet)[1] or ".png"
    sheet_name = f"{label}{ext}"
    shutil.copy2(sheet, os.path.join(anon_dir, sheet_name))
    views_dir = os.path.join(anon_dir, "_views", label)
    os.makedirs(views_dir, exist_ok=True)
    view_names = {}
    for view_key, source in (entry.get("views") or {}).items():
        if source and os.path.isfile(source):
            target = f"{view_key}.png"
            shutil.copy2(source, os.path.join(views_dir, target))
            view_names[view_key] = f"_anon/_views/{label}/{target}"
    return f"_anon/{sheet_name}", view_names


def build_version_pairs(old_round, new_round, cases, modes, out_dir, seed=DEFAULT_SEED,
                        scale=14, limit=None):
    """§4.3 新旧版本对照：同题同模式，两侧都交付才成对。"""
    pairs, failed = [], []
    for case in cases:
        for mode in modes:
            if limit is not None and len(pairs) >= limit:
                return pairs, failed
            sides = {"A": ("old", old_round, case, mode), "B": ("new", new_round, case, mode)}
            left_key = _side_mapping(seed, case, mode, "version")
            right_key = "B" if left_key == "A" else "A"
            loaded = {}
            reason = None
            for key in ("A", "B"):
                side_name, round_dir, c, m = sides[key]
                item, err = _load_model_solution(round_dir, c, m)
                if item is None:
                    reason = f"{side_name} 侧未交付或无法严格关联：{err}"
                    break
                loaded[key] = dict(item, side=side_name)
            if reason:
                failed.append({"case": case, "mode": mode, "reason": reason})
                continue
            pair_no = len(pairs) + 1
            label = f"pair-{pair_no:03d}"
            anon_dir = material_layout(out_dir)["anonDir"]
            rendered = {}
            ok = True
            for pos, key in (("left", left_key), ("right", right_key)):
                side = loaded[key]
                prefix = f"{label}-{pos[0].upper()}"
                entry = _render_side(side, material_layout(out_dir)["workDir"], scale, prefix)
                sheet_rel, views_rel = _copy_sheet(entry, anon_dir, prefix)
                rendered[pos] = {
                    "side": side["side"],
                    "image": sheet_rel,
                    "views": views_rel,
                    "sha256": _sha256_file(os.path.join(out_dir, "views", sheet_rel.replace("/", os.sep))),
                    "modelPath": _rel(side["modelPath"]),
                    "solutionPath": _rel(side["solutionPath"]),
                    "revision": side["revision"],
                    "runId": side["runId"],
                    "voxels": side["model"].get("totalVoxels"),
                    "bricks": len((side["solution"] or {}).get("steps") or []),
                    "voxelSize": _voxel_size(side["model"]),
                    "_masks": entry["masks"],
                }
            if not ok:
                continue
            pairs.append({
                "pairId": label, "case": case, "mode": mode,
                "requirement": _m_desc(case),
                "left": rendered["left"], "right": rendered["right"],
                "leftSide": rendered["left"]["side"], "rightSide": rendered["right"]["side"],
            })
    return pairs, failed


def build_size_pairs(full_round, half_round, out_dir, seed=DEFAULT_SEED, scale=14,
                     limit=None, pairs_spec=None):
    """§4.1 规模对照：半目标 vs 原目标（同题同模式，只改目标块数）。"""
    try:
        from tools.e2e_cases_scale import SCALE_PAIRS
    except Exception:  # noqa: BLE001
        SCALE_PAIRS = ()
    pairs, failed = [], []
    for full_case, half_case, _half_target in pairs_spec or SCALE_PAIRS:
        for mode in ("fast", "fidelity"):
            if limit is not None and len(pairs) >= limit:
                return pairs, failed
            sides = {"A": ("half", half_round, half_case, mode),
                     "B": ("full", full_round, full_case, mode)}
            left_key = _side_mapping(seed, full_case, mode, "size")
            right_key = "B" if left_key == "A" else "A"
            loaded = {}
            reason = None
            for key in ("A", "B"):
                side_name, round_dir, c, m = sides[key]
                item, err = _load_model_solution(round_dir, c, m)
                if item is None:
                    reason = f"{side_name} 侧未交付或无法严格关联：{err}"
                    break
                loaded[key] = dict(item, side=side_name)
            if reason:
                failed.append({"case": full_case, "halfCase": half_case,
                               "mode": mode, "reason": reason})
                continue
            pair_no = len(pairs) + 1
            label = f"pair-{pair_no:03d}"
            anon_dir = material_layout(out_dir)["anonDir"]
            rendered = {}
            for pos, key in (("left", left_key), ("right", right_key)):
                side = loaded[key]
                prefix = f"{label}-{pos[0].upper()}"
                entry = _render_side(side, material_layout(out_dir)["workDir"], scale, prefix)
                sheet_rel, views_rel = _copy_sheet(entry, anon_dir, prefix)
                rendered[pos] = {
                    "side": side["side"],
                    "image": sheet_rel,
                    "views": views_rel,
                    "sha256": _sha256_file(os.path.join(out_dir, "views", sheet_rel.replace("/", os.sep))),
                    "modelPath": _rel(side["modelPath"]),
                    "solutionPath": _rel(side["solutionPath"]),
                    "revision": side["revision"],
                    "runId": side["runId"],
                    "voxels": side["model"].get("totalVoxels"),
                    "bricks": len((side["solution"] or {}).get("steps") or []),
                    "voxelSize": _voxel_size(side["model"]),
                    "_masks": entry["masks"],
                }
            pairs.append({
                "pairId": label, "case": full_case, "halfCase": half_case, "mode": mode,
                "requirement": _m_desc(full_case),
                "halfRequirement": _s_desc(half_case),
                "left": rendered["left"], "right": rendered["right"],
                "leftSide": rendered["left"]["side"], "rightSide": rendered["right"]["side"],
            })
    return pairs, failed


def build_mode_pairs(round_dir, out_dir, cases, modes, seed=DEFAULT_SEED, scale=14,
                     limit=None):
    """§4.4 双模式横评材料：同一轮次内同题配对快速 vs 高保真（不额外发起生成请求）。"""
    pairs, failed = [], []
    for case in cases:
        for mode in modes:
            if limit is not None and len(pairs) >= limit:
                return pairs, failed
            sides = {"A": ("fast", case, "fast"), "B": ("fidelity", case, "fidelity")}
            left_key = _side_mapping(seed, case, "mode", "mode")
            right_key = "B" if left_key == "A" else "A"
            loaded = {}
            reason = None
            for key in ("A", "B"):
                side_name, c, m = sides[key]
                item, err = _load_model_solution(round_dir, c, m)
                if item is None:
                    reason = f"{side_name} 侧未交付或无法严格关联：{err}"
                    break
                loaded[key] = dict(item, side=side_name)
            if reason:
                failed.append({"case": case, "mode": mode, "reason": reason})
                continue
            pair_no = len(pairs) + 1
            label = f"pair-{pair_no:03d}"
            anon_dir = material_layout(out_dir)["anonDir"]
            rendered = {}
            for pos, key in (("left", left_key), ("right", right_key)):
                side = loaded[key]
                prefix = f"{label}-{pos[0].upper()}"
                entry = _render_side(side, material_layout(out_dir)["workDir"], scale, prefix)
                sheet_rel, views_rel = _copy_sheet(entry, anon_dir, prefix)
                rendered[pos] = {
                    "side": side["side"],
                    "image": sheet_rel,
                    "views": views_rel,
                    "sha256": _sha256_file(os.path.join(out_dir, "views", sheet_rel.replace("/", os.sep))),
                    "modelPath": _rel(side["modelPath"]),
                    "solutionPath": _rel(side["solutionPath"]),
                    "revision": side["revision"],
                    "runId": side["runId"],
                    "voxels": side["model"].get("totalVoxels"),
                    "bricks": len((side["solution"] or {}).get("steps") or []),
                    "voxelSize": _voxel_size(side["model"]),
                    "_masks": entry["masks"],
                }
            pairs.append({
                "pairId": label, "case": case, "mode": mode,
                "requirement": _m_desc(case),
                "left": rendered["left"], "right": rendered["right"],
                "leftSide": rendered["left"]["side"], "rightSide": rendered["right"]["side"],
            })
    return pairs, failed


def _emit_outline(out_dir, pairs, scale):
    """为每对生成等尺寸轮廓对照图与叠加图，并写回 manifest 条目。"""
    outline_dir = material_layout(out_dir)["outlineDir"]
    os.makedirs(outline_dir, exist_ok=True)
    for pair in pairs:
        left_masks = pair["left"].pop("_masks", {}) or {}
        right_masks = pair["right"].pop("_masks", {}) or {}
        equal, meta_eq = compose_equal_size(left_masks, right_masks, scale)
        overlay, meta_ov = compose_overlay(left_masks, right_masks, scale)
        equal_rel = overlay_rel = None
        if equal is not None:
            equal_path = os.path.join(outline_dir, f"{pair['pairId']}-equal.png")
            equal.save(equal_path)
            equal_rel = f"_anon/outline/{pair['pairId']}-equal.png"
        if overlay is not None:
            overlay_path = os.path.join(outline_dir, f"{pair['pairId']}-overlay.png")
            overlay.save(overlay_path)
            overlay_rel = f"_anon/outline/{pair['pairId']}-overlay.png"
        pair["outlineEqual"] = equal_rel
        pair["outlineOverlay"] = overlay_rel
        pair["outlineMeta"] = {"equal": meta_eq, "overlay": meta_ov}
    return outline_dir


def _review_material(out_dir, pairs, pairing, extra_note=""):
    """写匿名评审材料（不含版本、块数、评分）。"""
    review_dir = material_layout(out_dir)["reviewDir"]
    os.makedirs(review_dir, exist_ok=True)
    review_pairs = []
    for pair in pairs:
        item = {
            "pairId": pair["pairId"],
            "requirement": pair.get("requirement") or "",
            "leftImage": "../" + pair["left"]["image"],
            "rightImage": "../" + pair["right"]["image"],
        }
        if pair.get("outlineEqual"):
            item["outlineEqualImage"] = "../" + pair["outlineEqual"]
        if pair.get("outlineOverlay"):
            item["outlineOverlayImage"] = "../" + pair["outlineOverlay"]
        if pair.get("halfRequirement"):
            item["halfRequirement"] = pair["halfRequirement"]
        review_pairs.append(item)
    instructions = (
        "逐对查看需求原文与左右匿名成品多视图（正/侧/顶/等轴），独立记录：左更符合 / 右更符合 / 持平，"
        "并写下可见理由（主体轮廓、部件数量、比例、负空间、配色）。"
        "判断精细度时请看等尺寸轮廓对照图（两侧同一 px/体素 比例、同一画布、底部对齐、带比例尺）："
        "颜色成品图按各自包围盒渲染，画面占比大不代表更精细。"
        "请勿查看 views/manifest.json；它包含左右与版本的映射。"
    )
    _write_json(os.path.join(review_dir, "review-sheet.json"), {
        "schemaVersion": "scale-outline-review-sheet/1",
        "generatedAt": _now_iso(),
        "pairing": pairing,
        "instructions": instructions,
        "pairs": review_pairs,
        "resultFormat": {"reviews": [{"pairId": "P01", "winner": "left|right|tie",
                                      "reason": "可见理由"}]},
    })
    _write_json(os.path.join(review_dir, "review-template.json"), {
        "schemaVersion": "scale-outline-review/1",
        "pairing": pairing,
        "reviews": [{"pairId": p["pairId"], "winner": None, "reason": ""} for p in pairs],
    })
    lines = ["# 匿名成品对照评审表", "",
             f"> 生成时间：{_now_iso()}；共 {len(pairs)} 对；对照口径：{pairing}。",
             "> 左右顺序已随机打乱；本表不显示版本、模式、块数、评分与原始文件名。"
             "请只使用 `review/` 与本表引用的匿名图片，勿查看 `views/manifest.json`。", "",
             "## 评审方法", "",
             "逐对查看原需求与左右两张多视图（正/侧/顶/等轴），记录「左更符合 / 右更符合 / 持平」"
             "及可见理由（主体轮廓、部件数量、比例、负空间、配色）。",
             "判断精细度时另看**等尺寸轮廓对照**：两侧按同一 px/体素 比例、同一画布、底部对齐渲染，"
             "并带比例尺——颜色成品图各按自身包围盒渲染，画面占比大不等于更精细。", ""]
    if extra_note:
        lines += [extra_note, ""]
    lines += ["## 对照清单", "", "| 编号 | 原需求 | 左图 | 右图 | 等尺寸轮廓 | 叠加轮廓 |",
              "|---|---|---|---|---|---|"]
    for item in review_pairs:
        req = str(item["requirement"]).replace("|", "｜").replace("\n", " ")
        left_link = f"[左图]({item['leftImage']})"
        right_link = f"[右图]({item['rightImage']})"
        eq_link = f"[等尺寸]({item['outlineEqualImage']})" if item.get("outlineEqualImage") else "-"
        ov_link = f"[叠加]({item['outlineOverlayImage']})" if item.get("outlineOverlayImage") else "-"
        lines.append(f"| {item['pairId']} | {req} | {left_link} | {right_link} | {eq_link} | {ov_link} |")
    lines += ["", "## 填写方式", "",
              "复制 `review-template.json` 填写后另存（如 `human-review.json`），"
              "交给验收工具负责人汇总（工具按 manifest 内部映射把左右还原为 A/B 两侧）。", ""]
    _write_text(os.path.join(review_dir, "review-sheet.md"), "\n".join(lines))
    return review_dir


def build(pairing, out_dir, seed=DEFAULT_SEED, scale=14, cases=None, modes=None,
          old_round=None, new_round=None, full_round=None, half_round=None,
          round_dir=None, limit=None):
    """生成整套匿名对照材料并写 manifest。"""
    out_dir = _abs(out_dir)
    layout = material_layout(out_dir)
    views_dir = layout["viewsDir"]
    _reset_dir(layout["anonDir"])
    _reset_dir(layout["reviewDir"])
    work_root = layout["workDir"]
    _reset_dir(work_root)
    if pairing == "version":
        pairs, failed = build_version_pairs(_abs(old_round), _abs(new_round), cases, modes,
                                            out_dir, seed=seed, scale=scale, limit=limit)
    elif pairing == "mode":
        pairs, failed = build_mode_pairs(_abs(round_dir), out_dir, cases, modes,
                                         seed=seed, scale=scale, limit=limit)
    else:
        pairs, failed = build_size_pairs(_abs(full_round), _abs(half_round), out_dir,
                                         seed=seed, scale=scale, limit=limit)
    _emit_outline(out_dir, pairs, scale)
    extra = ""
    if pairing == "size":
        extra = ("> 本表对照的是「同一主体、只改目标块数」的两件作品（半目标 vs 原目标）；"
                 "评的是形体与细节，不按目标块数多少判断优劣。")
    elif pairing == "mode":
        extra = ("> 本表对照的是**同一题、同一目标块数**的快速与高保真两个模式；"
                 "回答「同样的积木预算，高保真是否带来可见改善」，不按耗时或块数判胜。")
    _review_material(out_dir, pairs, pairing, extra)
    if os.path.isdir(work_root):
        shutil.rmtree(work_root)
    manifest = {
        "schemaVersion": SCHEMA, "generatedAt": _now_iso(), "pairing": pairing,
        "seed": seed, "scale": scale, "pxPerVoxel": scale,
        "oldRound": _rel(_abs(old_round)) if old_round else None,
        "newRound": _rel(_abs(new_round)) if new_round else None,
        "fullRound": _rel(_abs(full_round)) if full_round else None,
        "halfRound": _rel(_abs(half_round)) if half_round else None,
        "round": _rel(_abs(round_dir)) if round_dir else None,
        "mappingRule": "左右按 sha256(seed|case|mode|pairing) 最低位随机：0→A 在左、1→B 在左；同种子可复现",
        "anonymity": "评审材料隐藏版本、模式、块数与机器评分；左右映射只保存在本 manifest（勿发给评审人）",
        "equalSizeRule": "等尺寸轮廓对照：两侧剪影同一 px/体素 比例、同一画布（包围盒并集）、底部对齐，"
                         "附比例尺（10 体素）；剪影不含颜色与砖缝",
        "renderedPairs": len(pairs), "failed": failed, "pairs": pairs,
        "paths": {
            "manifest": _rel(layout["manifest"]),
            "anonDir": _rel(layout["anonDir"]),
            "outlineDir": _rel(layout["outlineDir"]),
            "reviewSheet": _rel(layout["reviewSheet"]),
            "reviewSheetMd": _rel(layout["reviewSheetMd"]),
            "reviewTemplate": _rel(layout["reviewTemplate"]),
        },
        "note": "只对两侧都交付且能严格关联到同一 run 的配对出图；单侧未交付不入对照。",
    }
    _write_json(layout["manifest"], manifest)
    return manifest


def main(argv=None):
    ap = argparse.ArgumentParser(description="等尺寸轮廓对照材料生成（§4.3 / §4.1 / §4.4）")
    ap.add_argument("--pairing", choices=("version", "size", "mode"), required=True)
    ap.add_argument("--old-round", default=None, help="旧版轮次目录（pairing=version）")
    ap.add_argument("--new-round", default=None, help="新版轮次目录（pairing=version）")
    ap.add_argument("--full-round", default=None, help="原目标轮次目录（pairing=size）")
    ap.add_argument("--half-round", default=None, help="半目标轮次目录（pairing=size）")
    ap.add_argument("--round", default=None, help="轮次目录（pairing=mode：同轮次内快速 vs 高保真）")
    ap.add_argument("--cases", default="M01-M20")
    ap.add_argument("--modes", default="fast,fidelity")
    ap.add_argument("--out", required=True)
    ap.add_argument("--seed", type=int, default=DEFAULT_SEED)
    ap.add_argument("--scale", type=int, default=14)
    ap.add_argument("--limit", type=int, default=None, help="只出前 N 对（自检用）")
    args = ap.parse_args(argv)
    if args.pairing == "version":
        if not (args.old_round and args.new_round):
            ap.error("pairing=version 需要 --old-round 与 --new-round")
        cases = _parse_cases(args.cases)
        modes = [m.strip() for m in str(args.modes).split(",") if m.strip()]
        manifest = build("version", args.out, seed=args.seed, scale=args.scale, cases=cases,
                         modes=modes, old_round=args.old_round, new_round=args.new_round,
                         limit=args.limit)
    elif args.pairing == "mode":
        if not args.round:
            ap.error("pairing=mode 需要 --round")
        cases = _parse_cases(args.cases)
        modes = [m.strip() for m in str(args.modes).split(",") if m.strip()]
        manifest = build("mode", args.out, seed=args.seed, scale=args.scale, cases=cases,
                         modes=modes, round_dir=args.round, limit=args.limit)
    else:
        if not (args.full_round and args.half_round):
            ap.error("pairing=size 需要 --full-round 与 --half-round")
        manifest = build("size", args.out, seed=args.seed, scale=args.scale,
                         full_round=args.full_round, half_round=args.half_round, limit=args.limit)
    print("已生成匿名对照材料：%s 对 → %s" % (manifest["renderedPairs"], _rel(args.out)))
    for item in manifest["failed"]:
        print("  跳过：%s:%s —— %s" % (item.get("case"), item.get("mode"), item.get("reason")))
    print("  评审表：%s" % manifest["paths"]["reviewSheetMd"])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
