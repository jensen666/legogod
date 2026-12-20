# -*- coding: utf-8 -*-
"""规模标定测量：复算已交付方案的实际网格/层数/体素/块数与体素-块比。

用途（依据 2026-12-17 规模精细化需求 §三.1）：
「用历史同类几何的实际铺砖结果校准估算」——本工具直接读轮次证据目录里的最终
model / solution 产物，输出每题的规模实测值，用于标定体素/块换算区间，
也用于验证「是不是网格没被用满」这类判断。

用法：
    python -m tools.scale_measure --round artifacts/e2e-20/shape-accept-new
    python -m tools.scale_measure --round <dir> --cases M16,M17,M18 --json out.json
"""
from __future__ import annotations

import argparse
import json
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)


def _load_last(directory, prefix):
    files = sorted(directory.glob(prefix + "*.json"))
    if not files:
        return None
    return json.loads(files[-1].read_text(encoding="utf-8"))


def measure_case(round_dir, case_id, arm):
    """单题单臂的规模实测；缺证据返回 None。"""
    evidence = os.path.join(round_dir, case_id, arm, "evidence")
    if not os.path.isdir(evidence):
        evidence = os.path.join(round_dir, case_id, "evidence")
    if not os.path.isdir(evidence):
        return None
    import pathlib
    d = pathlib.Path(evidence)
    model = _load_last(d, "model_")
    solution = _load_last(d, "solution_") or {}
    if not model:
        return None
    grid = model.get("grid") or {}
    voxels = int(model.get("totalVoxels") or 0)
    bricks = len(solution.get("steps") or [])
    layers = len(model.get("layers") or [])
    capacity = int(grid.get("w") or 0) * int(grid.get("d") or 0) * layers
    usage = solution.get("usage") or {}
    units = sum(c for pid, c in usage.items() if str(pid).upper().startswith("B1X1"))
    return {
        "case": case_id, "arm": arm,
        "grid": f"{grid.get('w')}x{grid.get('d')}", "layers": layers,
        "voxels": voxels, "bricks": bricks,
        "voxelsPerPiece": round(voxels / bricks, 2) if bricks else None,
        "capacity": capacity,
        "fillRatio": round(voxels / capacity, 4) if capacity else None,
        "unitParts": units,
        "unitRatio": round(units / bricks, 4) if bricks else None,
    }


def main(argv=None):
    ap = argparse.ArgumentParser(description="规模标定测量（读已交付产物复算实际块数与体素）")
    ap.add_argument("--round", required=True, help="轮次证据目录")
    ap.add_argument("--cases", default=None, help="案例清单，逗号分隔（缺省=目录内全部）")
    ap.add_argument("--arms", default="fast,fidelity")
    ap.add_argument("--json", default=None, help="把结果写成 JSON")
    args = ap.parse_args(argv)

    round_dir = os.path.abspath(args.round)
    arms = [a.strip() for a in args.arms.split(",") if a.strip()]
    if args.cases:
        cases = [c.strip() for c in args.cases.split(",") if c.strip()]
    else:
        cases = sorted({e.name for e in os.scandir(round_dir)
                        if e.is_dir() and any(
                            os.path.isdir(os.path.join(round_dir, e.name, arm, "evidence"))
                            for arm in arms)})
    rows = []
    for case in cases:
        for arm in arms:
            row = measure_case(round_dir, case, arm)
            if row:
                rows.append(row)
    print(f"{'case':6s} {'arm':10s} {'grid':10s} {'lay':>4s} {'vox':>6s} {'brick':>6s} "
          f"{'v/brick':>8s} {'fill':>7s} {'1x1%':>7s}")
    for r in rows:
        def _f(value, spec):
            return format(value, spec) if value is not None else "-"
        print("{case:6s} {arm:10s} {grid:10s} {layers:4d} {voxels:6d} {bricks:6d} "
              "{vpb:>8s} {fill:>7s} {unit:>7s}".format(
                  case=r["case"], arm=r["arm"], grid=r["grid"], layers=r["layers"],
                  voxels=r["voxels"], bricks=r["bricks"],
                  vpb=_f(r["voxelsPerPiece"], ".2f"), fill=_f(r["fillRatio"], ".1%"),
                  unit=_f(r["unitRatio"], ".1%")))
    ratios = [r["voxelsPerPiece"] for r in rows if r.get("voxelsPerPiece")]
    if ratios:
        ratios.sort()
        mid = ratios[len(ratios) // 2]
        print(f"\n体素/块：n={len(ratios)} 中位={mid:.2f} 范围={ratios[0]:.2f}–{ratios[-1]:.2f}")
    if args.json:
        with open(args.json, "w", encoding="utf-8") as f:
            json.dump({"round": round_dir, "rows": rows}, f, ensure_ascii=False, indent=2)
        print(f"已写出：{args.json}")
    return 0 if rows else 2


if __name__ == "__main__":
    sys.exit(main())
