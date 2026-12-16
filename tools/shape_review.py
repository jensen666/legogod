# -*- coding: utf-8 -*-
"""复盘双模式 40 个历史任务的失败归因（方案 03 项），并从原始证据复算结论。

数据范围（只读）：
  artifacts/e2e-20/20261114-1332-mode20-paired/：M01–M20 × fast/fidelity 共 40 个任务。
  artifacts/e2e-20/20261114-ab-analyze-final/ab-analyze.json：几何契约 OFF/ON 旁证，
  只作第八节旁证，不混入 40 任务分母。

口径：
  失败 = 未交付（taskOk=false）或已交付但按「当前冻结断言」复算未通过。
  旧运行记录中的 assertOk/requirement_tier.errors 保留为 recorded 结果，只用于
  2026-12-15 测量修正前后的对照，不再作为失败判定依据。
  成功 = taskOk=true 且当前冻结断言复算通过。
  主因必填且只能取 FAILURE_CAUSES 之一；主因计数之和必须等于失败任务数。
  逐题"初稿 vs 终稿"用初稿 model（r001）与终稿 model 重新执行冻结案例检查，
  不从终稿反推初稿；缺失证据标记在 evidence.missing，不编造。

用法：
  python -m tools.shape_review                  # 生成 JSON 与 Markdown
  python -m tools.shape_review --check          # 只做一致性校验
  python -m tools.shape_review --round <dir> --out-dir <dir>
  python -m tools.shape_review --json-only / --md-only
"""
from __future__ import annotations

import argparse
import datetime
import json
import os
import re
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

try:  # 私有部署可覆盖默认输出目录；公开版输出到 artifacts/shape-review
    from tools import _private_config
except Exception:  # noqa: BLE001
    _private_config = None

from tools.e2e_assert import _colored_cells  # noqa: E402
from tools.e2e_assert_20 import (  # noqa: E402
    _part_cells_by_pattern, _part_counts, _require_parts, _solid,
)
from tools.e2e_assert_mode20 import (  # noqa: E402
    _components_xz, _components_3d, _bbox, _centroid, resolve_check,
)
from tools.e2e_cases_mode20 import find_m_case  # noqa: E402
from tools.shape_manifest import compute_assertion_version  # noqa: E402

DEFAULT_ROUND = "artifacts/e2e-20/20261114-1332-mode20-paired"
DEFAULT_AB = "artifacts/e2e-20/20261114-ab-analyze-final/ab-analyze.json"
OUT_DIR = getattr(_private_config, "REVIEW_OUT_DIR", "") or os.path.join("artifacts", "shape-review")
JSON_NAME = "历史失败复盘.json"
MD_NAME = "历史失败复盘.md"
ARMS = ("fast", "fidelity")
CASES = [f"M{i:02d}" for i in range(1, 21)]
TARGET_RATIO_MIN = 0.5

FAILURE_CAUSES = (
    "规划遗漏", "几何表达", "部位标注", "修订丢失特征", "块数偏差",
    "结构求解", "评审或断言误判", "运行异常", "证据不足",
)
STAGES = ("plan", "draw", "revise", "solve", "review", "assert")
DVF = ("初稿未画/画错", "修订删掉/退化", "终稿仍有但断言未识别",
       "仅块数不足", "未交付", "不适用（通过）")
STAGE_LABEL = {
    "plan": "规划", "draw": "绘制初稿", "revise": "修订", "solve": "求解/铺砖",
    "review": "视觉评审", "assert": "断言测量",
}


def _read_json(path):
    with open(path, "r", encoding="utf-8") as handle:
        return json.load(handle)


def _rev_no(path):
    """从 model_*_rNNN_*.json 文件名取版本号 NNN；取不到返回 None。"""
    match = re.search(r"_r(\d{3})_", os.path.basename(path))
    return int(match.group(1)) if match else None


def _ctx(model):
    """构造与 check_objects_m 相同的检查上下文（solution 置空：M 组检查不依赖方案步骤）。"""
    return {
        "model": model,
        "solution": {},
        "counts": _part_counts(model),
        "colored": _colored_cells(model),
        "solid": _solid(model),
    }


def _eval_case(case, model):
    """用冻结案例定义重算单个模型的 require_parts 与逐条 feature_checks。"""
    ctx = _ctx(model)
    require_errors = []
    label = f"{case['id']} {case['name']}"
    _require_parts(model, require_errors, label, case.get("require_parts") or [])
    checks = []
    for spec in case.get("checks") or []:
        name, args = spec[0], spec[1:]
        fn = resolve_check(name)
        if fn is None:
            errs = [f"断言配置错误：未知检查 {name}"]
        else:
            try:
                errs = list(fn(ctx, *args) or [])
            except Exception as exc:  # noqa: BLE001 - 复算失败必须可读
                errs = [f"检查 {name} 执行失败：{exc.__class__.__name__}: {exc}"]
        checks.append({"name": name, "errors": errs})
    return require_errors, checks


def _ratio_error(bricks, target):
    """目标块数比未达 50% 时的断言文案（与断言器逐字一致，便于复算核对）。"""
    if not bricks or not target:
        return None
    ratio = bricks / float(target)
    if ratio < TARGET_RATIO_MIN:
        return (f"需求达标档：实际零件 {bricks} / 目标 {target} = {ratio:.1%}"
                f" < {TARGET_RATIO_MIN:.0%}（目标块数未达标）")
    return None


def _audit_assertion(case_id, arm, model):
    """对已确认的断言误判候选做离线复算审计（只依赖最终模型原始几何）。"""
    if not model:
        return None
    ctx = _ctx(model)
    if case_id in ("M05", "M11"):
        narrow = ("塔身", "塔", "tower") if case_id == "M05" else ("城墙", "墙", "wall")
        wide = narrow + ("垛口", "battlements", "crenellation", "女墙")
        fn = resolve_check("crenellated_top_min")
        narrow_err = list(fn(ctx, narrow, 2) or [])
        wide_err = list(fn(ctx, wide, 2) or [])
        _hits, cells = _part_cells_by_pattern(model, ("垛口", "battlements", "crenellation", "女墙"))
        return {
            "kind": "crenellated_top_min",
            "case": case_id, "arm": arm,
            "narrow_patterns": list(narrow),
            "wide_patterns": list(wide),
            "narrow_ok": not narrow_err,
            "wide_ok": not wide_err,
            "wide_errors": wide_err,
            "battlements_cells": len(cells),
        }
    if case_id in ("M03", "M13"):
        required = 2 if case_id == "M03" else 4
        _hits, cells = _part_cells_by_pattern(model, ("桥墩", "桥台", "pier", "abutment"))
        all_comps = len(_components_xz(cells))
        if case_id == "M03":
            contact = {c for c in cells if c[1] <= 1}
            basis = "y<=1（落地层）"
        else:
            contact = {c for c in cells if c[1] >= 1}
            basis = "y>=1（排除落地底板）"
        contact_comps = len(_components_xz(contact))
        return {
            "kind": "g_legs_separate_min", "case": case_id, "arm": arm,
            "required": required, "xz_components_all": all_comps,
            "contact_basis": basis, "contact_components": contact_comps,
            "contact_ok": contact_comps >= required,
        }
    if case_id == "M02" and arm == "fidelity":
        fn = resolve_check("parts_adjacent_min")
        narrow = list(fn(ctx, ("尾巴", "尾", "tail"), ("身体", "body"), 1) or [])
        alias = list(fn(ctx, ("尾巴", "尾", "tail"),
                        ("身体", "body", "躯干", "torso"), 1) or [])
        return {
            "kind": "parts_adjacent_min", "case": case_id, "arm": arm,
            "narrow_ok": not narrow, "alias_ok": not alias,
            "alias_errors": alias,
        }
    return None


def _load_task(round_dir, case_id, arm):
    """读取单臂记录、runRecord、结果、断言与 evidence 目录。"""
    case_dir = os.path.join(round_dir, case_id, arm)
    task_path = os.path.join(case_dir, f"{case_id}.json")
    task = _read_json(task_path)
    evidence_dir = os.path.join(case_dir, "evidence")
    models = sorted(
        (os.path.join(evidence_dir, name) for name in os.listdir(evidence_dir))
        if os.path.isdir(evidence_dir) else [],
    )
    models = [path for path in models if os.path.basename(path).startswith("model_")]
    models.sort(key=lambda p: (_rev_no(p) or 0, os.path.basename(p)))
    task["_path"] = os.path.relpath(task_path, ROOT).replace("\\", "/")
    task["_case_dir"] = case_dir
    task["_evidence_dir"] = evidence_dir
    task["_models"] = [os.path.relpath(p, ROOT).replace("\\", "/") for p in models]
    return task


def _model_json(round_dir, rel_path):
    return _read_json(os.path.join(ROOT, rel_path))


def _evidence_status(task, run_record, metrics, revisions):
    """证据可用性扫描：逐项标记存在/缺失，不把缺失当通过或失败。"""
    assertion = task.get("assertion") or {}
    skipped = assertion.get("skipped")
    artifacts = (task.get("result") or {}).get("artifacts") or {}
    evdir = task.get("_evidence_dir") or ""
    ev_files = sorted(os.listdir(evdir)) if os.path.isdir(evdir) else []
    has_solution = any(name.startswith("solution_") for name in ev_files)
    has_md = any(name.startswith("拼装步骤_") for name in ev_files)
    has_viz = any(name.endswith(".html") for name in ev_files)
    artifact_versions = sorted(artifacts.keys())
    artifact_copied = {
        key: os.path.basename(value) in ev_files for key, value in artifacts.items()
    }
    missing = []
    if not run_record:
        missing.append("runRecord（无运行记录）")
    if not revisions:
        missing.append("model 证据（无模型版本）")
    if metrics is None and not skipped:
        missing.append("assertion.metrics（断言结果缺失且未标注跳过）")
    if not has_solution and (task.get("status") == "done"):
        missing.append("solution_rNNN（交付任务缺方案副本）")
    if not has_md and (task.get("status") == "done"):
        missing.append("拼装步骤.md（交付任务缺步骤文档）")
    missing.append("规划正文（40 例均只落盘 plan 阶段耗时，无规划载荷）")
    missing.append("各中间修订的 solution/砖数（仅终稿 solution 落盘）")
    if not has_viz:
        missing.append("viz HTML（证据目录未复制，仅 result.artifacts 记录文件名）")
    uncopied = [key for key, copied in artifact_copied.items()
                if not copied and not key.startswith("viz_")]
    if uncopied:
        missing.append("产物副本缺失：%s" % "、".join(uncopied))
    returns = {
        "dir": task.get("_case_dir"),
        "evidence_files": ev_files,
        "run_record": bool(run_record),
        "assertion_present": metrics is not None,
        "assertion_skipped": skipped,
        "model_revisions": [r["revision"] for r in revisions],
        "draft_revision": revisions[0]["revision"] if revisions else None,
        "final_revision": revisions[-1]["revision"] if revisions else None,
        "has_solution": has_solution,
        "has_steps_md": has_md,
        "has_viz_html": has_viz,
        "artifact_versions": artifact_versions,
        "artifact_copied": artifact_copied,
        "screenshots": len(task.get("screenshots") or []),
        "plan_payload_present": False,
        "draft_solution_present": False,
        "missing": missing,
    }
    return returns


# ---------------------------------------------------------------- 人工裁定表
# 主因/次因属于定性判断，必须基于下方 evidence 指向的原始字段；数字全部由脚本复算。
# 键为 "<case>/<arm>"，只登记失败任务；成功任务由脚本自动判定。
ADJUDICATION = {
    "M01/fast": {
        "main": "几何表达", "secondary": [],
        "stage": "draw", "dvf": "初稿未画/画错",
        "note": "门只画成 2 格贴面（role=surface, z=1），墙体 y=0 整层实心；wall_opening_min 判门洞高度 1<2。初稿与终稿同一缺陷，无修订介入。",
        "evidence": [
            ("assertion", "assertion.metrics.feature_checks[wall_opening_min].errors"),
            ("draft", "parts[door].role/boxes；layers[y=0..1].rows"),
            ("final", "parts[door].role/boxes；layers[y=0..1].rows"),
        ],
        "confidence": "高",
    },
    "M01/fidelity": {
        "main": "几何表达", "secondary": ["结构求解"],
        "stage": "draw", "dvf": "初稿未画/画错",
        "note": "r001 门洞开口从 y=4 才开始（门未落地），终稿仍只 1 层高；r003 结构候选新增 (4,1,0)/(5,1,0) 两个墙格悬空，使墙面+屋顶并集断开成 [594,2]，该并集检查在 r001 是通过的。",
        "evidence": [
            ("assertion", "assertion.metrics.feature_checks[wall_opening_min/parts_union_components].errors"),
            ("draft", "parts[door].boxes；layers[].rows"),
            ("final", "parts[walls].boxes；layers[].rows"),
            ("run", "runRecord.revisionChain[2].cause；runRecord.structuralCandidates.results[1]"),
        ],
        "confidence": "高",
    },
    "M02/fast": {
        "main": "几何表达", "secondary": [],
        "stage": "draw", "dvf": "初稿未画/画错",
        "note": "两只耳各 4 格、位于头两侧同高（质心 y=7.5 与头相同），不是下垂耳；draw 阶段因耳几何不独立被门禁拒绝 4 次，最终门禁重放复核仍失败。",
        "evidence": [
            ("assertion", "assertion.metrics.feature_checks[part_below_ref].errors；assertion.metrics.final_gate_replay.errors"),
            ("draft", "parts[ear_left/ear_right].boxes；layers[].rows"),
            ("run", "runRecord.rejections[]（kind=gate, partIds=ear_left/ear_right）"),
        ],
        "confidence": "高",
    },
    "M02/fidelity": {
        "main": "几何表达", "secondary": ["评审或断言误判"],
        "stage": "draw", "dvf": "初稿未画/画错",
        "note": "两耳 48 格但 bbox y=6..9 与头 (6..9) 同高、质心 y 相同，未下垂；另 parts_adjacent_min 只找 ('身体','body')，而部位实际命名为 ('躯干','torso')，属断言别名漏配（用 躯干/torso 复算可通过）。",
        "evidence": [
            ("assertion", "assertion.metrics.feature_checks[part_below_ref/parts_adjacent_min].errors"),
            ("draft", "parts[ears].boxes；parts[torso].id/name"),
            ("audit", "assertion_audit.alias_ok"),
        ],
        "confidence": "高",
    },
    "M03/fidelity": {
        "main": "块数偏差", "secondary": ["评审或断言误判"],
        "stage": "solve", "dvf": "仅块数不足",
        "note": "终稿 29 砖 / 目标 100（29%），目标规模硬失败；g_legs_separate_min 因桥墩部位盒把拱圈并入，xz 投影连成 1 块，但落地层（y<=1）左右桥墩实为 2 块，属部位划分导致的误判（视觉复核为两墩一拱）。",
        "evidence": [
            ("assertion", "assertion.metrics.bricks/target_blocks/bricks_ratio"),
            ("final", "parts[pier_left/pier_right].boxes"),
            ("audit", "assertion_audit.contact_components（落地层分立桥墩数）"),
        ],
        "confidence": "中高",
    },
    "M05/fast": {
        "main": "评审或断言误判", "secondary": [],
        "stage": "assert", "dvf": "终稿仍有但断言未识别",
        "note": "垛口另立 battlements 部位（40 格，y=10..11 有凹凸口），但 crenellated_top_min 只对 '塔身' 求顶部剖面；塔身顶面平齐 y=9，故判无垛口。把垛口并入检查部位复算即通过。",
        "evidence": [
            ("assertion", "assertion.metrics.feature_checks[crenellated_top_min].errors"),
            ("final", "parts[tower_body].boxes；parts[battlements].boxes；layers[y=9..11].rows"),
            ("audit", "assertion_audit.wide_ok=True（塔身+垛口并集复算）"),
            ("shot", "01-workbench-result.png（顶部垛口可见）"),
        ],
        "confidence": "高",
    },
    "M05/fidelity": {
        "main": "评审或断言误判", "secondary": [],
        "stage": "assert", "dvf": "终稿仍有但断言未识别",
        "note": "r001 曾因整体过实（g_not_solid_block）失败，r002/r003 已修正；终稿垛口在独立 battlements 部位（32 格）真实成型，但 crenellated_top_min 仍只检查 '塔身' 部位而误判。",
        "evidence": [
            ("assertion", "assertion.metrics.feature_checks[crenellated_top_min].errors"),
            ("final", "parts[tower_body/battlements].boxes；layers[y=9..11].rows"),
            ("audit", "assertion_audit.wide_ok=True（塔身+垛口并集复算）"),
            ("shot", "01-workbench-result.png（顶部垛口可见）"),
        ],
        "confidence": "高",
    },
    "M06/fidelity": {
        "main": "修订丢失特征", "secondary": ["块数偏差"],
        "stage": "revise", "dvf": "修订删掉/退化",
        "note": "r001–r005 的 g_not_solid_block 均通过（r001 填充率 0.516）；r006 class2 coverage 修订缩小包围盒，r007 结构候选终稿填充率升至 0.583>0.58，被判堆实心方块，同时砖数 25/60=41.7% 未达标。",
        "evidence": [
            ("assertion", "assertion.metrics.feature_checks[g_not_solid_block].errors；bricks_ratio"),
            ("draft", "model_*_r001：parts[roots/trunk/canopy].voxels；包围盒填充率"),
            ("final", "model_*_r007：parts[roots/trunk/canopy].voxels；包围盒填充率"),
            ("run", "runRecord.revisionChain[4..6].cause；runRecord.failures（coverage）"),
        ],
        "confidence": "高",
    },
    "M07/fast": {
        "main": "几何表达", "secondary": [],
        "stage": "draw", "dvf": "初稿未画/画错",
        "note": "船身两端截面 28/24 vs 最大截面 31（比值 0.90）> 0.85，未形成收分；初稿即如此，终稿无修订。属阈值边缘失败（差 0.05），需在假设中复核阈值。",
        "evidence": [
            ("assertion", "assertion.metrics.feature_checks[cigar_taper_min].errors"),
            ("draft", "parts[hull].boxes"),
            ("final", "parts[hull].boxes"),
        ],
        "confidence": "高",
    },
    "M07/fidelity": {
        "main": "修订丢失特征", "secondary": [],
        "stage": "revise", "dvf": "修订删掉/退化",
        "note": "r001/r002 的 cigar_taper_min 通过；r003 视觉修订后船身两端比值变为 1.00，r004 回滚到 r003（最高视觉分整模）把退化版本留为终稿；视觉评审本意是修船身过扁，结果收分被删掉。",
        "evidence": [
            ("assertion", "assertion.metrics.feature_checks[cigar_taper_min].errors"),
            ("draft", "model_*_r001：parts[hull].boxes（复算通过）"),
            ("final", "model_*_r004：parts[hull].boxes（复算失败）"),
            ("run", "runRecord.revisionChain[2..3].cause（visual / visual_rollback）"),
        ],
        "confidence": "高",
    },
    "M08/fast": {
        "main": "几何表达", "secondary": [],
        "stage": "draw", "dvf": "初稿未画/画错",
        "note": "两耳各只有 5 格且左右耳在 x=5/6 处相邻，xz 投影连成 1 块，尖形计数 1<2；四爪虽分四个 part，但并集为 1 个 3D 连通块（爪子相互贴连），分组 1<4。初稿=终稿。",
        "evidence": [
            ("assertion", "assertion.metrics.feature_checks[tapered_parts_min/g_part_clusters_min].errors"),
            ("draft", "parts[ear_*].boxes；parts[*paw*].boxes"),
            ("final", "parts[ear_*].boxes；parts[*paw*].boxes"),
        ],
        "confidence": "中高",
    },
    "M08/fidelity": {
        "main": "几何表达", "secondary": [],
        "stage": "draw", "dvf": "初稿未画/画错",
        "note": "双耳各 5 格、两层收分，但左右耳在 x=5/6 相邻，xz 投影合成 1 块，尖形计数 1<2；四爪本次已四块分立通过。初稿即失败，视觉修订未改耳。",
        "evidence": [
            ("assertion", "assertion.metrics.feature_checks[tapered_parts_min].errors"),
            ("draft", "parts[ear_*].boxes"),
            ("final", "parts[ear_*].boxes"),
        ],
        "confidence": "中高",
    },
    "M09/fast": {
        "main": "块数偏差", "secondary": [],
        "stage": "solve", "dvf": "仅块数不足",
        "note": "47 砖 / 目标 100 = 47.0%，距 50% 门槛仅差 3 个百分点；全部特征检查通过。scaleMetrics.estimatedVoxels=380（约 3.8 体素/目标块），规划估计本身偏低。",
        "evidence": [
            ("assertion", "assertion.metrics.bricks/target_blocks/bricks_ratio"),
            ("run", "runRecord.scaleMetrics.estimatedVoxels/actualVoxels"),
        ],
        "confidence": "高",
    },
    "M11/fast": {
        "main": "结构求解", "secondary": ["几何表达"],
        "stage": "draw", "dvf": "未交付",
        "note": "r001 已出现主体(1748 格)与围合内院(420 格)两个连通分量；solve 判零件图不连通（20 组 32 块），连续 7 轮修订打满预算，3 个结构候选均被拒（solve_failed/solve_timeout），任务未交付、无最终产物与断言。",
        "evidence": [
            ("run", "runRecord.failures[]；runRecord.timeline；runRecord.structuralCandidates.results[]"),
            ("assertion", "assertion.skipped（任务未成功，无最终产物）"),
            ("draft", "parts[courtyard].boxes；failures[1].failure.info.components"),
        ],
        "confidence": "高",
    },
    "M12/fast": {
        "main": "几何表达", "secondary": [],
        "stage": "draw", "dvf": "初稿未画/画错",
        "note": "三面白帆的最小维度 6>2（厚实心块，非薄帆）；船身两端端面 40/40 与最大截面 1.00>0.75，没有尖艏尖艉；初稿=终稿，无修订。",
        "evidence": [
            ("assertion", "assertion.metrics.feature_checks[thin_plate_min/cigar_taper_min].errors"),
            ("draft", "parts[sail_*].boxes；parts[hull/bow/stern].boxes"),
            ("final", "parts[sail_*].boxes；parts[hull/bow/stern].boxes"),
        ],
        "confidence": "高",
    },
    "M12/fidelity": {
        "main": "几何表达", "secondary": ["块数偏差"],
        "stage": "draw", "dvf": "初稿未画/画错",
        "note": "帆最小维度 7>2；并集检查显示前桅+前帆（42 格）、后桅+后帆（34 格）与船身主体分成 3 个 3D 连通块（桅帆悬空），r001 与终稿同样；砖数 114/260=43.8% 未达标。",
        "evidence": [
            ("assertion", "assertion.metrics.feature_checks[thin_plate_min/parts_union_components].errors；bricks_ratio"),
            ("draft", "各 part boxes；并集连通分量 [1046,42,34]"),
            ("final", "各 part boxes；并集连通分量 [928,42,34]"),
        ],
        "confidence": "高",
    },
    "M13/fast": {
        "main": "几何表达", "secondary": ["块数偏差"],
        "stage": "draw", "dvf": "初稿未画/画错",
        "note": "两端引桥只画了一侧（pair_sides 左/右 1/0）；桥面与桥墩体素 6-邻接接触面 0（空间未搭接）；砖数 81/260=31.2%。初稿=终稿。",
        "evidence": [
            ("assertion", "assertion.metrics.feature_checks[pair_sides_min/parts_adjacent_min].errors；bricks_ratio"),
            ("draft", "parts[ramps].boxes；parts[bridge_body/piers].boxes"),
            ("final", "parts[ramps].boxes；parts[bridge_body/piers].boxes"),
        ],
        "confidence": "高",
    },
    "M13/fidelity": {
        "main": "评审或断言误判", "secondary": [],
        "stage": "assert", "dvf": "终稿仍有但断言未识别",
        "note": "四组桥墩部位含 y=0 整层落地底板，xz 投影连成 1 块，g_legs_separate_min 判 1<4；排除落地底板后 y>=1 的四根墩柱是 4 个独立分量，视觉复核也是三孔四墩。其余检查含砖数(62%)均通过。",
        "evidence": [
            ("assertion", "assertion.metrics.feature_checks[g_legs_separate_min].errors"),
            ("final", "parts[piers].boxes（含 y=0 底板 + 4 根墩柱）"),
            ("audit", "assertion_audit.contact_components=4（排除底板复算）"),
            ("shot", "01-workbench-result.png（三孔四墩可见）"),
        ],
        "confidence": "高",
    },
    "M14/fast": {
        "main": "几何表达", "secondary": ["评审或断言误判"],
        "stage": "draw", "dvf": "初稿未画/画错",
        "note": "云梯 bbox y=10..13 完全落在车身水平包围盒内，xz 外伸 0<1（没有真正伸出车体）；另 color_ratio_min 要求白色占比>=5%，但需求原文只写红色车身，未要求白色涂装（断言口径超出原文）。",
        "evidence": [
            ("assertion", "assertion.metrics.feature_checks[part_extends_beyond/color_ratio_min].errors"),
            ("draft", "parts[ladder].boxes；parts[body].boxes"),
            ("final", "parts[ladder].boxes；parts[body].boxes"),
        ],
        "confidence": "高",
    },
    "M14/fidelity": {
        "main": "几何表达", "secondary": ["评审或断言误判"],
        "stage": "draw", "dvf": "初稿未画/画错",
        "note": "云梯基段+伸出段水平包围盒仍在车身内（外伸 0<1）；视觉修订被回滚（revisionChain visual_rollback），终稿 r002 与 r001 几何等价；最终门禁重放还因 ladder 不满足几何独立判据失败；白色占比 2%<5% 同为超原文口径。",
        "evidence": [
            ("assertion", "assertion.metrics.feature_checks[part_extends_beyond/color_ratio_min].errors；final_gate_replay.errors"),
            ("draft", "parts[ladder/ladder_ext].boxes；parts[body].boxes"),
            ("run", "runRecord.revisionChain[1]（visual_rollback）；runRecord.failures"),
        ],
        "confidence": "高",
    },
    "M15/fast": {
        "main": "部位标注", "secondary": [],
        "stage": "draw", "dvf": "终稿仍有但断言未识别",
        "note": "部位清单没有头部：body(躯干) 462 格、bbox (3..10,4..8,6..18) 覆盖头胸整体；同题高保真把头部另立 head(象头) 230 格 + body 258 格，本臂头部几何并入躯干部位但未独立命名/绑定，导致 require_parts 判缺头及 3 条依赖头部的检查连锁失败。",
        "evidence": [
            ("assertion", "assertion.metrics.requirement_tier.require_parts.errors"),
            ("final", "parts[body].boxes/layers[].rows（含头胸整体）"),
            ("run", "runRecord.revisionChain[0]（部位绑定通过，头部未单独成部位）"),
        ],
        "confidence": "中",
    },
    "M15/fidelity": {
        "main": "几何表达", "secondary": ["块数偏差"],
        "stage": "draw", "dvf": "初稿未画/画错",
        "note": "两耳各 40 格但相对头部 x 向伸出 0<1（贴在头侧未外张）；四腿 xz 投影仅 2 块<4（两两合并）；砖数 98/220=44.5%。初稿=终稿。",
        "evidence": [
            ("assertion", "assertion.metrics.feature_checks[part_extends_beyond/g_legs_separate_min].errors；bricks_ratio"),
            ("draft", "parts[ear_*/leg_*].boxes"),
            ("final", "parts[ear_*/leg_*].boxes"),
        ],
        "confidence": "高",
    },
    "M16/fast": {
        "main": "几何表达", "secondary": ["块数偏差"],
        "stage": "draw", "dvf": "初稿未画/画错",
        "note": "四条塔腿 xz 投影 4 块但每块 y=0..4 水平轮廓不变（直柱），外张量 0.12<0.5；砖数 57/320=17.8%，scaleMetrics.estimatedVoxels=320（1 体素/目标块）。",
        "evidence": [
            ("assertion", "assertion.metrics.feature_checks[legs_splay_min].errors；bricks_ratio"),
            ("draft", "parts[legs].boxes（每腿逐层 bbox 相同）"),
            ("run", "runRecord.scaleMetrics.estimatedVoxels"),
        ],
        "confidence": "高",
    },
    "M16/fidelity": {
        "main": "几何表达", "secondary": ["块数偏差"],
        "stage": "draw", "dvf": "初稿未画/画错",
        "note": "legs 部位 416 格为 1 个 3D 连通块（四腿被横向结构连成整体），xz 投影 1 块，g_part_clusters 1<4 且无法验证外张；终稿视觉呈阶梯金字塔而非外张四腿；砖数 132/320=41.2%；两次视觉修订后回滚，终稿由结构候选补桥接。",
        "evidence": [
            ("assertion", "assertion.metrics.feature_checks[g_part_clusters_min/legs_splay_min].errors；bricks_ratio"),
            ("draft", "parts[legs/arch].boxes"),
            ("final", "parts[legs/arch].boxes"),
            ("shot", "01-workbench-result.png（整体为层叠台阶）"),
        ],
        "confidence": "高",
    },
    "M17/fidelity": {
        "main": "几何表达", "secondary": ["块数偏差"],
        "stage": "draw", "dvf": "初稿未画/画错",
        "note": "三片贝壳屋顶共 630 格，但全模斜面字符 0、各层均无斜坡，shell_roof_min 判 0<6；砖数 124/260=47.7%。初稿=终稿，结构候选只补了连通桥接，未重塑屋面。",
        "evidence": [
            ("assertion", "assertion.metrics.feature_checks[shell_roof_min].errors；bricks_ratio"),
            ("draft", "parts[shell_*].boxes；layers[].rows（无斜坡字符）"),
            ("final", "parts[shell_*].boxes；layers[].rows（无斜坡字符）"),
            ("shot", "01-workbench-result.png（方块堆叠、无贝壳曲线）"),
        ],
        "confidence": "高",
    },
    "M18/fast": {
        "main": "几何表达", "secondary": ["块数偏差"],
        "stage": "draw", "dvf": "初稿未画/画错",
        "note": "吊舱部位 64 格，3D 连通块只有 6 块（部分舱体相互贴连被合并）<8；周向区段 6/8<8；砖数 90/280=32.1%。class1 support 修订只改平台支撑，未改吊舱。",
        "evidence": [
            ("assertion", "assertion.metrics.feature_checks[perimeter_objects_min].errors；bricks_ratio"),
            ("draft", "parts[gondolas].boxes；3D 连通块 6"),
            ("final", "parts[gondolas].boxes；3D 连通块 6"),
        ],
        "confidence": "高",
    },
    "M18/fidelity": {
        "main": "几何表达", "secondary": ["块数偏差"],
        "stage": "draw", "dvf": "初稿未画/画错",
        "note": "吊舱部位 108 格压成 4 个 3D 连通块（两个 42 格大块各含多个舱位合并）<8；砖数 81/280=28.9%，scaleMetrics.estimatedVoxels=1400。视觉评审两次指认轮面/吊舱缺失，修订均回滚。",
        "evidence": [
            ("assertion", "assertion.metrics.feature_checks[perimeter_objects_min].errors；bricks_ratio"),
            ("draft", "parts[gondola].boxes；3D 连通块 4"),
            ("final", "parts[gondola].boxes；3D 连通块 4"),
            ("run", "runRecord.revisionChain[1..5]；runRecord.failures（visual/disconnected）"),
        ],
        "confidence": "高",
    },
    "M19/fast": {
        "main": "块数偏差", "secondary": [],
        "stage": "solve", "dvf": "仅块数不足",
        "note": "70 砖 / 目标 220 = 31.8%，无任何特征检查失败；scaleMetrics.estimatedVoxels=950。",
        "evidence": [
            ("assertion", "assertion.metrics.bricks/target_blocks/bricks_ratio"),
            ("run", "runRecord.scaleMetrics"),
        ],
        "confidence": "高",
    },
    "M19/fidelity": {
        "main": "块数偏差", "secondary": [],
        "stage": "solve", "dvf": "仅块数不足",
        "note": "64 砖 / 目标 220 = 29.1%，无特征检查失败；视觉评审 4/5 只是诊断，不参与需求断言判定；多次修订/回滚后终稿仍规模不足。",
        "evidence": [
            ("assertion", "assertion.metrics.bricks/target_blocks/bricks_ratio"),
            ("run", "runRecord.scaleMetrics；runRecord.revisionChain"),
        ],
        "confidence": "高",
    },
    "M20/fidelity": {
        "main": "块数偏差", "secondary": [],
        "stage": "solve", "dvf": "仅块数不足",
        "note": "118 砖 / 目标 320 = 36.9%，无特征检查失败；视觉修订两次后回滚，终稿规模仍不足。",
        "evidence": [
            ("assertion", "assertion.metrics.bricks/target_blocks/bricks_ratio"),
            ("run", "runRecord.scaleMetrics；runRecord.revisionChain"),
        ],
        "confidence": "高",
    },
}


HYPOTHESES = {
    "几何表达": {
        "title": "把需求特征编译成可检查的几何约束，而不是只写在名称/notes 里",
        "hypothesis": "若在造型指令与门禁中强制核心特征以可验证几何表达（门洞≥2 层贯通、垂耳质心低于头≥1 层、薄帆最薄维度≤2、尖耳逐层收分且相互分离、塔腿外张≥0.5、吊舱≥8 个独立块、云梯水平外伸≥1 格、屋面出现斜坡体素），则当前断言下 17 例几何表达失败中多数可转为通过（旧断言下 18 例；M12-fast 经 2026-12-15 测量修正后已通过）。",
        "falsify": "在冻结题上重跑：若加入约束后对应检查通过数没有增加，或只提高砖数而几何检查仍失败，或出现新的门禁/求解失败，则假设被证伪。",
        "evidence": "逐题 final model 的 parts[].boxes/layers[].rows 与 feature_checks；代表 M16-fid、M08-fid、M12-fast、M17-fid、M18-fid、M14-fid、M01-fast、M02-fast。",
    },
    "块数偏差": {
        "title": "目标块数应驱动零件数预算，而不是只给一个体素估计",
        "hypothesis": "若 plan_scale 把「目标 N 块」换算为零件数预算（≈N），并在初稿后校验 bricks_ratio 与目标误差、必要时扩写细节/加块，则当前断言下 5 例主因与若干次因的块数不足可改善；尤其 M09-fast（47.0%）只差 3 个百分点。",
        "falsify": "重跑后若 bricks_ratio 仍<50%（例如被求解器合并、或细节被门禁删掉），或块数提高但需求断言通过数不升，则假设被证伪。",
        "evidence": "assertion.metrics.bricks/target_blocks/bricks_ratio；runRecord.scaleMetrics.estimatedVoxels；代表 M16-fast(17.8%)、M19-fid(29.1%)、M20-fid(36.9%)、M09-fast(47.0%)、M03-fid(29.0%)。",
    },
    "评审或断言误判": {
        "title": "检查器输入部位与需求部位对齐，避免把真实特征判没",
        "hypothesis": "2026-12-15 已按此假设修正检查输入并离线重放：顶部独立垛口并入（M05 两臂、M11-fast）、桥墩按落地层独立墩脚统计（M13-fidelity）、薄帆分块判定/尖艏尖艉端部并入（M12-fast）、长鼻底部下垂口径（M15-fidelity）后，这些任务转为通过；历史 40 臂复算需求断言通过 10→14 例、回归 0，证明旧断言误判已被当前冻结断言修正。",
        "falsify": "若修检查输入后视觉人工复核认为该特征不成立（例如垛口只是平顶、桥墩实际连成墙），或修复导致其他案例判定翻转，则假设被证伪；本轮未见回归翻转。",
        "evidence": "assertion_audit（wide_ok/contact_components/alias_ok）与 final model 原始几何；M05-fast、M05-fid、M11-fast、M12-fast、M13-fid、M15-fid。",
    },
    "修订丢失特征": {
        "title": "修订后必须回归检查初稿已通过的需求断言",
        "hypothesis": "若每次视觉/结构修订后重算需求检查，并把「初稿已通过、修订后失败」视为禁止退化（拒绝该修订或回滚到上一通过稿，而不是最高视觉分稿），则 M06-fid、M07-fid 可保持通过。",
        "falsify": "若回滚到上一通过稿导致结构/统一校验失败，或视觉分下降到不可接受，则需先解决取舍再验证该假设。",
        "evidence": "model_*_r001..r007 的复算结果与 revisionChain cause；M06-fid（r007 填充率 0.583）、M07-fid（r003/r004 收分 1.00）。",
    },
    "部位标注": {
        "title": "需求列出的部位必须独立成 part，不能并入相邻部位",
        "hypothesis": "若要求头部等需求部位独立命名/绑定（禁止并入躯干），M15-fast 的缺头及 3 条连锁失败可通过；几何体量显示头部已并入 body。",
        "falsify": "若拆分后该部位几何不成立（无法通过门禁最小体量/独立判据），或拆分反而造成结构断裂，则假设被证伪。",
        "evidence": "parts[body].boxes 与同题 fidelity 的 head/body 对照；require_parts 错误。",
    },
    "结构求解": {
        "title": "初稿阶段先验整体连通性，再进入铺砖",
        "hypothesis": "若 draw 后对需求部位并集做连通预检（内院/主体必须搭接或允许一次桥接），M11-fast 不必在 solve 7 轮打满预算后未交付。",
        "falsify": "若预检后桥接仍无法满足零件级连通或导致预算超时，则假设被证伪。",
        "evidence": "runRecord.failures/timeline/structuralCandidates；r001 主体 1748 格与内院 420 格两个分量。",
    },
}


def _build_task(round_dir, case_id, arm, case):
    task = _load_task(round_dir, case_id, arm)
    run_record = task.get("runRecord") or {}
    result = task.get("result") or {}
    assertion = task.get("assertion") or {}
    metrics = assertion.get("metrics")
    revisions, draft_eval, final_eval = [], None, None
    for index, rel in enumerate(task["_models"]):
        model = _model_json(round_dir, rel)
        item = {
            "revision": "r%03d" % (_rev_no(rel) or 0),
            "revisionNote": model.get("revisionNote"),
            "file": rel,
        }
        revisions.append(item)
        evaluated = _eval_case(case, model)
        if index == 0:
            draft_eval = evaluated
        if index == len(task["_models"]) - 1:
            final_eval = evaluated
    final_model = _model_json(round_dir, task["_models"][-1]) if task["_models"] else None
    status = task.get("status")
    task_ok = bool(task.get("taskOk"))
    assert_ok = task.get("assertOk")
    delivered = status == "done"
    target = metrics.get("target_blocks") if metrics else None
    bricks = metrics.get("bricks") if metrics else None
    ratio = metrics.get("bricks_ratio") if metrics else None
    attempts = run_record.get("drawAttempts") or []
    draw_requests = max(
        [int(item.get("request") or 0) for item in attempts if isinstance(item, dict)] or [0]
    )
    requirement_errors_recorded = ((metrics or {}).get("requirement_tier") or {}).get("errors") or []
    recomputed_errors = []
    if delivered and final_eval is not None:
        require_errors, check_errors = final_eval
        recomputed_errors = list(require_errors)
        for item in check_errors:
            recomputed_errors.extend(item["errors"])
        block_err = _ratio_error(bricks, target)
        if block_err:
            recomputed_errors.append(block_err)
    # 旧记录失败项中不属于「部位/特征检查」与「目标块数」的错误（评审过期、最终
    # 门禁、数据项等）无法用几何复算覆盖，必须保留为失败，不能当成测量修正翻转。
    recorded_feature_errors = set()
    for item in ((metrics or {}).get("feature_checks") or []):
        recorded_feature_errors |= set(item.get("errors") or [])
    recorded_require = (((metrics or {}).get("require_parts") or {}).get("errors")) or []
    recorded_feature_errors |= set(recorded_require)
    recorded_non_feature_errors = [
        error for error in requirement_errors_recorded
        if error not in recorded_feature_errors
        and "目标块数" not in error and "需求达标档" not in error
    ]
    recorded_ok = (assert_ok is True)
    recomputed_ok = None
    if delivered:
        recomputed_ok = (not recomputed_errors) and (not recorded_non_feature_errors)
    matches = (set(recomputed_errors) == set(requirement_errors_recorded)) if delivered else None
    failed = (not task_ok) or (recomputed_ok is False)
    if not delivered:
        basis = "未交付"
    elif recomputed_ok is not True:
        basis = "交付但需求断言未通过"
    else:
        basis = "通过"
    measurement_flip = None
    if delivered and recorded_ok is False and recomputed_ok is True:
        recorded_fail_names = [
            item.get("name") for item in ((metrics or {}).get("feature_checks") or [])
            if item.get("errors")
        ]
        if recorded_require:
            recorded_fail_names.append("require_parts")
        if any(("目标块数" in error or "需求达标档" in error)
               for error in requirement_errors_recorded):
            recorded_fail_names.append("target_blocks")
        measurement_flip = {
            "from": "旧断言记录未通过",
            "to": "当前冻结断言复算通过",
            "recorded_failing": recorded_fail_names,
            "recorded_errors": list(requirement_errors_recorded),
            "recomputed_errors": list(recomputed_errors),
        }
    feature_failures = []
    if final_eval is not None:
        require_errors, check_errors = final_eval
        draft_req, draft_checks = draft_eval if draft_eval else ([], [])
        draft_failed_names = {
            item["name"] for item in draft_checks if item["errors"]
        }
        for item in check_errors:
            if not item["errors"]:
                continue
            feature_failures.append({
                "name": item["name"],
                "errors": item["errors"],
                "draft_ok": item["name"] not in draft_failed_names,
            })
        if require_errors:
            feature_failures.append({
                "name": "require_parts",
                "errors": require_errors,
                "draft_ok": not draft_req,
            })
    block_fail = bool(target and bricks and bricks / float(target) < TARGET_RATIO_MIN)
    audit = _audit_assertion(case_id, arm, final_model)
    evidence = _evidence_status(task, run_record, metrics, revisions)
    row = {
        "case": case_id, "arm": arm, "mode": task.get("mode"),
        "run_id": task.get("runId") or run_record.get("runId"),
        "job_id": task.get("job_id") or task.get("jobId"),
        "status": status, "outcome": task.get("outcome"),
        "task_ok": task_ok, "assert_ok": assert_ok, "delivered": delivered,
        "failed": failed, "failure_basis": basis,
        "elapsed_s": task.get("elapsedFinal"),
        "review_overall": ((result.get("review") or {}).get("scores") or {}).get("overall"),
        "review_flag": result.get("review_flag"),
        "target_blocks": target, "bricks": bricks, "bricks_ratio": ratio,
        "target_ok": (ratio is not None and ratio >= TARGET_RATIO_MIN) if ratio is not None else None,
        "block_fail": block_fail,
        "validation_ok": (metrics or {}).get("validation_ok"),
        "final_gate_ok": (metrics or {}).get("final_gate_ok"),
        "final_gate_errors": ((metrics or {}).get("final_gate_replay") or {}).get("errors") or [],
        "version_overwrites": (metrics or {}).get("version_overwrites"),
        "review_stale": (metrics or {}).get("review_stale"),
        "draw_attempts": len(attempts),
        "draw_requests": draw_requests,
        "rejections": len(run_record.get("rejections") or []),
        "failures": [
            {"kind": item.get("kind"), "stage": item.get("stage"),
             "message": (item.get("message") or (item.get("errors") or [""])[0])[:300]}
            for item in (run_record.get("failures") or [])
        ],
        "rejection_summaries": [
            {"phase": item.get("phase"), "request": item.get("request"),
             "kind": item.get("kind"), "summary": (item.get("summary") or "")[:200]}
            for item in (run_record.get("rejections") or [])
        ],
        "timeline_phases": [item.get("phase") for item in (run_record.get("timeline") or [])],
        "revision_chain": [
            {"revision": item.get("revision"), "cause": item.get("cause"),
             "rolledBackTo": item.get("rolledBackTo")}
            for item in (run_record.get("revisionChain") or [])
        ],
        "revisions": revisions,
        "scale_metrics": run_record.get("scaleMetrics"),
        "requirement_errors_recorded": requirement_errors_recorded,
        "requirement_errors_recomputed": recomputed_errors,
        "recompute_matches_recorded": matches,
        "measurement_flip": measurement_flip,
        "feature_failures": feature_failures,
        "requirement_ok": recomputed_ok,
        "assertion_ok_recorded": assert_ok,
        "assert_ok_recomputed": recomputed_ok,
        "assertion_audit": audit,
        "evidence": evidence,
        "assertion_skipped": assertion.get("skipped"),
    }
    if failed:
        verdict = ADJUDICATION.get(f"{case_id}/{arm}")
        if verdict is None:
            raise SystemExit(f"失败任务缺人工裁定：{case_id}/{arm}")
        if verdict["main"] not in FAILURE_CAUSES:
            raise SystemExit(f"主因不在固定分类：{case_id}/{arm} -> {verdict['main']}")
        row.update({
            "main_cause": verdict["main"],
            "secondary_causes": list(verdict["secondary"]),
            "earliest_stage": verdict["stage"],
            "draft_vs_final": verdict["dvf"],
            "attribution_note": verdict["note"],
            "confidence": verdict["confidence"],
        })
        resolved = []
        for source, field in verdict["evidence"]:
            if source == "assertion":
                path = task["_path"]
            elif source in ("draft", "final"):
                path = task["_models"][0 if source == "draft" else -1]
            elif source == "run":
                path = task["_path"]
            elif source == "shot":
                path = os.path.relpath(
                    os.path.join(task["_case_dir"], field.split("（")[0]), ROOT
                ).replace("\\", "/")
                field = field
            else:
                path = None
            resolved.append({"source": source, "file": path, "field": field})
        row["evidence_refs"] = resolved
    else:
        row.update({
            "main_cause": None, "secondary_causes": [],
            "earliest_stage": None, "draft_vs_final": "不适用（通过）",
            "attribution_note": "需求断言全部通过，无失败归因。",
            "confidence": "高", "evidence_refs": [],
        })
    return row


def _stats(tasks):
    failures = [t for t in tasks if t["failed"]]
    passes = [t for t in tasks if not t["failed"]]
    cause_counts = {cause: 0 for cause in FAILURE_CAUSES}
    for task in failures:
        cause_counts[task["main_cause"]] += 1
    total = len(failures)
    main_counts = [
        {"cause": cause, "count": count,
         "share": round(count / float(total), 4) if total else 0.0}
        for cause, count in cause_counts.items() if count
    ]
    main_counts.sort(key=lambda item: (-item["count"],
                                       FAILURE_CAUSES.index(item["cause"])))
    secondary_counts = {cause: 0 for cause in FAILURE_CAUSES}
    for task in failures:
        for cause in task["secondary_causes"]:
            secondary_counts[cause] += 1
    secondary = [
        {"cause": cause, "count": count,
         "share": round(count / float(total), 4) if total else 0.0}
        for cause, count in secondary_counts.items() if count
    ]
    secondary.sort(key=lambda item: -item["count"])
    dvf_counts = {key: 0 for key in DVF}
    for task in failures:
        dvf_counts[task["draft_vs_final"]] += 1
    stage_counts = {key: 0 for key in STAGES}
    for task in failures:
        if task["earliest_stage"] in stage_counts:
            stage_counts[task["earliest_stage"]] += 1
    by_arm = {}
    for arm in ARMS:
        arm_tasks = [t for t in tasks if t["arm"] == arm]
        by_arm[arm] = {
            "tasks": len(arm_tasks),
            "failed": sum(1 for t in arm_tasks if t["failed"]),
            "delivered": sum(1 for t in arm_tasks if t["delivered"]),
            "assert_passed": sum(1 for t in arm_tasks if not t["failed"]),
        }
    by_tier = {}
    for tier, ids in (("简单", CASES[:10]), ("复杂", CASES[10:])):
        tier_tasks = [t for t in tasks if t["case"] in ids]
        tier_failures = [t for t in tier_tasks if t["failed"]]
        counts = {}
        for task in tier_failures:
            counts[task["main_cause"]] = counts.get(task["main_cause"], 0) + 1
        by_tier[tier] = {
            "tasks": len(tier_tasks), "failed": len(tier_failures),
            "main_causes": counts,
        }
    block_below = [t for t in tasks if t["block_fail"]]
    gate_fail = [t for t in tasks if t["final_gate_ok"] is False]
    audit_hits = {}
    for task in tasks:
        audit = task.get("assertion_audit") or {}
        if not audit:
            continue
        if audit.get("kind") == "crenellated_top_min":
            audit_hits.setdefault("crenellated_top_min", []).append({
                "case": task["case"], "arm": task["arm"],
                "narrow_ok": audit.get("narrow_ok"), "wide_ok": audit.get("wide_ok"),
            })
        elif audit.get("kind") == "g_legs_separate_min":
            audit_hits.setdefault("g_legs_separate_min", []).append({
                "case": task["case"], "arm": task["arm"],
                "all": audit.get("xz_components_all"),
                "contact": audit.get("contact_components"),
                "required": audit.get("required"),
            })
        elif audit.get("kind") == "parts_adjacent_min":
            audit_hits.setdefault("parts_adjacent_min", []).append({
                "case": task["case"], "arm": task["arm"],
                "narrow_ok": audit.get("narrow_ok"), "alias_ok": audit.get("alias_ok"),
            })
    return {
        "tasks_total": len(tasks), "failed": len(failures), "passed": len(passes),
        "failure_basis": {
            "delivered_assert_failed": sum(
                1 for t in failures if t["failure_basis"] == "交付但需求断言未通过"),
            "not_delivered": sum(1 for t in failures if not t["delivered"]),
        },
        "main_cause_counts": main_counts,
        "main_cause_sum": sum(item["count"] for item in main_counts),
        "secondary_cause_counts": secondary,
        "draft_vs_final_counts": dvf_counts,
        "stage_counts": stage_counts,
        "by_arm": by_arm,
        "by_tier": by_tier,
        "block_below_half": len(block_below),
        "block_below_half_cases": [f"{t['case']}/{t['arm']}" for t in block_below],
        "final_gate_replay_failed": len(gate_fail),
        "final_gate_replay_failed_cases": [f"{t['case']}/{t['arm']}" for t in gate_fail],
        "assertion_audit": audit_hits,
    }


def _side_evidence(ab_path):
    path = os.path.join(ROOT, ab_path)
    if not os.path.exists(path):
        return {"present": False, "path": ab_path,
                "note": "几何契约 A/B 分析产物缺失，旁证小节标为未获得。"}
    data = _read_json(path)
    groups = data.get("groups") or {}
    keys = ("delivered", "requirementPass", "assertPass", "supportTotal",
            "contractChecksTotal", "contractViolations", "contractIntercepts",
            "interceptedCases", "repairedCases", "contractRepairRate",
            "finalGateBad", "versionHashBad", "elapsedMedian", "drawMedian")
    out = {"present": True, "path": ab_path, "arms": {}}
    for arm in ("off", "on"):
        group = (groups.get(arm) or {}).get("ALL") or {}
        out["arms"][arm] = {key: group.get(key) for key in keys if key in group}
    pairs = []
    for case in data.get("cases") or []:
        off = case.get("off") or {}
        on = case.get("on") or {}
        pairs.append({
            "case": case.get("case"), "suite": case.get("suite"),
            "off_delivered": off.get("taskOk"), "on_delivered": on.get("taskOk"),
            "off_requirement_ok": off.get("requirement_ok"),
            "on_requirement_ok": on.get("requirement_ok"),
        })
    out["cases"] = pairs
    out["verdict"] = data.get("verdict") or {}
    out["gates"] = [
        {"id": gate.get("id"), "title": gate.get("title"), "status": gate.get("status")}
        for gate in (data.get("gates") or [])
    ]
    out["note"] = "旁证分母为几何契约 OFF/ON 真实任务（20 例×2 臂，多轮中位），与本附件 40 任务分母不同，不混算。"
    return out


def _top3(stats, hypotheses, failures):
    top = []
    for item in stats["main_cause_counts"][:3]:
        cause = item["cause"]
        hypothesis = HYPOTHESES.get(cause) or {
            "title": cause, "hypothesis": "待补充", "falsify": "待补充",
        }
        matched = [task for task in failures if task["main_cause"] == cause]
        top.append({
            "rank": len(top) + 1,
            "cause": cause,
            "count": item["count"],
            "share": item["share"],
            "representative_cases": [task["case"] + "/" + task["arm"] for task in matched],
            "evidence_refs": [
                {"case_arm": task["case"] + "/" + task["arm"],
                 "run_id": task["run_id"],
                 "refs": task["evidence_refs"]}
                for task in matched[:3]
            ],
            "hypothesis": hypothesis,
        })
    return top


def build_report(round_dir=DEFAULT_ROUND, ab_path=DEFAULT_AB):
    """从原始证据生成完整复盘报告字典（tasks/stats/top3/旁证/自检）。"""
    round_abs = os.path.join(ROOT, round_dir)
    if not os.path.isdir(round_abs):
        raise SystemExit(f"证据目录不存在：{round_dir}")
    tasks = []
    for case_id in CASES:
        case = find_m_case(case_id)
        if case is None:
            raise SystemExit(f"无法定位冻结案例：{case_id}")
        for arm in ARMS:
            tasks.append(_build_task(round_dir, case_id, arm, case))
    stats = _stats(tasks)
    report = {
        "schema": "legogod-shape-review-v1",
        "generated_at": datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "round_dir": round_dir,
        "scope": {
            "tasks": len(tasks), "cases": 20, "arms": list(ARMS),
            "source": "M01–M20 × fast/fidelity 双模式真实浏览器任务（单轮）",
            "read_only": True,
        },
        "failure_definition": [
            "失败 = 未交付（taskOk=false）或已交付但按当前冻结断言复算未通过（部位/特征/目标块数/数据项）。",
            "成功 = taskOk=true 且当前冻结断言复算通过。",
            "主因必填且取固定九分类之一；主因计数之和必须等于失败任务数。",
            "同一任务可同时有多个问题：主因只取一个，按『最早可观察偏差 + 修复次因后仍会失败』确定，其余记次因；次因可重复出现但不能替代主因。",
            "未交付任务不执行需求断言（assertion.skipped），仍计失败；其主因由运行记录（timeline/failures/structuralCandidates）与初稿几何归因。",
            "初稿 vs 终稿：对 r001 与终稿 model 重新执行当前冻结案例检查，不从终稿反推初稿。",
            "旧断言结果：运行记录中的 assertOk/requirement_tier.errors 保留为 recorded，只用于 2026-12-15 测量修正前后对照（见第一节测量修正小节）。",
        ],
        "taxonomy": list(FAILURE_CAUSES),
        "tasks": tasks,
        "stats": stats,
        "top3": _top3(stats, HYPOTHESES, [t for t in tasks if t["failed"]]),
        "hypotheses": HYPOTHESES,
        "side_evidence": _side_evidence(ab_path),
        "limitations": [
            "40 个任务为单轮真实运行，只作本轮观察，不宣称统计显著。",
            "plan 阶段只落盘起止耗时，规划正文不可得；规划遗漏只能由初稿几何与部位清单间接判断。",
            "各中间修订只落盘 model，没有 solution/砖数；初稿→终稿的砖数变化不可复算。",
            "历史运行记录中的断言结果是 2026-12-15 测量修正前的旧断言；本附件按当前冻结断言重算，旧→新翻转见第一节（仅测量修正，不计产品收益）。",
            "本轮不做盲评，美观度/主体辨识度未参与失败口径。",
        ],
    }
    version = compute_assertion_version("M")
    recorded_pass = [t for t in tasks if t.get("assertion_ok_recorded") is True]
    flips = [t for t in tasks if t.get("measurement_flip")]
    report["scope"]["assertionVersion"] = version["id"]
    report["measurement_correction"] = {
        "scenario": "2026-12-15 测量修正后按当前冻结断言重算历史 40 臂",
        "assertionVersion": version["id"],
        "recordedRequirementPass": len(recorded_pass),
        "recomputedRequirementPass": sum(1 for t in tasks if not t["failed"]),
        "flipCount": len(flips),
        "flips": [
            {"case": t["case"], "arm": t["arm"], "runId": t["run_id"],
             "recordedFailing": t["measurement_flip"]["recorded_failing"],
             "recordedErrors": t["measurement_flip"]["recorded_errors"]}
            for t in flips
        ],
        "note": "翻转任务均为仅测量修正（旧断言误判被离线复算证实），不计产品收益；"
                "评审/数据项等非几何失败保留为真实失败。",
    }
    report["self_check"] = _self_check(report)
    return report


def _self_check(report):
    tasks = report["tasks"]
    stats = report["stats"]
    failures = [t for t in tasks if t["failed"]]
    checks = {
        "task_count_40": len(tasks) == 40,
        "case_arm_coverage": len({(t["case"], t["arm"]) for t in tasks}) == 40,
        "failure_computed": len(failures) == report["stats"]["failed"],
        "main_cause_sum_matches_failures":
            stats["main_cause_sum"] == len(failures),
        "all_failures_have_main_cause":
            all(t["main_cause"] in FAILURE_CAUSES for t in failures),
        "all_successes_have_no_cause":
            all(t["main_cause"] is None for t in tasks if not t["failed"]),
        "taxonomy_fixed": tuple(report["taxonomy"]) == FAILURE_CAUSES,
        "stage_valid": all(t["earliest_stage"] in STAGES for t in failures),
        "dvf_valid": all(t["draft_vs_final"] in DVF for t in failures),
        "recomputed_requirement_consistent":
            all(t["assert_ok_recomputed"] is (not t["failed"]) for t in tasks if t["delivered"]),
        "measurement_correction_documented":
            len([t for t in tasks if t.get("measurement_flip")])
            == (report.get("measurement_correction") or {}).get("flipCount")
            and (report.get("measurement_correction") or {}).get("recomputedRequirementPass")
            == stats["passed"],
        "recorded_pass_documented":
            (report.get("measurement_correction") or {}).get("recordedRequirementPass")
            == len([t for t in tasks if t.get("assertion_ok_recorded") is True]),
    }
    checks["all_ok"] = all(checks.values())
    return checks


def _md_cell(text):
    return str(text).replace("|", "／").replace("\n", " ").strip()


def render_markdown(report):
    """渲染中文 Markdown；所有数字来自 build_report 复算结果。"""
    stats = report["stats"]
    tasks = report["tasks"]
    failures = [t for t in tasks if t["failed"]]
    passed = [t for t in tasks if not t["failed"]]
    lines = []
    add = lines.append
    add("# 历史失败复盘（双模式 40 任务）")
    add("")
    add("> 附件：方案 03 项「复盘历史失败案例」。数据：`%s`（M01–M20 × fast/fidelity，共 %d 个任务，单轮真实运行）。"
        % (report["round_dir"], stats["tasks_total"]))
    add("> 几何契约 OFF/ON 只作旁证（第七节），分母与本节 40 任务分开。全部数字由 `python -m tools.shape_review` 从原始证据复算生成。")
    add("")
    add("## 一、失败口径与计数")
    add("")
    add("### 测量修正（旧断言 → 当前断言）")
    add("")
    mc = report.get("measurement_correction") or {}
    add("本附件由 `python -m tools.shape_review` 按 **当前冻结断言** `%s` 从原始证据复算；"
        "旧运行记录中的断言结果（recorded）保留在 `tasks[].assert_ok_recorded` / "
        "`requirement_errors_recorded`，只用于对照，不再作为失败判定依据。"
        % mc.get("assertionVersion", "—"))
    add("")
    add("| 题号 | 模式 | run_id | 旧断言记录 | 当前断言复算 | 旧记录失败检查 |")
    add("|---|---|---|---|---|---|")
    for item in mc.get("flips") or []:
        add("| %s | %s | %s | 未通过 | 通过 | %s |" % (
            item["case"], item["arm"], item["runId"],
            "、".join(item.get("recordedFailing") or []) or "—"))
    add("")
    add("需求断言通过数：旧记录 **%d** → 当前复算 **%d**（翻转 %d 例，全部为仅测量修正，"
        "不计作产品收益；评审/数据项等非几何失败保留）。"
        % (mc.get("recordedRequirementPass", 0), mc.get("recomputedRequirementPass", 0),
           mc.get("flipCount", 0)))
    add("")
    add("**失败口径**：")
    for item in report["failure_definition"]:
        add("- %s" % item)
    add("")
    add("| 项目 | 数量 |")
    add("|---|---:|")
    add("| 任务总数 | %d |" % stats["tasks_total"])
    add("| 通过（断言全通过） | %d |" % stats["passed"])
    add("| 失败 | %d |" % stats["failed"])
    add("| 其中：交付但需求断言未通过 | %d |" % stats["failure_basis"]["delivered_assert_failed"])
    add("| 其中：未交付 | %d |" % stats["failure_basis"]["not_delivered"])
    add("| 目标块数（bricks/target<50%%）未达标 | %d |" % stats["block_below_half"])
    add("| 最终门禁重放未通过 | %d |" % stats["final_gate_replay_failed"])
    add("")
    add("按模式：快速失败 %d/20、高保真失败 %d/20；按档位：简单 %d/20 失败、复杂 %d/20 失败。"
        % (stats["by_arm"]["fast"]["failed"], stats["by_arm"]["fidelity"]["failed"],
           stats["by_tier"]["简单"]["failed"], stats["by_tier"]["复杂"]["failed"]))
    add("")
    add("> 口径说明：2026-11-14 双模式报告 §6.2 的失败分类是断言症状分句（如“目标块数未达标”“垛口不足”），"
        "本附件的九分类是“最早可观察偏差的主因”，两者维度不同，数量不可直接相加或互相校验。")
    add("")
    add("### 主因计数（必填，合计=失败总数）")
    add("")
    add("| 主因 | 数量 | 占失败数 |")
    add("|---|---:|---:|")
    for item in stats["main_cause_counts"]:
        add("| %s | %d | %.1f%% |" % (item["cause"], item["count"], item["share"] * 100))
    add("| **合计** | **%d** | **100.0%%** |" % stats["main_cause_sum"])
    add("")
    add("### 次因暴露（可与主因同时出现，不计入主因合计）")
    add("")
    add("| 次因 | 任务数 | 占失败数 |")
    add("|---|---:|---:|")
    for item in stats["secondary_cause_counts"]:
        add("| %s | %d | %.1f%% |" % (item["cause"], item["count"], item["share"] * 100))
    add("")
    add("## 二、40 任务逐题归因表")
    add("")
    add("| # | 题号 | 模式 | run_id | 状态/结果 | 失败口径 | 主因 | 次因 | 最早阶段 | 初稿vs终稿 | 关键依据 |")
    add("|---:|---|---|---|---|---|---|---|---|---|---|")
    for index, task in enumerate(tasks, 1):
        if task["failed"]:
            note = task["attribution_note"]
            if len(note) > 90:
                note = note[:90] + "…"
            key = _md_cell(note)
            add("| %d | %s | %s | %s | %s/%s | %s | %s | %s | %s | %s | %s |" % (
                index, task["case"], task["arm"], task["run_id"],
                task["status"], task["outcome"], task["failure_basis"],
                task["main_cause"], "、".join(task["secondary_causes"]) or "—",
                STAGE_LABEL.get(task["earliest_stage"], task["earliest_stage"]),
                task["draft_vs_final"], key))
        else:
            add("| %d | %s | %s | %s | %s/%s | 通过 | — | — | — | 不适用 | 需求断言全通过 |" % (
                index, task["case"], task["arm"], task["run_id"],
                task["status"], task["outcome"]))
    add("")
    add("## 三、证据可用性扫描")
    add("")
    add("| # | 题号/模式 | 版本数（初稿→终稿） | timeline 阶段数 | revisionChain | drawAttempts | failures | rejections | 截图 | 断言 | 缺失证据 |")
    add("|---:|---|---:|---:|---:|---:|---:|---:|---:|---|---|")
    for index, task in enumerate(tasks, 1):
        ev = task["evidence"]
        missing = [item for item in ev["missing"] if not item.startswith(("规划正文", "各中间修订", "viz HTML"))]
        add("| %d | %s/%s | %d（%s→%s） | %d | %d | %d | %d | %d | %d | %s | %s |" % (
            index, task["case"], task["arm"], len(ev["model_revisions"]),
            ev["draft_revision"], ev["final_revision"], len(task["timeline_phases"]),
            len(task["revision_chain"]), task["draw_attempts"], len(task["failures"]),
            len(task["rejection_summaries"]), ev["screenshots"],
            "已记录" if ev["assertion_present"] else "跳过：%s" % (ev["assertion_skipped"] or "未知"),
            "；".join(missing) if missing else "—"))
    add("")
    add("共同证据缺口：40 例均无规划正文（仅 plan 起止耗时）；各中间修订只落盘 model，无 solution/砖数；证据目录未复制 viz HTML。M11-fast 未交付，只有 run+model 两件证据且日志页取证超时。")
    add("")
    add("## 四、同题初稿 vs 终稿")
    add("")
    add("对 r001 与终稿分别重跑冻结案例检查（不看终稿反推初稿）：")
    add("")
    add("| 初稿 vs 终稿判定 | 任务数 | 说明 |")
    add("|---|---:|---|")
    dvf_desc = {
        "初稿未画/画错": "r001 已不满足同一检查，修订没有改变该特征",
        "修订删掉/退化": "r001/r002 可通过，后续修订或回滚把特征改坏",
        "终稿仍有但断言未识别": "终稿几何存在该特征，但检查器部位/别名未覆盖",
        "仅块数不足": "需求特征检查通过，只差目标块数（含附带断言误判的 M03-fid）",
        "未交付": "任务未成功，断言跳过",
        "不适用（通过）": "断言全通过",
    }
    for key, count in stats["draft_vs_final_counts"].items():
        if count:
            cases = [f"{t['case']}/{t['arm']}" for t in failures if t["draft_vs_final"] == key]
            add("| %s | %d | %s（%s） |" % (key, count, dvf_desc[key], "、".join(cases)))
    add("")
    unrecognized = [t for t in failures
                    if t["draft_vs_final"] == "终稿仍有但断言未识别"
                    or "评审或断言误判" in t["secondary_causes"]]
    add("含次因口径：终稿已存在特征但断言未识别的任务共 %d 例（其中主因归“评审或断言误判” %d 例、"
        "主因归“部位标注” %d 例、其余 %d 例为其他主因的次因）。"
        % (len(unrecognized),
           sum(1 for t in unrecognized if t["main_cause"] == "评审或断言误判"),
           sum(1 for t in unrecognized if t["main_cause"] == "部位标注"),
           sum(1 for t in unrecognized if t["main_cause"] not in ("评审或断言误判", "部位标注"))))
    add("")
    add("**修订退化案例（初稿通过、终稿失败）**：")
    for task in failures:
        if task["draft_vs_final"] != "修订删掉/退化":
            continue
        add("- %s/%s（run %s）：%s" % (task["case"], task["arm"], task["run_id"],
                                       task["attribution_note"]))
    add("")
    add("**终稿仍有但断言未识别（含次因）**：")
    for task in failures:
        if task["draft_vs_final"] == "终稿仍有但断言未识别" or "评审或断言误判" in task["secondary_causes"]:
            add("- %s/%s：%s" % (task["case"], task["arm"], task["attribution_note"]))
    add("")
    add("## 五、前三类问题")
    add("")
    for item in report["top3"]:
        add("### %d. %s（%d 例，占失败数 %.1f%%）" % (
            item["rank"], item["cause"], item["count"], item["share"] * 100))
        cases = [f"{t['case']}/{t['arm']}" for t in failures if t["main_cause"] == item["cause"]]
        add("")
        add("- 代表案例：%s" % "、".join(cases))
        add("- 证据位置（文件/字段/版本，取代表案例，完整见 JSON `tasks[].evidence_refs`）：")
        shown = 0
        for task in failures:
            if task["main_cause"] != item["cause"]:
                continue
            shown += 1
            if shown > 3:
                break
            add("  - %s/%s（run %s）：%s" % (
                task["case"], task["arm"], task["run_id"],
                "；".join("%s → %s" % (ref["file"] or "（本报告复算）", ref["field"])
                          for ref in (task["evidence_refs"] or [])[:4])))
        add("- 补充证据：%s" % item["hypothesis"].get("evidence", ""))
        add("- 可证伪改进假设：%s" % item["hypothesis"].get("hypothesis", ""))
        add("- 证伪条件：%s" % item["hypothesis"].get("falsify", ""))
        add("")
    add("## 六、主要问题是否在造型，以及优先验证环节")
    add("")
    shape_causes = {"几何表达", "修订丢失特征"}
    shape_main = sum(item["count"] for item in stats["main_cause_counts"]
                     if item["cause"] in shape_causes)
    add("**结论：主要问题在造型，但不全在造型。** 造型相关主因（几何表达 %d + 修订丢失特征 %d）共 %d/%d，占 %.1f%%；"
        "说明当前 A 路线的首要矛盾仍是「需求特征没有被画成可检查的几何」，而不是模式或浏览器机制。"
        % (next(x["count"] for x in stats["main_cause_counts"] if x["cause"] == "几何表达"),
           next(x["count"] for x in stats["main_cause_counts"] if x["cause"] == "修订丢失特征"),
           shape_main, stats["failed"], shape_main / float(stats["failed"]) * 100))
    add("")
    add("同时有 %d 例主因/次因涉及评审或断言误判、%d 例主因/次因涉及块数未达标、%d 例主因为部位标注、%d 例为结构求解。"
        "这些不是造型能力本身的问题，若直接用于评价路线会把测量误差算到造型上。"
        % (sum(1 for t in failures if "评审或断言误判" in t["secondary_causes"] or t["main_cause"] == "评审或断言误判"),
           stats["block_below_half"],
           sum(1 for t in failures if t["main_cause"] == "部位标注"),
           sum(1 for t in failures if t["main_cause"] == "结构求解")))
    add("")
    add("**优先验证顺序（先测量、后规模、再造型）**：")
    add("1. 先离线修正断言部位/别名：**已于 2026-12-15 执行**——修正顶部独立垛口并入、"
        "桥墩落地层独立性、薄帆分块、尖艏尖艉端部、长鼻底部下垂口径与 M14 白色涂装超原文断言；"
        "历史 40 臂复算需求断言通过 %d→%d 例（见第一节测量修正），翻转均为仅测量修正。"
        % (mc.get("recordedRequirementPass", 0), mc.get("recomputedRequirementPass", 0)))
    add("2. 再核查规模链路：目标块数→零件数/体素预算的换算与初稿后 bricks_ratio 校验（5 例主因、共 %d 例块数<50%%）。" % stats["block_below_half"])
    add("3. 然后针对造型原语改进（门洞/垂耳/尖耳/薄帆/外张塔腿/吊舱/云梯外伸/贝壳屋面）。")
    add("4. 最后补修订回归保护（初稿已通过的需求检查不得在修订后退化），避免 M06-fid、M07-fid 这类自伤。")
    add("")
    add("## 七、旁证：几何契约既有反例（分母与 40 任务分开）")
    add("")
    side = report["side_evidence"]
    if not side.get("present"):
        add("- 未获得 A/B 分析产物：%s" % side.get("note"))
    else:
        off = side["arms"].get("off") or {}
        on = side["arms"].get("on") or {}
        add("来源：`%s`（20 例 × OFF/ON 两臂、多轮中位，共 60 个真实任务，**不混入 40 任务分母**）。" % side["path"])
        add("")
        def _fmt(value):
            if value is None:
                return "—"
            if isinstance(value, list):
                return "、".join(str(item) for item in value) or "—"
            if isinstance(value, float) and value.is_integer():
                return str(int(value))
            return str(value)

        add("| 指标（多轮中位，来自分析 JSON 原值） | OFF | ON（几何契约） |")
        add("|---|---:|---:|")
        for key, label in (("delivered", "有交付例数"), ("requirementPass", "需求断言通过数"),
                           ("assertPass", "全断言通过数"), ("supportTotal", "support 类失败尝试"),
                           ("contractChecksTotal", "契约检查次数"),
                           ("contractViolations", "契约违规条数（多轮中位）"),
                           ("contractIntercepts", "契约拦截事件"),
                           ("interceptedCases", "触发拦截的案例"),
                           ("contractRepairRate", "拦截后修复率"),
                           ("finalGateBad", "最终门禁坏例"),
                           ("versionHashBad", "版本/哈希坏例"),
                           ("elapsedMedian", "单例耗时中位(s)"),
                           ("drawMedian", "draw 请求中位")):
            add("| %s | %s | %s |" % (label, _fmt(off.get(key)), _fmt(on.get(key))))
        add("")
        add("既有反例（ON 臂）：拦截案例 %d 例（%s），修复成功 0 例（`contractRepairRate=%s`）；最终门禁坏例 %s；版本/哈希坏例 %s。"
            % (len(on.get("interceptedCases") or []),
               "、".join(on.get("interceptedCases") or []) or "—",
               _fmt(on.get("contractRepairRate")),
               _fmt(on.get("finalGateBad")), _fmt(on.get("versionHashBad"))))
        add("")
        add("与既有报告的口径差异：报告 §5.3 以逐轮合计写「契约检查 34 次、违规 9/34 条（26.5%）」，本表按 `ab-analyze.json` 的多轮中位原值展示，两者口径不同、不互相改写；旁证只用于说明“拦截后修复失败”这一反例方向。")
        add("")
        add("结论：几何契约 OFF/ON 旁证指向“拦截后无法修复、交付与耗时反向”，且该实验已于 2026-11-14 否决并保持默认关闭；本附件只引用其反例，不把其任务数与本轮 40 题混算。")
    add("")
    add("## 八、证据缺口与局限")
    add("")
    for item in report["limitations"]:
        add("- %s" % item)
    add("")
    add("## 九、复算方法与自检")
    add("")
    add("```powershell")
    add("python -m tools.shape_review          # 重新生成 JSON+MD")
    add("python -m tools.shape_review --check  # 只做一致性校验")
    add("python -m pytest test/test_shape_review.py -q")
    add("```")
    add("")
    add("| 自检项 | 结果 |")
    add("|---|---|")
    for key, value in report["self_check"].items():
        add("| %s | %s |" % (key, "通过" if value else "未通过"))
    add("")
    return "\n".join(lines) + "\n"


def main(argv=None):
    parser = argparse.ArgumentParser(description="复盘双模式 40 个历史任务（方案 03 项）")
    parser.add_argument("--round", default=DEFAULT_ROUND, help="双模式证据目录")
    parser.add_argument("--ab", default=DEFAULT_AB, help="几何契约 A/B 分析 JSON（旁证）")
    parser.add_argument("--out-dir", default=OUT_DIR, help="输出目录")
    parser.add_argument("--json-only", action="store_true")
    parser.add_argument("--md-only", action="store_true")
    parser.add_argument("--check", action="store_true", help="只做一致性校验，不写文件")
    args = parser.parse_args(argv)
    report = build_report(args.round, args.ab)
    if args.check:
        payload = json.dumps(report["self_check"], ensure_ascii=False, indent=2)
        print(payload)
        return 0 if report["self_check"]["all_ok"] else 1
    out_dir = os.path.join(ROOT, args.out_dir)
    os.makedirs(out_dir, exist_ok=True)
    if not args.md_only:
        json_path = os.path.join(out_dir, JSON_NAME)
        with open(json_path, "w", encoding="utf-8") as handle:
            json.dump(report, handle, ensure_ascii=False, indent=2)
        print("已写入", os.path.relpath(json_path, ROOT))
    if not args.json_only:
        md_path = os.path.join(out_dir, MD_NAME)
        with open(md_path, "w", encoding="utf-8") as handle:
            handle.write(render_markdown(report))
        print("已写入", os.path.relpath(md_path, ROOT))
    print("失败 %d / 任务 %d；主因合计 %d；自检 %s"
          % (report["stats"]["failed"], report["stats"]["tasks_total"],
             report["stats"]["main_cause_sum"],
             "通过" if report["self_check"]["all_ok"] else "未通过"))
    return 0 if report["self_check"]["all_ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
