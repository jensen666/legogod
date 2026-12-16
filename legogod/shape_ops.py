# ============================================================
# 造型路线实验算子辅助（仅实验入口调用，不改变生产默认路径）：
# - B 路线受限参数化表达展开：repeat / mirror_pair → 现有标准算子（不执行任意代码）；
# - C 路线局部算子平移合并：部件局部坐标 → 全局坐标；
# - C 路线布局（整体包围盒/部件比例/连接位置）校验。
# ============================================================
from .parts_library import COLORS

MAX_REPEAT_COUNT = 16
MAX_DSL_OPS = 240
_STD_GEO = ("box", "cylinder", "wedge", "loft")
_STD_ALL = _STD_GEO + ("hollow", "mirror", "paint")


def _int(v):
    """解析 JSON 整数（容忍整值 float，拒绝 bool）。"""
    if isinstance(v, bool):
        return None
    if isinstance(v, int):
        return v
    if isinstance(v, float) and v.is_integer():
        return int(v)
    return None


def _num(v):
    if isinstance(v, bool):
        return None
    return float(v) if isinstance(v, (int, float)) else None


def _axis_delta(axis, step, idx):
    return {"x": (step * idx, 0, 0), "y": (0, step * idx, 0),
            "z": (0, 0, step * idx)}[axis]


def _shift_one(op, delta, implicit_center=None):
    """平移单个标准算子；返回 (errors, shifted|None)。不在此处做完整 Schema 校验。"""
    dx, dy, dz = delta
    if not isinstance(op, dict):
        return ["算子必须是对象"], None
    name = op.get("op")
    if name in ("repeat", "mirror_pair", "mirror"):
        return [f"局部/重复算子内不支持 {name!r}（对称请用顶层 mirror / mirror_pair）"], None
    if name not in _STD_ALL:
        return [f"未知算子 {name!r}"], None
    out = dict(op)
    if name == "paint":
        cells = op.get("cells")
        if not isinstance(cells, list):
            return ["paint 缺少 cells 列表"], None
        shifted = []
        for c in cells:
            if not (isinstance(c, (list, tuple)) and len(c) == 3
                    and all(_int(v) is not None for v in c)):
                return [f"paint cells 必须是 [x,y,z] 整数三元组：{c!r}"], None
            shifted.append([_int(c[0]) + dx, _int(c[1]) + dy, _int(c[2]) + dz])
        out["cells"] = shifted
        return [], out
    if name == "loft":
        sections = op.get("sections")
        if not isinstance(sections, list):
            return ["loft 缺少 sections 列表"], None
        new_secs = []
        for sec in sections:
            if not isinstance(sec, dict):
                return ["loft section 必须是对象"], None
            item = dict(sec)
            y = _int(sec.get("y"))
            if y is None:
                return ["loft section 缺少整数 y"], None
            item["y"] = y + dy
            cx = _num(sec.get("cx")) if sec.get("cx") is not None else (
                implicit_center[0] if implicit_center else None)
            cz = _num(sec.get("cz")) if sec.get("cz") is not None else (
                implicit_center[1] if implicit_center else None)
            if cx is None or cz is None:
                return ["重复/局部平移中的 loft section 必须显式给出 cx/cz"], None
            item["cx"], item["cz"] = round(cx + dx, 3), round(cz + dz, 3)
            new_secs.append(item)
        out["sections"] = new_secs
        return [], out
    for key in ("x", "y", "z"):
        if _int(op.get(key)) is None:
            return [f"{name} 缺少整数参数 {key}"], None
    if name == "cylinder":
        cx, cz = _num(op.get("cx")), _num(op.get("cz"))
        if cx is None or cz is None:
            return ["cylinder 缺少数值参数 cx/cz"], None
        out["cx"], out["cz"] = round(cx + dx, 3), round(cz + dz, 3)
        out["y"] = _int(op.get("y")) + dy
        return [], out
    out["x"] = _int(op.get("x")) + dx
    out["y"] = _int(op.get("y")) + dy
    out["z"] = _int(op.get("z")) + dz
    return [], out


def shift_ops(ops, dx, dy, dz, implicit_center=None):
    """平移一组标准算子（不递归 mirror）；返回 (errors, shifted_ops)。"""
    errs, out = [], []
    for i, op in enumerate(ops or []):
        e, shifted = _shift_one(op, (dx, dy, dz), implicit_center=implicit_center)
        if e:
            errs += [f"ops[{i}]：{x}" for x in e]
        else:
            out.append(shifted)
    return errs, out


def expand_dsl_ops(ops, grid=None):
    """把 B 路线受限参数化算子展开为标准算子闭集。

    支持（其余仍按现有标准算子处理，最终由 validate_ops_schema 把关）：
    - repeat：沿 x/y/z 轴把子算子复制 count 份、步长 step（子算子内禁用 mirror/mirror_pair）；
    - mirror_pair：写入原子算子及其关于网格中轴的镜像副本（等价于原算子 + mirror）。
    返回 (errors, expanded_ops, stats)。
    """
    if not isinstance(ops, list) or not ops:
        return ["ops 缺失或为空"], [], {}
    stats = {"repeatOps": 0, "mirrorPairOps": 0}
    center = None
    if isinstance(grid, (list, tuple)) and len(grid) == 2:
        center = ((grid[0] - 1) / 2.0, (grid[1] - 1) / 2.0)

    def walk(items, allow_symmetry, depth):
        out, errs = [], []
        if depth > 6:
            return ["repeat/mirror_pair 嵌套层数超过上限 6"], out
        for i, op in enumerate(items):
            if not isinstance(op, dict):
                errs.append(f"ops[{i}] 必须是对象")
                continue
            name = op.get("op")
            if name == "repeat":
                axis = str(op.get("axis") or "")
                count = _int(op.get("count"))
                step = _int(op.get("step"))
                sub = op.get("ops")
                if axis not in ("x", "y", "z"):
                    errs.append(f"ops[{i}]（repeat）的 axis 必须是 x/y/z")
                    continue
                if count is None or not (1 <= count <= MAX_REPEAT_COUNT):
                    errs.append(f"ops[{i}]（repeat）的 count 必须是 1..{MAX_REPEAT_COUNT} 的整数")
                    continue
                if step is None or step == 0:
                    errs.append(f"ops[{i}]（repeat）的 step 必须是非零整数")
                    continue
                if not isinstance(sub, list) or not sub:
                    errs.append(f"ops[{i}]（repeat）缺少非空 ops 子算子列表")
                    continue
                sub_errs, sub_ops = walk(sub, False, depth + 1)
                if sub_errs:
                    errs += [f"ops[{i}]（repeat 子算子）{e}" for e in sub_errs]
                    continue
                for k in range(count):
                    sh_errs, shifted = shift_ops(sub_ops, *_axis_delta(axis, step, k),
                                                 implicit_center=center)
                    if sh_errs:
                        errs += [f"ops[{i}]（repeat 第 {k + 1} 份）{e}" for e in sh_errs]
                        break
                    out += shifted
                stats["repeatOps"] += 1
                continue
            if name == "mirror_pair":
                if not allow_symmetry:
                    errs.append(f"ops[{i}]：repeat/mirror_pair 内部不能再嵌套 mirror_pair")
                    continue
                axis = str(op.get("axis") or "")
                sub = op.get("ops")
                if axis not in ("x", "z"):
                    errs.append(f"ops[{i}]（mirror_pair）的 axis 必须是 x 或 z")
                    continue
                if not isinstance(sub, list) or not sub:
                    errs.append(f"ops[{i}]（mirror_pair）缺少非空 ops 子算子列表")
                    continue
                sub_errs, sub_ops = walk(sub, False, depth + 1)
                if sub_errs:
                    errs += [f"ops[{i}]（mirror_pair 子算子）{e}" for e in sub_errs]
                    continue
                out += [dict(x) for x in sub_ops]
                out.append({"op": "mirror", "axis": axis, "ops": [dict(x) for x in sub_ops]})
                stats["mirrorPairOps"] += 1
                continue
            if name == "mirror" and not allow_symmetry:
                errs.append(f"ops[{i}]：repeat/mirror_pair 内部不支持 mirror")
                continue
            out.append(op)
        return errs, out

    errs, expanded = walk(ops, True, 0)
    if len(expanded) > MAX_DSL_OPS:
        errs.append(f"展开后算子数 {len(expanded)} 超过上限 {MAX_DSL_OPS}")
    stats["expandedOps"] = len(expanded)
    return errs, expanded, stats


def validate_part_layout(layout, parts_norm, grid, layers):
    """校验 C 路线布局（整体包围盒/部件盒/颜色/连接位置）；返回 (errors, normalized|None)。"""
    if not isinstance(layout, dict):
        return ["layout 必须是对象"], None
    gw, gd = int(grid[0]), int(grid[1])
    nl = int(layers)
    errs = []
    bbox = layout.get("bbox") if isinstance(layout.get("bbox"), dict) else {}
    bw, bd, bh = _int(bbox.get("w")), _int(bbox.get("d")), _int(bbox.get("h"))
    if None in (bw, bd, bh) or not (1 <= bw <= gw and 1 <= bd <= gd and 1 <= bh <= nl):
        errs.append(f"bbox 必须是整数 w/d/h 且不超过网格 {gw}×{gd}×{nl} 层")
        bw = bd = bh = 0
    decl = layout.get("parts")
    if not isinstance(decl, list) or not decl:
        return errs + ["layout.parts 缺失或为空"], None
    plan_ids = [p["id"] for p in (parts_norm or [])]
    plan_set = set(plan_ids)
    seen, parts = set(), []
    for i, raw in enumerate(decl):
        if not isinstance(raw, dict):
            errs.append(f"layout.parts[{i}] 必须是对象")
            continue
        pid = str(raw.get("id") or "").strip()
        if pid not in plan_set:
            errs.append(f"layout.parts[{i}] 的 id {pid!r} 不在规划部位清单里")
            continue
        if pid in seen:
            errs.append(f"layout.parts[{i}] 部位 id 重复：{pid!r}")
            continue
        seen.add(pid)
        box = raw.get("box") if isinstance(raw.get("box"), dict) else {}
        vals = {k: _int(box.get(k)) for k in ("x", "y", "z", "w", "d", "h")}
        if any(v is None for v in vals.values()) or any(vals[k] < 0 for k in ("x", "y", "z")) \
                or any(vals[k] < 1 for k in ("w", "d", "h")):
            errs.append(f"部位 {pid} 的 box 必须含整数 x/y/z/w/d/h（x/y/z≥0，w/d/h≥1）")
            continue
        if vals["x"] + vals["w"] > gw or vals["z"] + vals["d"] > gd or vals["y"] + vals["h"] > nl:
            errs.append(f"部位 {pid} 的 box 超出网格 {gw}×{gd}×{nl} 层")
            continue
        color = str(raw.get("color") or "").strip()
        if color not in COLORS:
            errs.append(f"部位 {pid} 的 color {color!r} 不可用（需从零件颜色表中选）")
            continue
        connect = raw.get("connect") if raw.get("connect") is not None else []
        if not isinstance(connect, list) or any(str(c) not in plan_set for c in connect):
            errs.append(f"部位 {pid} 的 connect 必须是规划内部位 id 的列表")
            continue
        parts.append({"id": pid, "box": vals, "color": color,
                      "connect": [str(c) for c in connect],
                      "note": str(raw.get("note") or "")[:120]})
    missing = [pid for pid in plan_ids if pid not in seen]
    if missing:
        errs.append("layout 缺少规划部位：" + "、".join(missing))
    if errs:
        return errs, None
    by_id = {p["id"]: p for p in parts}
    root = [p for p in parts if p["box"]["y"] == 0]
    if not root:
        errs.append("layout 至少需要一个 y=0 的落地部位")
    for p in parts:
        if p["box"]["y"] > 0 and not p["connect"]:
            errs.append(f"部位 {p['id']} 悬空（y>0）但没有 connect 说明连接位置")
        for cid in p["connect"]:
            if cid == p["id"]:
                errs.append(f"部位 {p['id']} 的 connect 不能指向自己")
    if errs:
        return errs, None
    default_part = str(layout.get("defaultPart") or "").strip()
    if default_part not in plan_set:
        solid = [p for p in parts if next((q for q in parts_norm if q["id"] == p["id"]),
                                          {}).get("role", "solid") == "solid"]
        pool = solid or parts
        default_part = max(pool, key=lambda p: p["box"]["w"] * p["box"]["d"] * p["box"]["h"])["id"]
    return [], {"bbox": {"w": bw, "d": bd, "h": bh}, "parts": parts,
                "defaultPart": default_part}


def validate_local_ops(ops, part_ids, first_part=None):
    """C 路线局部算子校验：只允许标准算子闭集（局部细化不含 mirror/repeat），
    每个算子归属限本批部件；坐标边界由平移后的全局编译校验。"""
    from .voxel_ops import validate_ops_schema
    if not isinstance(ops, list) or not ops:
        return ["ops 缺失或为空"]
    errs = []
    for i, op in enumerate(ops):
        if not isinstance(op, dict):
            errs.append(f"ops[{i}] 必须是对象")
        elif op.get("op") in ("mirror", "repeat", "mirror_pair"):
            errs.append(f"ops[{i}] 局部细化不支持 {op.get('op')}，请直接写出局部几何")
    if errs:
        return errs
    allowed = [str(p) for p in (part_ids or [])]
    return validate_ops_schema(ops, first_part, allowed)
