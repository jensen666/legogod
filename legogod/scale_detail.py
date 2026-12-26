# ============================================================
# 目标规模造型精细化的生产接入层（快速/高保真共用）
#
# 作用（依据 2026-12-17 规模精细化需求 §三）：
#   1. 快速模式按需求原文中的块数自动启用，未指定目标时不干预；
#   2. 目标块数 N 一律以**需求原文**为准（模型自报的 targetBlocks 只用于交叉校验，
#      不能用来下调达标基准；需求 §三.1）；
#   3. 规划阶段：按同类几何实测标定反推体素量级与网格分配，把主体比例与关键部位
#      空间配额写进规划引导；规划结果与原文 N 不自洽时在既有请求预算内要求重规划；
#   4. 画稿阶段：校验体量上限、比例与轮廓（scale_shape）与关键部位配额（scale_focus），
#      过小/变形给出数值级反馈，进入既有草稿 revise_ops(r000) 纠错循环；
#   5. 每次检查写入 chain.scale_checks 供运行记录与验收审计。
#
# 边界：不新增模型阶段/候选/修订额度；不放宽门禁、预检与统一校验；
#      不按目标块数切换模式；任何异常 fail-open，回退旧行为并留日志，绝不阻断任务。
# ============================================================
import os

from . import scale_plan
from .prompts import MAX_LAYERS

ENV_SCALE_DETAIL = "LEGOGOD_SCALE_DETAIL"
_ON_VALUES = ("1", "on", "true", "yes")
_MAX_CHECKS = 40


def enabled(chain=None):
    """按当前任务选择，保留跑批工具的显式单变量对照。"""
    raw = (os.environ.get(ENV_SCALE_DETAIL) or "").strip().lower()
    if raw in _ON_VALUES or raw in ("0", "off", "false", "no"):
        return raw in _ON_VALUES
    return getattr(chain, "mode", None) == "fast" and target_blocks_for(chain) is not None


def _emit(chain, kind, text):
    emit = getattr(chain, "emit", None)
    if callable(emit):
        try:
            emit(kind, text)
        except Exception:  # noqa: BLE001 - 日志失败不得改变主链
            pass


def _module():
    """延迟导入需求几何义务模块（复用可辨识部位清单）；不可用返回 None。"""
    try:
        from . import requirement_compile
        return requirement_compile
    except Exception:  # noqa: BLE001
        return None


def target_blocks_for(chain):
    """本任务的目标块数 N。

    **需求原文是唯一权威**（需求 §三.1「目标以用户原文为准，不能用模型下调后的
    数字计算达标率」「未指定块数时保持原有自动规划，不擅自加入目标或触发规模
    重试」）：
      * 原文解析出目标 → 用原文的 N；
      * 原文没有目标 → 返回 None。**不得回落到规划自报的 targetBlocks**：
        模型自报数字既不能用来下调达标基准，也不能凭空把无目标任务变成
        规模优化任务（那会造成虚假达标与铺法改写）。
    """
    n = scale_plan.target_blocks(getattr(chain, "desc", None))
    return n if (n and n > 0) else None


def mode_of(chain):
    """当前模式（fast / fidelity），用于双模式差异化（§三.2）。"""
    for attr in ("mode", "task_mode", "quality_mode"):
        val = getattr(chain, attr, None)
        if val:
            return str(val).strip().lower()
    return "fast"


def _recognizable_parts(desc, limit=8):
    """从需求原文提取「辨识度高」的部位清单（通用语义，不按题号/案例名）。

    复用需求几何义务编译器已经产出的部位标签，避免再造一套关键词表。
    """
    mod = _module()
    if mod is None:
        return []
    try:
        obs = mod.compile_obligations(desc, None, None) or []
    except Exception:  # noqa: BLE001
        return []
    out, seen = [], set()
    for ob in obs:
        if not isinstance(ob, dict):
            continue
        label = str(ob.get("label") or "").strip()
        if not label or label in seen:
            continue
        seen.add(label)
        out.append(label)
        if len(out) >= limit:
            break
    return out


def focus_quotas_for(chain):
    """本任务的关键部位空间配额（按模式区分：高保真配额更大）。

    配额同时带「规划体量分配」：按需求义务种类把规划体量拆到各结构部位上
    （需求 §三.1「规划时明确…关键部位的空间需求」），并在画稿阶段作为下限检查。
    体量预算按规划声明的**主体形态**（subject.shape）选取；无声明时用 compact。
    """
    try:
        from . import scale_focus
        desc = getattr(chain, "desc", None)
        n = target_blocks_for(chain)
        quotas = scale_focus.focus_quotas(desc, n, mode_of(chain))
        if not quotas or not n:
            return quotas
        plan = getattr(chain, "plan", None)
        subj = scale_plan.subject_of(plan) if isinstance(plan, dict) else None
        shape = (subj or {}).get("shape") or scale_plan.ASPECT_COMPACT
        budget = scale_plan.voxel_budget(n, shape)
        if not budget:
            return quotas
        alloc = scale_focus.allocate(budget["voxels"], quotas)
        by_id = {a.get("id"): a for a in alloc if isinstance(a, dict)}
        for q in quotas:
            a = by_id.get(q.get("id"))
            if not a:
                continue
            q["plannedCells"] = a.get("cells")
            q["plannedPerItem"] = a.get("cellsPerItem")
            q["plannedShare"] = a.get("share")
        return quotas
    except Exception:  # noqa: BLE001
        return []


# ---------------------------------------------------------------- 规划阶段


def plan_guidance(chain):
    """规划阶段引导文本：先分主体/附属部件，再按主体形态规划网格与体量。

    没有目标块数时返回空串（未指定目标的旧任务保持原有自动规划）。
    **不再按需求原文的关键词数量决定整体形态**（第四轮修正）。
    """
    desc = getattr(chain, "desc", None)
    n = scale_plan.target_blocks(desc)
    if not n:
        return ""
    global_budget = scale_plan.voxel_budget(n, scale_plan.ASPECT_COMPACT)
    if not global_budget:
        return ""
    pcal = global_budget["planCalibration"]
    suggestions = {}
    for shape in (scale_plan.ASPECT_TALL, scale_plan.ASPECT_WIDE,
                  scale_plan.ASPECT_RADIAL, scale_plan.ASPECT_COMPACT):
        g = scale_plan.plan_grid(n, shape)
        if g:
            suggestions[shape] = g
    lines = ["## 目标规模规划（先分主体与附属部件，再按主体形态分配空间）"]
    lines.append(
        f"- 目标：约 {n} 块积木（以需求原文为准，不要自行下调）。"
        f"块数是设计目标：多用的积木必须换来可见的造型细节，"
        f"不能只是把同一个矮胖模型拆成更多小砖。")
    lines.append(
        "- **第一步：区分主体与附属部件（规划必须写 subject，程序按它测量比例/轮廓）**：")
    lines.append(
        "  * `subject.mainParts`：承载整体轮廓与比例的**主体**部位 id（可多个）——"
        "船身/机身/塔身/轮缘+轮轴+辐条/桥身+桥面/基座+屋顶等；")
    lines.append(
        "  * `subject.attachments`：挂在主体上的**附属部件** id——桅杆、船帆、机翼、引擎、"
        "吊舱、天线、护栏、云梯、车轮、门窗等；")
    lines.append(
        "  * `subject.shape`：主体形态，只能是 `tall` / `wide` / `radial` / `compact` 之一；"
        "`subject.proportion`（可选）写 wide 主体的目标水平长宽比（如 2.2 表示细长）。")
    lines.append(
        "  * 所有必需的非 surface 部位都必须归入 mainParts 或 attachments；"
        "**不要按需求原文里出现的『塔/桅杆/轮/桥』等关键词数量决定整体形态**——"
        "先判断谁承载整体轮廓（主体），谁只是挂在上面（附属部件）。")
    lines.append(
        "  * 程序只按 **主体部位** 的体素测长宽比、收尖与剪影镂空；附属部件不参与主体比例，"
        "但每件都必须上下凸点连接/支撑、落在该出现的位置。")
    lines.append("- 第二步：按主体形态四选一规划网格 grid 与层数 layers（建议值，容量须装下规划体量）：")
    labels = {
        scale_plan.ASPECT_TALL: (
            f"tall（高耸主体：层数优先，吃满 {MAX_LAYERS} 层后按预算收窄底面）"),
        scale_plan.ASPECT_WIDE: "wide（横向/细长主体：长轴优先铺开，短轴按比例收窄；层数留给主体高度与桅杆/垂尾等竖直附属件）",
        scale_plan.ASPECT_RADIAL: "radial（轮/环主体：轮面在 x-y 竖直面，宽≈层数=轮面直径；z 深留给吊舱与两侧支架）",
        scale_plan.ASPECT_COMPACT: "compact（方整/紧凑主体：方形占位，层数按预算）",
    }
    for shape in (scale_plan.ASPECT_TALL, scale_plan.ASPECT_WIDE,
                  scale_plan.ASPECT_RADIAL, scale_plan.ASPECT_COMPACT):
        g = suggestions.get(shape)
        if g:
            lines.append(f"  * {labels[shape]}：{g['w']}×{g['d']}×{g['layers']}"
                         f"（容量 {g['capacity']} 体素，建议填充率约 {g['profile']['fillTarget']:.0%}）")
    lines.append(
        f"- 体量参考（按同类几何的**细砖铺法**实测标定，中位 {pcal['median']:.2f} 体素/块，"
        f"各形态 4.0–4.4）：规划体量约 {global_budget['voxels']} 格"
        f"（按主体形态可相差 ±10%），预计零件 {n} 块。"
        f"**平均每块只有约 {pcal['median']:.1f} 格**——块数缺口靠更细的砖和更细的结构达成，"
        f"不要靠把主体做胖、加厚或扩大底座。")
    lines.append(
        "- 规划输出要求：grid 与 layers 必须与最终造型严格一致；"
        "estimatedVoxels 填上述规划体量量级；estimatedParts 填按目标块数估算的积木数"
        "（与目标同量级即可，不要为凑数把体素堆成实心块）。")
    quotas = focus_quotas_for(chain)
    if quotas:
        lines.append("- 关键部位的空间预算（体量必须落在这些部位上，每个都要能指出来）：")
        for q in quotas[:8]:
            txt = f"{q.get('label')}"
            planned = q.get("plannedCells")
            per = q.get("plannedPerItem")
            count = q.get("count")
            if per and count:
                txt += f"（{count} 个，每个约 {per} 格，合计约 {planned} 格）"
            elif planned:
                txt += f"（合计约 {planned} 格）"
            lines.append(f"  - {txt}")
        lines.append("  这些是**下限也是落点**：优先做外张/收分/开口/层次/可数部件，"
                     "不要靠加厚墙体、扩大底座或填平空洞来接近块数。")
    parts = _recognizable_parts(desc)
    if parts:
        lines.append(
            "- 细化重点（新增的体素与零件优先用在这里，每个都要能指出来）："
            + "、".join(parts) + "。")
    lines.append(
        "- 规划必须带 `subject` 字段，例如：{\"subject\":{\"mainParts\":[\"hull\"],"
        "\"attachments\":[\"mast\",\"sail\"],\"shape\":\"wide\",\"proportion\":2.2}}。")
    lines.append(
        "- 比例守恒：只改目标块数时，关键部位与空间关系保持一致；"
        "规模变大要有能指出的轮廓、开口或部件层次改进，不能只是整体放大。")
    return "\n".join(lines)


def _aspect_hint(aspect):
    """主体形态对应的空间分配说明。"""
    return {
        scale_plan.ASPECT_TALL: "高耸主体优先纵向层数，层数吃满后按预算收窄底面宽度，"
                                "塔腿之间的净空与拱形空间要留给结构本身。",
        scale_plan.ASPECT_WIDE: "横向展开的主体优先跨度方向，厚度方向留出净空与部件间隙，"
                                "层数按预算适度保留。",
        scale_plan.ASPECT_RADIAL: "轮状主体优先轮面直径（x 与 y 两个方向），"
                                  "厚度方向留出轮内空间与吊舱外廓。",
        scale_plan.ASPECT_COMPACT: "紧凑体量按方形占位，先加大主体体量再考虑层数。",
    }.get(aspect, "按主体长宽高比例分配网格，优先把体素花在关键部位上。")


def prepare_plan(chain):
    """返回规划引导文本（关闭、无目标或异常时返回空串）。"""
    chain.scale_target = None
    chain.scale_checks = []
    chain.scale_plan_gaps = []
    chain.scale_quotas = []
    chain.scale_subject = None
    if not enabled(chain):
        return ""
    try:
        text = plan_guidance(chain)
    except Exception as exc:  # noqa: BLE001
        _emit(chain, "error", f"目标规模规划引导异常（按旧行为继续）：{exc}")
        return ""
    n = target_blocks_for(chain)
    if n:
        chain.scale_target = n
    try:
        chain.scale_quotas = focus_quotas_for(chain)
    except Exception:  # noqa: BLE001
        chain.scale_quotas = []
    return text


def check_plan(chain, args):
    """规划一致性检查（只在开关开启且需求原文给出目标块数时生效）。"""
    if not enabled(chain):
        return []
    try:
        n = target_blocks_for(chain)
        if not n:
            return []
        errs = list(scale_plan.subject_errors(args) or [])
        errs += list(scale_plan.plan_errors(args, getattr(chain, "desc", None)) or [])
    except Exception as exc:  # noqa: BLE001
        _emit(chain, "error", f"规模规划一致性检查异常（不阻断）：{exc}")
        return []
    return [str(e) for e in errs or []]


def after_plan(chain, plan):
    """规划完成后记录规模规划摘要（只记录，不阻断）。"""
    if not enabled(chain):
        return []
    try:
        n = target_blocks_for(chain)
        if not n:
            return []
        desc = getattr(chain, "desc", None)
        subject = scale_plan.subject_of(plan) or {
            "shape": scale_plan.ASPECT_COMPACT, "mainParts": [], "attachments": [],
            "proportion": None, "declared": False}
        aspect = subject.get("shape") or scale_plan.ASPECT_COMPACT
        grid = scale_plan.plan_grid(n, aspect, proportion=subject.get("proportion"))
        chain.scale_subject = subject
        # 规划确认后按声明形态重算关键部位配额与规划体量
        try:
            chain.scale_quotas = focus_quotas_for(chain)
        except Exception:  # noqa: BLE001
            pass
        summary = {
            "targetBlocks": n,
            "targetSource": "需求原文",
            "layerCap": MAX_LAYERS,
            "aspect": aspect,
            "subject": subject,
            "plannedVoxels": (scale_plan.voxel_budget(n, aspect) or {}).get("voxels"),
            "plannedGrid": {"w": grid["w"], "d": grid["d"], "layers": grid["layers"]},
            "planGrid": {"w": (plan or {}).get("grid", {}).get("w"),
                         "d": (plan or {}).get("grid", {}).get("d"),
                         "layers": (plan or {}).get("layers")},
            "estimatedVoxels": (plan or {}).get("estimatedVoxels"),
            "estimatedParts": (plan or {}).get("estimatedParts"),
            "plannedProfile": grid.get("profile"),
            "calibration": grid["budget"].get("calibration"),
        }
        chain.scale_plan_summary = summary
        _emit(chain, "info",
              f"目标规模规划：目标 {n} 块（{summary['targetSource']}），"
              f"主体部位 {'/'.join(subject.get('mainParts') or []) or '-'}"
              f"（形态 {aspect}，附属部件 {len(subject.get('attachments') or [])} 个），"
              f"建议网格 {grid['w']}×{grid['d']}×{grid['layers']}"
              f"（容量 {grid['capacity']} 体素），本次规划 "
              f"{summary['planGrid']['w']}×{summary['planGrid']['d']}×"
              f"{summary['planGrid']['layers']}、预估 {summary['estimatedVoxels']} 体素")
        return [summary]
    except Exception as exc:  # noqa: BLE001
        _emit(chain, "error", f"规模规划摘要异常（忽略）：{exc}")
        return []


# ---------------------------------------------------------------- 画稿阶段


def draw_guidance(chain):
    """造型阶段引导文本（按规划声明的主体/附属部件与主体形态落地；关闭时为空串）。"""
    if not enabled(chain):
        return ""
    n = target_blocks_for(chain)
    if not n:
        return ""
    desc = getattr(chain, "desc", None)
    plan = getattr(chain, "plan", None)
    subject = getattr(chain, "scale_subject", None) or scale_plan.subject_of(plan) or {
        "shape": scale_plan.ASPECT_COMPACT, "mainParts": [], "attachments": [],
        "proportion": None, "declared": False}
    aspect = subject.get("shape") or scale_plan.ASPECT_COMPACT
    budget = scale_plan.voxel_budget(n, aspect)
    if not budget:
        return ""
    elong = scale_plan.planned_elongation(subject, aspect)
    pcal = budget["planCalibration"]
    lines = ["## 目标规模在造型阶段的落实（程序会逐条检查实际体量与比例）"]
    mains = subject.get("mainParts") or []
    atts = subject.get("attachments") or []
    if mains:
        lines.append(
            f"- **主体部位**（比例/剪影只按这些部位的实体测）：{'、'.join(mains)}。"
            "主体必须真实、连续成型；主体缺失或比例失衡会被直接打回。")
    if atts:
        lines.append(
            f"- **附属部件**：{'、'.join(atts[:12])}{' 等' if len(atts) > 12 else ''}。"
            "附属部件外挂/上举，不参与主体长宽比与主体剪影判定，但每件都要真实接在主体上"
            "（上下凸点/跨缝砖）或落地，不能变成悬空孤块。")
    lines.append(
        f"- 体量上限：实体体素不超过 {budget['voxels'] * scale_plan.DRAW_VOXEL_RATIO_HI:.0f} 格"
        f"（目标 {n} 块，按{aspect}类细砖铺法实测标定的规划体量 {budget['voxels']} 格）。"
        f"块数是设计目标不是库存，造型不能无限膨胀。")
    lines.append(
        f"- **块数靠更细的砖达成，不靠把主体做胖**：平均每块约 {pcal['median']:.1f} 格，"
        f"所以你要做的是**更细的结构**（更薄的腿、更细的辐条、更密的层次、更小的零件），"
        f"而不是更大的块面。")
    lines.append(
        "- **不要整体放大造型**。体量不足时，正确做法是把分辨率用在关键部位上："
        "收尖、曲面过渡、开口与拱洞、部件分离、层次分段。"
        "把整体轮廓撑大（加厚墙体、扩大底座、填平空洞）既不增加辨识度，"
        "也会被比例检查判为退化。")
    if elong > 1.0:
        lines.append(
            f"- **比例是硬要求**：**主体部位**水平长宽比不得低于 {elong:.1f}，"
            f"否则程序会打回。沿长轴铺开主体，不要把主体撑成方块堆"
            f"（外挂机翼/桅杆/吊舱不会计入主体长宽比）。")
    if aspect == scale_plan.ASPECT_RADIAL:
        lines.append(
            "- **轮面剪影**：轮/环主体的轮面放在 x-y 竖直面（宽≈层数=直径），"
            "轮心与辐条之间必须真实留空；程序按最佳投影面的剪影镂空占比检查"
            "（实心圆盘会被打回）。吊舱沿轮缘等角度分布并各成独立可数件。")
    elif aspect == scale_plan.ASPECT_TALL:
        lines.append(
            "- **竖向收分**：高耸主体吃满层数上限，逐层收窄/收尖，保留塔腿之间的净空与"
            "平台分层；不要做成等宽实心方柱或阶梯金字塔。")
    elif aspect == scale_plan.ASPECT_WIDE:
        lines.append(
            "- **长轴比例**：横向主体沿长轴铺开，短轴克制；主体的高度与附属部件"
            "（桅杆/帆/垂尾/云梯）用层数表达，不要把主体加宽成方块。")
    lines.append(
        "- 填充率检查：造型不能是实心盒子（要有开口、拱洞、留白与部件间隙），"
        "也不能空得只剩几根杆（主体要有体量）。")
    quotas = getattr(chain, "scale_quotas", None) or focus_quotas_for(chain)
    if quotas:
        lines.append("- 关键部位的空间预算（程序按实测体量检查，低于下限会打回）：")
        for q in quotas[:8]:
            txt = f"{q.get('label')}"
            planned = q.get("plannedCells")
            per = q.get("plannedPerItem")
            count = q.get("count")
            if per and count:
                txt += f"（{count} 个，每个约 {per} 格）"
            elif planned:
                txt += f"（合计约 {planned} 格）"
            lines.append(f"  - {txt}")
        lines.append("  这些体量必须**真的落在这些部位上**；"
                     "其余体量不要堆在主体块面上。")
    return "\n".join(lines)


def evaluate_candidate(chain, model, *, stage="draw", parts=None, assignment=None):
    """对候选模型执行规模校验，返回 (violations, result)；无目标时 (None, None)。

    **护栏 fail-closed**：校验器自身异常时返回一条 scale_error 违规，而不是
    「按通过处理」放行——无法确认体量合规时不得把候选当作合规模型提交
    （需求 §三.1/§三.3：块数是设计目标，不得靠放大体量凑数）。
    """
    if not enabled(chain):
        return None, None
    try:
        n = target_blocks_for(chain)
        if not n:
            return None, None
        quotas = getattr(chain, "scale_quotas", None) or focus_quotas_for(chain)
        violations = scale_plan.draw_violations(model, getattr(chain, "plan", None),
                                                getattr(chain, "desc", None),
                                                quotas=quotas, parts=parts,
                                                assignment=assignment)
        result = {
            "targetBlocks": n,
            "voxels": int((model or {}).get("totalVoxels") or 0),
            "violations": violations,
            "ok": not violations,
        }
        record_check(chain, stage, result, model)
        return violations, result
    except Exception as exc:  # noqa: BLE001
        # fail-closed：校验器自身故障时不得当作「通过」放行候选。
        _emit(chain, "error", f"规模校验异常（按不通过处理）：{exc}")
        result = {
            "targetBlocks": 0,
            "voxels": int((model or {}).get("totalVoxels") or 0),
            "violations": [{"kind": "scale_error",
                            "message": f"规模校验异常，无法确认体量合规：{exc}"}],
            "ok": False,
            "error": str(exc),
        }
        record_check(chain, stage, result, model)
        return list(result["violations"]), result


def record_check(chain, stage, result, model=None):
    """把一次规模校验摘要追加到 chain.scale_checks（有界）。"""
    if not isinstance(result, dict):
        return None
    checks = getattr(chain, "scale_checks", None)
    if not isinstance(checks, list):
        checks = []
        chain.scale_checks = checks
    entry = {
        "stage": stage,
        "revision": getattr(chain, "revision", None),
        "ok": bool(result.get("ok")),
        "targetBlocks": result.get("targetBlocks"),
        "voxels": result.get("voxels"),
        "kinds": sorted({v.get("kind") for v in (result.get("violations") or [])
                         if isinstance(v, dict) and v.get("kind")}),
    }
    checks.append(entry)
    if len(checks) > _MAX_CHECKS:
        del checks[:-_MAX_CHECKS]
    return entry


def degradation_note(chain, bricks, target=None):
    """目标块数不可达时的降级说明（需求 §三.1：说明限制与实际交付块数）。

    返回 None（达标或在区间内）或一段可写入运行记录/报告的说明文字。
    """
    try:
        n = target or target_blocks_for(chain)
        if not n:
            return None
        b = int(bricks or 0)
        if b <= 0:
            return None
        st = scale_plan.band_status(b, n)
        if st["status"] == "hit":
            return None
        if st["status"] == "under":
            reason = ("当前网格与铺法在可拼装前提下最多只能交付这么多块："
                      "几何体量不足以支撑目标块数（受现有网格上限与逐层支撑约束限制）")
        else:
            reason = ("当前几何体量已经超过目标块数所需：继续加砖只会变成碎砖凑数，"
                      "已按「不机械拆分大砖」的要求停止")
        return (f"目标 {n} 块，实际交付 {b} 块（比值 {st['ratio']:.2f}，"
                f"目标区间 {scale_plan.TARGET_BAND_LO:.2f}–{scale_plan.TARGET_BAND_HI:.2f}）；"
                f"{reason}。方案安全可拼，已保留交付。")
    except Exception:  # noqa: BLE001
        return None


def feedback_text(chain, violations, *, base_revision="r000", allow_redraw=True,
                  two_dimensional=False):
    """构造规模未达标时的纠偏反馈（数值证据 + 修正方向）。

    two_dimensional=True 时走二维画稿兼容通道：该通道没有草稿修订机制，
    反馈必须要求重新输出完整画稿，不能让模型去找不存在的 revise_ops(r000)。
    """
    items = [v for v in (violations or []) if isinstance(v, dict)]
    if not items:
        return ""
    lines = ["目标规模/比例未达标（程序按几何实测核算，不按主观判断）："]
    for v in items[:6]:
        msg = str(v.get("message") or v.get("kind") or "").strip()
        if msg:
            lines.append(f"- {msg}")
    if two_dimensional:
        lines.append("请重新输出完整画稿（save_design3 或 save_design），"
                     "把体量与比例做到规划要求内；网格与层数必须与规划一致。")
        return "\n".join(lines)
    if base_revision == "r000":
        lines.append(
            "当前候选已编译并存入草稿 r000（不晋升正式版本）。请优先只改体量/比例相关的算子："
            "输出 {\"action\":\"revise_ops\",\"args\":{\"baseRevision\":\"r000\","
            "\"ops\":[基于当前草稿算子原样复制并只修正上述体量/比例后的完整列表]}}；"
            "无关部位的算子必须原样保留，防删核心不得丢失。")
        if allow_redraw:
            lines.append("也可输出一次完整 save_design3（整模重绘机会每任务 1 次），"
                         "但不得丢掉已满足的特征。")
    else:
        lines.append(f"请修正上述体量/比例问题后重新提交（baseRevision 必须为 {base_revision}）："
                     "只改体量与比例相关部位，其余部位原样保留，已满足的特征不得退化。")
    return "\n".join(lines)
