# ============================================================
# 需求几何义务：检查、纠偏反馈与特征保留（生产主链经 shape_improve 调用）
#
# 编译/引导见 requirement_compile；通用几何谓词见 requirement_predicates。
# 本模块不依赖 tools/ 断言器、不调用模型、不改主链状态；异常按未满足留痕，不阻断任务。
# ============================================================
import math

from . import requirement_predicates as pred
from .requirement_compile import (brief_lines, compile_obligations, draw_guidance,
                                  feedback_text, plan_gaps, plan_guidance,
                                  retention_violations)
from .requirement_predicates import (bbox, centroid, components_3d, components_xz,
                                     exposed, neighbors6, span)

_SLOPE_CHARS = set("\\/^vbdpq")
# ---------------------------------------------------------------- 几何检查
def _slope_cells(model, cells):
    """cells 中设计行字符属于斜面/坡字符的格数。"""
    chars = {}
    for layer in (model or {}).get("layers") or []:
        y = layer.get("y")
        for z, row in enumerate(layer.get("rows") or []):
            for x, ch in enumerate(row):
                if ch != ".":
                    chars[(x, y, z)] = ch
    return {c for c in cells if chars.get(c) in _SLOPE_CHARS}


def _match(parts, hints):
    """按 hints 收集命中部位与精确体素并集；hints 为空时取全部部位。"""
    hits = pred.match_parts(parts, hints) if hints else list(parts or [])
    cells = set()
    for p in hits:
        cells |= pred.part_cells(p)
    return hits, cells


def _span_any(cells, axes):
    """组合轴跨度：取各轴跨度的最大值（如 axis='xz'）。"""
    if not cells:
        return 0
    text = str(axes or "xz").lower()
    vals = [pred.span(cells, ax) for ax in "xyz" if ax in text]
    return max(vals) if vals else 0


def _spans_sides(cells, solid, ref_cells=None, hits=None):
    """成对/两侧判据：多个部件，或体素横跨参照（默认整模）中心两侧。"""
    if not cells:
        return False, "没有几何体素"
    if len(hits or []) >= 2:
        return True, ""
    base = ref_cells or solid
    b = pred.bbox(base)
    if b is None:
        return False, "缺少参照包围盒"
    for idx in (0, 2):
        lo, hi = b[idx], b[idx + 1]
        center = (lo + hi) / 2.0
        vals = [c[idx] for c in cells]
        if min(vals) < center - 0.5 and max(vals) > center + 0.5:
            return True, ""
    comps = pred.components_xz(cells)
    cents = [pred.centroid({c for c in cells if (c[0], c[2]) in comp}) for comp in comps]
    if len(cents) >= 2 and (any(cc[0] < center for cc in cents) and any(cc[0] > center for cc in cents)):
        return True, ""
    return False, f"部件未横跨两侧（中心范围 {[round(cc[0], 1) for cc in cents[:6]]}）"


def dominant_color(cells, cell_colors):
    """给定体素集合中最常见的颜色字符。"""
    counts = {}
    for cell in cells:
        ch = cell_colors.get(cell)
        if ch:
            counts[ch] = counts.get(ch, 0) + 1
    if not counts:
        return None
    return max(counts.items(), key=lambda kv: kv[1])[0]


def color_ratio_status(part_cells, color_chars, cell_colors, solid, min_ratio=0.35):
    """部位外露表面中指定色系的占比 >= min_ratio（只看真实外露格）。"""
    if not part_cells:
        return False, "部位没有几何体素", 0.0
    target = set(color_chars or ())
    exposed_cells = {c for c in part_cells if pred.exposed(c, solid)}
    if not exposed_cells:
        return False, "部位没有外露表面", 0.0
    hit = sum(1 for c in exposed_cells if cell_colors.get(c) in target)
    ratio = hit / float(len(exposed_cells))
    return (ratio >= float(min_ratio),
            f"外露表面指定色系占比 {hit}/{len(exposed_cells)}={ratio:.0%} < {min_ratio:.0%}",
            ratio)


def visible_color_patches(part_cells, host_cells, cell_colors, solid, min_cells=1):
    """部位外露且与宿主主色不同的异色块数（按层 2D 连通块；窗户/前灯/眼睛等细节可辨）。"""
    if not part_cells:
        return 0
    base = host_cells or solid
    host_dom = dominant_color(base, cell_colors)
    exposed_cells = {c for c in part_cells
                     if pred.exposed(c, solid) and cell_colors.get(c)
                     and (host_dom is None or cell_colors.get(c) != host_dom)}
    by_y = {}
    for (x, y, z) in exposed_cells:
        by_y.setdefault(y, set()).add((x, z))
    patches = 0
    for plane in by_y.values():
        comps = pred.components_xz({(x, 0, z) for (x, z) in plane})
        patches += sum(1 for comp in comps if len(comp) >= min_cells)
    return patches


def splay_status(cells, min_drift=0.5):
    """外张：各独立腿块底部质心离中心距离 - 顶部质心距离的平均 >= min_drift 且落地。"""
    comps = components_xz(cells)
    if len(comps) < 2:
        return False, f"独立腿块 {len(comps)} < 2（腿被合并，无法外张）"
    b = bbox(cells)
    cx, cz = (b[0] + b[1]) / 2.0, (b[4] + b[5]) / 2.0
    drifts, floating = [], 0
    for comp in comps:
        sub = {c for c in cells if (c[0], c[2]) in comp}
        ys = sorted({c[1] for c in sub})
        if not ys or ys[0] != 0:
            floating += 1
        low = {c for c in sub if c[1] == ys[0]}
        high = {c for c in sub if c[1] == ys[-1]}
        cl, ch = centroid(low), centroid(high)
        dl = math.hypot(cl[0] - cx, cl[2] - cz)
        dh = math.hypot(ch[0] - cx, ch[2] - cz)
        drifts.append(dl - dh)
    if floating:
        return False, f"{floating} 条腿未落地（最低层不是 y=0）"
    avg = sum(drifts) / len(drifts)
    return avg >= float(min_drift), f"外张均值 {avg:.2f} < {min_drift}"

def taper_status(cells, min_length=6, min_elongation=1.5, max_end_ratio=0.85):
    """收尖/收窄：长轴 >= min_length，且两端截面 <= 最大截面 × max_end_ratio。

    第四轮度量修正：「收尖」只衡量**两端相对中部是否收窄**（端面/最大截面）。
    长轴/次轴比属于「比例」，由 scale_shape 按主体形态单独判定（M12 船体
    15×9 端面 4/36 明显收尖，却因 15/9=1.67<1.8 被误报为未收尖）。
    min_elongation 保留为兼容参数，不再作为收尖失败条件。
    """
    if not cells:
        return False, "没有几何体素"
    spans = sorted(((span(cells, ax), i) for i, ax in enumerate("xyz")), reverse=True)
    long_span, long_idx = spans[0]
    errs = []
    if long_span < min_length:
        errs.append(f"长轴跨度 {long_span} < {min_length}")
    lo = min(c[long_idx] for c in cells)
    hi = max(c[long_idx] for c in cells)

    def section_size(val):
        return len({(c[(long_idx + 1) % 3], c[(long_idx + 2) % 3]) for c in cells
                    if c[long_idx] == val})

    max_sec = max(section_size(v) for v in range(lo, hi + 1))
    ends = (section_size(lo), section_size(hi))
    if max_sec and max(ends) / float(max_sec) > float(max_end_ratio):
        errs.append(f"两端未收分（端面 {ends} / 最大截面 {max_sec} > {max_end_ratio}）")
    return not errs, "；".join(errs)

def thin_status(cells, min_span=2, max_thickness=2):
    """薄面：整体或逐片连通块最大跨度 >= min_span 且最薄维度 <= max_thickness。"""
    if not cells:
        return False, "没有几何体素"

    def judge(sub):
        spans = sorted(span(sub, ax) for ax in "xyz")
        errs = []
        if spans[2] < min_span:
            errs.append(f"最大跨度 {spans[2]} < {min_span}")
        if spans[0] > max_thickness:
            errs.append(f"最薄维度 {spans[0]} > {max_thickness}（厚实心块）")
        if spans[1] < 2 and spans[2] >= min_span:
            errs.append(f"第二跨度 {spans[1]} < 2（细条）")
        return errs

    overall = judge(cells)
    if not overall:
        return True, ""
    comps = sorted(components_3d(cells), key=len, reverse=True)
    largest = len(comps[0]) if comps else 0
    mains = [c for c in comps if len(c) >= max(2, int(largest * 0.1))]
    bad = [errs for comp in mains if (errs := judge(comp))]
    if mains and not bad:
        return True, ""
    if bad:
        return False, "；".join(bad[0][:3])
    return False, "；".join(overall)

def extends_status(part_cells, ref_cells, axis="xz", min_overhang=1):
    """外伸/突出：部件在指定轴（组合轴取各轴）超出参照部位包围盒 >= min_overhang 格。"""
    if not part_cells or not ref_cells:
        return False, "缺少部件或参照部位几何"
    pb, rb = bbox(part_cells), bbox(ref_cells)
    over = {}
    for ch in str(axis or "xz"):
        idx = {"x": 0, "y": 1, "z": 2}.get(ch)
        if idx is None:
            continue
        lo = idx * 2
        over[ch] = max(rb[lo] - pb[lo], pb[lo + 1] - rb[lo + 1], 0)
    best = max(over.values()) if over else 0
    if best < int(min_overhang):
        return False, f"沿轴 {axis} 超出参照部位仅 {best} 格 < {min_overhang}"
    return True, ""

def below_status(part_cells, ref_cells, min_gap=0.5):
    """下垂/低于：质心低于参照 >= min_gap；长件允许最低层低于参照 >= max(min_gap,2)。"""
    if not part_cells or not ref_cells:
        return False, "缺少部件或参照部位几何"
    gap = centroid(ref_cells)[1] - centroid(part_cells)[1]
    if gap >= float(min_gap):
        return True, ""
    low_gap = min(c[1] for c in ref_cells) - min(c[1] for c in part_cells)
    if low_gap >= max(float(min_gap), 2.0):
        return True, ""
    return False, (f"质心差 {gap:.2f} < {min_gap} 且最低层差 {low_gap} < "
                   f"{max(float(min_gap), 2.0):.0f}（未下垂）")

def raised_status(part_cells, ref_cells, min_gap=1):
    """顶部高于：部件最低层高于参照最高层 >= min_gap。"""
    if not part_cells or not ref_cells:
        return False, "缺少部件或参照部位几何"
    gap = min(c[1] for c in part_cells) - max(c[1] for c in ref_cells)
    return gap >= int(min_gap), f"最低层高于参照最高层 {gap} < {min_gap}"

def perimeter_status(part_cells, ref_cells, min_count=8, min_sectors=8, min_radius_frac=0.5):
    """沿周分布：独立块数 >= min_count、位于参照环外圈且覆盖足够角向区段。"""
    if not part_cells or not ref_cells:
        return False, "缺少对象或参照环几何"
    spans = sorted(((span(ref_cells, ax), ax) for ax in "xyz"), reverse=True)
    a1 = {"x": 0, "y": 1, "z": 2}[spans[0][1]]
    a2 = {"x": 0, "y": 1, "z": 2}[spans[1][1]]
    center = centroid(ref_cells)
    radius = max(math.hypot(c[a1] - center[a1], c[a2] - center[a2]) for c in ref_cells)
    if radius <= 0:
        return False, "参照环尺寸为 0"
    on_rim = []
    for comp in components_3d(part_cells):
        cc = centroid(comp)
        dist = math.hypot(cc[a1] - center[a1], cc[a2] - center[a2])
        if dist >= float(min_radius_frac) * radius:
            on_rim.append(cc)
    errs = []
    if len(on_rim) < int(min_count):
        errs.append(f"外圈独立块 {len(on_rim)} < {min_count}")
    divisor = 360.0 / max(1, int(min_sectors))
    sectors = {int((math.degrees(math.atan2(cc[a2] - center[a2], cc[a1] - center[a1])) % 360.0)
                   // divisor) % int(min_sectors) for cc in on_rim}
    if len(sectors) < int(min_sectors):
        errs.append(f"角向区段 {len(sectors)}/{min_sectors} < {min_sectors}")
    return not errs, "；".join(errs)


def _check_one(model, solid, cell_colors, parts, ob):
    """检查单条义务，返回 (ok, errors, metrics)。任何异常按未满足并带原因返回。"""
    kind, hints, params = ob.get("kind"), ob.get("part_hints") or [], ob.get("params") or {}
    hits, cells = _match(parts, hints)
    errors, metrics = [], {}
    if hints and not hits:
        return False, [f"未找到部位 {'/'.join(hints[:4])}（义务：{ob.get('label')}）"], {}

    if kind == "opening_through":
        ok, detail = pred.wall_opening_status(model, int(params.get("min_height", 2)),
                                              int(params.get("max_bottom_offset", 1)))
        metrics["enclosure"] = [(y, e) for y, _p, e in pred.enclosure_rows(model)]
        return ok, ([] if ok else [detail]), metrics
    if kind == "passages":
        struct = cells or solid
        runs = pred.through_runs(model, struct, "auto", int(params.get("min_height", 2)),
                                 int(params.get("min_lintel", 1)))
        metrics = {"runs": len(runs)}
        need = int(params.get("count", 1))
        return len(runs) >= need, ([] if len(runs) >= need else
                                   [f"独立贯通孔洞 {len(runs)} < {need}（需竖向≥{params.get('min_height', 2)}层且上方有实体）"]), metrics
    if kind == "window_evidence":
        host_hits, host_cells = _match(parts, params.get("host_hints") or [])
        patches = visible_color_patches(cells, host_cells, cell_colors, solid)
        metrics = {"patches": patches}
        need = int(params.get("count", 2))
        return patches >= need, ([] if patches >= need else
                                 [f"可辨外露异色窗块 {patches} < {need}（或改为真实开洞）"]), metrics
    if kind == "crenellated_top":
        host_hits, host_cells = _match(parts, hints) if hints else (parts, _solid_of(parts))
        merged = set(host_cells or solid)
        ok, detail = pred.crenel_status(merged, int(params.get("min_notches", 2)),
                                        int(params.get("min_depth", 1)))
        if not ok:
            attach, extra = pred.top_attachments(parts, host_hits, host_cells or solid)
            if extra:
                ok2, detail2 = pred.crenel_status(host_cells or solid,
                                                  int(params.get("min_notches", 2)),
                                                  int(params.get("min_depth", 1)), extra)
                if ok2:
                    ok, detail = True, ""
                else:
                    detail = f"{detail}；并入顶部附加部位后仍不足（{detail2}）"
        metrics = {"hostVoxels": len(host_cells or solid)}
        return ok, ([] if ok else [detail]), metrics
    if kind in ("sloped_roof", "shell_roof"):
        target = cells if cells else solid
        slopes = len(_slope_cells(model, target))
        metrics["slopeVoxels"] = slopes
        if kind == "sloped_roof":
            need = int(params.get("min_slope", 2))
            return slopes >= need, ([] if slopes >= need else
                                    [f"屋面斜面体素 {slopes} < {need}（平顶/平板不算坡屋顶）"]), metrics
        top_levels = len({max(c[1] for c in target if c[0] == x and c[2] == z)
                          for x, z in {(c[0], c[2]) for c in target}}) if target else 0
        metrics["topLevels"] = top_levels
        ok = slopes >= int(params.get("min_slope", 6)) and top_levels >= int(params.get("min_top_levels", 2))
        return ok, ([] if ok else
                    [f"曲面屋顶不足：斜面体素 {slopes}（需≥{params.get('min_slope', 6)}）、"
                     f"顶高变化层 {top_levels}（需≥{params.get('min_top_levels', 2)}）"]), metrics
    if kind == "interior_void":
        rows = pred.enclosure_rows(model)
        total = sum(e for _y, _p, e in rows)
        top_open = sum(e for y, _p, e in rows if y >= 1)
        metrics = {"enclosed": total, "enclosedAboveBase": top_open}
        need = int(params.get("min_enclosed", 2))
        ok = total >= need and top_open >= int(params.get("min_top_open", 2))
        return ok, ([] if ok else [f"围合内部空腔 {total}（y≥1 层 {top_open}）不足："
                                   f"内院/中空被填实或未围合（需≥{need}）"]), metrics
    if kind == "separate_count":
        need = int(params.get("count", 2))
        use_base = bool(params.get("base_aware"))
        if use_base:
            comps, mode = pred.base_components(cells, need)
            got = len(comps) if mode != "未落地" else 0
            metrics = {"components": got, "mode": mode}
            if mode == "未落地":
                return False, [f"分立足未落地（所有腿/墩最低层不是 y=0）"], metrics
        else:
            comps = pred.components_3d(cells)
            got = len(comps)
            metrics = {"components": got}
        errs = []
        if got < need:
            errs.append(f"独立可数实体块 {got} < {need}（被合并/贴成整块）")
        if params.get("sides") and got >= 2:
            sides_ok, detail = _spans_sides(cells, solid, hits=hits)
            metrics["sides"] = sides_ok
            if not sides_ok:
                errs.append(f"未分居两侧：{detail}")
        if params.get("perimeter"):
            rim_hits, rim_cells = _match(parts, ["轮缘", "轮圈", "圆环", "环", "rim", "ring"])
            if rim_cells:
                ok, detail = perimeter_status(cells, rim_cells, need, need, 0.5)
                metrics["perimeter"] = ok
                if not ok:
                    errs.append(f"沿周分布不足：{detail}")
        return not errs, errs, metrics
    if kind == "paired_sides":
        ref_hits, ref_cells = _match(parts, params.get("ref_hints") or [])
        ok, detail = _spans_sides(cells, solid, ref_cells or None, hits=hits)
        errs = [] if ok else [detail]
        if params.get("grounded") and cells and min(c[1] for c in cells) != 0:
            errs.append("成对部件未落地（最低层不是 y=0）")
        return not errs, errs, {"cells": len(cells)}
    if kind == "below_ref":
        ref_hits, ref_cells = _match(parts, params.get("ref_hints") or ["头部", "头", "head"])
        if not ref_cells:
            return False, ["未找到参照部位（如头部）"], {}
        ok, detail = below_status(cells, ref_cells, float(params.get("min_gap", 0.5)))
        return ok, ([] if ok else [detail]), {"cells": len(cells)}
    if kind == "raised_above":
        ref_hits, ref_cells = _match(parts, params.get("ref_hints") or [])
        if not ref_cells:
            return False, ["未找到参照部位"], {}
        ok, detail = raised_status(cells, ref_cells, int(params.get("min_gap", 1)))
        return ok, ([] if ok else [detail]), {"cells": len(cells)}
    if kind == "extends_beyond":
        ref_hits, ref_cells = _match(parts, params.get("ref_hints") or [])
        if not ref_cells:
            return False, ["未找到参照部位"], {}
        ok, detail = extends_status(cells, ref_cells, params.get("axis", "xz"),
                                         int(params.get("min_overhang", 1)))
        return ok, ([] if ok else [detail]), {"cells": len(cells)}
    if kind == "span_min":
        got = _span_any(cells or solid, params.get("axis", "xz"))
        need = int(params.get("min", 2))
        return got >= need, ([] if got >= need else [f"跨度 {got} < {need}（轴 {params.get('axis')}）"]), {"span": got}
    if kind == "splay":
        ok, detail = splay_status(cells, float(params.get("min_drift", 0.5)))
        return ok, ([] if ok else [detail]), {"cells": len(cells)}
    if kind == "levels":
        if params.get("storeys"):
            ok, detail, counts = pred.storeys_status(solid, int(params.get("min_levels", 2)), 4)
            return ok, ([] if ok else [detail]), {"layers": len(counts)}
        ok, detail = pred.levels_status(cells or solid, int(params.get("min_levels", 2)),
                                        int(params.get("min_span", 2)))
        return ok, ([] if ok else [detail]), {"cells": len(cells or solid)}
    if kind == "tiered":
        counts = {}
        for _x, y, _z in solid:
            counts[y] = counts.get(y, 0) + 1
        got = len(set(counts.values()))
        need = int(params.get("min_levels", 3))
        return got >= need, ([] if got >= need else
                             [f"各层截面尺寸档位 {got} < {need}（等宽直柱/无逐层收分）"]), {"tiers": got}
    if kind == "taper":
        target = cells if cells else solid
        ok, detail = taper_status(target, int(params.get("min_length", 5)),
                                       float(params.get("min_elongation", 1.5)),
                                       float(params.get("max_end_ratio", 0.85)))
        return ok, ([] if ok else [detail]), {"cells": len(target)}
    if kind == "thin_plate":
        ok, detail = thin_status(cells, int(params.get("min_span", 2)),
                                      int(params.get("max_thickness", 2)))
        return ok, ([] if ok else [detail]), {"cells": len(cells)}
    if kind == "grounded":
        target = cells or solid
        ok = bool(target) and min(c[1] for c in target) == 0
        return ok, ([] if ok else ["未落到 y=0 地面（悬空）"]), {"minY": min((c[1] for c in target), default=None)}
    if kind == "color_region":
        target = cells if cells else solid
        chars = params.get("color_chars") or []
        if not chars:
            patches = visible_color_patches(target, solid - target, cell_colors, solid)
            need = int(params.get("count", 2))
            return patches >= need, ([] if patches >= need else
                                     [f"与宿主异色的外露块 {patches} < {need}"]), {"patches": patches}
        ok, detail, ratio = color_ratio_status(target, chars, cell_colors, solid,
                                                    float(params.get("min_ratio", 0.35)))
        return ok, ([] if ok else [detail]), {"ratio": round(ratio, 3), "cells": len(target)}
    if kind == "radial_spokes":
        from .radial_metrics import spokes_status
        _ring_hits, ring_cells = _match(parts, params.get("ring_hints") or [
            "轮缘", "轮圈", "圆环", "环", "rim", "ring"])
        ok, spe_errs, spe_metrics = spokes_status(
            cells, ring_cells, int(params.get("min_count", 4)),
            float(params.get("min_reach_ratio", 0.5)))
        return ok, spe_errs, spe_metrics
    return False, [f"未知义务类型 {kind}"], {}


def _solid_of(parts):
    cells = set()
    for p in parts or []:
        cells |= pred.part_cells(p)
    return cells


def check_obligations(model, assignment, parts, obligations):
    """对模型执行全部义务检查，返回结构化结果（不抛异常；异常记为该义务未满足）。"""
    model = model if isinstance(model, dict) else {}
    plist = list(parts or model.get("parts") or [])
    solid = pred.model_solid(model)
    cell_colors = pred.model_colors(model)
    results = []
    for ob in obligations or []:
        try:
            ok, errors, metrics = _check_one(model, solid, cell_colors, plist, ob)
        except Exception as exc:  # noqa: BLE001 - 单条检查异常不拖垮整轮
            ok, errors, metrics = False, [f"义务检查异常：{type(exc).__name__}: {exc}"], {}
        results.append({"id": ob.get("id"), "kind": ob.get("kind"), "label": ob.get("label"),
                        "hard": bool(ob.get("hard", True)), "ok": bool(ok),
                        "errors": [str(e) for e in errors
                                   if e not in ("", "None", "空")][:6],
                        "metrics": metrics, "instruction": ob.get("instruction")})
    failed = [r for r in results if not r["ok"]]
    hard_failed = [r for r in failed if r["hard"]]
    return {
        "ok": not hard_failed,
        "passed": len(results) - len(failed),
        "total": len(results),
        "results": results,
        "failed_ids": [r["id"] for r in failed],
        "hard_failed_ids": [r["id"] for r in hard_failed],
    }
