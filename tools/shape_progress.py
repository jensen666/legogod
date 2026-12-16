# -*- coding: utf-8 -*-
"""当前轮次「初稿 r001 → 终稿」特征改善/退化对照（只读证据，复用冻结案例检查）。

与 tools.shape_review（历史 40 任务人工归因）互补：本工具不要求人工裁定，
对任意轮次目录（双模式 fast/fidelity 或路线臂 A-fast/B-fast…）自动：
- 找到每臂 r001 与最终 model；用冻结案例的 require_parts + feature checks 分别复算
  「仅部位与几何特征」通过情况（不含目标块数规模项）；
- 输出 初稿→终稿 的 improved / degraded / unchanged_pass / unchanged_fail / undelivered，
  供基线报告「同题从初稿到终稿改善和退化的案例」与路线失败归因使用。

限制（如实写入输出）：初稿没有 solution，砖数/目标规模无法复算；只比较特征检查。
用法：
    python -m tools.shape_progress --round artifacts/e2e-20/shape-baseline-m \
        --json-out artifacts/shape-eval/baseline-progress.json \
        --md-out artifacts/shape-eval/baseline-progress.md
"""
import argparse
import glob
import json
import os
import re
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from tools.e2e_cases_mode20 import find_m_case  # noqa: E402
from tools.e2e_cases_r import find_r_case  # noqa: E402
from tools.shape_review import _eval_case, _read_json  # noqa: E402


def _rev(path):
    m = re.search(r"_r(\d{3})_", os.path.basename(path))
    return int(m.group(1)) if m else -1


def _case_of(case_id):
    return find_m_case(case_id) if case_id.startswith("M") else find_r_case(case_id)


def _checks_summary(require_errors, checks):
    """返回 (feature_ok, failing_checks, passed_names)。"""
    failing = [c["name"] for c in checks if c.get("errors")]
    passed = [c["name"] for c in checks if not c.get("errors")]
    return (not require_errors and not failing), failing, passed


def _arm_dirs(round_dir):
    arms = []
    for case_dir in sorted(glob.glob(os.path.join(round_dir, "M*")) + glob.glob(os.path.join(round_dir, "R*"))):
        if not os.path.isdir(case_dir):
            continue
        case_id = os.path.basename(case_dir)
        for arm_dir in sorted(glob.glob(os.path.join(case_dir, "*"))):
            if os.path.isdir(arm_dir) and os.path.isfile(os.path.join(arm_dir, f"{case_id}.json")):
                arms.append((case_id, os.path.basename(arm_dir), arm_dir))
    return arms


def analyze(round_dir):
    tasks = []
    for case_id, arm, arm_dir in _arm_dirs(round_dir):
        rec = _read_json(os.path.join(arm_dir, f"{case_id}.json"))
        case = _case_of(case_id)
        result = rec.get("result") or {}
        delivered = bool(result.get("ok"))
        ev = os.path.join(arm_dir, "evidence")
        models = sorted((p for p in glob.glob(os.path.join(ev, "model_*.json"))), key=_rev)
        entry = {"case": case_id, "arm": arm, "mode": rec.get("mode"), "route": rec.get("shapeRoute"),
                 "runId": rec.get("runId"), "outcome": rec.get("outcome"),
                 "delivered": delivered, "taskOk": bool(rec.get("taskOk")),
                 "assertOk": rec.get("assertOk"), "models": len(models),
                 "draftRevision": None, "finalRevision": None,
                 "draftFeatureOk": None, "finalFeatureOk": None,
                 "draftFailing": [], "finalFailing": [],
                 "fixed": [], "newlyFailed": [], "verdict": "no_evidence",
                 "bricks": None, "target": None, "bricksRatio": None,
                 "failure": None, "evidenceDir": os.path.relpath(ev, ROOT).replace("\\", "/")}
        # 失败归因摘要（运行记录 failure / assertion 第一失败项）
        failure = result.get("failure") or {}
        if failure:
            inner = failure.get("failure") if isinstance(failure.get("failure"), dict) else failure
            entry["failure"] = {"kind": inner.get("kind") or failure.get("kind"),
                                "stage": inner.get("stage") or failure.get("stage"),
                                "message": str(inner.get("message") or failure.get("message") or "")[:240]}
        metrics = ((rec.get("assertion") or {}).get("metrics") or {})
        if metrics:
            entry["bricks"] = metrics.get("bricks")
            entry["target"] = metrics.get("target_blocks")
            entry["bricksRatio"] = metrics.get("bricks_ratio")
        if not models:
            entry["verdict"] = "undelivered" if not delivered else "no_model"
            tasks.append(entry)
            continue
        draft_path, final_path = models[0], models[-1]
        entry["draftRevision"] = "r%03d" % _rev(draft_path)
        entry["finalRevision"] = "r%03d" % _rev(final_path)
        try:
            draft_model = _read_json(draft_path)
            final_model = _read_json(final_path)
            d_req, d_checks = _eval_case(case, draft_model)
            f_req, f_checks = _eval_case(case, final_model)
        except Exception as exc:  # noqa: BLE001 - 单臂失败不影响其他
            entry["verdict"] = "analysis_error"
            entry["error"] = f"{type(exc).__name__}: {exc}"
            tasks.append(entry)
            continue
        d_ok, d_fail, _ = _checks_summary(d_req, d_checks)
        f_ok, f_fail, _ = _checks_summary(f_req, f_checks)
        entry.update({"draftFeatureOk": d_ok, "finalFeatureOk": f_ok,
                      "draftFailing": d_fail, "finalFailing": f_fail,
                      "fixed": [x for x in d_fail if x not in f_fail],
                      "newlyFailed": [x for x in f_fail if x not in d_fail]})
        if not delivered:
            entry["verdict"] = "undelivered"
        elif d_ok and f_ok:
            entry["verdict"] = "unchanged_pass"
        elif not d_ok and f_ok:
            entry["verdict"] = "improved"
        elif d_ok and not f_ok:
            entry["verdict"] = "degraded"
        else:
            entry["verdict"] = "unchanged_fail"
        tasks.append(entry)
    summary = {}
    for t in tasks:
        summary[t["verdict"]] = summary.get(t["verdict"], 0) + 1
    return {"round": round_dir, "tasks": tasks, "verdictCounts": summary,
            "note": "初稿=r001 model、终稿=最新版本 model；仅复算冻结案例的 require_parts+feature checks"
                    "（不含块数规模项，初稿无 solution 无法算砖数）；结论只作本轮观察。"}


def render_md(report, title="初稿 → 终稿 特征对照"):
    lines = [f"# {title}", "",
             f"> 轮次：`{report['round']}`；任务数：{len(report['tasks'])}；"
             "初稿=r001 model、终稿=最新版本 model；仅复算冻结案例的部位+几何特征检查（不含块数规模项，初稿无 solution 无法算砖数）。", ""]
    lines += ["## 一、判定分布", "", "| 判定 | 数量 |", "|---|---:|"]
    for k in ("improved", "degraded", "unchanged_pass", "unchanged_fail", "undelivered", "no_model", "analysis_error"):
        if report["verdictCounts"].get(k):
            lines.append(f"| {k} | {report['verdictCounts'][k]} |")
    lines += ["", "## 二、逐题对照", "",
              "| 题号 | 臂 | 交付 | 初稿 r | 终稿 r | 初稿特征 | 终稿特征 | 改善项 | 退化项 | 结论 | 块数/目标 |",
              "|---|---|---|---|---|---|---|---|---|---|---|"]
    for t in report["tasks"]:
        lines.append(
            f"| {t['case']} | {t['arm']} | {'是' if t['delivered'] else '否'} | {t['draftRevision'] or '—'} | "
            f"{t['finalRevision'] or '—'} | {'通过' if t['draftFeatureOk'] else ('未过' if t['draftFeatureOk'] is False else '—')} | "
            f"{'通过' if t['finalFeatureOk'] else ('未过' if t['finalFeatureOk'] is False else '—')} | "
            f"{'、'.join(t['fixed']) or '—'} | {'、'.join(t['newlyFailed']) or '—'} | {t['verdict']} | "
            f"{t['bricks']}/{t['target']}={t['bricksRatio']} |")
    improved = [t for t in report["tasks"] if t["verdict"] == "improved"]
    degraded = [t for t in report["tasks"] if t["verdict"] == "degraded"]
    lines += ["", "## 三、改善案例（初稿特征未过 → 终稿通过）", ""]
    if improved:
        for t in improved:
            lines.append(f"- {t['case']}/{t['arm']}（{t['draftRevision']}→{t['finalRevision']}）：修复 "
                         f"{'、'.join(t['fixed']) or '—'}；{t.get('evidenceDir')}")
    else:
        lines.append("- 本轮无“初稿特征未过 → 终稿通过”案例。")
    lines += ["", "## 四、退化案例（初稿通过 → 终稿特征未过）", ""]
    if degraded:
        for t in degraded:
            lines.append(f"- {t['case']}/{t['arm']}（{t['draftRevision']}→{t['finalRevision']}）：退化 "
                         f"{'、'.join(t['newlyFailed']) or '—'}；{t.get('evidenceDir')}")
    else:
        lines.append("- 本轮无“初稿通过 → 终稿特征未过”案例。")
    unchanged_fail = [t for t in report["tasks"] if t["verdict"] == "unchanged_fail"]
    if unchanged_fail:
        lines += ["", "## 五、初稿与终稿均未过的案例（部分修订）", ""]
        for t in unchanged_fail:
            if t["fixed"] or t["newlyFailed"]:
                lines.append(f"- {t['case']}/{t['arm']}：改善 {'、'.join(t['fixed']) or '—'}；仍失败/新增 "
                             f"{'、'.join(t['finalFailing']) or '—'}")
    return "\n".join(lines) + "\n"


def main(argv=None):
    ap = argparse.ArgumentParser(description="当前轮次初稿→终稿特征改善/退化对照")
    ap.add_argument("--round", required=True)
    ap.add_argument("--json-out", default=None)
    ap.add_argument("--md-out", default=None)
    ap.add_argument("--title", default="初稿 → 终稿 特征对照")
    args = ap.parse_args(argv)
    report = analyze(args.round)
    text = render_md(report, args.title)
    if args.json_out:
        with open(args.json_out, "w", encoding="utf-8") as f:
            json.dump(report, f, ensure_ascii=False, indent=2)
        print(f"[shape-progress] JSON：{args.json_out}")
    if args.md_out:
        with open(args.md_out, "w", encoding="utf-8") as f:
            f.write(text)
        print(f"[shape-progress] MD：{args.md_out}")
    if not args.json_out and not args.md_out:
        print(text)
    print(f"[shape-progress] 判定分布：{report['verdictCounts']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
