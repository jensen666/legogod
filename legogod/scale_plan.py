# ============================================================
# 目标块数反向规划与按造型分配空间（纯计算层）
#
# 依据：2026-12-17 规模精细化需求 §三.1 / §三.2 / §三.3
#
# 本模块只做纯计算，不发起模型请求、不写文件、绝不抛异常（非法输入返回空/None）。
# 生产接入层在 scale_detail.py；本模块被它与回归测试直接调用。
#
# 核心口径（与历史实测同源）：
#   * 目标块数 N：唯一入口 plan_scale.parse_target_blocks（需求原文「目标 N 块」/
#     「目标约 N 块」）。需求原文是权威，模型自报的 targetBlocks 只用于交叉校验。
#   * 体素/块：按同类几何标定（见 CALIBRATION，历史 70 份已交付方案复算）。
#     规划按标定区间给预算，**不把单一换算比例设为硬性拒绝条件**（需求 §三.1）。
#   * 网格分配：按主体取向与比例（长宽比）分配，先在现有上限内分配，
#     不等比放大所有上限（需求 §三.2）。
#   * 画稿校验：不再用「体素总数下限」硬性拒绝（那会把造型撑成实心块），
#     改为「体量上限 + 比例/轮廓护栏 + 关键部位配额」（需求 §三.3 / §三.4）。
# ============================================================

import math

from .plan_scale import parse_target_blocks

# ---------------------------------------------------------------- 标定常量

# 每块积木覆盖的体素数：按主体取向分别标定。
# 来源：tools/scale_measure.py 复算 artifacts/e2e-20 三臂 70 份已交付方案
#      （旧臂 40 + 新臂 40 的可读子集；同一题同一模式的实际铺砖结果）。
# 用途只有两个：规划时估算预计体素数与预计零件数；给铺砖侧一个「该造多少体素」
# 的参考量。**不作为硬性拒绝条件**（需求 §三.1）。
CALIBRATION = {
    "tall": {"median": 6.15, "lo": 3.91, "hi": 12.05, "n": 16},
    "wide": {"median": 8.06, "lo": 4.78, "hi": 10.91, "n": 14},
    "radial": {"median": 6.80, "lo": 4.95, "hi": 9.43, "n": 10},
    "compact": {"median": 7.71, "lo": 3.88, "hi": 11.05, "n": 30},
}
CALIBRATION_GLOBAL = {"median": 7.36, "lo": 3.88, "hi": 12.05, "n": 70}

# 规划用的「细砖口径」标定（每块积木覆盖的体素数）。
#
# 为什么需要第二套口径（实测依据）：
#   CALIBRATION 是历史已交付方案的**大砖铺法**实测（6.15–8.06 体素/块）。
#   但实测同时证明：上一轮新版为了凑块数把体量放大到 5.8 倍（铁塔 332→1940 体素），
#   成品却退化成「婚礼蛋糕式层叠块堆」，而且块数仍只有 0.50N（161/320）——
#   **体量膨胀既没换来块数，也没换来外形**。
#   正确的分工是：几何体量只按「能表达结构的最小体量」增长，块数缺口由**更细的砖**
#   在铺砖阶段补齐（需求 §三.5「区分几何细化和仅改变铺法的收益」）。
#   因此规划体量按**细砖铺法的实测单块面积**标定，而不是按大砖口径。
#
# 来源：tools/scale_tiling_calib.py 对 40 份历史已交付几何 × 7 档单块上限的实测，
#       取 cap=4 与 cap=6 两档实测单块面积的中位（见下表）。
#       cap=4 实测中位单块面积：tall 3.594 / wide 3.899 / radial 3.750 / compact 3.594
#       cap=6 实测中位单块面积：tall 4.754 / wide 5.448 / radial 5.121 / compact 5.050
PLAN_CALIBRATION = {
    "tall": {"median": 4.0, "lo": 3.59, "hi": 4.75, "n": 10},
    "wide": {"median": 4.4, "lo": 3.90, "hi": 5.45, "n": 8},
    "radial": {"median": 4.2, "lo": 3.75, "hi": 5.12, "n": 6},
    "compact": {"median": 4.0, "lo": 3.59, "hi": 5.05, "n": 16},
}
PLAN_CALIBRATION_GLOBAL = {"median": 4.1, "lo": 3.59, "hi": 5.45, "n": 40}

# 兼容旧名：全局中位（历史交付实测中位约 7.4；仓库既有基线记 7.98）。
VOXELS_PER_BRICK_MEDIAN = CALIBRATION_GLOBAL["median"]
VOXELS_PER_BRICK_LO = CALIBRATION_GLOBAL["lo"]
VOXELS_PER_BRICK_HI = CALIBRATION_GLOBAL["hi"]
MEASURED_VOXELS_PER_BRICK_MEDIAN = CALIBRATION_GLOBAL["median"]
MEASURED_VOXELS_PER_BRICK_RANGE = (CALIBRATION_GLOBAL["lo"], CALIBRATION_GLOBAL["hi"])

# 规划体素相对标定中心值的容差（规划是估值，允许噪声，但不作为拒绝条件）。
PLAN_VOXEL_RATIO_LO = 0.75
PLAN_VOXEL_RATIO_HI = 1.35

# 画稿实际体素相对规划体量的上限：块数是设计目标不是库存，造型不能无限膨胀。
# 1.45 倍的宽限来自「规划体量按细砖口径给出、模型可能略多一点」的实测散布；
# 收紧它是为了拦住上一轮的实心化（体量放大 5.8 倍却只铺出 0.50N 块）。
DRAW_VOXEL_RATIO_LO = 0.55
DRAW_VOXEL_RATIO_HI = 1.45

# 规划体素占自身网格的填充率带：过低说明造型太空、过满说明是实心盒子。
PLAN_FILL_RATIO_LO = 0.12
PLAN_FILL_RATIO_HI = 0.80

# 画稿实体占自身网格的填充率带（同上，用于挡住「加厚墙体/填平空洞」凑数）。
DRAW_FILL_RATIO_LO = 0.10
DRAW_FILL_RATIO_HI = 0.78

# 目标块数命中区间（需求 §四.2 双边区间；历史 0.5 单边口径另行保留）。
TARGET_BAND_LO = 0.70
TARGET_BAND_HI = 1.30

# 细分偏好（铺砖侧）：偏好的最大单块覆盖体素数。默认沿用现状（大砖优先），
# 开启细分时上限压到 8 格（2×4），既能明显增加块数又不会退化成 1×1 碎砖。
DEFAULT_MAX_BRICK_AREA = 16
REFINED_MAX_BRICK_AREA = 8

# 1×1 零件占比上限：超过此值说明在用碎砖凑数（需求 §三.5 禁止）。
UNIT_RATIO_MAX = 0.25

# ---------------------------------------------------------------- 主体空间规划
#
# 设计变更（2026-12-19，第四轮）：**不再按需求原文里的关键词数量决定整体形态**。
# 上一轮 aspect_of() 用「塔/桅杆/桥/船身/轮…」的出现次数投票决定整模取向：
#   * M07「小帆船：棕色船身、一根桅杆」→ 桅杆 1 票、船身 1 票，平局默认 tall，
#     8×8×14 把船身压成方柱；
#   * M12「三桅大帆船」→ 只有「桅杆」命中 tall，规划成 15×15×14 方形网格，
#     船艏艉收尖比例 1.67 被判「不够细长」；
#   * M09「小飞机」→「机身」命中 wide，但翼展把整模长宽比拉到 1.27，
#     主体机身被整体包围盒误伤。
# 新口径：plan_design 必须显式声明 subject（主体部位 / 附属部件 / 主体形态）：
#   subject = {
#     "mainParts": ["船身", "船艏", "船艉"],   # 承载整体轮廓与比例的主体部位 id
#     "attachments": ["桅杆", "船帆"],          # 挂在主体上的附属部件 id
#     "shape": "wide",                          # tall | wide | radial | compact
#     "proportion": 2.2                         # 可选：主体水平长宽比目标（wide 用）
#   }
# 比例 / 收尖 / 剪影镂空只在 **主体部位** 的体素上测量，附属部件不参与；网格
# 由主体形态规划，不再由需求文本关键词计数决定。

ASPECT_TALL = "tall"       # 高耸主体：优先纵向层数
ASPECT_WIDE = "wide"       # 横向/细长主体：优先长轴与跨度
ASPECT_RADIAL = "radial"   # 轮/环主体：轮面直径优先（x-y 竖直轮面）
ASPECT_COMPACT = "compact"  # 方整/紧凑主体
SHAPES = (ASPECT_TALL, ASPECT_WIDE, ASPECT_RADIAL, ASPECT_COMPACT)

# 横向展开类主体的最小长宽比（历史同类几何实测下限 1.60，中位约 2.6）。
WIDE_ELONG_MIN = 1.60
# 模型可在 subject.proportion 里声明的细长比例上限（防离谱输入）。
ELONGATED_ELONG = 2.60
MAX_DECLARED_PROPORTION = 8.0


def normalize_shape(value):
    """把主体形态声明归一化到 tall/wide/radial/compact；非法返回 None。"""
    text = str(value or "").strip().lower()
    if text in SHAPES:
        return text
    aliases = {
        "high": ASPECT_TALL, "tall": ASPECT_TALL, "vertical": ASPECT_TALL,
        "long": ASPECT_WIDE, "wide": ASPECT_WIDE, "elongated": ASPECT_WIDE,
        "ring": ASPECT_RADIAL, "circle": ASPECT_RADIAL, "wheel": ASPECT_RADIAL,
        "square": ASPECT_COMPACT, "box": ASPECT_COMPACT,
    }
    return aliases.get(text)


def subject_of(plan_args):
    """读取规划里的主体空间规划 subject（兼容 spacePlan / orientation 别名）。

    返回 {"shape", "mainParts", "attachments", "proportion", "declared"}；
    缺失或结构非法返回 None（不抛异常）。
    """
    if not isinstance(plan_args, dict):
        return None
    raw = plan_args.get("subject")
    if raw is None:
        raw = plan_args.get("spacePlan")
    if not isinstance(raw, dict):
        return None
    shape = normalize_shape(raw.get("shape") or raw.get("orientation") or raw.get("aspect"))
    mains = raw.get("mainParts") if raw.get("mainParts") is not None else raw.get("mainPart")
    if isinstance(mains, str):
        mains = [mains]
    if not isinstance(mains, list):
        mains = []
    mains = [str(m).strip() for m in mains if str(m).strip()]
    atts = raw.get("attachments")
    if atts is None:
        atts = raw.get("accessories")
    if isinstance(atts, str):
        atts = [atts]
    if not isinstance(atts, list):
        atts = []
    atts = [str(a).strip() for a in atts if str(a).strip()]
    prop = raw.get("proportion")
    try:
        prop = float(prop) if prop is not None else None
    except (TypeError, ValueError):
        prop = None
    if prop is not None and (prop <= 0 or prop > MAX_DECLARED_PROPORTION):
        prop = None
    return {
        "shape": shape or ASPECT_COMPACT,
        "declaredShape": shape,
        "mainParts": list(dict.fromkeys(mains)),
        "attachments": list(dict.fromkeys(atts)),
        "proportion": prop,
        "declared": True,
    }


def _plan_part_decls(plan_args):
    """规划里的 parts 声明（id/required/role）。"""
    raw = plan_args.get("parts") if isinstance(plan_args, dict) else None
    out = []
    for p in raw or []:
        if not isinstance(p, dict):
            continue
        pid = str(p.get("id") or "").strip()
        if not pid:
            continue
        out.append({"id": pid, "required": bool(p.get("required", True)),
                    "role": str(p.get("role") or "solid").strip().lower()})
    return out


def subject_errors(plan_args, max_layers=None):
    """校验主体/附属部件空间规划与网格取向是否自洽；返回错误列表。

    仅在目标规模功能开启且需求给出目标块数时由 scale_detail.check_plan 调用。
    任何输入都不抛异常。
    """
    try:
        return _subject_errors(plan_args, max_layers)
    except Exception as e:  # noqa: BLE001
        return [f"主体空间规划检查无法完成（输入非法）：{type(e).__name__}: {e}"]


def _subject_errors(plan_args, max_layers):
    from .prompts import MAX_LAYERS as CAP_LAYERS

    if not isinstance(plan_args, dict):
        return ["规划参数必须是对象"]
    raw = plan_args.get("subject")
    if raw is None:
        raw = plan_args.get("spacePlan")
    if not isinstance(raw, dict):
        return ["缺少 subject（主体空间规划）：请显式写出 "
                "{\"subject\":{\"mainParts\":[\"主体部位id\"],\"attachments\":[\"附属部件id\"],"
                "\"shape\":\"tall|wide|radial|compact\"}}——先区分主体与附属部件，"
                "再按主体形态规划网格；不得用需求关键词数量决定整体形态"]
    errs = []
    decls = _plan_part_decls(plan_args)
    ids = {p["id"] for p in decls}
    required_solid = {p["id"] for p in decls if p["required"] and p["role"] != "surface"}
    shape = normalize_shape(raw.get("shape") or raw.get("orientation") or raw.get("aspect"))
    if shape is None:
        errs.append(f"subject.shape 非法（{raw.get('shape')!r}）：只能是 "
                    f"tall / wide / radial / compact")
    mains = raw.get("mainParts") if raw.get("mainParts") is not None else raw.get("mainPart")
    if isinstance(mains, str):
        mains = [mains]
    if not isinstance(mains, list) or not [str(m).strip() for m in mains if str(m).strip()]:
        errs.append("subject.mainParts 缺失：必须列出承载整体轮廓与比例的主体部位 id（可多个）")
        mains = []
    mains = [str(m).strip() for m in mains if str(m).strip()]
    atts = raw.get("attachments")
    if atts is None:
        atts = raw.get("accessories")
    if isinstance(atts, str):
        atts = [atts]
    if not isinstance(atts, list):
        errs.append("subject.attachments 必须是数组（可为空 []）：附属部件 id 列表")
        atts = []
    atts = [str(a).strip() for a in atts if str(a).strip()]
    if ids:
        unknown = sorted(set(mains) - ids)
        if unknown:
            errs.append(f"subject.mainParts 含未声明部位：{'、'.join(unknown)}")
        unknown_a = sorted(set(atts) - ids)
        if unknown_a:
            errs.append(f"subject.attachments 含未声明部位：{'、'.join(unknown_a)}")
        both = sorted(set(mains) & set(atts))
        if both:
            errs.append(f"部位不能同时是主体与附属部件：{'、'.join(both)}")
        unclassified = sorted(required_solid - set(mains) - set(atts))
        if unclassified:
            errs.append(f"这些必需部位未分类到主体 mainParts 或附属部件 attachments："
                        f"{'、'.join(unclassified)}")
    prop = raw.get("proportion")
    if prop is not None:
        try:
            pv = float(prop)
        except (TypeError, ValueError):
            pv = None
        if pv is None or pv <= 0 or pv > MAX_DECLARED_PROPORTION:
            errs.append(f"subject.proportion 非法（{prop!r}）：应为 1–{MAX_DECLARED_PROPORTION} 的数值")
    # 网格取向应与主体形态一致（只校验明显的自相矛盾，不做硬性尺寸指定）
    grid = plan_args.get("grid") if isinstance(plan_args.get("grid"), dict) else {}
    gw = _as_int(grid.get("w"))
    gd = _as_int(grid.get("d"))
    gl = _as_int(plan_args.get("layers"))
    cap_layers = int(max_layers or CAP_LAYERS)
    if shape and gw and gd and gl:
        if shape == ASPECT_WIDE:
            ratio = max(gw, gd) / float(max(1, min(gw, gd)))
            if ratio < 1.30:
                errs.append(f"主体形态为 wide（横向/细长），但网格 {gw}×{gd} 长宽比只有 "
                            f"{ratio:.2f} < 1.30：请把长轴铺开（横向展开不是方形占位）")
        elif shape == ASPECT_RADIAL:
            if not (abs(gw - gl) <= 2 or abs(gd - gl) <= 2):
                errs.append(f"主体形态为 radial（轮/环），但网格 {gw}×{gd}×{gl} 层里没有"
                            f"接近圆形的轮面（x 宽或 z 深应与层数 y 接近）："
                            f"请让轮面在 x-y 竖直面按直径分配（width ≈ layers）")
        elif shape == ASPECT_TALL:
            if gl < min(6, cap_layers):
                errs.append(f"主体形态为 tall（高耸），但只有 {gl} 层（至少 "
                            f"{min(6, cap_layers)} 层）：请优先纵向层数")
    return errs

# ---------------------------------------------------------------- 工具函数


def _is_int(v):
    return isinstance(v, int) and not isinstance(v, bool)


def _as_int(v):
    if _is_int(v):
        return v
    if isinstance(v, float) and v.is_integer():
        return int(v)
    if isinstance(v, str):
        s = v.strip()
        if s.isdigit():
            return int(s)
    return None


def _clamp(v, lo, hi):
    return max(lo, min(hi, v))


def target_blocks(desc):
    """需求原文的目标块数 N；解析不到返回 None（与 plan_scale 同源同优先级）。"""
    try:
        return parse_target_blocks(desc)
    except Exception:  # noqa: BLE001 - 解析失败按无目标处理
        return None


def aspect_of(desc):
    """【已弃用】不再按需求文本的关键词数量判定整体形态。

    第四轮起主体形态由规划阶段的 subject 显式声明（subject_of(plan_args)），
    几何护栏只测主体部位。保留本函数只为兼容旧调用，恒返回 compact（中性，
    不施加任何形态特化约束）。新代码请使用 subject_of / normalize_shape。
    """
    return ASPECT_COMPACT


def calibration_of(aspect):
    """该主体取向的体素/块标定（同类几何实测，大砖铺法口径）。"""
    return CALIBRATION.get(aspect or ASPECT_COMPACT, CALIBRATION_GLOBAL)


def plan_calibration_of(aspect):
    """规划用的体素/块标定（同类几何 × 细砖铺法的实测口径）。

    与 calibration_of 的区别：大砖口径（6.15–8.06）描述「历史已交付方案实际铺成
    什么样」，细砖口径（3.6–5.5）描述「要达到目标块数，允许多少体量就够」——
    几何体量按后者规划，块数缺口由铺砖阶段的细分补齐（需求 §三.1 / §三.5）。
    """
    return PLAN_CALIBRATION.get(aspect or ASPECT_COMPACT, PLAN_CALIBRATION_GLOBAL)


def is_elongated(desc):
    """【已弃用】不再用关键词判断细长；返回 False。"""
    return False


def planned_elongation(desc_or_shape, aspect=None):
    """规划期期望的主体水平长宽比（1.0 = 不作要求）。

    入参可以是 shape 字符串、subject 字典或 plan 字典（读取 proportion）；
    旧的 (desc, aspect) 位置参数形式仍接受，但 desc 文本不再参与关键词判定。
    """
    prop = None
    shape = None
    if isinstance(desc_or_shape, dict):
        if "subject" in desc_or_shape or "spacePlan" in desc_or_shape:
            subj = subject_of(desc_or_shape) or {}
        else:
            subj = desc_or_shape
        shape = normalize_shape(subj.get("shape")) or normalize_shape(aspect)
        try:
            prop = float(subj.get("proportion")) if subj.get("proportion") is not None else None
        except (TypeError, ValueError):
            prop = None
    else:
        shape = normalize_shape(desc_or_shape) or normalize_shape(aspect)
    if shape != ASPECT_WIDE:
        return 1.0
    base = WIDE_ELONG_MIN
    if prop and prop > 0:
        base = max(base, min(prop, MAX_DECLARED_PROPORTION))
    return base


def voxel_budget(target, aspect=None):
    """目标块数 N → 体素预算 {target, voxels, min, max, aspect, calibration}。

    voxels 是**规划体量**：按同类几何的「细砖铺法」实测标定（PLAN_CALIBRATION），
    即「达到目标块数所需的最小合理体量」；块数缺口由铺砖阶段用更细的砖补齐
    （需求 §三.5：区分几何细化与仅改铺法的收益）。
    min/max 给出该取向的实测散布区间（大砖口径 CALIBRATION，仅作参考与报告，
    **不作硬性拒绝条件**，需求 §三.1）。
    """
    n = _as_int(target)
    if not n or n <= 0:
        return None
    cal = calibration_of(aspect)
    pcal = plan_calibration_of(aspect)
    v_star = n * pcal["median"]
    out = {
        "target": n,
        "aspect": aspect or ASPECT_COMPACT,
        "voxels": int(round(v_star)),
        "min": int(round(n * cal["lo"])),
        "max": int(round(n * cal["hi"])),
        "fillRatio": PLAN_FILL_RATIO_LO,
        "calibration": dict(cal),
        "planCalibration": dict(pcal),
        "observedMedian": cal["median"],
        "planVoxelsPerBrick": pcal["median"],
        "advisory": True,
    }
    return out


def plan_grid(target, aspect=None, max_wd=None, max_layers=None, desc=None,
              proportion=None):
    """按目标体素预算与主体形态分配网格 (w, d, layers) 与理由说明。

    原则（需求 §三.2）：
      * 高塔优先纵向层数 → 层数先吃满，再按预算收 footprint；
      * 桥梁/细长主体优先跨度与净空 → 长度方向吃满宽度上限，厚度按比例收窄，
        层数按预算补；
      * 轮状优先轮面直径与轮内空间 → 轮面在 x-y 竖直面，x 宽 ≈ y 层数（等径），
        z 深留给吊舱与支架；
      * 紧凑体量 → 方形 footprint，层数按预算中位数。
    所有取值都不超过现有上限（不做等比放大）。
    """
    from .prompts import MAX_LAYERS, MAX_WD

    cap_wd = int(max_wd or MAX_WD)
    cap_layers = int(max_layers or MAX_LAYERS)
    asp = normalize_shape(aspect) or ASPECT_COMPACT
    budget = voxel_budget(target, asp)
    if not budget:
        return None
    want = budget["voxels"]
    elong = planned_elongation({"shape": asp, "proportion": proportion}, asp)

    if asp == ASPECT_TALL:
        layers = cap_layers
        side = _side_for_area(want, layers, cap_wd, fill=0.35)
        w = d = side
    elif asp == ASPECT_WIDE:
        # 长轴优先：按预算把长轴放大到合适尺寸（不超过上限），短轴按目标比例收窄；
        # 层数按预算补足，并至少留 8 层给主体高度与附属部件（桅杆/帆/垂直尾翼等）。
        floor_layers = min(8, cap_layers)
        side_est = (max(1.0, want) * max(1.0, elong) / (floor_layers * 0.35)) ** 0.5
        w = _clamp(int(round(side_est)), 12, cap_wd)
        d = _clamp(int(round(w / max(1.0, elong))), 4, cap_wd)
        layers = _clamp(int(round(want / (w * d * 0.32))), floor_layers, cap_layers)
    elif asp == ASPECT_RADIAL:
        # 竖直轮面：x 宽与 y 层数同为轮面直径（受层数上限约束），z 深给吊舱/支架。
        diameter = _clamp(min(cap_wd, cap_layers), 8, cap_wd)
        w = diameter
        layers = diameter
        d = _clamp(int(round(want / (w * layers * 0.45))), 6, cap_wd)
    else:
        side = _side_for_area(want, 8, cap_wd, fill=0.38)
        w = d = side
        layers = _clamp(int(round(want / (side * side * 0.38))), 4, cap_layers)

    w = _clamp(int(w), 4, cap_wd)
    d = _clamp(int(d), 4, cap_wd)
    layers = _clamp(int(layers), 2, cap_layers)
    capacity = w * d * layers
    fill = want / capacity if capacity else 0.0
    rationale = (
        f"目标 {budget['target']} 块 → 按{asp}类几何细砖铺法实测标定（中位 "
        f"{budget['planCalibration']['median']:.2f} 体素/块，规划体量 "
        f"{budget['voxels']}）→ 主体形态 {asp} → 网格 "
        f"{w}×{d}×{layers}，容量 {capacity} 体素，建议填充率 {fill:.0%}"
    )
    return {
        "w": w, "d": d, "layers": layers, "capacity": capacity,
        "aspect": asp, "rationale": rationale,
        "budget": budget,
        "profile": {"elongation": elong, "aspect": asp,
                    "fillTarget": round(fill, 4),
                    "minLayers": min(layers, cap_layers)},
    }


def _side_for_area(want_voxels, layers, cap_wd, fill=0.4):
    """由体素预算反推方形 footprint 边长（保持填充率在合理区间）。"""
    if layers <= 0:
        return min(cap_wd, 12)
    side = (max(1.0, want_voxels / (layers * fill)) ** 0.5)
    return int(_clamp(round(side), 6, cap_wd))


# ---------------------------------------------------------------- 一致性判据


def plan_errors(plan_args, desc, max_wd=None, max_layers=None):
    """规划阶段规模一致性检查，返回错误字符串列表（空列表 = 与目标自洽）。

    只在「需求原文给出目标块数」时生效；没有目标的旧任务不受影响。
    校验项：
      1) targetBlocks 与原文 N 一致（原文是权威；模型不能自行下调）；
      2) 网格容量必须装得下该取向实测标定的体素量级（否则几何上不可能达标）；
      3) 规划填充率过高（>80%）视为实心盒子式凑数；
      4) estimatedParts 与 N 明显不成比例（提示，不拦截）。
    注意：**不再用「预估体素是否落在换算区间」做硬性拒绝**——单一换算比例不能
    当拒绝条件（需求 §三.1）；体量不足改由画稿阶段的比例/焦点护栏纠偏。
    """
    try:
        return _plan_errors(plan_args, desc, max_wd, max_layers)
    except Exception as e:  # noqa: BLE001 - 契约要求绝不抛异常
        return [f"规模规划检查无法完成（输入非法）：{type(e).__name__}: {e}"]


def _plan_errors(plan_args, desc, max_wd, max_layers):
    from .prompts import MAX_LAYERS, MAX_VOX, MAX_WD

    if not isinstance(plan_args, dict):
        return []
    n = target_blocks(desc)
    if not n:
        return []
    cap_wd = int(max_wd or MAX_WD)
    cap_layers = int(max_layers or MAX_LAYERS)

    errs = []
    grid = plan_args.get("grid") if isinstance(plan_args.get("grid"), dict) else {}
    gw = _as_int(grid.get("w"))
    gd = _as_int(grid.get("d"))
    gl = _as_int(plan_args.get("layers"))
    est_vox = _as_int(plan_args.get("estimatedVoxels"))
    est_parts = _as_int(plan_args.get("estimatedParts"))

    subj = subject_of(plan_args)
    aspect = (subj or {}).get("shape") or ASPECT_COMPACT
    budget = voxel_budget(n, aspect)
    if not budget:
        return []

    # 1) targetBlocks 必须与原文一致（原文是权威）
    tgt = _as_int(plan_args.get("targetBlocks"))
    if tgt is not None:
        tol = max(5, int(round(n * 0.10)))
        if abs(tgt - n) > tol:
            errs.append(f"targetBlocks={tgt} 与需求原文目标块数 {n} 块不一致"
                        f"（容差 ±{tol} 块）——必须照需求原文，不能自行下调")

    # 2) 网格容量装不装得下标定量级
    if gw and gd and gl and gw > 0 and gd > 0 and gl > 0:
        capacity = gw * gd * gl
        need = budget["voxels"]
        if capacity < need:
            errs.append(f"规划网格 {gw}×{gd}×{gl} 容量只有 {capacity} 体素，"
                        f"装不下目标 {n} 块按{aspect}类实测标定的体素量级 {need}"
                        f"——请扩大网格或层数（上限 {cap_wd}×{cap_wd}×{cap_layers}）")
        else:
            fill = (est_vox / capacity) if est_vox else 0
            if est_vox and fill > PLAN_FILL_RATIO_HI:
                errs.append(f"规划体素 {est_vox} 占网格 {capacity} 的 {fill:.0%}，"
                            f"超过 {PLAN_FILL_RATIO_HI:.0%}：这会把造型做成实心盒子，"
                            f"请留出开口、拱洞、留白与部件间隙")
            elif est_vox and fill < PLAN_FILL_RATIO_LO:
                errs.append(f"规划体素 {est_vox} 只占网格 {capacity} 的 {fill:.0%}，"
                            f"低于 {PLAN_FILL_RATIO_LO:.0%}：造型会太空，"
                            f"请加大主体体量或缩小网格")

    # 3) 全局体素上限
    if est_vox is not None and est_vox > MAX_VOX:
        errs.append(f"预估体素 {est_vox} 超过全局体素上限 {MAX_VOX}")

    # 4) 预估零件数与 N 明显不成比例（提示级）
    if est_parts is not None and est_parts > 0:
        if est_parts < n * 0.3:
            errs.append(f"预估零件 {est_parts} 与目标 {n} 块明显不成比例——"
                        f"请按 {n} 块左右估算最终积木数")
        elif est_parts > n * 3.0:
            errs.append(f"预估零件 {est_parts} 远高于目标 {n} 块——"
                        f"请按 {n} 块左右估算最终积木数")
    return errs


def draw_violations(model, plan_args=None, desc=None, quotas=None, parts=None,
                    assignment=None):
    """画稿阶段规模校验，返回违规列表（空列表 = 通过；绝不抛异常）。

    检查项：
      1) 实际体素相对标定量级明显偏大（造型被撑成实心块）→ 拦截；
      2) 比例与轮廓护栏（scale_shape）：**只测主体部位**（subject.mainParts）：
         主体被撑方 / 轮面剪影被填实 / 极端实心块；附属部件不参与主体比例；
      3) 关键部位空间配额（scale_focus）：新增空间是否用在可辨识部位上；
      4) 实体占自身网格的填充率过满或过空。
    **不再用「体素总数下限」硬性拒绝**：那会把造型整体放大以凑体量，
    正是上一轮新版成品退化成「阶梯块堆 / 整块平板」的原因（需求 §三.3）。
    parts/assignment 为候选稿的部位绑定结果；缺失时从 model["parts"] 或整模兜底。
    """
    try:
        return _draw_violations(model, plan_args, desc, quotas, parts, assignment)
    except Exception as e:  # noqa: BLE001 - 契约要求绝不抛异常
        return [{"kind": "scale_error", "message": f"规模检查异常（按通过处理）：{e}"}]


def _draw_violations(model, plan_args, desc, quotas, parts=None, assignment=None):
    if not isinstance(model, dict):
        return []
    n = target_blocks(desc)
    if not n:
        return []
    subj = subject_of(plan_args)
    aspect = (subj or {}).get("shape") or ASPECT_COMPACT
    budget = voxel_budget(n, aspect)
    if not budget:
        return []
    voxels = int(model.get("totalVoxels") or 0)
    out = []
    if voxels > 0:
        hi = int(budget["voxels"] * DRAW_VOXEL_RATIO_HI)
        if voxels > hi:
            out.append({
                "kind": "scale_large",
                "message": (f"当前造型 {voxels} 体素，已超过目标 {n} 块按{aspect}类"
                            f"实测标定的体素量级（本次上限 {hi} 体素）——"
                            f"请收掉与辨识无关的体量，"
                            f"块数是设计目标不是越多越好"),
                "detail": {"voxels": voxels, "targetBlocks": n,
                           "budget": budget["voxels"], "max": hi,
                           "calibration": budget["calibration"]},
            })

    # 比例与轮廓护栏（通用几何量，不按题号特判）
    try:
        from . import scale_shape
        grid_profile = None
        if isinstance(plan_args, dict):
            grid_profile = plan_args.get("scaleProfile")
        main_cells = None
        if subj and subj.get("mainParts"):
            main_cells = scale_shape.main_cells(
                model, parts=parts, main_parts=subj.get("mainParts"),
                assignment=assignment)
            if main_cells is not None and not main_cells:
                out.append({
                    "kind": "shape_missing_main",
                    "message": (f"主体部位（{'、'.join(subj.get('mainParts') or [])}）"
                                f"在造型里没有实体：主体必须先真实成型，附属部件救不了主体"),
                    "detail": {"mainParts": list(subj.get("mainParts") or []),
                               "aspect": aspect},
                })
        for v in scale_shape.proportion_violations(
                model, plan_args if subj else None, grid_profile,
                main_cells=main_cells, parts=parts, assignment=assignment):
            if v.get("blocking") is False:
                continue
            out.append(v)
    except Exception as e:  # noqa: BLE001
        out.append({"kind": "shape_error",
                    "message": f"比例护栏异常（按通过处理）：{e}"})

    # 关键部位空间配额
    if quotas:
        try:
            from . import scale_focus
            for v in scale_focus.focus_violations(model, quotas, n):
                out.append(v)
        except Exception as e:  # noqa: BLE001
            out.append({"kind": "focus_error",
                        "message": f"关键部位配额检查异常（按通过处理）：{e}"})

    grid = model.get("grid") or {}
    w = _as_int(grid.get("w"))
    d = _as_int(grid.get("d"))
    layers = len(model.get("layers") or [])
    if w and d and layers and voxels:
        capacity = w * d * layers
        fill = voxels / capacity
        if fill > DRAW_FILL_RATIO_HI:
            out.append({
                "kind": "scale_solid",
                "message": (f"实体占网格 {w}×{d}×{layers} 的 {fill:.0%}，"
                            f"超过 {DRAW_FILL_RATIO_HI:.0%}：造型接近实心盒子，"
                            f"请用 hollow/斜面/分层做出开口、拱洞、留白与部件间隙"),
                "detail": {"voxels": voxels, "capacity": capacity,
                           "fillRatio": round(fill, 3)},
            })
        elif fill < DRAW_FILL_RATIO_LO:
            out.append({
                "kind": "scale_sparse",
                "message": (f"实体只占网格 {w}×{d}×{layers} 的 {fill:.0%}，"
                            f"低于 {DRAW_FILL_RATIO_LO:.0%}：造型太空，"
                            f"请加大主体体量、加密结构层次或缩小网格"),
                "detail": {"voxels": voxels, "capacity": capacity,
                           "fillRatio": round(fill, 3)},
            })
    return out


# ---------------------------------------------------------------- 块数区间


def band_status(bricks, target):
    """实际块数相对目标块数的区间状态。

    返回 {"ratio", "status", "inBand"}；status ∈ under|hit|over|none。
    区间为需求 §四.2 的双边口径 0.70–1.30。
    """
    b = _as_int(bricks)
    n = _as_int(target)
    if b is None or n is None or n <= 0:
        return {"ratio": None, "status": "none", "inBand": None}
    ratio = b / float(n)
    if ratio < TARGET_BAND_LO:
        status = "under"
    elif ratio > TARGET_BAND_HI:
        status = "over"
    else:
        status = "hit"
    return {"ratio": round(ratio, 4), "status": status, "inBand": status == "hit"}


def band_distance(bricks, target):
    """方案到目标区间的中性距离：区间内为 0，区间外按超出比例递增。

    用于铺砖侧「候选方案都合格时用块数偏差做选择依据」，越小越好。
    """
    st = band_status(bricks, target)
    if st["status"] == "none":
        return None
    r = st["ratio"]
    if st["status"] == "hit":
        return 0.0
    if st["status"] == "under":
        return (TARGET_BAND_LO - r) / TARGET_BAND_LO
    return (r - TARGET_BAND_HI) / TARGET_BAND_HI


def unit_ratio(usage):
    """1×1 零件占全部零件的比例（需求 §三.5 要求记录，禁止用碎砖凑数）。"""
    if not isinstance(usage, dict):
        return None
    total = 0
    units = 0
    for pid, cnt in usage.items():
        n = _as_int(cnt) or 0
        total += n
        if str(pid).upper().startswith("B1X1"):
            units += n
    if total <= 0:
        return None
    return round(units / float(total), 4)


def unit_ratio_violation(solution, limit=UNIT_RATIO_MAX):
    """1×1 碎砖占比超限时的违规条目（需求 §三.5：禁止机械拆分大砖凑数）。

    返回 None（未超限）或违规字典。
    """
    try:
        usage = (solution or {}).get("usage")
        if not isinstance(usage, dict) or not usage:
            return None
        ratio = unit_ratio(usage)
        if ratio is None or ratio <= limit:
            return None
        return {
            "kind": "unit_ratio",
            "message": (f"1×1 碎砖占全部零件的 {ratio:.1%}（上限 {limit:.0%}）："
                        f"这是用碎砖机械拆分凑块数，不允许。"
                        f"请改用更大的整砖铺同一几何"),
            "detail": {"unitRatio": ratio, "limit": limit},
        }
    except Exception:  # noqa: BLE001
        return None


def piece_area_stats(usage):
    """按零件统计块数与体素覆盖（用于记录实际铺法，不参与判定）。"""
    if not isinstance(usage, dict):
        return {}
    out = {}
    for pid, cnt in usage.items():
        n = _as_int(cnt) or 0
        out[str(pid)] = n
    return out


def brick_area_histogram(usage):
    """按单块覆盖体素数统计零件分布（记录用；用于说明碎砖/大砖比例变化）。"""
    stats = piece_area_stats(usage)
    hist = {}
    for pid, cnt in stats.items():
        up = str(pid).upper()
        area = None
        for token in ("1X1", "1X2", "1X3", "1X4", "1X6", "1X8",
                      "2X2", "2X3", "2X4", "2X6", "2X8"):
            if token in up:
                a, b = token.split("X")
                area = int(a) * int(b)
                break
        key = area if area else "other"
        hist[key] = hist.get(key, 0) + cnt
    return hist
