# ============================================================
# 需求几何义务的通用几何谓词（生产侧，供 requirement_shape 调用）
#
# 只做纯几何/颜色计算，不依赖 tools/ 断言模块、不调用模型、不改主链状态。
# 输入模型沿用生产 model 结构：layers[{y, rows, colorRows?}] + grid +
# parts[{id,name,role,cells?/boxes?}]；cells 为 {(x,y,z)} 或 boxes 展开集合。
# ============================================================
import math

from .parts_library import COLOR_CHARS

SLOPE_CHARS = set("\\/^vbdpq")


def _num(value, default=0):
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def model_solid(model):
    """模型全部实体格 {(x,y,z)}（rows 非 '.' 即实体）。"""
    out = set()
    for layer in (model or {}).get("layers") or []:
        y = _num(layer.get("y"))
        for z, row in enumerate(layer.get("rows") or []):
            for x, ch in enumerate(row):
                if ch != ".":
                    out.add((x, y, z))
    return out


def model_colors(model):
    """逐体素颜色字符 {(x,y,z): 'R'}：优先 colorRows，缺省按层 color 兜底。"""
    out = {}
    for layer in (model or {}).get("layers") or []:
        y = _num(layer.get("y"))
        rows = layer.get("rows") or []
        crows = layer.get("colorRows")
        fallback = COLOR_CHARS.get(layer.get("color"))
        for z, row in enumerate(rows):
            for x, ch in enumerate(row):
                if ch == ".":
                    continue
                color = None
                if isinstance(crows, list) and z < len(crows) and x < len(crows[z]):
                    cand = crows[z][x]
                    if cand and cand != ".":
                        color = cand
                if not color:
                    color = fallback
                if color:
                    out[(x, y, z)] = color
    return out


def part_cells(part):
    """部位占用格：优先精确 cells，其次 boxes 展开（离线/公开模型只有 boxes）。"""
    raw = part.get("cells")
    if raw:
        out = set()
        for c in raw:
            try:
                out.add((int(c[0]), int(c[1]), int(c[2])))
            except (TypeError, ValueError, IndexError):
                continue
        if out:
            return out
    out = set()
    for b in part.get("boxes") or []:
        try:
            x1, x2 = int(b.get("x1")), int(b.get("x2"))
            y1, y2 = int(b.get("y1")), int(b.get("y2"))
            z1, z2 = int(b.get("z1")), int(b.get("z2"))
        except (TypeError, ValueError):
            continue
        for x in range(min(x1, x2), max(x1, x2) + 1):
            for y in range(min(y1, y2), max(y1, y2) + 1):
                for z in range(min(z1, z2), max(z1, z2) + 1):
                    out.add((x, y, z))
    return out


def _part_match_strength(part, key):
    """单个关键词与部位的匹配强度（3=名称以它结尾/完全相等；2=id 命中；1=名称中修饰出现）。

    中文部位名通常是「修饰语 + 中心词」（如「前桅白帆」中心词是帆、「塔腿外张桁架带」
    中心词是桁架带）。直接子串匹配会把它们误算成桅杆/塔腿，把独立可数件合并成 1 个
    （M12「3个独立桅杆=1」、M16「4个独立塔腿=3」均为度量误报）。以中心词为准：
    名称以关键词结尾（或完全相等）才算强命中；名称中仅作为修饰语出现只在没有
    任何强命中部位时兜底。
    """
    k = str(key or "").strip().lower()
    if not k:
        return 0
    pid = str(part.get("id") or "").strip().lower()
    name = str(part.get("name") or "").strip().lower()
    if name == k or name.endswith(k):
        return 3
    if k.isascii():
        # ascii token 在 id 中按词边界出现（fore_mast / mast_1 / mast）才算，避免 sail 命中 detail
        tokens = [t for t in pid.replace("-", "_").split("_") if t]
        if k == pid or k in tokens or any(t.startswith(k) or t.endswith(k) for t in tokens):
            return 2
    if k in name:
        return 1
    return 0


def match_parts(parts, hints):
    """按 id/名称命中部位；hints 为空/None 时返回空列表。

    中心词优先（见 _part_match_strength）：有强命中（名称以关键词结尾 / id 词元命中）
    时只返回强命中部位，避免「前桅白帆」「塔腿外张桁架带」这类修饰语命中把主体
    可数件合并；无强命中时回退到名称子串包含，保证召回。
    """
    keys = [str(h).strip().lower() for h in (hints or []) if str(h).strip()]
    if not keys:
        return []
    plist = [p for p in (parts or []) if isinstance(p, dict)]
    scored = []
    for part in plist:
        score = max((_part_match_strength(part, k) for k in keys), default=0)
        if score > 0:
            scored.append((score, part))
    if not scored:
        return []
    top = max(s for s, _ in scored)
    if top >= 2:
        return [p for s, p in scored if s >= 2]
    return [p for _s, p in scored]


def bbox(cells):
    if not cells:
        return None
    return (min(c[0] for c in cells), max(c[0] for c in cells),
            min(c[1] for c in cells), max(c[1] for c in cells),
            min(c[2] for c in cells), max(c[2] for c in cells))


def span(cells, axis):
    if not cells:
        return 0
    idx = {"x": 0, "y": 1, "z": 2}
    vals = [c[idx[axis]] for c in cells]
    return max(vals) - min(vals) + 1


def centroid(cells):
    n = float(len(cells))
    return (sum(c[0] for c in cells) / n, sum(c[1] for c in cells) / n,
            sum(c[2] for c in cells) / n)


def neighbors6(cell):
    x, y, z = cell
    return ((x + 1, y, z), (x - 1, y, z), (x, y + 1, z),
            (x, y - 1, z), (x, y, z + 1), (x, y, z - 1))


def exposed(cell, solid):
    return any(nb not in solid for nb in neighbors6(cell))


def components_3d(cells):
    todo, comps = set(cells), []
    while todo:
        start = todo.pop()
        comp, stack = {start}, [start]
        while stack:
            for nb in neighbors6(stack.pop()):
                if nb in todo:
                    todo.discard(nb)
                    comp.add(nb)
                    stack.append(nb)
        comps.append(comp)
    return comps


def components_xz(cells):
    todo = {(x, z) for (x, _y, z) in cells}
    comps = []
    while todo:
        start = todo.pop()
        comp, stack = {start}, [start]
        while stack:
            x, z = stack.pop()
            for nb in ((x + 1, z), (x - 1, z), (x, z + 1), (x, z - 1)):
                if nb in todo:
                    todo.discard(nb)
                    comp.add(nb)
                    stack.append(nb)
        comps.append(comp)
    return comps


def base_components(cells, n):
    """分立足统计：整体 xz 投影分量；共用落地底板/顶部连梁时按落地层墩脚计。"""
    comps = components_xz(cells)
    if len(comps) >= n:
        return comps, "整体"
    ys = sorted({c[1] for c in cells})
    if not ys or ys[0] != 0:
        return comps, "未落地"
    for drop in range(0, 3):
        low = ys[0] + drop
        if low > ys[-1]:
            break
        plane = {(x, z) for (x, y, z) in cells if y == low}
        low_comps = components_xz({(x, low, z) for (x, z) in plane})
        if len(low_comps) < n:
            if len(low_comps) <= 1 and drop < 2:
                continue
            break
        extending = sum(1 for comp in low_comps
                        if any((x, yy, z) in cells for (x, z) in comp
                               for yy in ys if yy > low))
        if extending < len(low_comps):
            break
        return low_comps, f"y={low}层墩脚"
    return comps, "整体"


# ---------------------------------------------------------------- 开口/中空
def enclosure_rows(model):
    """逐层围合统计 [(y, 实体数, 围合空格数)]（从网格边界 flood fill 求补集）。"""
    grid = (model or {}).get("grid") or {}
    w = _num(grid.get("w"))
    d = _num(grid.get("d"))
    solid = model_solid(model)
    out = []
    for y in sorted({c[1] for c in solid}):
        plane = {(x, z) for (x, yy, z) in solid if yy == y}
        if not plane:
            continue
        outside = set()
        stack = [(x, z) for x in range(-1, w + 1) for z in (-1, d)]
        stack += [(x, z) for x in (-1, w) for z in range(d)]
        while stack:
            x, z = stack.pop()
            if (x, z) in outside or (x, z) in plane:
                continue
            if not (-1 <= x <= w and -1 <= z <= d):
                continue
            outside.add((x, z))
            stack += ((x + 1, z), (x - 1, z), (x, z + 1), (x, z - 1))
        enclosed = sum(1 for x in range(w) for z in range(d)
                       if (x, z) not in plane and (x, z) not in outside)
        out.append((y, len(plane), enclosed))
    return out


def wall_opening_status(model, min_height=2, max_bottom_offset=1):
    """墙体底部真实开口：底部连续 enc==0 层 >= min_height，且上方恢复围合 enc>0。"""
    rows = enclosure_rows(model)
    if not rows:
        return False, "模型没有实体层"
    ys = [r[0] for r in rows]
    if len(ys) < min_height:
        return False, f"结构层数 {len(ys)} < {min_height}，无法形成贯通门洞"
    runs = []
    for y, plane_n, enclosed in rows:
        if plane_n and enclosed == 0:
            if runs and y == runs[-1][-1] + 1:
                runs[-1].append(y)
            else:
                runs.append([y])
    if not runs:
        return False, "各层始终围合或填实：没有与外部连通的底部开口（门洞未贯通）"
    bottom = runs[0]
    if bottom[0] - ys[0] > max_bottom_offset:
        return False, (f"底部开口未从墙体底部开始（最低开口 y={bottom[0]}，墙底 y={ys[0]}）")
    if len(bottom) < min_height:
        return False, f"门洞/开口高度 {len(bottom)} < {min_height}（太矮或仅单层浅坑）"
    if not any(enclosed > 0 for y, _p, enclosed in rows if y > bottom[-1]):
        return False, "开口上方没有恢复围合：整面缺墙而非墙上的门洞"
    return True, ""


def through_runs(model, struct_cells, axis="auto", min_height=2, min_lintel=1):
    """沿 x/z 方向的独立贯通孔洞段：孔洞竖向 >= min_height、上方有实体、彼此独立。"""
    axes = ["x", "z"] if axis in (None, "auto", "xz", "zx") else [axis]
    grid = (model or {}).get("grid") or {}
    solid = model_solid(model)
    best = []
    for ax in axes:
        b = bbox(struct_cells)
        if b is None:
            continue
        x0, x1, y0, y1, z0, z1 = b
        if ax == "x":
            across_lo, across_hi, pass_lo, pass_hi = z0, z1, x0, x1
            limit = _num(grid.get("w"), x1 + 2)

            def cell_of(pos, y, across):
                return (pos, y, across)
        else:
            across_lo, across_hi, pass_lo, pass_hi = x0, x1, z0, z1
            limit = _num(grid.get("d"), z1 + 2)

            def cell_of(pos, y, across):
                return (across, y, pos)
        p_min, p_max = max(0, pass_lo - 1), min(limit - 1, pass_hi + 1)
        valid = set()
        for across in range(across_lo, across_hi + 1):
            ys_ok = [y for y in range(y0, y1 + 1)
                     if all(cell_of(pos, y, across) not in solid
                            for pos in range(p_min, p_max + 1))]
            if not ys_ok:
                continue
            best_len, best_seg, cur_s, prev = 0, None, ys_ok[0], ys_ok[0]
            for y in ys_ok[1:]:
                if y == prev + 1:
                    prev = y
                    continue
                if prev - cur_s + 1 > best_len:
                    best_len, best_seg = prev - cur_s + 1, (cur_s, prev)
                cur_s = prev = y
            if prev - cur_s + 1 > best_len:
                best_len, best_seg = prev - cur_s + 1, (cur_s, prev)
            if best_seg is None or best_len < min_height:
                continue
            lintel = sum(1 for pos in range(p_min, p_max + 1)
                         if cell_of(pos, best_seg[1] + 1, across) in solid)
            if lintel >= min_lintel:
                valid.add(across)
        runs = []
        for across in sorted(valid):
            if runs and across == runs[-1][-1] + 1:
                runs[-1].append(across)
            else:
                runs.append([across])
        if len(runs) > len(best):
            best = runs
    return best


# ---------------------------------------------------------------- 轮廓/部件关系
def crenel_status(cells, min_notches=2, min_depth=1, extra_cells=None):
    """顶部垛口：一维剖面凸起组或顶面凸起块组 >= min_notches 且存在低凹。"""
    merged = set(cells) | set(extra_cells or ())
    if not merged:
        return False, "没有几何体素"
    detail, dip_axes = [], 0
    for axis in ("x", "z"):
        profile = {}
        for (x, y, z) in merged:
            key = x if axis == "x" else z
            profile[key] = max(profile.get(key, -1), y)
        top = max(profile.values())
        runs, dips, prev_top, started = 0, 0, None, False
        for key in sorted(profile):
            is_top = profile[key] == top
            if is_top and started and prev_top != top:
                runs += 1
            if is_top and not started:
                runs += 1
                started = True
            prev_top = profile[key]
        dips = sum(1 for v in profile.values() if v <= top - int(min_depth))
        if dips >= 1:
            dip_axes += 1
        if runs >= int(min_notches) and dips >= 1:
            return True, ""
        detail.append(f"轴{axis}: 凸起{runs}组/低凹{dips}处")
    top = max(c[1] for c in merged)
    top_plane = {(c[0], c[2]) for c in merged if c[1] == top}
    groups = components_xz({(x, top, z) for (x, z) in top_plane})
    if len(groups) >= int(min_notches) and dip_axes >= 1:
        return True, ""
    detail.append(f"顶面凸起组{len(groups)}组(需>={min_notches}且有低凹)")
    return False, "；".join(detail)


def top_attachments(parts, host_hits, host_cells):
    """与宿主顶部相接、最低层不低于宿主顶层的独立部位（独立垛口/女儿墙类）。"""
    if not host_cells:
        return [], set()
    top = max(c[1] for c in host_cells)
    hit_ids = {id(p) for p in host_hits}
    attachments, extra = [], set()
    for part in parts or []:
        if id(part) in hit_ids or (part.get("role") or "solid") == "surface":
            continue
        pcells = part_cells(part)
        if not pcells or min(c[1] for c in pcells) < top:
            continue
        if not any(nb in host_cells for c in pcells for nb in neighbors6(c)):
            continue
        attachments.append(part)
        extra |= pcells
    return attachments, extra


def storeys_status(solid, n, min_cells=4):
    """完整结构层数：实体格数 >= min_cells 的 y 层数量 >= n。"""
    counts = {}
    for _x, y, _z in solid:
        counts[y] = counts.get(y, 0) + 1
    got = sum(1 for c in counts.values() if c >= min_cells)
    return got >= n, f"实体≥{min_cells}格的完整层 {got} < {n}", counts


def levels_status(cells, n, min_span=2):
    """沿高度分布的独立层带：有效层（水平跨度 >= min_span）的非连续带数 >= n。"""
    if not cells:
        return False, "没有几何体素"
    levels = []
    for y in sorted({c[1] for c in cells}):
        plane = {c for c in cells if c[1] == y}
        if max(span(plane, "x"), span(plane, "z")) >= min_span:
            levels.append(y)
    bands = []
    for y in levels:
        if bands and y == bands[-1][-1] + 1:
            bands[-1].append(y)
        else:
            bands.append([y])
    return len(bands) >= n, f"有效层带 {len(bands)} < {n}（有效层 y={levels[:10]}）"
