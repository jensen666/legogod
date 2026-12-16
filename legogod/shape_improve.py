# ============================================================
# 初稿造型质量提升的生产接入层（快速/高保真共用）
#
# 作用：
#   1. 开关 LEGOGOD_SHAPE_IMPROVE（默认启用；off/0/false/no 回退旧行为）；
#   2. 规划/造型前把需求编译成「几何义务」并生成引导文本；
#   3. 画稿候选与修订时检查义务：首次画稿未满足的核心义务在既有 draw 请求预算内
#      引导局部纠错；修订/结构候选不得让已通过义务退化（特征保留到交付）；
#   4. 每次检查写入 chain.obligation_checks 供运行记录与验收审计。
# 边界：不新增模型阶段/候选/修订额度，不改门禁/求解/交付规则；任何异常 fail-open，
#       回退旧行为并留日志，绝不阻断任务。
# ============================================================
import os

ENV_IMPROVE = "LEGOGOD_SHAPE_IMPROVE"
_OFF_VALUES = ("off", "0", "false", "no")
_MAX_CHECKS = 40


def enabled():
    """是否启用需求几何义务引导与检查（默认启用；显式关闭回退旧行为）。"""
    raw = (os.environ.get(ENV_IMPROVE) or "").strip().lower()
    return raw not in _OFF_VALUES


def _emit(chain, kind, text):
    emit = getattr(chain, "emit", None)
    if callable(emit):
        try:
            emit(kind, text)
        except Exception:  # noqa: BLE001 - 日志失败不得改变主链
            pass


def _module():
    """延迟导入需求几何义务模块；不可用时返回 None（fail-open）。"""
    try:
        from . import requirement_shape
        return requirement_shape
    except Exception:  # noqa: BLE001 - 模块缺失按旧行为继续
        return None


def prepare_plan(chain):
    """编译需求几何义务并返回规划引导文本（关闭或失败时返回空串）。"""
    chain.improve_shape = False
    chain.shape_obligations = []
    chain.shape_plan_gaps = []
    if not enabled():
        return ""
    mod = _module()
    if mod is None:
        _emit(chain, "error", "需求几何义务模块不可用，按旧行为继续（未启用造型改进）")
        return ""
    try:
        obs = mod.compile_obligations(chain.desc, None, None) or []
        obs = [o for o in obs if isinstance(o, dict)]
    except Exception as exc:  # noqa: BLE001
        _emit(chain, "error", f"需求几何义务编译异常（按旧行为继续）：{exc}")
        return ""
    chain.shape_obligations = obs
    chain.improve_shape = True
    if not obs:
        return ""
    try:
        text = mod.plan_guidance(chain.desc, obs) or ""
    except Exception as exc:  # noqa: BLE001
        _emit(chain, "error", f"规划引导生成异常（继续旧规划提示）：{exc}")
        text = ""
    return str(text)


def after_plan(chain, plan):
    """规划完成后记录未覆盖的义务（温和提示，不阻断规划）。"""
    if not getattr(chain, "improve_shape", False):
        return []
    mod = _module()
    obs = getattr(chain, "shape_obligations", None) or []
    if mod is None or not obs:
        return []
    try:
        gaps = mod.plan_gaps(plan, obs) or []
    except Exception as exc:  # noqa: BLE001
        _emit(chain, "error", f"规划义务覆盖检查异常（忽略）：{exc}")
        return []
    chain.shape_plan_gaps = [str(g) for g in gaps]
    if gaps:
        _emit(chain, "info", "规划未显式覆盖的几何义务（造型阶段按清单补齐）："
              + "；".join(str(g) for g in gaps[:6]))
    return list(chain.shape_plan_gaps)


def guidance_for_draw(chain):
    """返回注入造型阶段的需求几何义务清单文本（关闭时为空串）。"""
    if not getattr(chain, "improve_shape", False):
        return ""
    mod = _module()
    obs = getattr(chain, "shape_obligations", None) or []
    if mod is None or not obs:
        return ""
    try:
        text = mod.draw_guidance(chain.desc, obs, getattr(chain, "plan", None),
                                 getattr(chain, "parts_norm", None)) or ""
    except Exception as exc:  # noqa: BLE001
        _emit(chain, "error", f"造型引导生成异常（继续旧提示）：{exc}")
        return ""
    gaps = getattr(chain, "shape_plan_gaps", None) or []
    if gaps:
        text += "\n规划阶段未覆盖、但造型必须补上的义务：\n- " + "\n- ".join(str(g) for g in gaps[:8])
    return str(text)


def _check(chain, model, assignment=None, parts=None):
    """执行一次义务检查；关闭/无义务/异常时返回 None。"""
    if not getattr(chain, "improve_shape", False):
        return None
    mod = _module()
    obs = getattr(chain, "shape_obligations", None) or []
    if mod is None or not obs or not isinstance(model, dict):
        return None
    try:
        result = mod.check_obligations(model, assignment or {}, parts or [], obs)
    except Exception as exc:  # noqa: BLE001
        _emit(chain, "error", f"需求几何义务检查异常（按通过处理）：{exc}")
        return None
    return result if isinstance(result, dict) else None


def _obligations_by_id(chain):
    return {o.get("id"): o for o in (getattr(chain, "shape_obligations", None) or [])
            if isinstance(o, dict)}


def hard_failures(chain, result):
    """返回 result 中属于硬义务（必须满足的核心造型）的失败项。"""
    if not isinstance(result, dict):
        return []
    by_id = _obligations_by_id(chain)
    out = []
    for item in result.get("results") or []:
        if not isinstance(item, dict) or item.get("ok"):
            continue
        ob = by_id.get(item.get("id")) or {}
        if ob.get("hard", True):
            out.append(item)
    return out


def evaluate_candidate(chain, model, assignment=None, parts=None, *, stage="draw",
                       revision=None, record=True):
    """检查候选模型并落审计记录，返回 (result, hard_failed_items)；无义务时 (None, [])。"""
    result = _check(chain, model, assignment, parts)
    if result is None:
        return None, []
    failed = hard_failures(chain, result)
    if record:
        record_check(chain, stage, result, model, revision=revision, hard_failed=failed)
    return result, failed


def record_check(chain, stage, result, model=None, *, revision=None, hard_failed=None):
    """把一次义务检查摘要追加到 chain.obligation_checks（有界）。"""
    if not isinstance(result, dict):
        return None
    checks = getattr(chain, "obligation_checks", None)
    if not isinstance(checks, list):
        checks = []
        chain.obligation_checks = checks
    entry = {
        "stage": stage,
        "revision": getattr(chain, "revision", None) if revision is None else revision,
        "ok": bool(result.get("ok")),
        "passed": result.get("passed"),
        "total": result.get("total"),
        "failedIds": list(result.get("failed_ids") or [])[:12],
        "hardFailedIds": [str(x.get("id")) for x in (hard_failed if hard_failed is not None
                                                     else [])][:12],
        "voxels": int((model or {}).get("totalVoxels") or 0),
    }
    checks.append(entry)
    if len(checks) > _MAX_CHECKS:
        del checks[:-_MAX_CHECKS]
    return entry


def feedback_text(chain, result, *, base_revision="r000", allow_redraw=True):
    """构造义务未通过时的纠偏反馈（逐条义务 + 数值证据 + 修正方式）。"""
    mod = _module()
    failed = hard_failures(chain, result)
    if mod is None:
        return ""
    try:
        body = mod.feedback_text(result, 8) or ""
    except Exception as exc:  # noqa: BLE001
        body = f"需求几何义务未通过：{exc}"
    if not body and failed:
        body = "需求几何义务未通过：\n- " + "\n- ".join(str(i.get("label") or i.get("id"))
                                                      for i in failed[:8])
    lines = [body]
    if base_revision == "r000":
        lines.append(
            "当前候选已编译并存入草稿 r000（不晋升正式版本）。请优先只改与上述义务相关的算子："
            "输出 {\"action\":\"revise_ops\",\"args\":{\"baseRevision\":\"r000\","
            "\"ops\":[基于当前草稿算子原样复制并只修正上述问题后的完整列表]}}；"
            "无关部位的算子必须原样保留，防删核心不得丢失。")
        if allow_redraw:
            lines.append("也可输出一次完整 save_design3（整模重绘机会每任务 1 次），但不得丢掉已满足的特征。")
    else:
        lines.append(
            f"请修正上述义务并重新提交（baseRevision 必须为 {base_revision}）："
            "只改相关部位算子，其余算子原样保留，已通过的特征不得退化。")
    return "\n".join(str(x) for x in lines if x)


def record_feedback(chain, result, **kw):
    """构造反馈并写入 chain.observe（便于模型在下一轮看到）。"""
    text = feedback_text(chain, result, **kw)
    if text:
        chain.observe(text)
    return text


def retention_between(chain, before, after):
    """比较两次义务检查：返回「之前通过、之后失败」的退化项列表。"""
    if not isinstance(before, dict) or not isinstance(after, dict):
        return []
    mod = _module()
    if mod is not None:
        try:
            violations = mod.retention_violations(before, after) or []
            return [v for v in violations if v]
        except Exception:  # noqa: BLE001 - 模块未提供/异常时用同口径兜底实现
            pass
    prev_ok = {r.get("id") for r in before.get("results") or [] if r.get("ok")}
    return [r for r in after.get("results") or []
            if r.get("id") in prev_ok and not r.get("ok")]


def revision_regression(chain, target_model, target_assignment=None, target_parts=None):
    """修订/候选前检查特征保留：返回 (regressions, before_result, after_result)。

    仅当「之前通过、之后失败」的义务存在时判退化；之前本就失败的义务不拦截修正尝试。
    """
    if not getattr(chain, "improve_shape", False):
        return [], None, None
    obs = getattr(chain, "shape_obligations", None) or []
    if not obs or not isinstance(target_model, dict):
        return [], None, None
    before = _check(chain, getattr(chain, "model", None), getattr(chain, "assignment", None),
                    getattr(chain, "parts_norm", None))
    after = _check(chain, target_model, target_assignment, target_parts)
    if not isinstance(before, dict) or not isinstance(after, dict):
        return [], before, after
    return list(retention_between(chain, before, after)), before, after


def regression_text(chain, violations, base_revision, *, hint="修订"):
    """特征退化的拒绝反馈：点名退化义务与数值，要求保留已通过特征。"""
    by_id = _obligations_by_id(chain)
    lines = []
    for v in violations[:8]:
        if isinstance(v, dict):
            ob = by_id.get(v.get("id")) or {}
            label = v.get("label") or ob.get("label") or v.get("id") or "义务"
            detail = "；".join(str(e) for e in (v.get("errors") or [])[:2])
            lines.append(f"- {label}" + (f"：{detail}" if detail else ""))
        else:
            lines.append(f"- {v}")
    if not lines:
        return ""
    return (f"{hint}会抹掉已通过的需求特征（特征退化，上一有效版本未变）：\n"
            + "\n".join(lines)
            + f"\n已满足的特征不得退化；请保留这些部位与几何，只改动失败相关部位后重新提交"
              f"（baseRevision={base_revision}）。")
