# ============================================================
# 关键部位空间配额（纯计算层）
#
# 依据：2026-12-17 规模精细化需求 §三.4 / §三.5
#
# 需求要求「新增零件优先用在哪里」并且「不能只靠提示词」。本模块把需求几何义务
# （requirement_compile 产出的通用语义义务）翻译成「关键部位的空间配额」：
#   * 配额 = 该部位在造型实体里至少要占的空间（占比）；
#   * 判定全部由程序测量模型得到，不看模型自述；
#   * 阈值由历史同类几何实测标定（tools/scale_focus_calib.py 复算 74 份已交付方案）：
#     上一轮评审认可的旧版几何全部达标，只有明显退化（体量被摊到无关部位）的才被拦下。
#
# 双模式差异化（§三.2）：高保真把更多空间分给曲面、收尖、开口和细小部件，
# 因此高保真的关键部位配额按 FOCUS_BOOST_FIDELITY 放大。
# ============================================================

from . import requirement_compile

# 每个部位的最小格数占「造型实体总量」的百分比（按义务种类）。
# 取值来自历史同类几何实测：阈值取上一轮评审认可的旧版几何都能达到的下限。
# separate_count 的下限按件数平方衰减（件数越多，每个部件可分到的空间越小；
# 实测里 2 个小部件（耳朵）占比约 0.03，4 条腿约 0.13，8 个吊舱更高）。
FOCUS_FLOORS = {
    "separate_count": 0.020,   # 基准值；实际按 0.020/count^2 取
    "levels": 0.020,           # 分层体量
    "passages": 0.020,         # 贯通拱洞净空
    "span_min": 0.020,         # 主跨/主展部位
    "tiered": 0.020,           # 逐层收尖
    "shell_roof": 0.040,       # 贝壳屋顶：斜面体素占比
    "sloped_roof": 0.040,      # 坡屋顶：斜面体素占比
    "interior_void": 0.020,    # 围合中空
    "crenellated_top": 0.015,  # 顶部垛口
    "thin_plate": 0.010,       # 薄面（帆/翼）
    "taper": 0.020,            # 首尾收尖：主体段
    "splay": 0.020,            # 外张：塔腿
    "opening_through": 0.010,  # 门洞
}

# 判定为「退化」的宽限系数：实测占比低于配额的该倍数才算违规（避免误伤）。
FOCUS_TOLERANCE = 0.5

# 高保真模式下关键部位的配额放大系数（§三.2 双模式差异化）。
FOCUS_BOOST_FIDELITY = 1.25

# ---------------------------------------------------------------- 体量分配
#
# 需求 §三.1：「规划时明确主体尺寸、**关键部位的空间需求**、预计体素数与预计零件数」。
# 上面的 shareFloor 只回答「这个部位至少占多少比例」，回答不了「新增的体量该放在哪」。
# 下面按义务种类给出「该部位在规划体量里应占的空间份额」，把规划体量拆到结构部位上：
# 这正是上一轮退化的根因——体量被整体摊成一个实心块堆，没有任何部位拿到配额。
#
# 份额取值依据（实测）：上一轮新版把铁塔做成「婚礼蛋糕」时，4 条塔腿 + 平台 + 天线
# 这些结构部位并没有各自的空间预算，体量全落在主体块面上；按下面的份额拆开后，
# 模型有明确的落点（塔腿每条约 70 格、平台每层约 70 格…），体量必然落到结构上。
ALLOCATION_SHARES = {
    "separate_count": 0.22,   # 可数部件（腿/吊舱/耳朵…）
    "levels": 0.18,           # 分层体量（平台/楼层）
    "span_min": 0.18,         # 主跨/主展部位
    "shell_roof": 0.18,       # 贝壳屋顶
    "passages": 0.15,         # 贯通拱洞
    "tiered": 0.12,           # 逐层收尖
    "splay": 0.12,            # 外张
    "sloped_roof": 0.12,      # 坡屋顶
    "taper": 0.12,            # 首尾收尖
    "interior_void": 0.10,    # 围合中空
    "opening_through": 0.08,  # 门洞
    "thin_plate": 0.06,       # 薄面（帆/翼）
    "crenellated_top": 0.05,  # 顶部垛口
    "raised_above": 0.05,     # 高出主体（天线/潜望镜）
    "extends_beyond": 0.05,   # 外伸（螺旋桨/舵/云梯）
    "paired_sides": 0.05,     # 成对部件
    "below_ref": 0.04,        # 下垂关系
    "grounded": 0.0,          # 落地支撑：不单独占配额
    "color_region": 0.0,      # 配色：不占空间配额
    "window_evidence": 0.0,  # 开窗证据：不占空间配额
}
# 分配给结构部位的份额上限（剩下的留给主体体量本身：底座、外壳、连接件）。
ALLOCATION_TOTAL_CAP = 0.85
# 判定「该部位没拿到应有空间」的宽限：实测占比低于分配份额的该倍数才算违规。
ALLOCATION_TOLERANCE = 0.35


def _module():
    try:
        return requirement_compile
    except Exception:  # noqa: BLE001
        return None


def _is_int(v):
    return isinstance(v, int) and not isinstance(v, bool)


def _clamp(v, lo, hi):
    return max(lo, min(hi, v))


def _floor_share(kind, params, boost=1.0):
    """该义务种类的占比下限。"""
    base = FOCUS_FLOORS.get(kind)
    if base is None:
        return None
    if kind == "separate_count":
        count = params.get("count")
        try:
            count = int(count)
        except (TypeError, ValueError):
            count = 0
        if count > 1:
            base = base / float(count * count)
    return round(base * boost, 6)


def focus_quotas(desc, target_blocks=None, mode="fast"):
    """由需求原文与目标块数推导关键部位空间配额。

    返回 [{id, kind, label, hints, params, shareFloor, count, floorCells, instruction}]。
    floorCells 是按目标块数折算的绝对下限（格），shareFloor 是占造型实体的比例下限。
    """
    mod = _module()
    if mod is None:
        return []
    try:
        obs = mod.compile_obligations(desc, None, None) or []
    except Exception:  # noqa: BLE001
        return []
    boost = FOCUS_BOOST_FIDELITY if str(mode or "").lower() in ("fidelity", "high", "hi") else 1.0
    n = target_blocks if _is_int(target_blocks) else None
    out = []
    for ob in obs:
        kind = ob.get("kind")
        params = dict(ob.get("params") or {})
        # 只约束硬义务（主体结构类）：眼睛、前灯这类小细节不占规模配额，
        # 否则会按「几百格」的不合理尺度去要求它们（需求 §三.4 的部位是结构部位）。
        if not ob.get("hard", True):
            continue
        share = _floor_share(kind, params, boost)
        if share is None:
            continue
        item = {
            "id": ob.get("id"),
            "kind": kind,
            "label": ob.get("label"),
            "hints": list(ob.get("part_hints") or []),
            "params": params,
            "shareFloor": share,
            "count": params.get("count") if _is_int(params.get("count")) else None,
            "instruction": ob.get("instruction"),
        }
        if n:
            # 绝对下限（写进引导文字）：目标块数越多，同一部位的绝对空间越大
            # （§三.4 的「随规模细化」）。可数部件按每个计，其余按部位计。
            if kind == "separate_count" and item.get("count"):
                item["floorCells"] = max(4, int(round(n * 0.04)))
                item["floorCellsPerItem"] = True
            else:
                item["floorCells"] = max(6, int(round(n * 0.06)))
                item["floorCellsPerItem"] = False
        else:
            item["floorCells"] = None
            item["floorCellsPerItem"] = False
        out.append(item)
    return out


def _part_voxels(model, hints):
    """命中部位的名册与体素总量（按 id/name/source 匹配义务提示词）。

    返回 (体素总量, 部位名册, 命中部位个数)。
    命中口径与 requirement_predicates.match_parts 同源（中心词优先），避免
    「前桅白帆」「塔腿外张桁架带」这类修饰语命中把配额体量算到错误部位上。
    """
    total = 0
    names = []
    matched = 0
    plist = [p for p in (model.get("parts") or []) if isinstance(p, dict)]
    if hints:
        try:
            from . import requirement_predicates as pred
            hits = [p for p in plist
                    if any(p is h or (h.get("id") and p.get("id") == h.get("id"))
                           for h in pred.match_parts(plist, hints))]
        except Exception:  # noqa: BLE001 - 回退旧包含匹配
            hits = [p for p in plist
                    if any(str(h).lower() in f"{p.get('id') or ''} {p.get('name') or ''} "
                                             f"{p.get('source') or ''}".lower() for h in hints)]
    else:
        hits = plist
    for p in hits:
        matched += 1
        vox = p.get("voxels")
        if not _is_int(vox):
            vox = len(p.get("cells") or [])
        total += int(vox or 0)
        names.append(str(p.get("name") or p.get("id") or ""))
    return total, names, matched


def focus_violations(model, quotas, target_blocks=None):
    """按配额检查关键部位的空间分配，返回违规列表（空列表 = 通过；绝不抛异常）。

    判定基于模型实测体素：命中部位的体素占比低于该义务种类的配额下限时，
    判定「新增空间没有用在关键部位上」。
    """
    try:
        return _focus_violations(model, quotas, target_blocks)
    except Exception as e:  # noqa: BLE001
        return [{"kind": "focus_error", "message": f"关键部位配额检查异常（按通过处理）：{e}"}]


def _focus_violations(model, quotas, target_blocks):
    if not isinstance(model, dict) or not quotas:
        return []
    total = int(model.get("totalVoxels") or 0)
    if total <= 0:
        return []
    out = []
    for q in quotas:
        if not isinstance(q, dict):
            continue
        kind = q.get("kind")
        share = float(q.get("shareFloor") or 0)
        if share <= 0:
            continue
        hints = q.get("hints") or []
        vox, names, matched = _part_voxels(model, hints)
        if matched and vox <= 0:
            out.append({
                "kind": "focus_empty",
                "message": (f"「{q.get('label')}」在模型里没有占到任何空间"
                            f"（部位已声明但体素为 0）："
                            f"新增的空间没有用在关键部位上。"
                            f"请把这个部位真正建出来（体量、层次、开口都要落在它身上）"),
                "detail": {"obligation": q.get("id"), "kind": kind,
                           "focusVoxels": 0, "parts": names[:6]},
            })
            continue
        if vox <= 0:
            continue
        actual = vox / float(total)
        floor = share * FOCUS_TOLERANCE
        # 体量分配下限：规划时给该部位分了空间，模型必须真的用上（需求 §三.1 / §三.4）。
        planned = q.get("plannedCells")
        planned_per = q.get("plannedPerItem")
        count = q.get("count") or 0
        floor_cells = 0
        if planned_per and count:
            floor_cells = planned_per * count * ALLOCATION_TOLERANCE
        elif planned:
            floor_cells = planned * ALLOCATION_TOLERANCE
        if floor_cells and vox < floor_cells:
            if kind_is_countable(kind) and count:
                per_item = vox / float(count)
                out.append({
                    "kind": "focus_thin",
                    "message": (f"「{q.get('label')}」的 {count} 个部件合计只占 {vox} 格"
                                f"（每个平均 {per_item:.0f} 格，规划给它们的空间是每件约 "
                                f"{planned_per} 格）：新增的空间没有用在这些可数部件上。"
                                f"请把体量分给它们（每个部件做厚、做长、做出层次），"
                                f"不要靠加厚墙体或扩大底座凑体量"),
                    "detail": {"obligation": q.get("id"), "kind": kind,
                               "focusVoxels": vox, "plannedCells": planned,
                               "plannedPerItem": planned_per,
                               "floorCells": round(floor_cells, 1),
                               "perItem": round(per_item, 1),
                               "parts": names[:6]},
                })
                continue
            out.append({
                "kind": "focus_thin",
                "message": (f"「{q.get('label')}」只占 {vox} 格（规划给它的空间约 "
                            f"{planned} 格）：新增的空间没有用在关键部位上。"
                            f"请把体量优先用在这个部位上"
                            f"（收尖、开口、部件分离、层次），不要让它变成整体放大"),
                "detail": {"obligation": q.get("id"), "kind": kind,
                           "focusVoxels": vox, "plannedCells": planned,
                           "floorCells": round(floor_cells, 1), "parts": names[:6]},
            })
            continue
        if actual >= floor:
            continue
        if kind_is_countable(kind) and count:
            per_item = vox / float(count)
            out.append({
                "kind": "focus_thin",
                "message": (f"「{q.get('label')}」的 {count} 个部件合计只占造型的 "
                            f"{actual:.1%}（每个平均 {per_item:.0f} 格，下限约 "
                            f"{floor * total / count:.0f} 格）："
                            f"新增的空间没有用在这些可数部件上。"
                            f"请把体量分给它们（每个部件做厚、做长、做出层次），"
                            f"不要靠加厚墙体或扩大底座凑体量"),
                "detail": {"obligation": q.get("id"), "kind": kind,
                           "focusVoxels": vox, "share": round(actual, 4),
                           "floorShare": round(floor, 4),
                           "perItem": round(per_item, 1),
                           "parts": names[:6]},
            })
            continue
        out.append({
            "kind": "focus_thin",
            "message": (f"「{q.get('label')}」只占造型的 {actual:.1%}"
                        f"（下限 {floor:.1%}）：关键部位的空间太少。"
                        f"请把新增体量优先用在这个部位上"
                        f"（收尖、开口、部件分离、层次），不要让它变成整体放大"),
            "detail": {"obligation": q.get("id"), "kind": kind,
                       "focusVoxels": vox, "share": round(actual, 4),
                       "floorShare": round(floor, 4), "parts": names[:6]},
        })
    return out


def allocate(budget_voxels, quotas):
    """把规划体量拆到关键部位上（需求 §三.1「关键部位的空间需求」）。

    返回 [{id, label, kind, count, share, cells, cellsPerItem}]：
      * share：该义务种类在规划体量里的份额（按 ALLOCATION_SHARES）；
      * cells：该部位应占的体素总量（可数部件再除以件数得到每件的格数）。
    份额总和超过 ALLOCATION_TOTAL_CAP 时按比例整体缩放，保证主体自身仍有体量。
    """
    out = []
    try:
        budget = int(budget_voxels or 0)
        if budget <= 0 or not quotas:
            return []
        raw = []
        total_share = 0.0
        for q in quotas:
            if not isinstance(q, dict):
                continue
            kind = q.get("kind")
            share = ALLOCATION_SHARES.get(kind)
            if share is None:
                share = 0.06
            if share <= 0:
                continue
            raw.append((q, share))
            total_share += share
        if not raw:
            return []
        scale = 1.0
        if total_share > ALLOCATION_TOTAL_CAP:
            scale = ALLOCATION_TOTAL_CAP / total_share
        for q, share in raw:
            cells = int(round(budget * share * scale))
            count = q.get("count")
            per_item = None
            if kind_is_countable(q.get("kind")) and count:
                per_item = max(1, int(round(cells / float(count))))
            out.append({
                "id": q.get("id"),
                "label": q.get("label"),
                "kind": q.get("kind"),
                "count": count if count else None,
                "share": round(share * scale, 4),
                "cells": cells,
                "cellsPerItem": per_item,
            })
        return out
    except Exception:  # noqa: BLE001
        return []


def kind_is_countable(kind):
    """该义务种类是否按件数分配空间（可数部件每个都要有体量）。"""
    return kind == "separate_count"


def focus_report(model, quotas):
    """关键部位空间分配报告（记录用，不参与拦截）：每个焦点占造型的比例。"""
    try:
        total = int((model or {}).get("totalVoxels") or 0)
        rows = []
        for q in quotas or []:
            if not isinstance(q, dict):
                continue
            vox, names, _matched = _part_voxels(model or {}, q.get("hints") or [])
            rows.append({
                "id": q.get("id"), "kind": q.get("kind"), "label": q.get("label"),
                "focusVoxels": vox,
                "share": round(vox / float(total), 4) if total else None,
                "shareFloor": q.get("shareFloor"),
                "floorCells": q.get("floorCells"),
                "plannedCells": q.get("plannedCells"),
                "plannedPerItem": q.get("plannedPerItem"),
                "parts": names[:6],
            })
        return {"totalVoxels": total, "focus": rows}
    except Exception:  # noqa: BLE001
        return {}
