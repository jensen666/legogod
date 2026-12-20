# -*- coding: utf-8 -*-
"""汇总「目标规模」跑批轮次：逐题指标 + 门槛统计。

用法：
    python -m tools.scale_round_report --round artifacts/e2e-20/20261218-scale-old
    python -m tools.scale_round_report --round <dir> --json out.json

口径：
  * 实际块数 B 取最终 solution 的零件数（solution.steps 零件记录），与断言链一致；
  * 目标块数 N 取冻结案例原文解析值（tools.e2e_cases_mode20 / tools.e2e_cases_scale）；
  * 双边区间 0.70 <= B/N <= 1.30 为本轮新指标；历史单边口径 B/N >= 0.5 并列保留；
  * 费用取 run 记录 usage.listCost（未记录则记为未知，不按零计算）。
"""
from __future__ import annotations

import argparse
import glob
import json
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

BAND_LO, BAND_HI = 0.70, 1.30
LEGACY_MIN = 0.50


def _load(path):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return None


def _target_blocks(desc):
    from tools.e2e_cases_mode20 import parse_target_blocks as parse_m
    try:
        return int(parse_m(desc))
    except Exception:  # noqa: BLE001
        pass
    try:
        from tools.e2e_cases_scale import parse_target_blocks as parse_s
        return int(parse_s(desc))
    except Exception:  # noqa: BLE001
        return None


def _solution_stats(case_dir):
    """从证据目录或 run 记录里取最终方案的体素/零件数与用量。"""
    stats = {"voxels": None, "bricks": None, "usage": None}
    sols = sorted(glob.glob(os.path.join(case_dir, "**", "solution_*.json"), recursive=True))
    if sols:
        data = _load(sols[-1]) or {}
        steps = data.get("steps") or []
        bricks = len([s for s in steps if isinstance(s, dict)])
        stats["bricks"] = bricks or data.get("bricks")
        stats["voxels"] = data.get("voxels")
        stats["usage"] = data.get("usage") or None
    return stats


def collect(round_dir):
    rows = []
    for path in sorted(glob.glob(os.path.join(round_dir, "*", "*", "*.json"))):
        stem = os.path.splitext(os.path.basename(path))[0]
        if not (len(stem) >= 3 and stem[0].isalpha() and stem[1:].isdigit()):
            continue
        case = os.path.basename(os.path.dirname(os.path.dirname(path)))
        arm = os.path.basename(os.path.dirname(path))
        data = _load(path)
        if not isinstance(data, dict):
            continue
        rr = data.get("runRecord") or {}
        desc = data.get("desc") or rr.get("desc") or ""
        target = _target_blocks(desc)
        stats = _solution_stats(os.path.dirname(path))
        bricks = stats["bricks"]
        usage_candidates = [stats["usage"], rr.get("usage"),
                            (data.get("result") or {}).get("usage")]
        usage = next((u for u in usage_candidates
                      if isinstance(u, dict) and u.get("listCost") is not None),
                     usage_candidates[0] or {})
        ratio = (bricks / float(target)) if (bricks and target) else None
        assertion = (data.get("assertion") or {}).get("metrics") or {}
        if bricks is None:
            # 证据目录尚未回填时（例如跑批尚未收尾），退回断言指标里的块数
            bricks = assertion.get("bricks")
        if ratio is None and bricks and target:
            ratio = bricks / float(target)
        elif ratio is not None:
            ratio = round(ratio, 4)
        rows.append({
            "case": case, "arm": arm,
            "status": data.get("status"), "outcome": data.get("outcome"),
            "taskOk": data.get("taskOk"), "assertOk": data.get("assertOk"),
            "target": target, "bricks": bricks, "voxels": stats["voxels"],
            "ratio": round(ratio, 4) if ratio is not None else None,
            "band": (None if ratio is None else
                     ("hit" if BAND_LO <= ratio <= BAND_HI else ("under" if ratio < BAND_LO else "over"))),
            "legacyOk": None if ratio is None else ratio >= LEGACY_MIN,
            "elapsedS": data.get("elapsedFinal") or data.get("elapsedS"),
            "cost": usage.get("listCost"), "costKnown": usage.get("costKnown"),
            "assertionOk": assertion.get("assertion_ok"),
            "assertionErrors": list(assertion.get("assertion_errors") or []),
            "failure": (data.get("failure") or rr.get("failure") or
                        (data.get("result") or {}).get("failure")),
            "startedAt": data.get("startedAt"), "runId": data.get("runId"),
        })
    return rows


def _pct(values, q):
    if not values:
        return None
    s = sorted(values)
    idx = min(len(s) - 1, max(0, int(round(q * (len(s) - 1)))))
    return s[idx]


def summarize(rows, round_dir=None):
    ratio_rows = [r for r in rows if r.get("ratio") is not None]
    costs = [r["cost"] for r in rows if r.get("cost") is not None]
    times = [r["elapsedS"] for r in rows if r.get("elapsedS")]
    by_mode = {}
    for mode in ("fast", "fidelity"):
        sub = [r for r in rows if r.get("arm") == mode]
        sub_ratio = [r for r in sub if r.get("ratio") is not None]
        sub_cost = [r["cost"] for r in sub if r.get("cost") is not None]
        sub_time = [r["elapsedS"] for r in sub if r.get("elapsedS")]
        by_mode[mode] = {
            "tasks": len(sub),
            "delivered": len([r for r in sub if r.get("taskOk")]),
            "assertOk": len([r for r in sub if r.get("assertOk")]),
            "bandHit": len([r for r in sub_ratio if r["band"] == "hit"]),
            "bandUnder": len([r for r in sub_ratio if r["band"] == "under"]),
            "bandOver": len([r for r in sub_ratio if r["band"] == "over"]),
            "legacyOk": len([r for r in sub_ratio if r["legacyOk"]]),
            "costSum": round(sum(sub_cost), 6) if sub_cost else None,
            "costKnown": len(sub_cost),
            "p50S": _pct(sub_time, 0.5), "p90S": _pct(sub_time, 0.9),
        }
    return {
        "round": os.path.abspath(round_dir) if round_dir else None,
        "tasks": len(rows),
        "delivered": len([r for r in rows if r.get("taskOk")]),
        "assertOk": len([r for r in rows if r.get("assertOk")]),
        "withRatio": len(ratio_rows),
        "bandHit": len([r for r in ratio_rows if r["band"] == "hit"]),
        "bandUnder": len([r for r in ratio_rows if r["band"] == "under"]),
        "bandOver": len([r for r in ratio_rows if r["band"] == "over"]),
        "legacyOk": len([r for r in ratio_rows if r["legacyOk"]]),
        "costSum": round(sum(costs), 6) if costs else None,
        "costKnown": len(costs),
        "p50S": _pct(times, 0.5), "p90S": _pct(times, 0.9),
        "byMode": by_mode,
    }


def main():
    ap = argparse.ArgumentParser(description="规模跑批轮次逐题指标与门槛汇总")
    ap.add_argument("--round", required=True)
    ap.add_argument("--json", default=None)
    ap.add_argument("--rows", action="store_true", help="打印逐题明细")
    args = ap.parse_args()
    rows = collect(args.round)
    summary = summarize(rows, args.round)
    if args.rows:
        print(f"{'case':5s} {'arm':9s} {'status':8s} {'outcome':20s} {'task':5s} {'assertOk':8s} "
              f"{'target':>6s} {'bricks':>6s} {'ratio':>7s} {'band':6s} {'cost':>9s} {'sec':>7s}")
        for r in rows:
            print("{case:5s} {arm:9s} {status:8s} {outcome:20s} {task:5s} {assert_ok:8s} "
                  "{target:>6} {bricks:>6} {ratio:>7} {band:6} {cost:>9} {elapsed:>7}".format(
                      case=r["case"], arm=r["arm"], status=str(r["status"]),
                      outcome=str(r["outcome"]), task=str(r["taskOk"]),
                      assert_ok=str(r["assertOk"]), target=str(r["target"]),
                      bricks=str(r["bricks"]), ratio=str(r["ratio"]), band=str(r["band"]),
                      cost=("-" if r["cost"] is None else f"{r['cost']:.5f}"),
                      elapsed=str(r["elapsedS"])))
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    if args.json:
        with open(args.json, "w", encoding="utf-8") as f:
            json.dump({"summary": summary, "rows": rows}, f, ensure_ascii=False, indent=2)
        print(f"已写出：{args.json}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
