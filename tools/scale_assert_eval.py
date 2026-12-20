# -*- coding: utf-8 -*-
"""离线补算/复核逐题断言（不重新跑任务，只读已交付产物）。

用途：
  * 半目标（S 组）案例不在 M 案例池里，浏览器执行器的内联断言会跳过；
    本工具用同一套冻结断言链对已交付产物离线补算，写出 <CASE>/<arm>/assertion-eval.json。
  * 也可对 M 组做一致性复核：离线重算结果必须与内联断言逐题一致，
    证明「离线补算」与「跑批时内联断言」等价。

用法：
    python -m tools.scale_assert_eval --round artifacts/e2e-20/20261218-scale-half
    python -m tools.scale_assert_eval --round artifacts/e2e-20/20261218-scale-new --all --check-inline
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

from tools import e2e_assert_mode20  # noqa: E402
from tools.e2e_cases_mode20 import find_m_case  # noqa: E402


def _find_case(case_id, desc):
    case = find_m_case(case_id, desc=desc)
    if case is not None:
        return case, "M"
    try:
        from tools.e2e_cases_scale import find_scale_case
        s_case = find_scale_case(case_id)
    except Exception:  # noqa: BLE001
        s_case = None
    if s_case is not None:
        return s_case, "S"
    return None, None


def _evidence(case_dir):
    """读该题的证据文件：run / model / solution。"""
    def newest(pattern):
        files = sorted(glob.glob(os.path.join(case_dir, "evidence", pattern)))
        if not files:
            return None
        try:
            with open(files[-1], encoding="utf-8") as f:
                return json.load(f)
        except (OSError, ValueError):
            return None
    return newest("run_*.json"), newest("model_*.json"), newest("solution_*.json")


def load_metrics(round_dir, case_id, arm):
    """取该单例的断言指标：优先用离线补算结果（assertion-eval.json），否则用内联断言。"""
    adir = os.path.join(os.path.abspath(round_dir), case_id, arm)
    side = os.path.join(adir, "assertion-eval.json")
    if os.path.isfile(side):
        try:
            with open(side, encoding="utf-8") as f:
                data = json.load(f)
            if data.get("metrics"):
                return data["metrics"], data.get("assertion_errors") or []
        except (OSError, ValueError):
            pass
    inline = os.path.join(adir, f"{case_id}.json")
    if os.path.isfile(inline):
        try:
            with open(inline, encoding="utf-8") as f:
                data = json.load(f)
            metrics = (data.get("assertion") or {}).get("metrics")
            if metrics:
                return metrics, list(metrics.get("assertion_errors") or [])
        except (OSError, ValueError):
            pass
    return None, []


def evaluate(round_dir):
    base = os.path.abspath(round_dir)
    results = []
    for case_id in sorted(os.listdir(base)):
        cdir = os.path.join(base, case_id)
        if not os.path.isdir(cdir) or not (case_id[:1].isalpha() and case_id[1:3].isdigit()):
            continue
        for arm in sorted(os.listdir(cdir)):
            adir = os.path.join(cdir, arm)
            if not os.path.isdir(adir) or arm not in ("fast", "fidelity"):
                continue
            record = model = solution = None
            # 证据目录里可能同时存在「失败尝试」与「复跑成功」的产物（文件名按 run_id 排序，
            # 不能简单取最后一个）。必须按当前单例记录的 runId 精确选取。
            run_id = None
            case_json = os.path.join(adir, f"{case_id}.json")
            if os.path.isfile(case_json):
                try:
                    with open(case_json, encoding="utf-8") as f:
                        run_id = json.load(f).get("runId")
                except (OSError, ValueError):
                    run_id = None
            evid = os.path.join(adir, "evidence")

            def _pick(pattern):
                files = sorted(glob.glob(os.path.join(evid, pattern)))
                if run_id:
                    exact = [f for f in files if os.path.basename(f).endswith(f"_{run_id}.json")]
                    if exact:
                        files = exact
                if not files:
                    return None
                try:
                    with open(files[-1], encoding="utf-8") as f:
                        return json.load(f)
                except (OSError, ValueError):
                    return None

            record = _pick("run_*.json")
            model = _pick("model_*.json")
            solution = _pick("solution_*.json")
            if not (record and model and solution):
                results.append({"case": case_id, "arm": arm, "ok": False,
                                "error": "缺少 run/model/solution 证据（未交付或证据未回填）"})
                continue
            desc = record.get("desc") or ""
            case, pool = _find_case(case_id, desc)
            if case is None:
                results.append({"case": case_id, "arm": arm, "ok": False,
                                "error": f"无法匹配案例池：case_id={case_id!r}"})
                continue
            # 与浏览器执行器内联断言同口径：旧 run 记录没有 review 时用任务结果 result.review 补入
            review_fallback = None
            case_json = os.path.join(adir, f"{case_id}.json")
            if os.path.isfile(case_json):
                try:
                    with open(case_json, encoding="utf-8") as f:
                        review_fallback = (json.load(f).get("result") or {}).get("review") or None
                except (OSError, ValueError):
                    review_fallback = None
            errors, metrics = e2e_assert_mode20.check_objects_m(
                record, model, solution, case, review_fallback=review_fallback)
            out = {
                "case": case_id, "arm": arm, "pool": pool, "ok": True,
                "assertion_ok": metrics.get("assertion_ok"),
                "assertion_errors": errors,
                "metrics": metrics,
            }
            with open(os.path.join(adir, "assertion-eval.json"), "w", encoding="utf-8") as f:
                json.dump(out, f, ensure_ascii=False, indent=2)
            results.append(out)
    return results


def check_inline(round_dir, results):
    """离线重算与内联断言逐题比对（用于证明离线补算等价）。"""
    diffs = []
    checked = 0
    for row in results:
        if not row.get("ok"):
            continue
        path = os.path.join(os.path.abspath(round_dir), row["case"], row["arm"], f"{row['case']}.json")
        if not os.path.isfile(path):
            continue
        with open(path, encoding="utf-8") as f:
            inline = (json.load(f).get("assertion") or {}).get("metrics")
        if not inline:
            continue
        checked += 1
        if bool(inline.get("assertion_ok")) != bool(row.get("assertion_ok")):
            diffs.append((row["case"], row["arm"], inline.get("assertion_ok"), row.get("assertion_ok")))
    return checked, diffs


def main():
    ap = argparse.ArgumentParser(description="离线补算/复核逐题断言")
    ap.add_argument("--round", required=True)
    ap.add_argument("--all", action="store_true", help="连同已有内联断言的单例一起重算")
    ap.add_argument("--check-inline", action="store_true", help="与内联断言逐题比对")
    args = ap.parse_args()
    results = evaluate(args.round)
    ok = [r for r in results if r.get("ok")]
    bad = [r for r in results if not r.get("ok")]
    print(f"[scale-assert-eval] 补算 {len(ok)} 例，失败 {len(bad)} 例")
    for row in bad:
        print(f"  {row['case']}:{row['arm']} → {row.get('error')}")
    if args.check_inline:
        checked, diffs = check_inline(args.round, results)
        print(f"[scale-assert-eval] 与内联断言比对：可比 {checked} 例，差异 {len(diffs)} 例")
        for d in diffs[:10]:
            print(f"  {d[0]}:{d[1]} 内联={d[2]} 离线={d[3]}")
        if diffs:
            return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
