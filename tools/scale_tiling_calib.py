# -*- coding: utf-8 -*-
"""铺法标定：实测「单块覆盖体素数上限 → 实际块数 / 平均单块面积 / 耗时」。

依据：2026-12-17 规模精细化需求 §三.1（用历史同类几何的
实际铺砖结果校准估算）与 §三.5（区分几何细化与仅改变铺法的收益）。

对每份历史已交付模型，用同一几何在不同单块上限下重铺，得到阶梯表
（legogod/tiler.py 的 BRICK_AREA_LADDER 就是它的产物）。

用法：
    python -m tools.scale_tiling_calib
    python -m tools.scale_tiling_calib --round artifacts/e2e-20/20261218-scale-new --cases M16,M19
"""
from __future__ import annotations

import argparse
import json
import os
import statistics
import sys
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from legogod import tiler  # noqa: E402
from legogod.validate import validate_solution  # noqa: E402
from tools import e2e_cases_mode20 as cases  # noqa: E402

CAPS = (16, 12, 8, 6, 4, 3, 2)
ROUNDS = [("old", "20261218-scale-old"), ("new", "20261218-scale-new")]


def _layers_of(model):
    return sorted(model.get("layers") or [], key=lambda item: item["y"])


def _load_models(round_dir, cases_filter=None):
    out = []
    base = os.path.join(ROOT, "artifacts", "e2e-20", round_dir)
    if not os.path.isdir(base):
        return out
    for cid in sorted(os.listdir(base)):
        if cases_filter and cid not in cases_filter:
            continue
        for mode in ("fast", "fidelity"):
            ev = os.path.join(base, cid, mode, "evidence")
            if not os.path.isdir(ev):
                continue
            files = sorted(f for f in os.listdir(ev)
                           if f.startswith("model_") and f.endswith(".json"))
            if not files:
                continue
            model = json.loads(open(os.path.join(ev, files[-1]), encoding="utf-8").read())
            if int(model.get("totalVoxels") or 0) <= 0:
                continue
            out.append((cid, mode, model))
    return out


def main(argv=None):
    ap = argparse.ArgumentParser(description="铺法标定")
    ap.add_argument("--round", default=None, help="只跑某一轮目录名")
    ap.add_argument("--cases", default=None, help="题号筛选，逗号分隔")
    ap.add_argument("--deadline", type=float, default=45.0, help="单次铺砖时间上限（秒）")
    ap.add_argument("--json", default=None)
    args = ap.parse_args(argv)

    case_filter = None
    if args.cases:
        case_filter = {c.strip() for c in args.cases.split(",") if c.strip()}
    target_of = {c["id"]: c.get("target_blocks") for c in cases.M_CASES}

    rounds = ([(args.round, args.round)] if args.round else ROUNDS)
    rows = []
    for _arm, rdir in rounds:
        for cid, mode, model in _load_models(rdir, case_filter):
            voxels = int(model.get("totalVoxels") or 0)
            n = target_of.get(cid)
            layers = _layers_of(model)
            for cap in CAPS:
                t0 = time.monotonic()
                sol, fail = tiler.solve_with_budget(
                    model, layers,
                    deadline=time.monotonic() + args.deadline,
                    rounds=1, validate_fn=validate_solution, log=lambda *a, **k: None,
                    max_area=cap,
                )
                elapsed = time.monotonic() - t0
                bricks = len((sol or {}).get("steps") or [])
                rows.append({
                    "case": cid, "mode": mode, "cap": cap, "target": n,
                    "voxels": voxels, "ok": sol is not None, "bricks": bricks,
                    "avgArea": round(voxels / bricks, 3) if bricks else None,
                    "ratio": round(bricks / n, 3) if (bricks and n) else None,
                    "elapsed": round(elapsed, 2),
                    "fail": (fail or {}).get("kind") if sol is None else None,
                })
                print(f"{cid} {mode:9s} cap={cap:2d} ok={str(sol is not None):5s} "
                      f"bricks={bricks:5d} avg={rows[-1]['avgArea']} "
                      f"B/N={rows[-1]['ratio']} t={elapsed:.1f}s "
                      f"{rows[-1]['fail'] or ''}", flush=True)
    print("\n=== 阶梯汇总（各上限下 avgArea 的中位/均值）===")
    summary = {}
    for cap in CAPS:
        vals = [r["avgArea"] for r in rows if r["cap"] == cap and r["avgArea"]]
        oks = [r for r in rows if r["cap"] == cap]
        if not vals:
            continue
        summary[cap] = {"median": round(statistics.median(vals), 2),
                        "mean": round(statistics.fmean(vals), 2),
                        "okRate": round(len(vals) / float(max(1, len(oks))), 3),
                        "n": len(vals)}
        print(f"cap={cap:2d} median={summary[cap]['median']:5.2f} "
              f"mean={summary[cap]['mean']:5.2f} 成功率={summary[cap]['okRate']:.0%} "
              f"n={summary[cap]['n']}")
    if args.json:
        with open(args.json, "w", encoding="utf-8") as f:
            json.dump({"rows": rows, "summary": summary}, f, ensure_ascii=False, indent=2)
        print("已写出", args.json)
    return 0


if __name__ == "__main__":
    sys.exit(main())
