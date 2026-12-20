# ============================================================
# 通用几何度量与比例/轮廓护栏（纯计算层）
#
# 依据：2026-12-17 规模精细化需求 §三.2 / §三.3 / §三.4
#
# 本模块只做纯计算，不发起模型请求、不写文件、绝不抛异常（非法输入返回空/None）。
#
# 第四轮口径修正（2026-12-19）：
#   1. **主体与附属部件分开量**：比例、收尖、剪影镂空只测规划声明的
#      subject.mainParts（船身/机身/塔身/轮缘…）的体素；桅杆/帆/机翼/吊舱/
#      天线等附属部件不再撑大主体包围盒，也不参与主体比例判定。
#   2. **形态来自规划声明**（subject.shape），不再按需求原文关键词数量判定。
#   3. **空腔用剪影投影量**：原先把「每层水平切片的 2D 围合空格」当镂空，
#      竖直放置的摩天轮（轮面在 x-y 平面）在水平切片上没有围合→误判为实心盘。
#      现在对 x-y / x-z / y-z 三个投影面分别算 2D 剪影的空洞占比，取最大者；
#      另给出 3D 封闭空腔体素数（cavityCells）作为留白/空腔的可核验度量。
#   4. **收尖与比例拆开**：收尖只看两端截面相对最大截面的收缩（见
#      requirement_shape.taper_status）；长宽比由本模块按主体形态判定。
# ============================================================

from .scale_plan import (ASPECT_COMPACT, ASPECT_RADIAL, ASPECT_TALL,
                         ASPECT_WIDE, normalize_shape, subject_of)

# ---------------------------------------------------------------- 主体比例档

# elong：主体水平面内长边/短边的最小期望比（1.0 = 不作要求）。
#   宽展类主体取历史同类实测下限 1.60（中位约 2.6）。
#   subject.proportion 可在规划里显式声明更细长的比例（≥1.6）。
# vertical：0 = 不作硬性要求（受层数上限约束；2026-12-20 起默认 32，高耸主体由 tall 的层数规划表达）。
# fill：主体占自身包围盒体积的填充率上限（只作参考记录，不单独拦截）。
# holeMin：主体在最佳投影面上的剪影空洞占投影包围盒面积的最小比例。
PROFILES = {
    ASPECT_TALL: {"elong": 1.00, "vertical": 0.00, "fill": 0.85, "holeMin": 0.0},
    ASPECT_WIDE: {"elong": 1.60, "vertical": 0.00, "fill": 0.85, "holeMin": 0.0},
    ASPECT_RADIAL: {"elong": 1.00, "vertical": 0.00, "fill": 0.85, "holeMin": 0.05},
    ASPECT_COMPACT: {"elong": 1.00, "vertical": 0.00, "fill": 0.85, "holeMin": 0.0},
}

# 比例容差：实际低于期望的这个比例时才算退化。
ELONG_TOLERANCE = 0.85
VERTICAL_TOLERANCE = 0.72
FILL_TOLERANCE = 1.0

# 轮/环类主体的最小剪影镂空（最佳投影面的空洞 / 投影包围盒面积）。
RADIAL_HOLE_FLOOR = 0.05

_MAX_DECLARED_PROPORTION = 8.0


# ---------------------------------------------------------------- 工具函数


def _is_int(v):
    return isinstance(v, int) and not isinstance(v, bool)


def _clamp(v, lo, hi):
    return max(lo, min(hi, v))


def model_cells(model):
    """模型全部实体格 {(x, y, z)}；无法还原时返回空集合。"""
    out = set()
    if not isinstance(model, dict):
        return out
    for idx, layer in enumerate(model.get("layers") or []):
        if not isinstance(layer, dict):
            continue
        y = layer.get("y")
        if not _is_int(y):
            y = idx
        cells = layer.get("cells")
        if isinstance(cells, list) and cells:
            for pair in cells:
                try:
                    x, z = int(pair[0]), int(pair[1])
                except (TypeError, ValueError, IndexError):
                    continue
                out.add((x, int(y), z))
            continue
        rows = layer.get("rows") or []
        for zi, row in enumerate(rows):
            if not isinstance(row, str):
                continue
            for xi, ch in enumerate(row):
                if ch not in (" ", ".", "\u3000", "0"):
                    out.add((xi, int(y), zi))
    return out


def _part_cells(part, assignment=None):
    """把一个部位记录还原为三维体素集合（兼容 cells / boxes / assignment 三种来源）。"""
    out = set()
    raw = part.get("cells") if isinstance(part, dict) else None
    if raw:
        for c in raw:
            try:
                if len(c) >= 3:
                    out.add((int(c[0]), int(c[1]), int(c[2])))
            except (TypeError, ValueError, IndexError):
                continue
    if not out and isinstance(part, dict):
        for b in part.get("boxes") or []:
            try:
                x1, x2 = int(b.get("x1")), int(b.get("x2"))
                y1, y2 = int(b.get("y1")), int(b.get("y2"))
                z1, z2 = int(b.get("z1")), int(b.get("z2"))
            except (AttributeError, TypeError, ValueError):
                continue
            for x in range(min(x1, x2), max(x1, x2) + 1):
                for y in range(min(y1, y2), max(y1, y2) + 1):
                    for z in range(min(z1, z2), max(z1, z2) + 1):
                        out.add((x, y, z))
    if not out and assignment and isinstance(part, dict):
        pid = str(part.get("id") or "")
        if pid:
            for cell, owner in assignment.items():
                if str(owner) == pid:
                    try:
                        out.add((int(cell[0]), int(cell[1]), int(cell[2])))
                    except (TypeError, ValueError, IndexError):
                        continue
    return out


def main_cells(model, parts=None, main_parts=None, assignment=None):
    """主体部位的实体格集合。

    返回：
      * set：主体部位（或推断的最大主体部位）的体素；
      * None：调用方给了 main_parts，但模型/部位信息不足以按部位定位（走整模兜底）；
      * 空集：明确声明了 main_parts，但模型里没有任何主体部位实体（应判缺失）。
    """
    try:
        solid = model_cells(model)
        plist = parts if isinstance(parts, list) else None
        if plist is None and isinstance(model, dict) and isinstance(model.get("parts"), list):
            plist = model["parts"]
        parsed = []
        if plist:
            for p in plist:
                if not isinstance(p, dict):
                    continue
                pid = str(p.get("id") or p.get("name") or "").strip()
                cells = _part_cells(p, assignment)
                if solid:
                    cells &= solid
                parsed.append((pid, cells, str(p.get("role") or "solid").strip().lower()))
        if main_parts:
            wanted = {str(m).strip() for m in main_parts if str(m).strip()}
            if parsed:
                sel = set()
                for pid, cells, _role in parsed:
                    if pid in wanted:
                        sel |= cells
                return sel
            if assignment:
                return {tuple(int(v) for v in c) for c, owner in assignment.items()
                        if str(owner) in wanted}
            return None
        # 未声明 mainParts：按结构推断最大主体部位（不是关键词，也不看题号）
        cands = [x for x in parsed if x[1] and x[2] != "surface"]
        if cands:
            return max(cands, key=lambda x: len(x[1]))[1]
        if solid:
            return set(solid)
        return set()
    except Exception:  # noqa: BLE001 - 契约要求绝不抛异常
        return None


def _bbox(cells):
    if not cells:
        return None
    xs = [c[0] for c in cells]
    ys = [c[1] for c in cells]
    zs = [c[2] for c in cells]
    return {
        "x": (min(xs), max(xs)), "y": (min(ys), max(ys)), "z": (min(zs), max(zs)),
        "w": max(xs) - min(xs) + 1, "d": max(zs) - min(zs) + 1, "h": max(ys) - min(ys) + 1,
    }


def _layer_slices(cells):
    """按 y 分层，返回 {y: {(x, z)}}。"""
    out = {}
    for (x, y, z) in cells:
        out.setdefault(y, set()).add((x, z))
    return out


def _enclosed_2d(occupied):
    """某二维占据图里被实体围住（不与图形外连通）的空格数。

    第四轮修正：旧实现只把包围盒内的空格取补集， Flood fill 的起点写在包围盒
    外（永远不在 free 集合里），于是所有非实体空格——包括角和开放缺口——都被
    当成「围合空腔」。现在在包围盒外扩一圈的画布上从外圈真正 flood fill，
    只有不与外部连通的空格才计入围合空洞。
    """
    if not occupied:
        return 0
    minx = min(p[0] for p in occupied)
    maxx = max(p[0] for p in occupied)
    minz = min(p[1] for p in occupied)
    maxz = max(p[1] for p in occupied)
    x0, x1, z0, z1 = minx - 1, maxx + 1, minz - 1, maxz + 1
    start = (x0, z0)
    seen = {start}
    stack = [start]
    while stack:
        x, z = stack.pop()
        for nx, nz in ((x + 1, z), (x - 1, z), (x, z + 1), (x, z - 1)):
            if (nx < x0 or nx > x1 or nz < z0 or nz > z1):
                continue
            if (nx, nz) in occupied or (nx, nz) in seen:
                continue
            seen.add((nx, nz))
            stack.append((nx, nz))
    return sum(1 for x in range(minx, maxx + 1) for z in range(minz, maxz + 1)
               if (x, z) not in occupied and (x, z) not in seen)


def _project(cells, plane):
    """把三维体素投影到二维平面：xy（正视，沿 z 看）、xz（俯视，沿 y 看）、yz（侧视）。"""
    if plane == "xy":
        return {(c[0], c[1]) for c in cells}
    if plane == "xz":
        return {(c[0], c[2]) for c in cells}
    return {(c[1], c[2]) for c in cells}


def _plane_metrics(occ):
    """单个投影面的剪影指标：占投影包围盒的面积比、围合空洞数、空洞占比。"""
    if not occ:
        return {"area": 0, "occupied": 0, "holes": 0, "holeRatio": 0.0, "fillRatio": 0.0}
    xs = [p[0] for p in occ]
    ys = [p[1] for p in occ]
    area = (max(xs) - min(xs) + 1) * (max(ys) - min(ys) + 1)
    holes = _enclosed_2d(occ)
    return {
        "area": area,
        "occupied": len(occ),
        "holes": holes,
        "holeRatio": round(holes / float(max(1, area)), 4),
        "fillRatio": round(len(occ) / float(max(1, area)), 4),
    }


def _cavity_cells(cells, box):
    """三维封闭空腔体素数（与模型外部不连通的空格）；用于留白/中空的度量佐证。"""
    if not cells or not box:
        return 0
    x0, x1 = box["x"]
    y0, y1 = box["y"]
    z0, z1 = box["z"]
    # 四周各扩一格作为外部空气，从边界 flood fill
    seen, stack = set(), []
    for x in range(x0 - 1, x1 + 2):
        for y in range(y0 - 1, y1 + 2):
            for z in (z0 - 1, z1 + 1):
                stack.append((x, y, z))
    for x in range(x0 - 1, x1 + 2):
        for z in range(z0 - 1, z1 + 2):
            for y in (y0 - 1, y1 + 1):
                stack.append((x, y, z))
    for y in range(y0 - 1, y1 + 2):
        for z in range(z0 - 1, z1 + 2):
            for x in (x0 - 1, x1 + 1):
                stack.append((x, y, z))
    while stack:
        cur = stack.pop()
        if cur in seen or cur in cells:
            continue
        seen.add(cur)
        x, y, z = cur
        if not (x0 - 1 <= x <= x1 + 1 and y0 - 1 <= y <= y1 + 1 and z0 - 1 <= z <= z1 + 1):
            continue
        stack.extend(((x + 1, y, z), (x - 1, y, z), (x, y + 1, z),
                      (x, y - 1, z), (x, y, z + 1), (x, y, z - 1)))
    enclosed = 0
    for x in range(x0, x1 + 1):
        for y in range(y0, y1 + 1):
            for z in range(z0, z1 + 1):
                if (x, y, z) not in cells and (x, y, z) not in seen:
                    enclosed += 1
    return enclosed


def metrics(model, cells=None):
    """模型（或指定主体体素集合）的通用几何度量（空模型返回 None）。

    除长宽比/高宽比/填充率外，给出三投影面剪影指标 silhouette、最佳剪影
    空洞占比 bestHoleRatio、3D 封闭空腔 cavityCells。
    """
    try:
        if cells is None:
            cells = model_cells(model)
        else:
            cells = {tuple(int(v) for v in c) for c in cells} if cells else set()
        if not cells:
            return None
        box = _bbox(cells)
        v = len(cells)
        slices = _layer_slices(cells)
        layer_areas = {y: len(s) for y, s in slices.items()}
        areas = sorted(layer_areas.values())
        horiz = max(box["w"], box["d"])
        elong = horiz / float(max(1, min(box["w"], box["d"])))
        vertical = box["h"] / float(max(1, horiz))
        bbox_vol = max(1, box["w"] * box["d"] * box["h"])
        enclosed = sum(_enclosed_2d(s) for s in slices.values())
        silhouette = {plane: _plane_metrics(_project(cells, plane))
                      for plane in ("xy", "xz", "yz")}
        # 主投影面 = 投影实体最多（轮廓面积最大）的那一面，而不是「空洞占比最大」的面：
        # 后者会挑到俯视 xz 的底座缝隙，把竖直轮面（x-y）的实心/低镂空掩盖掉。
        best_plane = max(silhouette, key=lambda k: (
            silhouette[k]["occupied"], silhouette[k]["area"]))
        cavity = _cavity_cells(cells, box)
        base = areas[0] if areas else 0
        top = areas[-1] if areas else 0
        taper = (top / float(base)) if base else None
        return {
            "voxels": v,
            "layers": len(slices),
            "bbox": box,
            "elongation": round(elong, 3),
            "vertical": round(vertical, 3),
            "fill": round(v / float(bbox_vol), 4),
            "enclosedCells": enclosed,
            "silhouette": silhouette,
            "bestHolePlane": best_plane,
            "bestHoleRatio": silhouette[best_plane]["holeRatio"],
            "cavityCells": cavity,
            "cavityRatio": round(cavity / float(max(1, bbox_vol - v)), 4),
            "layerAreas": layer_areas,
            "taper": round(taper, 3) if taper is not None else None,
            "maxLayerArea": base,
            "minLayerArea": top,
        }
    except Exception:  # noqa: BLE001 - 契约要求绝不抛异常
        return None


def profile_of(plan_or_subject):
    """规划声明的主体形态档（含 subject.proportion 的宽展比例）。

    入参是 plan 字典（含 subject）或 subject 字典；传需求原文（str）已不再
    做关键词判定，返回中性 compact 档（长宽比不作要求）。
    """
    try:
        subj = None
        if isinstance(plan_or_subject, dict):
            if "subject" in plan_or_subject or "spacePlan" in plan_or_subject:
                subj = subject_of(plan_or_subject)
            else:
                subj = plan_or_subject
        shape = normalize_shape((subj or {}).get("shape")) or ASPECT_COMPACT
        prof = dict(PROFILES.get(shape, PROFILES[ASPECT_COMPACT]))
        prof["aspect"] = shape
        prop = (subj or {}).get("proportion")
        try:
            prop = float(prop) if prop is not None else None
        except (TypeError, ValueError):
            prop = None
        if prop and prop > 0:
            prof["declaredProportion"] = round(min(prop, _MAX_DECLARED_PROPORTION), 3)
            if shape in (ASPECT_WIDE,):
                prof["elong"] = max(prof["elong"], prof["declaredProportion"])
            elif shape == ASPECT_TALL and prop > 0:
                # 高耸主体允许声明竖向比例供规划参考；暂不作为几何硬门槛
                prof["vertical"] = max(prof["vertical"], 0.0)
        return prof
    except Exception:  # noqa: BLE001
        return dict(PROFILES[ASPECT_COMPACT], aspect=ASPECT_COMPACT)


def proportion_violations(model, plan_or_subject=None, target=None, main_cells=None,
                          parts=None, assignment=None):
    """比例与轮廓护栏：返回违规列表（空列表 = 健康；绝不抛异常）。

    只测主体部位体素（main_cells；缺省时由 plan.subject.mainParts 从 parts 还原，
    再缺省为整模）。检查项：
      1) 主体水平长宽比：低于声明形态期望（wide 的 elong×容差）→ 撑方；
      2) 高宽比：仅在 profile 显式要求时检查（当前默认不设硬门槛）；
      3) 主体填充率：超过参考值只记 advisory，不拦截；
      4) 竖向层数：与规划 minLayers 比较；
      5) 轮/环类主体：最佳投影面的剪影镂空占比必须 ≥ 下限（防实心盘）。
    """
    try:
        return _proportion_violations(model, plan_or_subject, target, main_cells,
                                      parts, assignment)
    except Exception as e:  # noqa: BLE001
        return [{"kind": "shape_error", "message": f"比例检查异常（按通过处理）：{e}"}]


def _proportion_violations(model, plan_or_subject, target, main_cells,
                           parts, assignment):
    prof = profile_of(plan_or_subject)
    subj = subject_of(plan_or_subject) if isinstance(plan_or_subject, dict) else None
    cells = main_cells
    if cells is None:
        cells = main_cells_of_plan(model, subj, parts=parts, assignment=assignment)
        if cells is None and subj and subj.get("mainParts"):
            # 声明了主体部位，但当前候选没有可按部位定位的信息（如尚未绑定的二维轨迹）：
            # 不能退化成整模包围盒测量（那正是旧口径误伤翼展/桅杆的根因），跳过比例判定。
            return []
    m = metrics(model, cells)
    if not m:
        return []
    out = []
    subject_scope = "主体" if cells is not None else "造型"

    elong_min = prof["elong"]
    if elong_min > 1.0 and m["elongation"] < elong_min * ELONG_TOLERANCE:
        out.append({
            "kind": "shape_square",
            "message": (f"{subject_scope}水平长宽比只有 {m['elongation']:.2f}"
                        f"（期望 ≥{elong_min:.2f}）：主体被撑成了接近正方的块堆，"
                        f"失去原有比例。请把**主体**体量沿长轴铺开（附属部件不计入），"
                        f"不要靠加厚墙体、扩大底座来接近块数"),
            "detail": {"elongation": m["elongation"], "expected": elong_min,
                       "bbox": m["bbox"], "voxels": m["voxels"],
                       "scope": "main" if cells is not None else "model"},
        })

    vert_min = prof["vertical"]
    if vert_min > 0 and m["vertical"] < vert_min * VERTICAL_TOLERANCE:
        out.append({
            "kind": "shape_squat",
            "message": (f"{subject_scope}高宽比只有 {m['vertical']:.2f}"
                        f"（期望 ≥{vert_min:.1f}）：高耸主体变矮胖了。请增加纵向层数、"
                        f"把体量往上收，而不是把底座和腰部加厚"),
            "detail": {"vertical": m["vertical"], "expected": vert_min,
                       "layers": m["layers"], "bbox": m["bbox"],
                       "scope": "main" if cells is not None else "model"},
        })

    fill_limit = prof["fill"] * FILL_TOLERANCE
    if m["fill"] > fill_limit:
        out.append({
            "kind": "shape_solid",
            "message": (f"{subject_scope}实体占自身包围盒的 {m['fill']:.0%}"
                        f"（参考上限 {fill_limit:.0%}）：造型接近实心盒子，"
                        f"没有开口、层次与部件间隙。请用 hollow/斜面/分层做出开口、"
                        f"拱洞、留白与部件间隙"),
            "detail": {"fill": m["fill"], "limit": round(fill_limit, 3),
                       "voxels": m["voxels"], "bbox": m["bbox"],
                       "advisory": True},
            "blocking": False,
        })

    if prof["aspect"] == ASPECT_RADIAL:
        hole_min = max(float(prof.get("holeMin") or 0.0), RADIAL_HOLE_FLOOR)
        hole_ratio = m["bestHoleRatio"]
        if hole_ratio < hole_min:
            plane = m.get("bestHolePlane")
            out.append({
                "kind": "shape_no_hole",
                "message": (f"轮/环类主体在最佳投影面（{plane}）的剪影镂空只占 "
                            f"{hole_ratio:.1%}（下限 {hole_min:.0%}）：轮面被填成了实心盘。"
                            f"请把轮心、辐条之间与吊舱之间的空间留出来"),
                "detail": {"holeRatio": hole_ratio, "bestPlane": plane,
                           "holes": (m.get("silhouette") or {}).get(plane, {}).get("holes"),
                           "holeMin": round(hole_min, 4),
                           "silhouette": m.get("silhouette")},
            })

    if target:
        try:
            min_layers = int(target.get("minLayers") or 0)
        except (TypeError, ValueError):
            min_layers = 0
        if min_layers and m["layers"] < min_layers:
            out.append({
                "kind": "shape_flat",
                "message": (f"{subject_scope}只有 {m['layers']} 层（期望 ≥{min_layers} 层）："
                            f"竖向层次退化。请增加结构层数（平台/分段/收分），"
                            f"不要把层次摊平成一块"),
                "detail": {"layers": m["layers"], "minLayers": min_layers},
            })
    return out


def main_cells_of_plan(model, subject, parts=None, assignment=None):
    """按规划 subject 定位主体体素；无 subject 时返回 None（调用方走整模/推断）。"""
    if not isinstance(subject, dict):
        return None
    mains = subject.get("mainParts") or []
    if not mains:
        return None
    return main_cells(model, parts=parts, main_parts=mains, assignment=assignment)
