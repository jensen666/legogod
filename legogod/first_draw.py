# ============================================================
# 首次画稿只读取证：规划完成后的第一个 draw 请求输出（任何反馈/重画/修订/保底之前）
#
# 记录 request/attempt、几何（model+parts+ops+assignment）、门禁与需求几何义务检查结果，
# 落盘 first_draw_*.json 供验收按冻结断言离线复算。取证不改变生成流程，失败仅记日志。
# ============================================================
from .paths import ARTIFACTS_DIR


def _public_parts(parts_norm):
    """规范化部位列表 → 可序列化证据结构（boxes/coreCells/voxels，供离线断言复算）。"""
    out = []
    for p in (parts_norm or []):
        cells = p.get("cells") or set()
        out.append({
            "id": p.get("id"), "name": p.get("name"), "required": bool(p.get("required")),
            "source": p.get("source"), "role": p.get("role") or "solid",
            "voxels": len(cells) if cells else int(p.get("voxels") or 0),
            "boxes": p.get("boxes") or [],
            "coreCells": [list(c) for c in sorted(p.get("core_cells") or set())],
        })
    return out


def _assignment_list(assign):
    """逐格归属 {(x,y,z): part} → 稳定排序的 [[x,y,z,part], ...]。"""
    if not isinstance(assign, dict):
        return None
    rows = []
    for cell, pid in assign.items():
        try:
            rows.append([int(cell[0]), int(cell[1]), int(cell[2]), str(pid)])
        except (TypeError, ValueError, IndexError):
            continue
    rows.sort()
    return rows


def snapshot(chain, *, action, outcome, draft=None, bundle=None, errors=None,
             elapsed=0.0, attempt=None, signature=None):
    """组装首次画稿取证载荷：请求/尝试号、几何数据、门禁与义务检查结果。"""
    model = ops = parts = assign = None
    gate_errors = []
    if draft is not None:
        model, ops = draft.get("model"), draft.get("ops")
        parts, assign = draft.get("parts_norm"), draft.get("assign")
        gate_errors = list(draft.get("gate_errors") or [])
    elif bundle is not None:
        model, ops = bundle.get("model"), bundle.get("ops")
        parts, assign = (bundle.get("bound") or {}).get("parts"), bundle.get("assign")
        gate_errors = list(bundle.get("gate_errs") or [])
    elif chain.model is not None:
        model, ops = chain.model, chain.ops
        parts, assign = chain.parts_norm, chain.assignment
    snapshot_model = None
    if isinstance(model, dict):
        snapshot_model = {k: v for k, v in model.items() if k != "parts"}
        snapshot_model["parts"] = _public_parts(parts) if parts else list(model.get("parts") or [])
        if ops is not None:
            snapshot_model["ops"] = ops
    payload = {
        "request": chain.phase_requests,
        "attempt": attempt or (len(chain.draw_attempts) or 1),
        "action": action,
        "outcome": outcome,
        "compiled": snapshot_model is not None,
        "gateErrors": [str(e)[:400] for e in gate_errors],
        "gateFailed": bool(gate_errors),
        "errors": [str(e)[:400] for e in (errors or [])][:12],
        "ops": ops,
        "model": snapshot_model,
        "assignment": _assignment_list(assign),
        "slug": (snapshot_model or {}).get("slug"),
        "signature": signature,
        "elapsedS": round(float(elapsed), 1),
        "obligationResult": None,
    }
    if snapshot_model is not None and getattr(chain, "improve_shape", False):
        try:
            from . import shape_improve
            payload["obligationResult"] = shape_improve._check(
                chain, snapshot_model, assign if isinstance(assign, dict) else None,
                parts if parts else snapshot_model["parts"])
        except Exception:  # noqa: BLE001 - 取证中的诊断检查失败不影响生成
            payload["obligationResult"] = None
    return payload


def capture(chain, **kw):
    """只读取证：首次 draw 请求输出落盘（仅记录一次）；取证失败不影响生成。"""
    if getattr(chain, "first_draw_attempted", False):
        return None
    chain.first_draw_attempted = True
    try:
        from .workflow_artifacts import record_first_draw
        # 测试会把 workflow.ARTIFACTS_DIR 隔离到临时目录；与主链落盘目录保持同一处
        try:
            from . import workflow as _wf
            out_dir = getattr(_wf, "ARTIFACTS_DIR", ARTIFACTS_DIR)
        except Exception:  # noqa: BLE001
            out_dir = ARTIFACTS_DIR
        return record_first_draw(chain, snapshot(chain, **kw), out_dir)
    except Exception as exc:  # noqa: BLE001 - 取证失败不得影响生成
        emit = getattr(chain, "emit", None)
        if callable(emit):
            try:
                emit("error", f"首次画稿取证落盘失败（不影响生成）：{exc}")
            except Exception:  # noqa: BLE001
                pass
        return None


def attempt_meta(chain):
    """最近一次 drawAttempts 记录的 (attempt, signature)。"""
    if chain.draw_attempts:
        last = chain.draw_attempts[-1]
        return last.get("attempt"), last.get("signature")
    return (len(chain.draw_attempts) + 1), None


def outcome(chain, draft, draft_before):
    """判定本次 draw 尝试的首次画稿结果名与错误摘要。"""
    if draft is not None and (draft_before is None or draft is not draft_before):
        if draft.get("gate_errors"):
            return "draft", list(draft["gate_errors"])
        if draft.get("obligation_errors"):
            return "draft", list(draft["obligation_errors"])
        if draft.get("scale_errors"):
            return "draft", list(draft["scale_errors"])
        if draft.get("contract_errors"):
            return "draft", [str(v.get("message", "")) for v in draft["contract_errors"]]
        return "draft", []
    last_pe = (chain.protocol_errors or [{}])[-1] if chain.protocol_errors else {}
    if getattr(chain, "last_compile_reject", None):
        return "compile_failed", [str(last_pe.get("summary") or "算子编译失败")]
    if last_pe.get("kind") in ("compile_ops", "parts_bind", "fidelity_color"):
        return "compile_failed", [str(last_pe.get("summary") or "算子编译/绑定失败")]
    return "protocol_failed", [str(last_pe.get("summary") or "输出无效")]
