# ============================================================
# 造型阶段（run_draw_phase）：三维算子主通道 + 二维画稿兼容回退
#
# 画图请求预算独立于通用阶段（workflow.MAX_DRAW_REQUESTS=3，复杂任务可放宽到 4）；
# 编译成功但门禁/需求几何义务未过的候选保存为草稿 r000，优先 revise_ops(r000) 局部纠错；
# 请求耗尽而草稿仍带门禁错误时，带门禁记录降级。首次画稿只读取证经 first_draw 落盘。
# ============================================================
from . import draw_budget as dbudget
from . import first_draw
from . import scale_detail
from . import shape_improve
from . import workflow_ops as wops
from .agent import validate_design_syntax


def _note_draw_attempt(chain, t0, *, action, outcome, compiled=False, ops_n=0, voxels=0,
                       gate_n=0, failed_parts=(), invalid_ops=(), signature=None,
                       contract_n=None):
    """记录一次 draw 实际请求的尝试结果（算子数/编译结果/门禁错误数/耗时，可观测性）。

    contract_n 是候选稿的几何契约违规数（None=旧口径，不写键；动态预算据此判实质进展）。
    """
    entry = {
        "attempt": len(chain.draw_attempts) + 1,
        "request": chain.phase_requests, "action": action, "outcome": outcome,
        "elapsedS": round(chain.clock() - t0, 1),
        "compiled": compiled, "opCount": ops_n, "voxels": voxels,
        "gateErrorCount": gate_n, "failedPartCount": len(set(failed_parts)),
        "failedParts": sorted(set(failed_parts))[:8],
        "invalidOpCount": len(set(invalid_ops)),
        "invalidOps": sorted(set(invalid_ops), key=str)[:12],
        "signature": signature,
    }
    if contract_n is not None:
        entry["contractErrorCount"] = max(0, int(contract_n))
    chain.draw_attempts.append(entry)


def _note_candidate_attempt(chain, t0, action, outcome, draft_before):
    """按「草稿是否更新为最新候选」记录一次候选尝试（编译失败/门禁失败/契约失败/接受）。"""
    draft = chain.draft
    if draft is not None and draft is not draft_before:
        _note_draw_attempt(chain, t0, action=action, outcome=outcome, compiled=True,
                           ops_n=len(draft["ops"]), voxels=draft["model"].get("totalVoxels", 0),
                           gate_n=len(draft["gate_errors"]), failed_parts=draft["bad_part_ids"],
                           contract_n=len(draft.get("contract_errors") or []),
                           signature=draft["signature"])
        return
    fp = getattr(chain, "last_compile_reject", None)
    if fp:
        _note_draw_attempt(chain, t0, action=action, outcome="compile_retry", compiled=False,
                           invalid_ops=fp.get("ops") or [],
                           signature="compile:" + fp["digest"])
    else:
        # 配额超限/版本过期/重绘用尽等协议拒绝：不是编译结果，不得混记（评审 P2）
        _note_draw_attempt(chain, t0, action=action, outcome="protocol_retry", compiled=False)


def run_draw_phase(chain, max_redraws, intro=None):
    """执行造型阶段：主推 save_design3 三维算子，兼容回退 save_design 二维画稿。

    画图请求预算独立于通用阶段（workflow.MAX_DRAW_REQUESTS=3，复杂任务可放宽到 4）；
    编译成功但门禁/需求几何义务未过的候选保存为草稿 r000，优先 revise_ops(r000) 局部纠错；
    请求耗尽而草稿仍带门禁错误时，按既有规则带门禁记录降级。
    """
    from . import workflow as wf  # 循环依赖：仅取预算常量与结构化失败异常
    chain.max_redraws = max_redraws  # 草稿反馈里的重绘提示读真实余量
    chain.first_draw_started = True
    parts_txt = "、".join(f"{p['id']}（{p['name']}）" for p in (chain.parts_norm or []))
    guide = shape_improve.guidance_for_draw(chain)
    scale_guide = scale_detail.draw_guidance(chain)
    base_intro = intro or (
        f"阶段：造型。网格严格 {chain.plan['grid']['w']}×{chain.plan['grid']['d']}、"
        f"恰好 {chain.plan['layers']} 层，逐条落实 {len(chain.plan.get('features') or [])} 条特征。"
        "**首选输出三维构造算子** {\"action\":\"save_design3\",\"args\":{…}}；"
        "无法使用算子时才降级为二维画稿 {\"action\":\"save_design\",\"args\":{…}}。"
        f"规划里的部位 id 只能用这些：{parts_txt}。")
    if guide:  # 关闭改进开关时不改变旧提示文本
        base_intro += "\n\n" + guide
    if scale_guide:  # 关闭目标规模开关时不改变旧提示文本
        base_intro += "\n\n" + scale_guide
    chain.begin_phase("draw", base_intro)
    while True:
        t0 = chain.clock()
        try:
            r = chain.model_turn(wops.draw_allowed_actions(chain),
                                 lambda a, act: wops.check_draw_schema(chain, a, act),
                                 reasoning_effort="low",
                                 request_limit=dbudget.draw_request_limit(
                                     chain, wf.MAX_DRAW_REQUESTS))
        except Exception as gf:  # noqa: BLE001 - 仅识别预算耗尽后降级，其余原样上抛
            from .workflow import GenerationFailure
            if isinstance(gf, GenerationFailure) and gf.kind == "protocol" and chain.draft is not None:
                draft = chain.best_draft or chain.draft
                if not getattr(chain, "first_draw_attempted", False):
                    attempt, sig = first_draw.attempt_meta(chain)
                    first_draw.capture(
                        chain, action=None, outcome="draft", draft=draft,
                        errors=(draft.get("gate_errors") or draft.get("obligation_errors")
                                or draft.get("scale_errors")
                                or draft.get("contract_errors") or []),
                        elapsed=0.0, attempt=attempt, signature=sig)
                chain.emit("info", "draw 纠错预算用尽，候选草稿带门禁/契约记录降级继续"
                           "（使用历史最佳草稿：门禁错误 "
                           f"{len(draft['gate_errors'])} 项、契约违规 "
                           f"{len(draft.get('contract_errors') or [])} 项、需求几何义务未过 "
                           f"{len(draft.get('obligation_errors') or [])} 项、规模未达标 "
                           f"{len(draft.get('scale_errors') or [])} 项，当前草稿 "
                           f"{len(chain.draft['gate_errors'])} 项）")
                wops.promote_candidate(
                    chain, draft["model"],
                    {"assign": draft["assign"], "parts": draft["parts_norm"]},
                    draft["ops"], draft["default_part"],
                    degraded_gate_errs=draft["gate_errors"])
                return None
            raise
        if not r:
            _note_draw_attempt(chain, t0, action=None, outcome="protocol_retry")
            attempt, sig = first_draw.attempt_meta(chain)
            last_pe = (chain.protocol_errors or [{}])[-1] if chain.protocol_errors else {}
            first_draw.capture(chain, action=None, outcome="protocol_failed",
                                errors=[str(last_pe.get("summary") or "无有效输出")],
                                elapsed=chain.clock() - t0, attempt=attempt, signature=sig)
            continue
        action, args = r
        chain.last_compile_reject = None  # 仅本次尝试的编译失败才计入尝试签名
        draft_before = chain.draft
        if action == "revise_ops":
            if wops.apply_draft_revision(chain, args):
                _note_draw_attempt(chain, t0, action=action, outcome="accepted", compiled=True,
                                   ops_n=len(chain.ops or []), voxels=chain.model.get("totalVoxels", 0),
                                   contract_n=0)
                attempt, sig = first_draw.attempt_meta(chain)
                first_draw.capture(chain, action=action, outcome="accepted",
                                    elapsed=chain.clock() - t0, attempt=attempt, signature=sig)
                return args
            _note_candidate_attempt(chain, t0, action, "draft", draft_before)
            draft = chain.draft
            new_draft = draft if (draft is not None and draft is not draft_before) else None
            outcome, errs = first_draw.outcome(chain, draft, draft_before)
            attempt, sig = first_draw.attempt_meta(chain)
            first_draw.capture(chain, action=action, outcome=outcome, draft=new_draft,
                                errors=errs, elapsed=chain.clock() - t0, attempt=attempt,
                                signature=sig)
            continue
        if action == "save_design3":
            if chain.draft is not None:
                if chain.redraws >= max_redraws:
                    chain.record_protocol_error("redraw_exhausted", "门禁失败后的完整重绘机会已用尽")
                    chain.observe("门禁失败后的完整重绘机会（每任务 1 次）已用尽：请基于当前草稿输出 "
                                  "revise_ops(r000) 局部纠错，完整 save_design3 不再受理。")
                    _note_draw_attempt(chain, t0, action=action, outcome="redraw_rejected")
                    attempt, sig = first_draw.attempt_meta(chain)
                    first_draw.capture(chain, action=action, outcome="protocol_failed",
                                        errors=["redraw_exhausted"], elapsed=chain.clock() - t0,
                                        attempt=attempt, signature=sig)
                    continue
                chain.redraws += 1
            if wops.accept_design3(chain, args, max_redraws):
                _note_draw_attempt(chain, t0, action=action, outcome="accepted", compiled=True,
                                   ops_n=len(chain.ops or []), voxels=chain.model.get("totalVoxels", 0),
                                   contract_n=0)
                attempt, sig = first_draw.attempt_meta(chain)
                first_draw.capture(chain, action=action, outcome="accepted",
                                    elapsed=chain.clock() - t0, attempt=attempt, signature=sig)
                return args
            _note_candidate_attempt(chain, t0, action, "draft", draft_before)
            draft = chain.draft
            new_draft = draft if (draft is not None and draft is not draft_before) else None
            outcome, errs = first_draw.outcome(chain, draft, draft_before)
            attempt, sig = first_draw.attempt_meta(chain)
            first_draw.capture(chain, action=action, outcome=outcome, draft=new_draft,
                                errors=errs, elapsed=chain.clock() - t0, attempt=attempt,
                                signature=sig)
            continue
        # save_design 二维画稿兼容回退（存在草稿时 allowed_actions 已排除该通道）
        errs, model, warns = validate_design_syntax(args)
        if errs:
            _note_draw_attempt(chain, t0, action=action, outcome="protocol_retry")
            attempt, sig = first_draw.attempt_meta(chain)
            first_draw.capture(chain, action=action, outcome="compile_failed", errors=errs,
                                elapsed=chain.clock() - t0, attempt=attempt, signature=sig)
            continue
        for w in warns:
            chain.emit("error", "⚠ " + w)
        chain.track = "ascii"
        chain.design_meta = {"name": str(args.get("name") or "乐高模型"),
                             "slug": model["slug"], "notes": str(args.get("notes") or ""),
                             "features": model["features"]}
        chain.layers = [{"module": L["module"][0], "color": L.get("color"),
                         "rows": L["rows"], "colorRows": L.get("colorRows")}
                        for L in model["layers"]]
        # 二维兼容通道同样要过规模校验：该通道没有草稿修订机制，只能重出完整画稿。
        scale_violations, _scale_result = scale_detail.evaluate_candidate(
            chain, model, stage="draw_2d")
        if scale_violations:
            msgs = [str(v.get("message") or v.get("kind") or "") for v in scale_violations]
            chain.record_rejection("scale", msgs[0] if msgs else "目标规模未达标", part_ids=[])
            chain.failures.append({"kind": "scale", "stage": "draw_2d",
                                   "errors": [m[:200] for m in msgs[:8]]})
            text = scale_detail.feedback_text(chain, scale_violations, two_dimensional=True)
            if text:
                chain.observe(text)
            _note_draw_attempt(chain, t0, action=action, outcome="draft",
                               voxels=model["totalVoxels"])
            continue
        chain.model = model
        _note_draw_attempt(chain, t0, action=action, outcome="accepted", compiled=True,
                           ops_n=0, voxels=model["totalVoxels"])
        attempt, sig = first_draw.attempt_meta(chain)
        first_draw.capture(chain, action=action, outcome="accepted",
                            elapsed=chain.clock() - t0, attempt=attempt, signature=sig)
        chain.emit("design", f"{model['name']} 设计：{model['grid']['w']}×{model['grid']['d']}×{len(model['layers'])}",
                   {"design": model, "slug": model["slug"]})
        return args
