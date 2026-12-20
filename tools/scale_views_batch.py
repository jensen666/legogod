# -*- coding: utf-8 -*-
"""批量件级成品渲染：把某一轮里所有已交付单例渲染成四视图成品图。

用法：
    python -m tools.scale_views_batch --round artifacts/e2e-20/20261218-scale-new \
        --out artifacts/e2e-20/20261218-scale-new/pieces-views
"""
from __future__ import annotations

import argparse
import glob
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from tools import shape_views  # noqa: E402


def main():
    ap = argparse.ArgumentParser(description="批量件级成品渲染")
    ap.add_argument("--round", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--mode", choices=("pieces", "voxels"), default="pieces")
    ap.add_argument("--scale", type=int, default=14)
    args = ap.parse_args()
    round_dir = os.path.abspath(args.round)
    out_dir = os.path.abspath(args.out)
    os.makedirs(out_dir, exist_ok=True)
    items = []
    for case_dir in sorted(os.listdir(round_dir)):
        cdir = os.path.join(round_dir, case_dir)
        if not os.path.isdir(cdir) or not (case_dir[:1].isalpha() and case_dir[1:3].isdigit()):
            continue
        for arm in sorted(os.listdir(cdir)):
            adir = os.path.join(cdir, arm)
            if not os.path.isdir(adir) or arm not in ("fast", "fidelity"):
                continue
            if not glob.glob(os.path.join(adir, "evidence", "solution_*.json")):
                continue  # 未交付/无方案的不渲染
            items.append((case_dir, arm))
    ok = 0
    for case, arm in items:
        entry = shape_views.render_item(round_dir, case, arm, out_dir,
                                        scale=args.scale, mode=args.mode)
        if entry.get("ok"):
            ok += 1
        else:
            print(f"[scale-views-batch] {case}:{arm} 失败：{entry.get('error')}")
    print(f"[scale-views-batch] 完成 {ok}/{len(items)}，输出 {out_dir}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
