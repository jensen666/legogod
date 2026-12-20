# -*- coding: utf-8 -*-
"""层数上限对照实验（14 层 vs 32 层）的离线对比分析（只读产物，不调模型）。

输入两轮真实 E2E 目录（同题、同模型、同模式、唯一变量 LEGOGOD_MAX_LAYERS），
输出逐题指标、配对差异与汇总（JSON + Markdown）。只做描述性对照，不做显著性宣称。

用法：
    python -m tools.layer_cap_compare \
        --arm14 artifacts/e2e-20/20261220-layer-cap-14 \
        --arm32 artifacts/e2e-20/20261220-layer-cap-32 \
        --out artifacts/e2e-20/20261220-layer-cap-analysis
"""
from __future__ import annotations

import argparse
import glob
import json
import math
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from legogod import scale_shape  # noqa: E402
from tools.e2e_assert_mode20 import (  # noqa: E402
    _components_3d, _components_xz, _centroid, _ring_plane, _slope_cells_in,
    _sub_cells, _top_peak_clusters, _part_cells_by_pattern,
)

CASES = ("M16", "M17", "M18")
MODES = ("fast", "fidelity")
CASE_NAMES = {"M16": "埃菲尔铁塔", "M17": "悉尼歌剧院", "M18": "游乐摩天轮"}


def _load(path):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return None


def _evidence(round_dir, case, mode, run_id):
    """按 runId 精确取该例交付的 model/solution；取不到再宽松回退（标注来源）。"""
    evid = os.path.join(round_dir, case, mode, "evidence")
    out = {"model": None, "solution": None, "modelPath": None, "solutionPath": None}

    def pick(prefix):
        files = sorted(glob.glob(os.path.join(evid, prefix + "*.json")))
        if run_id:
            exact = [f for f in files if os.path.basename(f).endswith("_%s.json" % run_id)]
            if exact:
                return exact[-1]
        return files[-1] if files else None

    mp = pick("model_")
    sp = pick("solution_")
    if mp:
        out["modelPath"] = mp
        out["model"] = _load(mp)
    if sp:
        out["solutionPath"] = sp
        out["solution"] = _load(sp)
    return out


def _layer_counts(model):
    """逐层实体格数 -> {y: 数量}；只认 rows/cells 中真实实体。"""
    cells = scale_shape.model_cells(model)
    counts = {}
    for (_x, y, _z) in cells:
        counts[y] = counts.get(y, 0) + 1
    return counts


def _m16_shape(model):
    """埃菲尔铁塔专项几何度量（与冻结断言同口径的数值化）。"""
    hits_legs, legs = _part_cells_by_pattern(model, ("塔腿", "腿", "leg"))
    hits_plat, plat = _part_cells_by_pattern(model, ("平台", "观景台", "platform"))
    hits_tower, tower = _part_cells_by_pattern(model, ("塔身", "塔体", "tower"))
    hits_ant, ant = _part_cells_by_pattern(model, ("天线", "antenna"))
    structure_patterns = ("塔腿", "腿", "leg", "塔身", "塔体", "tower",
                          "平台", "观景台", "platform", "桁架", "truss")
    _hits_s, structure = _part_cells_by_pattern(model, structure_patterns)
    solid = scale_shape.model_cells(model)
    out = {"legClusters": 0, "legsSplayAvg": None, "platformBands": 0,
           "tieredLevels": 0, "centerVoidEmpty": None,
           "antennaAbovePlatformY": None, "platformYLevels": [],
           "towerYLevels": 0, "legsVoxels": len(legs), "structureVoxels": len(structure)}
    out["tieredLevels"] = len({v for v in _layer_counts(model).values() if v})
    comps = _components_xz(legs) if legs else []
    out["legClusters"] = len(comps)
    if comps and structure:
        center = _centroid(structure)
        drifts = []
        for comp in comps:
            sub = _sub_cells(legs, comp)
            ys = sorted({c[1] for c in sub})
            if len(ys) < 2:
                drifts.append(0.0)
                continue
            bottom = [c for c in sub if c[1] == ys[0]]
            top = [c for c in sub if c[1] == ys[-1]]
            db = sum(math.hypot(c[0] - center[0], c[2] - center[2]) for c in bottom) / len(bottom)
            dt = sum(math.hypot(c[0] - center[0], c[2] - center[2]) for c in top) / len(top)
            drifts.append(db - dt)
        out["legsSplayAvg"] = round(sum(drifts) / len(drifts), 2)

    def _bands(cells):
        ys = []
        for y in sorted({c[1] for c in cells}):
            plane = {c for c in cells if c[1] == y}
            if max(max(c[0] for c in plane) - min(c[0] for c in plane) + 1,
                   max(c[2] for c in plane) - min(c[2] for c in plane) + 1) >= 2:
                ys.append(y)
        bands = []
        for y in ys:
            if bands and y == bands[-1][-1] + 1:
                bands[-1].append(y)
            else:
                bands.append([y])
        return bands, ys

    bands, plat_ys = _bands(plat)
    out["platformBands"] = len(bands)
    out["platformYLevels"] = plat_ys
    out["towerYLevels"] = len({c[1] for c in tower})
    if ant and plat:
        out["antennaAbovePlatformY"] = max(c[1] for c in ant) - max(c[1] for c in plat)
    if structure:
        xs = [c[0] for c in structure]; ys = [c[1] for c in structure]; zs = [c[2] for c in structure]
        x0, x1, y0, y1, z0, z1 = min(xs), max(xs), min(ys), max(ys), min(zs), max(zs)
        w, d = x1 - x0 + 1, z1 - z0 + 1
        cx_lo, cx_hi = x0 + (w + 2) // 3, x1 - (w + 2) // 3
        cz_lo, cz_hi = z0 + (d + 2) // 3, z1 - (d + 2) // 3
        if cx_lo <= cx_hi and cz_lo <= cz_hi:
            out["centerVoidEmpty"] = sum(
                1 for y in range(y0, y1 + 1) for x in range(cx_lo, cx_hi + 1)
                for z in range(cz_lo, cz_hi + 1) if (x, y, z) not in solid)
    return out


def _m17_shape(model):
    """悉尼歌剧院专项几何度量：屋顶高点簇/斜面/高度层次。"""
    hits_roof, roof = _part_cells_by_pattern(model, ("屋顶", "壳体", "贝壳", "shell", "roof"))
    hits_base, base = _part_cells_by_pattern(model, ("基座", "底座", "base", "podium"))
    hits_glass, glass = _part_cells_by_pattern(
        model, ("幕墙", "玻璃", "curtain", "glass", "facade"))
    out = {"roofParts": len(hits_roof), "roofComponents": 0, "roofPeakClusters": 0,
           "roofTopHeights": [], "roofSlopeCells": 0, "roofYspan": 0,
           "roofAbovePodiumY": None, "baseVoxels": len(base), "glassVoxels": len(glass)}
    if roof:
        peaks = _top_peak_clusters(roof)
        out["roofComponents"] = len(_components_3d(roof))
        out["roofPeakClusters"] = len(peaks)
        out["roofTopHeights"] = sorted({int(h) for _comp, h in peaks})
        out["roofSlopeCells"] = len(_slope_cells_in(model, roof))
        ys = [c[1] for c in roof]
        out["roofYspan"] = max(ys) - min(ys) + 1
        if base:
            out["roofAbovePodiumY"] = max(ys) - max(c[1] for c in base)
    return out


def _m18_shape(model):
    """游乐摩天轮专项几何度量：轮径/圆环/辐条/吊舱沿周分布。"""
    hits_rim, rim = _part_cells_by_pattern(model, ("轮缘", "轮圈", "圆环", "环", "rim", "ring"))
    hits_sp, spokes = _part_cells_by_pattern(model, ("辐条", "轮辐", "spoke"))
    hits_gon, gons = _part_cells_by_pattern(model, ("吊舱", "舱", "gondola", "cabin"))
    hits_sup, sup = _part_cells_by_pattern(model, ("支架", "支撑", "support", "frame"))
    hits_base, base = _part_cells_by_pattern(model, ("底座", "基座", "base"))
    out = {"rimVoxels": len(rim), "rimRadius": None, "wheelW": None, "wheelH": None,
           "wheelPlane": None, "ringSectors": 0, "ringRadialCV": None,
           "ringInnerRatio": None, "spokeVoxels": len(spokes),
           "spokeDirections": 0, "spokeReach": [], "gondolaComponents": 0,
           "gondolaOnRim": 0, "gondolaSectors": 0, "supportComponents": 0,
           "baseVoxels": len(base)}
    if not rim:
        return out
    a1, a2 = _ring_plane(rim)
    out["wheelPlane"] = "xyz"[a1] + "xyz"[a2]
    out["wheelW"] = max(c[a1] for c in rim) - min(c[a1] for c in rim) + 1
    out["wheelH"] = max(c[a2] for c in rim) - min(c[a2] for c in rim) + 1
    center = _centroid(rim)
    radius = max(math.hypot(c[a1] - center[a1], c[a2] - center[a2]) for c in rim)
    out["rimRadius"] = round(radius, 2)
    sectors, radii = set(), []
    for c in rim:
        dx, dy = c[a1] - center[a1], c[a2] - center[a2]
        radii.append(math.hypot(dx, dy))
        sectors.add(int(((math.degrees(math.atan2(dy, dx)) + 360.0) % 360.0) // 45))
    out["ringSectors"] = len(sectors)
    mean_r = sum(radii) / len(radii)
    if mean_r > 0:
        cv = (sum((r - mean_r) ** 2 for r in radii) / len(radii)) ** 0.5 / mean_r
        out["ringRadialCV"] = round(cv, 3)
        out["ringInnerRatio"] = round(
            sum(1 for r in radii if r < 0.5 * mean_r) / float(len(radii)), 3)
    spoke_only = set(spokes) - set(rim)
    reach = [0.0] * 8
    for c in spoke_only:
        ang = math.degrees(math.atan2(c[a2] - center[a2], c[a1] - center[a1])) % 360.0
        b = int(ang // 45.0) % 8
        reach[b] = max(reach[b], math.hypot(c[a1] - center[a1], c[a2] - center[a2]))
    out["spokeReach"] = [round(v, 1) for v in reach]
    out["spokeDirections"] = sum(1 for v in reach if v >= 0.5 * radius)
    comps = _components_3d(gons) if gons else []
    out["gondolaComponents"] = len(comps)
    gon_sectors = set()
    on_rim = 0
    for comp in comps:
        cc = _centroid(comp)
        dist = math.hypot(cc[a1] - center[a1], cc[a2] - center[a2])
        if dist >= 0.5 * radius:
            on_rim += 1
            ang = math.degrees(math.atan2(cc[a2] - center[a2], cc[a1] - center[a1])) % 360.0
            gon_sectors.add(int(ang // 45.0) % 8)
    out["gondolaOnRim"] = on_rim
    out["gondolaSectors"] = len(gon_sectors)
    out["supportComponents"] = len(_components_xz(sup)) if sup else 0
    return out


def _shape_of(case, model):
    try:
        if model is None:
            return {}
        if case == "M16":
            return _m16_shape(model)
        if case == "M17":
            return _m17_shape(model)
        if case == "M18":
            return _m18_shape(model)
    except Exception as exc:  # noqa: BLE001 - 分析失败如实记录，不阻断其他题
        return {"error": "%s: %s" % (type(exc).__name__, exc)}
    return {}


def _row(round_dir, arm, case, mode):
    """单题单臂全部指标。缺失记录时也返回可比对的行（status=missing）。"""
    rec_path = os.path.join(round_dir, case, mode, "%s.json" % case)
    rec = _load(rec_path)
    row = {"arm": arm, "case": case, "name": CASE_NAMES.get(case), "mode": mode,
           "round": os.path.basename(os.path.normpath(round_dir)),
           "recordPath": rec_path if rec else None}
    if not isinstance(rec, dict):
        row.update({"status": "missing", "outcome": None, "taskOk": False,
                    "assertOk": False, "failure": "无单题记录", "shape": {}})
        return row
    rr = rec.get("runRecord") if isinstance(rec.get("runRecord"), dict) else {}
    result = rec.get("result") if isinstance(rec.get("result"), dict) else {}
    am = rec.get("assertion") if isinstance(rec.get("assertion"), dict) else {}
    met = am.get("metrics") if isinstance(am.get("metrics"), dict) else {}
    run_id = rec.get("runId") or result.get("run_id") or rr.get("runId")
    ev = _evidence(round_dir, case, mode, run_id)
    model, solution = ev["model"], ev["solution"]
    shape_m = scale_shape.metrics(model) if model else None
    counts = _layer_counts(model) if model else {}
    grid = (model or {}).get("grid") or {}
    layers_planned = len((model or {}).get("layers") or [])
    scale_plan = rr.get("scalePlan") if isinstance(rr.get("scalePlan"), dict) else {}
    if not scale_plan:
        scale_plan = result.get("scalePlan") if isinstance(result.get("scalePlan"), dict) else {}
    usage = rr.get("usage") if isinstance(rr.get("usage"), dict) else {}
    if not usage:
        usage = result.get("usage") if isinstance(result.get("usage"), dict) else {}
    failure = rec.get("failure") or rr.get("failure") or result.get("failure")
    aerrs = met.get("assertion_errors") or []
    fchecks = met.get("feature_checks") or []
    review = met.get("review_overall")
    if review is None:
        review = (result.get("review") or {}).get("scores", {}).get("overall")
    row.update({
        "status": rec.get("status"), "outcome": rec.get("outcome") or met.get("outcome"),
        "taskOk": bool(rec.get("taskOk")), "assertOk": bool(rec.get("assertOk")),
        "elapsedS": rec.get("elapsedFinal") or rec.get("elapsedS") or rr.get("elapsedS"),
        "runId": run_id, "jobId": rec.get("job_id"), "failure": failure,
        "error": rec.get("error") or rr.get("error") or result.get("error"),
        "assertionErrors": aerrs,
        "target": met.get("target_blocks"),
        "bricks": met.get("bricks") if met.get("bricks") is not None else None,
        "bricksRatio": met.get("bricks_ratio"),
        "targetBand": (met.get("target_band") or {}).get("status"),
        "reviewOverall": review, "reviewFlag": met.get("review_flag") or rec.get("reviewFlag"),
        "drawRequests": met.get("draw_requests"),
        "parts": met.get("parts"), "solidParts": met.get("solid_parts"),
        "colors": met.get("colors"), "ops": met.get("ops"),
        "featureChecks": [{"name": c.get("name"), "ok": c.get("ok"),
                           "errors": c.get("errors") or []} for c in fchecks],
        "featureFailed": [c.get("name") for c in fchecks if c.get("ok") is False],
        "layerCap": scale_plan.get("layerCap"),
        "plannedGrid": scale_plan.get("plannedGrid"),
        "planGrid": scale_plan.get("planGrid"),
        "plannedAspect": scale_plan.get("aspect"),
        "subjectParts": (scale_plan.get("subject") or {}).get("mainParts"),
        "plannedVoxels": scale_plan.get("plannedVoxels"),
        "cost": usage.get("listCost"), "costKnown": usage.get("costKnown"),
        "requests": usage.get("requests"), "totalTokens": usage.get("totalTokens"),
        "grid": {"w": grid.get("w"), "d": grid.get("d"), "layers": layers_planned},
        "layers": layers_planned,
        "layersUsed": len({c[1] for c in scale_shape.model_cells(model)}) if model else None,
        "layerCellCounts": [counts[y] for y in sorted(counts)] if counts else [],
        "tieredLevels": len({v for v in counts.values() if v}) if counts else None,
        "voxels": int((model or {}).get("totalVoxels") or 0) if model else met.get("voxels"),
        "bricksFromSolution": len((solution or {}).get("steps") or []) if solution else None,
        "bbox": (shape_m or {}).get("bbox"),
        "bboxFill": (shape_m or {}).get("fill"),
        "heightRatio": (shape_m or {}).get("vertical"),
        "elongation": (shape_m or {}).get("elongation"),
        "maxLayerArea": (shape_m or {}).get("maxLayerArea"),
        "shape": _shape_of(case, model),
        "modelPath": ev["modelPath"], "solutionPath": ev["solutionPath"],
    })
    if row["bricks"] is None and row["bricksFromSolution"] is not None:
        row["bricks"] = row["bricksFromSolution"]
        if row["target"]:
            row["bricksRatio"] = round(row["bricks"] / float(row["target"]), 4)
    return row


def collect(round_dir, arm):
    rows = []
    for case in CASES:
        for mode in MODES:
            rows.append(_row(round_dir, arm, case, mode))
    return rows


def _mean(vals):
    vals = [v for v in vals if isinstance(v, (int, float))]
    return round(sum(vals) / float(len(vals)), 3) if vals else None


def summarize(rows):
    out = {"tasks": len(rows), "delivered": sum(1 for r in rows if r.get("taskOk")),
           "assertOk": sum(1 for r in rows if r.get("assertOk")),
           "withBricks": sum(1 for r in rows if r.get("bricks") is not None),
           "bandHit": sum(1 for r in rows if r.get("targetBand") == "hit")}
    by_mode = {}
    for mode in MODES:
        sub = [r for r in rows if r["mode"] == mode]
        by_mode[mode] = {
            "tasks": len(sub),
            "delivered": sum(1 for r in sub if r.get("taskOk")),
            "assertOk": sum(1 for r in sub if r.get("assertOk")),
            "bandHit": sum(1 for r in sub if r.get("targetBand") == "hit"),
            "maxLayers": max((r.get("layers") or 0 for r in sub), default=None),
            "layersOver14": sum(1 for r in sub if (r.get("layers") or 0) > 14),
            "meanLayers": _mean([r.get("layers") for r in sub]),
            "meanHeightRatio": _mean([r.get("heightRatio") for r in sub]),
            "meanBricksRatio": _mean([r.get("bricksRatio") for r in sub]),
            "reviewScored": sum(1 for r in sub if r.get("reviewOverall") is not None),
            "meanReview": _mean([r.get("reviewOverall") for r in sub]),
            "costSum": round(sum(r["cost"] for r in sub if r.get("cost") is not None), 6)
                       if any(r.get("cost") is not None for r in sub) else None,
            "elapsedSum": round(sum(r["elapsedS"] for r in sub if r.get("elapsedS")), 1)
                          if any(r.get("elapsedS") for r in sub) else None,
            "elapsedMedian": _median([r.get("elapsedS") for r in sub]),
        }
    out["byMode"] = by_mode
    out["overall"] = {
        "delivered": out["delivered"], "assertOk": out["assertOk"],
        "assertRate": round(out["assertOk"] / float(len(rows)), 4) if rows else None,
        "bandHit": out["bandHit"],
        "layerCaps": sorted({r.get("layerCap") for r in rows
                             if r.get("layerCap") is not None}),
        "maxLayers": max((r.get("layers") or 0 for r in rows), default=None),
        "maxPlannedLayers": max((((r.get("plannedGrid") or {}).get("layers")) or 0
                                 for r in rows), default=None),
        "layersOver14": sum(1 for r in rows if (r.get("layers") or 0) > 14),
        "meanHeightRatio": _mean([r.get("heightRatio") for r in rows]),
        "meanBricksRatio": _mean([r.get("bricksRatio") for r in rows]),
        "costSum": round(sum(r["cost"] for r in rows if r.get("cost") is not None), 6)
                   if any(r.get("cost") is not None for r in rows) else None,
        "elapsedSum": round(sum(r["elapsedS"] for r in rows if r.get("elapsedS")), 1)
                      if any(r.get("elapsedS") for r in rows) else None,
        "elapsedMedian": _median([r.get("elapsedS") for r in rows]),
    }
    return out


def _median(vals):
    vals = sorted(v for v in vals if isinstance(v, (int, float)))
    if not vals:
        return None
    n = len(vals)
    return vals[n // 2] if n % 2 else round((vals[n // 2 - 1] + vals[n // 2]) / 2.0, 1)


def _short_grid(g):
    if not g:
        return "-"
    return "%s×%s×%s" % (g.get("w"), g.get("d"), g.get("layers"))


def _clip(text, n=120):
    text = str(text or "").replace("\n", " ")
    return text if len(text) <= n else text[:n - 1] + "…"


def build_markdown(rows14, rows32, sum14, sum32):
    lines = ["# 层数上限 14 vs 32：逐题指标（自动汇总）", "",
             "> 由 `tools.layer_cap_compare` 从两轮真实 E2E 记录与最终产物生成；"
             "只做描述性对照。", ""]
    for mode in MODES:
        lines += ["## %s" % mode, "",
                  "| 题 | 臂 | 网格×层 | 规划 | 块/目标（比） | 断言 | 评审 | 层数 | 高宽比 | 耗时s | 费用 | 主要几何 |",
                  "|---|---|---|---|---|---|---|---|---|---|---|---|"]
        for case in CASES:
            for arm, rows in (("14", rows14), ("32", rows32)):
                r = next((x for x in rows if x["case"] == case and x["mode"] == mode), None)
                if not r:
                    continue
                sh = r.get("shape") or {}
                if case == "M16":
                    geom = ("腿簇%s/外张%s/平台带%s/梯度%s/中空%s" % (
                        sh.get("legClusters"), sh.get("legsSplayAvg"),
                        sh.get("platformBands"), sh.get("tieredLevels"),
                        sh.get("centerVoidEmpty")))
                elif case == "M17":
                    geom = ("屋顶高点簇%s/斜面%s/顶高档%s/组件%s/高出基座%s" % (
                        sh.get("roofPeakClusters"), sh.get("roofSlopeCells"),
                        len(sh.get("roofTopHeights") or []), sh.get("roofComponents"),
                        sh.get("roofAbovePodiumY")))
                else:
                    geom = ("轮径%s×%s/扇区%s/CV%s/辐条%s向/吊舱%s块·%s区" % (
                        sh.get("wheelW"), sh.get("wheelH"), sh.get("ringSectors"),
                        sh.get("ringRadialCV"), sh.get("spokeDirections"),
                        sh.get("gondolaComponents"), sh.get("gondolaSectors")))
                ratio = r.get("bricksRatio")
                ratio_txt = ("%s/%s（%s）" % (r.get("bricks"), r.get("target"), ratio)
                             if r.get("bricks") is not None else "-")
                lines.append("| %s %s | %s | %s | %s | %s | %s | %s | %s | %s | %s | %s | %s |"
                             % (case, CASE_NAMES.get(case, ""), arm,
                                _short_grid(r.get("grid")),
                                _short_grid(r.get("plannedGrid")),
                                ratio_txt,
                                "✅" if r.get("assertOk") else "❌",
                                r.get("reviewOverall") if r.get("reviewOverall") is not None else "-",
                                r.get("layers") if r.get("layers") is not None else "-",
                                r.get("heightRatio") if r.get("heightRatio") is not None else "-",
                                r.get("elapsedS") if r.get("elapsedS") is not None else "-",
                                ("%.4f" % r["cost"]) if r.get("cost") is not None else "-",
                                geom))
        lines.append("")
        lines.append("逐题失败/未过项：")
        for arm, rows in (("14", rows14), ("32", rows32)):
            for case in CASES:
                r = next((x for x in rows if x["case"] == case and x["mode"] == mode), None)
                if not r:
                    continue
                bad = []
                if not r.get("taskOk"):
                    bad.append("未交付：" + _clip(r.get("failure") or r.get("error") or "原因未知"))
                for e in (r.get("assertionErrors") or []):
                    bad.append(_clip(e))
                if bad:
                    lines.append("- %s %s（%s）：%s" % (case, arm, r.get("outcome"), "；".join(bad)))
        lines.append("")
    lines += ["## 两臂汇总", "",
              "| 指标 | 14 层 | 32 层 |", "|---|---|---|"]
    for label, key in (("生效层数上限（逐题回填）", "layerCaps"),
                       ("任务交付", "delivered"), ("断言通过", "assertOk"),
                       ("目标区间命中", "bandHit"), ("最大层数", "maxLayers"),
                       ("最大规划层数", "maxPlannedLayers"),
                       (">14层题数", "layersOver14"), ("平均高宽比", "meanHeightRatio"),
                       ("平均块数比", "meanBricksRatio"), ("总费用", "costSum"),
                       ("总耗时s", "elapsedSum"), ("中位耗时s", "elapsedMedian")):
        lines.append("| %s | %s | %s |" % (label, sum14["overall"].get(key), sum32["overall"].get(key)))
    lines.append("")
    return "\n".join(lines) + "\n"


def main(argv=None):
    ap = argparse.ArgumentParser(description="层数上限 14 vs 32 离线对照")
    ap.add_argument("--arm14", required=True)
    ap.add_argument("--arm32", required=True)
    ap.add_argument("--out", default=None)
    args = ap.parse_args(argv)
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except (AttributeError, ValueError):
        pass
    a14, a32 = os.path.abspath(args.arm14), os.path.abspath(args.arm32)
    rows14, rows32 = collect(a14, "14"), collect(a32, "32")
    sum14, sum32 = summarize(rows14), summarize(rows32)
    env14, env32 = _load(os.path.join(a14, "environment.json")) or {}, _load(os.path.join(a32, "environment.json")) or {}
    report = {
        "generatedBy": "tools.layer_cap_compare",
        "arm14": {"round": a14, "environment": {
            "label": env14.get("label"), "layerCap": env14.get("layerCap"),
            "scaleDetail": env14.get("scaleDetail"), "modelConfigured": env14.get("modelConfigured"),
            "cases": env14.get("cases"), "modes": env14.get("modes"),
            "concurrency": env14.get("concurrency"), "timeoutS": env14.get("timeoutS"),
            "startedAt": env14.get("startedAt"), "finishedAt": env14.get("finishedAt")}},
        "arm32": {"round": a32, "environment": {
            "label": env32.get("label"), "layerCap": env32.get("layerCap"),
            "scaleDetail": env32.get("scaleDetail"), "modelConfigured": env32.get("modelConfigured"),
            "cases": env32.get("cases"), "modes": env32.get("modes"),
            "concurrency": env32.get("concurrency"), "timeoutS": env32.get("timeoutS"),
            "startedAt": env32.get("startedAt"), "finishedAt": env32.get("finishedAt")}},
        "summary14": sum14, "summary32": sum32,
        "rows14": rows14, "rows32": rows32,
    }
    if args.out:
        os.makedirs(args.out, exist_ok=True)
        with open(os.path.join(args.out, "compare.json"), "w", encoding="utf-8") as f:
            json.dump(report, f, ensure_ascii=False, indent=2)
        md = build_markdown(rows14, rows32, sum14, sum32)
        with open(os.path.join(args.out, "compare-tables.md"), "w", encoding="utf-8") as f:
            f.write(md)
        print("已写出：%s" % os.path.join(args.out, "compare.json"))
        print("已写出：%s" % os.path.join(args.out, "compare-tables.md"))
    print(json.dumps({"summary14": sum14["overall"], "summary32": sum32["overall"]},
                     ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
