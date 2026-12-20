# -*- coding: utf-8 -*-
"""关键部位配额标定（离线）：用历史已交付方案复算配额下限的松紧。

口径（依据 2026-12-17 规模精细化需求 §三.1「用历史同类几何的
实际铺砖结果校准估算」）：
  * 旧臂（上一轮多数成品被评审认可）必须几乎全部通过 → 配额不能误伤；
  * 新臂里被评审批评为「阶梯块堆 / 整块平板」的题应当被拦下 → 配额要能拦住退化。

用法：
    python -m tools.scale_focus_calib
    python -m tools.scale_focus_calib --json out.json
"""
from __future__ import annotations

import argparse
import json
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from legogod import scale_focus, scale_shape  # noqa: E402
from tools import e2e_cases_mode20 as cases  # noqa: E402

ROUNDS = [("old", "20261218-scale-old"), ("new", "20261218-scale-new")]


def _load_review():
    """(case, mode) -> 上一轮 AI 代评胜方（old/new/tie）。"""
    out = {}
    try:
        rv = json.load(open(os.path.join(ROOT, "artifacts", "e2e-20", "ai-review-old-new.json"),
                            encoding="utf-8"))
        man = json.load(open(os.path.join(ROOT, "artifacts", "e2e-20", "scale-accept",
                                          "views", "manifest.json"), encoding="utf-8"))
        side = {p["pairId"]: p for p in man["pairs"]}
        for r in rv["reviews"]:
            p = side[r["pairId"]]
            out[(p["case"], p["mode"])] = r["winnerSide"]
    except Exception as exc:  # noqa: BLE001
        print("评审结果不可用：", exc)
    return out


def main(argv=None):
    ap = argparse.ArgumentParser(description="关键部位配额标定")
    ap.add_argument("--json", default=None)
    args = ap.parse_args(argv)

    review = _load_review()
    by_case = {c["id"]: c for c in cases.M_CASES}
    rows = []
    for arm, rdir in ROUNDS:
        base = os.path.join(ROOT, "artifacts", "e2e-20", rdir)
        for cid in sorted(by_case):
            desc = by_case[cid]["desc"]
            n = by_case[cid]["target_blocks"]
            for mode in ("fast", "fidelity"):
                ev = os.path.join(base, cid, mode, "evidence")
                if not os.path.isdir(ev):
                    continue
                files = sorted(f for f in os.listdir(ev)
                               if f.startswith("model_") and f.endswith(".json"))
                if not files:
                    continue
                model = json.loads(open(os.path.join(ev, files[-1]), encoding="utf-8").read())
                quotas = scale_focus.focus_quotas(desc, n, mode)
                focus_v = scale_focus.focus_violations(model, quotas, n)
                shape_v = scale_shape.proportion_violations(model, desc)
                rows.append({
                    "arm": arm, "case": cid, "mode": mode,
                    "review": review.get((cid, mode)),
                    "focusViolations": [v["kind"] for v in focus_v],
                    "shapeViolations": [v["kind"] for v in shape_v],
                    "focusDetail": [{"kind": v["kind"], "message": v["message"][:120]}
                                    for v in focus_v],
                    "shapeDetail": [{"kind": v["kind"], "message": v["message"][:120]}
                                    for v in shape_v],
                })
    print(f"{'arm':4s} {'case':5s} {'mode':9s} {'评审':5s} {'焦点违规':28s} {'比例违规':24s}")
    for r in rows:
        print(f"{r['arm']:4s} {r['case']:5s} {r['mode']:9s} {str(r['review']):5s} "
              f"{','.join(r['focusViolations']) or '-':28s} "
              f"{','.join(r['shapeViolations']) or '-':24s}")
    for arm in ("old", "new"):
        sub = [r for r in rows if r["arm"] == arm]
        fp = [r for r in sub if r["focusViolations"]]
        sp = [r for r in sub if r["shapeViolations"]]
        both = [r for r in sub if r["focusViolations"] or r["shapeViolations"]]
        print(f"\n{arm}: 共 {len(sub)} 焦点拦截 {len(fp)} 比例拦截 {len(sp)} "
              f"合计拦截 {len(both)}")
        for r in both:
            print(f"   {r['case']} {r['mode']:9s} 评审={r['review']} "
                  f"{r['focusViolations']} {r['shapeViolations']}")
    if args.json:
        with open(args.json, "w", encoding="utf-8") as f:
            json.dump(rows, f, ensure_ascii=False, indent=2)
        print("已写出", args.json)
    return 0


if __name__ == "__main__":
    sys.exit(main())
