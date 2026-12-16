# -*- coding: utf-8 -*-
"""把 shape_eval 的评估 JSON 渲染为报告用 Markdown 表格（只读评估结果，不重算判定）。

用法：
    python -m tools.shape_summary --eval artifacts/shape-eval/baseline-m.json --title "基线"
    python -m tools.shape_summary --eval <m.json> --eval-r <r.json> --paired --out <md>
"""
import argparse
import json
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)


def _pct(v, digits=1):
    if v is None:
        return "—"
    return f"{v * 100:.{digits}f}%"


def _num(v, digits=2):
    if v is None:
        return "—"
    if isinstance(v, float):
        return f"{v:.{digits}f}"
    return str(v)


def _qualified_text(q):
    if not isinstance(q, dict):
        return "—"
    return q.get("status") or "—"


def _metric_row(label, overall):
    digital = overall.get("digitalAssemblable") or {}
    req = overall.get("requirementRestored") or {}
    pg = overall.get("partsGeometryPass") or {}
    scale = overall.get("targetScale") or {}
    blind = overall.get("blind") or {}
    costs = overall.get("cost") or {}
    timings = overall.get("timings") or {}
    end = timings.get("endToEnd") or {}
    return (f"| {label} | {overall.get('total')} | {overall.get('delivered')} "
            f"({_pct(overall.get('deliveredRate'))}) | "
            f"{digital.get('count')}/{digital.get('denominator')} | "
            f"{req.get('count')}/{req.get('denominator')} | "
            f"{pg.get('count')}/{pg.get('denominator')} | "
            f"{scale.get('met')}/{scale.get('evaluated')} | "
            f"{_num(scale.get('meanAbsError'))} | "
            f"{_num(end.get('p50'), 1)} / {_num(end.get('p90'), 1)} | "
            f"{blind.get('status') or '—'} | "
            f"{_qualified_text(overall.get('qualified'))} | "
            f"{(overall.get('machinePass') or {}).get('count')}/{overall.get('total')} | "
            f"{costs.get('status') or '—'} |")


OVERALL_HEAD = ("| 范围 | 任务 | 交付 | 数字可拼装 | 需求还原 | 仅部位+几何 | 目标规模≥50% | "
                "块数平均误差 | 端到端 P50/P90(s) | 盲评 | 合格判定 | 机器两项 | 费用 |\n"
                "|---|---:|---|---|---|---|---|---:|---|---|---|---|---|")


def render_group_table(groups):
    lines = ["| 分组 | 模式 | 路线 | 任务 | 交付 | 数字可拼装 | 需求还原 | 仅部位+几何 | "
             "目标规模≥50% | 块数平均误差 | P50/P90(s) | 费用 |",
             "|---|---|---|---:|---:|---|---|---|---:|---:|---|---|"]
    for g in groups:
        digital = g.get("digitalAssemblable") or {}
        req = g.get("requirementRestored") or {}
        pg = g.get("partsGeometryPass") or {}
        scale = g.get("targetScale") or {}
        end = ((g.get("timings") or {}).get("endToEnd") or {})
        lines.append(
            f"| {g.get('group')} | {g.get('mode')} | {g.get('route')} | {g.get('total')} | "
            f"{g.get('delivered')} | {digital.get('count')}/{digital.get('denominator')} | "
            f"{req.get('count')}/{req.get('denominator')} | {pg.get('count')}/{pg.get('denominator')} | "
            f"{scale.get('met')}/{scale.get('evaluated')} | {_num(scale.get('meanAbsError'))} | "
            f"{_num(end.get('p50'), 1)}/{_num(end.get('p90'), 1)} | "
            f"{(g.get('cost') or {}).get('status') or '—'} |")
    return "\n".join(lines)


def render_comparison(comp):
    left, right = comp.get("left") or {}, comp.get("right") or {}
    lc, rc = comp.get("leftCounts") or {}, comp.get("rightCounts") or {}
    el, co = comp.get("elapsed") or {}, comp.get("cost") or {}
    lines = [f"### 对比 {left.get('armKey')} vs {right.get('armKey')}（scope={comp.get('scope')}，配对 {comp.get('pairs')} 题）", "",
             "| 指标 | 左（基线） | 右（候选） | 差值 |", "|---|---:|---:|---:|"]
    for key, label in (("delivered", "交付"), ("digital", "数字可拼装"), ("requirement", "需求还原"),
                       ("partsGeometry", "仅部位+几何"), ("scaleOnlyFail", "仅块数不达标"),
                       ("machinePass", "机器两项通过"), ("qualified", "合格（缺盲评不可判定）")):
        lv, rv = lc.get(key), rc.get(key)
        dv = (rv - lv) if isinstance(lv, (int, float)) and isinstance(rv, (int, float)) else None
        lines.append(f"| {label} | {_num(lv, 0)} | {_num(rv, 0)} | {_num(dv, 0)} |")
    lines += ["", f"- 翻转：数字 {comp.get('flips', {}).get('digital')}；需求 {comp.get('flips', {}).get('requirement')}；"
                  f"机器两项 {comp.get('flips', {}).get('machinePass')}",
              f"- 端到端 P50：左 {_num(el.get('left', {}).get('p50'), 1)}s → 右 {_num(el.get('right', {}).get('p50'), 1)}s"
              f"（比值 {_num(el.get('ratioP50'))}）；配对差值中位 {_num(el.get('pairedDiffMedian'), 1)}s",
              f"- 费用：左 {_num(co.get('leftTotal'), 4)} → 右 {_num(co.get('rightTotal'), 4)}"
              f"（比值 {_num(co.get('ratio'))}，known={co.get('leftKnown')}/{co.get('rightKnown')}）", ""]
    pre = comp.get("decisionPreconditions") or {}
    cond = pre.get("conditions") or {}
    if cond:
        lines += ["| 决策门槛 | 状态 | 通过 | 说明 |", "|---|---|---|---|"]
        for k, v in cond.items():
            lines.append(f"| {k} | {v.get('status')} | {v.get('pass')} | {str(v.get('note') or '')[:120]} |")
        lines += ["", f"**门槛综合：{pre.get('overall')}**", ""]
    return "\n".join(lines)


def render(eval_path, title="评估摘要", eval_r_path=None):
    with open(eval_path, encoding="utf-8") as f:
        d = json.load(f)
    s = d.get("summary") or {}
    lines = [f"## {title}", "",
             f"> 轮次：`{d.get('roundDir')}`；标签：`{d.get('label')}`；清单：`{d.get('caseSetId')}`；"
             f"评估器：`{d.get('schemaVersion')}`", ""]
    lines += ["### 总体", "", OVERALL_HEAD,
              _metric_row("本文件", s.get("overall") or {}), ""]
    groups = s.get("groups") or []
    if groups:
        lines += ["### 按组/模式/路线", "", render_group_table(groups), ""]
    routes = s.get("routes") or {}
    if routes:
        rlist = []
        for rk, rv in routes.items():
            item = dict(rv)
            item.setdefault("route", rk)
            rlist.append(item)
        # 路线级汇总放在 summary.groups 里没有；用 tasks 重算太贵，这里只列状态
        lines += ["### 路线状态", "", "| 路线 | 状态 | 任务数 | 评分任务 | 未验证任务 | 原因 |", "|---|---|---:|---:|---:|---|"]
        for it in rlist:
            lines.append(f"| {it.get('route')} | {it.get('status')} | {it.get('tasks')} | "
                         f"{it.get('scoredTasks')} | {it.get('unverifiedTasks')} | {str(it.get('reason') or '')[:100]} |")
        lines.append("")
    for comp in s.get("comparisons") or []:
        lines += [render_comparison(comp), ""]
    if eval_r_path:
        with open(eval_r_path, encoding="utf-8") as f:
            dr = json.load(f)
        sr = dr.get("summary") or {}
        lines += [f"### R 组（单独运行）", "", OVERALL_HEAD,
                  _metric_row("R 组", sr.get("overall") or {}), ""]
        for comp in sr.get("comparisons") or []:
            lines += [render_comparison(comp), ""]
        lines += [f"> R 组评估文件：`{eval_r_path}`", ""]
    dq = s.get("dataQuality") or {}
    lines += ["### 数据质量", "",
              f"- 异常：{json.dumps(dq.get('anomalies'), ensure_ascii=False)}",
              f"- 断言重放不一致：{json.dumps(dq.get('assertionReplayMismatches'), ensure_ascii=False)}",
              f"- 缺证据：{json.dumps(dq.get('missingEvidence'), ensure_ascii=False)}",
              f"- 路线未验证任务：{json.dumps(dq.get('routeUnverifiedTasks'), ensure_ascii=False)}", ""]
    return "\n".join(lines) + "\n"


def main(argv=None):
    ap = argparse.ArgumentParser(description="评估 JSON → Markdown 摘要")
    ap.add_argument("--eval", required=True)
    ap.add_argument("--eval-r", default=None, help="R 组评估 JSON（可选）")
    ap.add_argument("--title", default="评估摘要")
    ap.add_argument("--out", default=None, help="输出 Markdown；缺省打印")
    args = ap.parse_args(argv)
    text = render(args.eval, args.title, args.eval_r)
    if args.out:
        os.makedirs(os.path.dirname(os.path.abspath(args.out)), exist_ok=True)
        with open(args.out, "w", encoding="utf-8") as f:
            f.write(text)
        print(f"[shape-summary] 已写出 {args.out}")
    else:
        print(text)
    return 0


if __name__ == "__main__":
    sys.exit(main())
