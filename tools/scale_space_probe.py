# -*- coding: utf-8 -*-
"""空间利用率实测探针（需求 §三.2「先验证现有上限内的空间利用」）。

目的：在**不改任何上限**的前提下，量化已交付方案对现有网格上限
（MAX_WD × MAX_WD × MAX_LAYERS）的实际占用，回答两个问题：

  1. 纵向层数上限（当前默认 32；可用 LEGOGOD_MAX_LAYERS=14 回退旧基线）是否真的在限制造型？
     - 若绝大多数高耸主体都没有用满层数 → 瓶颈不在纵向容量，而在分配；
     - 若层数普遍顶到上限、且 x/y 方向仍有大量余量 → 才是「单轴受限」的真瓶颈。
  2. 现有上限内的空间到底被用掉了多少？
     - bbox 填充率（实体占自身包围盒）：低说明造型被压扁/留白过大；
     - 内部填充率（六面被包裹的不可见体素占比）：高说明在堆不可见填充凑体量；
     - x/y 跨度 vs MAX_WD：横向余量。

用法：
    python -m tools.scale_space_probe --round artifacts/e2e-20/20261218-scale-new
    python -m tools.scale_space_probe --round <dir> --json out.json
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from legogod.geometry import interior_cells  # noqa: E402
from legogod.prompts import MAX_LAYERS, MAX_WD  # noqa: E402
from legogod import scale_plan  # noqa: E402

MODEL_RE = re.compile(r"model_.*_r(\d+)_([0-9a-f]{6,})\.json$")


def _model_cells(model):
    """模型实体格集合 {(x, y, z)}。"""
    cells = set()
    for layer in (model or {}).get("layers") or []:
        y = layer.get("y")
        rows = layer.get("rows") or []
        for z, row in enumerate(rows):
            for x, ch in enumerate(row):
                if ch and ch != "." and ch != " ":
                    cells.add((x, y, z))
    return cells


def _metrics_for(path, model):
    cells = _model_cells(model)
    if not cells:
        return None
    xs = [c[0] for c in cells]
    ys = [c[1] for c in cells]
    zs = [c[2] for c in cells]
    bbox = (max(xs) - min(xs) + 1) * (max(ys) - min(ys) + 1) * (max(zs) - min(zs) + 1)
    grid = (model or {}).get("grid") or {}
    gw = int(grid.get("w") or 0)
    gd = int(grid.get("d") or 0)
    try:
        interior = len(interior_cells(model))
    except Exception:  # noqa: BLE001
        interior = None
    layers_used = len({c[1] for c in cells})
    z_span = max(zs) - min(zs) + 1
    x_span = max(xs) - min(xs) + 1
    y_span = max(ys) - min(ys) + 1
    foot = max(x_span, y_span)
    # 底面占比：最底层实体格数 / 各层最大实体格数（底座膨胀的观测量）
    per_layer = {}
    for (x, y, z) in cells:
        per_layer[y] = per_layer.get(y, 0) + 1
    base_area = per_layer.get(min(per_layer), 0)
    max_area = max(per_layer.values()) if per_layer else 0
    # 层片集中度：处在「宽板层」（面积 ≥ 最大层面积的 60%）里的体素占比。
    # 高耸主体应当主要由细腿/窄层构成；该值过高说明体量被摊成一层层宽板
    # （实测：上一轮新版的「婚礼蛋糕式铁塔」与「实心圆盘」都明显偏高）。
    slab_layers = {y for y, a in per_layer.items() if a >= 0.6 * max_area}
    slab_voxels = sum(a for y, a in per_layer.items() if y in slab_layers)
    return {
        "file": path.name,
        "voxels": len(cells),
        "layersUsed": layers_used,
        "layerCap": MAX_LAYERS,
        "layersAtCap": layers_used >= MAX_LAYERS,
        "xSpan": x_span,
        "ySpan": y_span,
        "zSpan": z_span,
        # 高耸度：层数 / 水平最大跨度（>1 = 高于宽）
        "heightRatio": round(layers_used / float(foot), 4) if foot else None,
        # 底座膨胀：底层面积 / 最厚一层面积（1 = 底座与主体同宽）
        "baseRatio": round(base_area / float(max_area), 4) if max_area else None,
        # 层片集中度：宽板层里的体素占比
        "slabShare": round(slab_voxels / float(len(cells)), 4) if cells else None,
        "maxLayerArea": max_area,
        "wdCap": MAX_WD,
        "wdUsedRatio": round(x_span / float(MAX_WD), 3),
        "gridW": gw or None,
        "gridD": gd or None,
        "gridCapacity": (gw * gd * (len((model or {}).get("layers") or []))) if gw and gd else None,
        "bboxFill": round(len(cells) / float(bbox), 4) if bbox else None,
        "interiorCells": interior,
        "interiorRatio": round(interior / float(len(cells)), 4) if interior is not None else None,
    }


def _median(values):
    vals = sorted(v for v in values if v is not None)
    if not vals:
        return None
    mid = len(vals) // 2
    if len(vals) % 2:
        return vals[mid]
    return round((vals[mid - 1] + vals[mid]) / 2.0, 4)


def scan(round_dir):
    root = Path(round_dir)
    rows = []
    for path in sorted(root.rglob("model_*.json")):
        if "evidence" not in path.parts:
            continue
        try:
            model = json.loads(path.read_text(encoding="utf-8"))
        except Exception:  # noqa: BLE001
            continue
        if not isinstance(model, dict) or not (model.get("layers") or []):
            continue
        m = _metrics_for(path, model)
        if not m:
            continue
        rel = path.relative_to(root).parts
        m["case"] = rel[0] if rel else None
        m["mode"] = rel[1] if len(rel) > 1 else None
        rows.append(m)
    return rows


def summarize(rows):
    tall_like = [r for r in rows if r["layersUsed"] >= 8]
    out = {
        "models": len(rows),
        "cases": sorted({r["case"] for r in rows if r["case"]}),
        "layerCap": MAX_LAYERS,
        "wdCap": MAX_WD,
        "atLayerCap": sum(1 for r in rows if r["layersAtCap"]),
        "atLayerCapRatio": round(sum(1 for r in rows if r["layersAtCap"]) / float(len(rows)), 4) if rows else None,
        "tallLikeModels": len(tall_like),
        "tallLikeAtLayerCap": sum(1 for r in tall_like if r["layersAtCap"]),
        "medianLayers": _median([r["layersUsed"] for r in rows]),
        "medianVoxels": _median([r["voxels"] for r in rows]),
        "medianBboxFill": _median([r["bboxFill"] for r in rows]),
        "medianInteriorRatio": _median([r["interiorRatio"] for r in rows]),
        "medianWdUsedRatio": _median([r["wdUsedRatio"] for r in rows]),
        "maxWdUsedRatio": max((r["wdUsedRatio"] for r in rows), default=None),
        "maxLayersUsed": max((r["layersUsed"] for r in rows), default=None),
    }
    return out


def conclusion(summary, rows):
    """按实测给出纵向瓶颈结论（不改上限，只陈述事实与建议）。"""
    if not summary.get("models"):
        return {"verdict": "no_data", "reason": "该轮没有可读的已交付模型"}
    at_cap = summary.get("atLayerCapRatio") or 0.0
    tall = summary.get("tallLikeModels") or 0
    tall_at_cap = summary.get("tallLikeAtLayerCap") or 0
    wd_ratio = summary.get("medianWdUsedRatio") or 0.0
    lines = []
    if tall and tall_at_cap / float(tall) >= 0.5:
        lines.append(
            f"纵向瓶颈成立：{tall} 份高耸主体（≥8 层）里 {tall_at_cap} 份顶到 "
            f"{MAX_LAYERS} 层上限（{tall_at_cap / float(tall):.0%}）。")
    else:
        lines.append(
            f"纵向瓶颈不成立：{tall} 份高耸主体（≥8 层）只有 {tall_at_cap} 份顶到 "
            f"{MAX_LAYERS} 层上限，主体层数并未被纵向容量卡住。")
    lines.append(
        f"横向余量：主体 x 跨度中位只用到宽度上限 {MAX_WD} 的 {wd_ratio:.0%}，"
        f"最大也只到 {summary.get('maxWdUsedRatio')}。")
    if tall and tall_at_cap / float(tall) >= 0.5 and wd_ratio < 0.6:
        verdict = "single_axis_bottleneck"
        reason = ("高耸主体普遍顶到纵向上限而横向仍大量空置：若要突破，应**只扩单轴"
                  "（纵向层数）**，不得等比放大所有上限；且须同步验证几何校验、求解、"
                  "渲染、步骤、Web/手机端显示、内存与超时边界。")
    else:
        verdict = "not_bottleneck"
        reason = ("现有上限内仍有空间未被利用：瓶颈在「按造型分配」而不是「容量上限」，"
                  "本轮不需要扩展任何轴。")
    return {"verdict": verdict, "reason": reason, "facts": lines}


def _per_case(rows):
    """逐题（case+mode）汇总：取该题最后一版模型的度量。"""
    out = {}
    for r in rows:
        key = f"{r.get('case')}/{r.get('mode')}"
        prev = out.get(key)
        if prev is None or r["layersUsed"] >= prev["layersUsed"]:
            out[key] = r
    return out


def compare(old_rows, new_rows):
    """旧臂 vs 新臂逐题对照（只做描述性比较，不用于判定通过）。"""
    old = _per_case(old_rows)
    new = _per_case(new_rows)
    keys = sorted(set(old) & set(new))
    rows = []
    for key in keys:
        o, n = old[key], new[key]
        rows.append({
            "case": key,
            "old": {k: o.get(k) for k in ("voxels", "layersUsed", "xSpan", "ySpan",
                                          "zSpan", "bboxFill", "interiorRatio",
                                          "heightRatio", "baseRatio")},
            "new": {k: n.get(k) for k in ("voxels", "layersUsed", "xSpan", "ySpan",
                                          "zSpan", "bboxFill", "interiorRatio",
                                          "heightRatio", "baseRatio")},
            "dVoxels": round((n.get("voxels") or 0) - (o.get("voxels") or 0), 1),
            "dBboxFill": round((n.get("bboxFill") or 0) - (o.get("bboxFill") or 0), 4),
            "dInteriorRatio": round((n.get("interiorRatio") or 0) - (o.get("interiorRatio") or 0), 4),
            "dHeightRatio": round((n.get("heightRatio") or 0) - (o.get("heightRatio") or 0), 4),
        })
    return rows


def main(argv=None):
    ap = argparse.ArgumentParser(description="空间利用率实测探针（§三.2 纵向瓶颈验证）")
    ap.add_argument("--round", required=True, help="轮次目录")
    ap.add_argument("--compare", default=None, help="对照轮次目录（旧臂）")
    ap.add_argument("--json", default=None, help="输出 JSON 路径")
    args = ap.parse_args(argv)
    rows = scan(args.round)
    summary = summarize(rows)
    report = {"round": args.round, "summary": summary,
              "conclusion": conclusion(summary, rows),
              "rows": rows}
    if args.compare:
        cmp_rows = compare(scan(args.compare), rows)
        report["compare"] = {"oldRound": args.compare, "rows": cmp_rows}
        report["compareSummary"] = {
            "paired": len(cmp_rows),
            "medianDBboxFill": _median([r["dBboxFill"] for r in cmp_rows]),
            "medianDInteriorRatio": _median([r["dInteriorRatio"] for r in cmp_rows]),
            "medianDHeightRatio": _median([r["dHeightRatio"] for r in cmp_rows]),
            "medianDVoxels": _median([r["dVoxels"] for r in cmp_rows]),
            "worseFill": sum(1 for r in cmp_rows if r["dBboxFill"] > 0.05),
            "worseInterior": sum(1 for r in cmp_rows if r["dInteriorRatio"] > 0.10),
        }
    if args.json:
        Path(args.json).parent.mkdir(parents=True, exist_ok=True)
        Path(args.json).write_text(json.dumps(report, ensure_ascii=False, indent=2),
                                    encoding="utf-8")
    print(json.dumps({"summary": summary, "conclusion": report["conclusion"],
                      "compareSummary": report.get("compareSummary")},
                     ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
