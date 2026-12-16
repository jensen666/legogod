# ============================================================
# 阶段 Schema 校验单源：plan / save(3) / revise / label 与 draw 动作分发
#
# 从 workflow_ops 拆出以控制单文件规模；workflow_ops 重导出保持既有接口不变。
# ============================================================
import re

from . import design_contract as dc
from . import part_binding as pb
from . import voxel_ops as vo
from .agent import MAX_LAYERS, MAX_VOX, MAX_WD, validate_design_syntax
DRAFT_BASE_REVISION = "r000"  # 草稿基线：尚未成为正式版本的候选稿

def check_plan_schema(chain, args):
    """校验 plan_design 阶段的规划结构与部位声明。"""
    if not isinstance(args, dict):
        return ["args 必须是对象"]
    errs = []
    feats = [str(f).strip() for f in (args.get("features") or []) if str(f).strip()]
    if not feats:
        errs.append("features 几何特征清单缺失")
    g = args.get("grid") if isinstance(args.get("grid"), dict) else {}
    try:
        gw, gd = int(g.get("w")), int(g.get("d"))
    except (TypeError, ValueError):
        gw = gd = 0
    try:
        layers_n = int(args.get("layers"))
    except (TypeError, ValueError):
        layers_n = 0
    try:
        est = int(args.get("estimatedVoxels"))
    except (TypeError, ValueError):
        est = 0
    if not (2 <= gw <= MAX_WD and 2 <= gd <= MAX_WD):
        errs.append(f"grid {gw}x{gd} 不合法（2..{MAX_WD}）")
    if not (2 <= layers_n <= MAX_LAYERS):
        errs.append(f"层数 {layers_n} 不合法（2..{MAX_LAYERS}）")
    if not (50 <= est <= MAX_VOX):
        errs.append(f"estimatedVoxels {est} 不合理（50~{MAX_VOX}）")
    perrs, parts_norm = dc.parse_parts_decl(args.get("parts"), chain.desc)
    if perrs:
        errs += perrs
    else:
        chain._parsed_parts = parts_norm
    return errs


def check_save_schema(chain, args):
    """画图阶段双轨 Schema 校验（save_design3 算子协议 / save_design 二维画稿协议）。"""
    if isinstance(args, dict) and "ops" in args:
        return check_save3_schema(args, chain.plan, chain.parts_norm)
    errs, model, _warns = validate_design_syntax(args)
    if errs:
        return errs
    pg = (chain.plan or {}).get("grid") or {}
    if (model["grid"]["w"], model["grid"]["d"]) != (pg.get("w"), pg.get("d")):
        errs.append(f"网格 {model['grid']['w']}x{model['grid']['d']} 与规划 {pg.get('w')}x{pg.get('d')} 不一致")
    if len(model["layers"]) != (chain.plan or {}).get("layers"):
        errs.append(f"层数 {len(model['layers'])} 与规划 {(chain.plan or {}).get('layers')} 不一致")
    if chain.mode == "fidelity" and not model.get("hasVoxelColors"):
        errs.append("高保真模式要求逐体素配色：每层提供 colorRows 或 colorPatches")
    lerrs, _, _ = pb.parse_part_labels(args, chain.parts_norm, model)
    if lerrs:
        errs += lerrs
    return errs


def check_revise_schema(chain, args):
    """修订阶段双轨 Schema 校验（revise_ops 算子修订 / revise_design 逐格补丁）。"""
    if not isinstance(args, dict):
        return ["补丁必须是对象"]
    errs = []
    if "ops" in args:
        if not isinstance(args.get("ops"), list) or not args["ops"]:
            return ["revise_ops 的 ops 必须是非空列表（完整的新算子列表）"]
        part_ids = [p["id"] for p in (chain.parts_norm or [])]
        errs += vo.validate_ops_schema(args["ops"], chain.default_part, part_ids)
        base = str(args.get("baseRevision") or "").strip()
        if not re.fullmatch(r"r\d{3}", base):
            errs.append("baseRevision 必须形如 r001")
        return errs
    edits = args.get("edits")
    if not isinstance(edits, list) or not edits:
        errs.append("补丁缺少 edits（逐格修改）或 ops（算子级修订）：不能整模重画")
    for k in ("layers", "grid", "rows", "colorRows", "parts", "boxes", "coreBoxes"):
        if k in args:
            errs.append(f"补丁不能携带 {k}——逐格修改用 edits，按部件调整用 ops（revise_ops）")
    base = str(args.get("baseRevision") or "").strip()
    if not re.fullmatch(r"r\d{3}", base):
        errs.append("baseRevision 必须形如 r001")
    return errs


def check_label_schema(chain, args):
    """label_parts 只补标注阶段的 Schema 校验。"""
    errs, _, _ = pb.parse_part_labels(args, chain.parts_norm, chain.model)
    for k in ("layers", "grid", "rows", "colorRows", "edits", "parts"):
        if k in args:
            errs.append(f"标注阶段不能携带 {k}——画稿保留，不要重新 save_design")
    return errs


def check_save3_schema(args, plan, parts_norm):
    """校验 save_design3 的顶层结构与算子静态 Schema。"""
    if not isinstance(args, dict):
        return ["save_design3 的 args 必须是对象"]
    errs = []
    if not str(args.get("slug") or "").strip():
        errs.append("缺少 slug（ascii-id）")
    feats = [str(f).strip() for f in (args.get("features") or []) if str(f).strip()]
    if not feats:
        errs.append("features 几何特征清单缺失")
    ops = args.get("ops")
    if not isinstance(ops, list) or not ops:
        errs.append("ops 缺失或为空：至少需要一个构造算子")
        return errs
    part_ids = [p["id"] for p in (parts_norm or [])]
    default_part = str(args.get("defaultPart") or "").strip()
    if default_part and part_ids and default_part not in part_ids:
        errs.append(f"defaultPart「{default_part}」不是规划里的部位（可用：{'、'.join(part_ids)}）")
    errs += vo.validate_ops_schema(ops, default_part, part_ids)
    return errs


def draw_allowed_actions(chain):
    """画图阶段可接受的 action：有候选草稿时只接受算子轨道纠错（save_design3/revise_ops）。"""
    if chain.draft is not None:
        return {"save_design3", "revise_ops"}
    return {"save_design3", "save_design"}


def check_draw_schema(chain, args, action=None):
    """画图阶段 Schema 分发：按 action 区分草稿修订（revise_ops）与 save 协议。

    action 缺省时（兼容旧直接调用）按 args 键推断；显式 action 优先，
    避免 save_design3 带杂散 baseRevision 被误路由进草稿 Schema。
    """
    is_revise = action == "revise_ops" or (
        action is None and isinstance(args, dict) and "baseRevision" in args)
    if is_revise:
        if chain.draft is None:
            return ["当前没有已编译的候选草稿，draw 阶段不接受 revise_ops——请先输出 save_design3"]
        return check_draft_revise_schema(chain, args)
    return check_save_schema(chain, args)


def check_draft_revise_schema(chain, args):
    """草稿局部纠错（revise_ops，基线 r000）的 Schema 校验。"""
    if not isinstance(args, dict):
        return ["revise_ops 的 args 必须是对象"]
    if not isinstance(args.get("ops"), list) or not args["ops"]:
        return ["revise_ops 的 ops 必须是非空列表（完整的新算子列表）"]
    errs = []
    part_ids = [p["id"] for p in (chain.parts_norm or [])]
    errs += vo.validate_ops_schema(args["ops"], chain.draft["default_part"], part_ids)
    base = str(args.get("baseRevision") or "").strip()
    if base != DRAFT_BASE_REVISION:
        errs.append(f"草稿修订的 baseRevision 必须是 \"{DRAFT_BASE_REVISION}\""
                    f"（草稿尚未成为正式版本），实际 {base or '(空)'!r}")
    for k in ("edits", "layers", "grid", "rows", "colorRows"):
        if k in args:
            errs.append(f"草稿修订不能携带 {k}——只接受完整算子列表 ops")
    return errs
