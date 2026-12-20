# ============================================================
# 程序化精确铺砖求解器：预算编排与下层快照复用
#
# 单层铺砖算法在 tiler_layer.py，多步局部图修复在 tiler_repair.py（单文件 ≤500 行约束）。
# 本模块保留所有对外公开接口与常量导出，保持既有调用与测试补丁挂载点完全兼容。
# ============================================================
import random
import re
import time

from . import suspension
from .geometry import interior_cells, step_cells, stud_cells
from .parts_library import COLORS, PART_MAP, voxel_color_map
from .support_reasons import reason_buckets
from .tiler_layer import (BRICK_SIZES, MAX_BACKTRACK, RESTARTS, TilerCancelled,  # noqa: F401
                          find_unsupported, precheck_support, solve_layer, solve_layer_exact)
from .tiler_repair import (analyze_disconnected, components_of as _components,  # noqa: F401
                           local_repair, main_color_of as _main_color,
                           typed_cells_of_layer as _typed_cells)

ROUNDS = 4
CROSS_SEAM_ROUNDS = 4
SEARCH_LADDER = ((MAX_BACKTRACK, RESTARTS), (100_000, 8), (400_000, 16))
MAX_REPAIR_STEPS = 6
# 精确求解器（solve_layer_exact，MRV 完整覆盖）的保留时间窗口（秒）。
# 启发式回溯是指数级的，遇到难层会把整层预算吃光，于是「精确求解几十毫秒就能
# 解出」的层被误报成「无法铺满」（需求 §4.5 M09/M12 的铺砖覆盖失败同类缺陷：
# 必须区分「几何真的不可行」与「预算被启发式吃光」）。
# 该窗口取自**全局**预算且有上限，不会延长全局截止时间。
EXACT_RESERVE_S = 5.0
# 受控细分的单块积木覆盖体素数上限（2×4 = 8 格）：同一几何能明显提高块数，
# 但不会退化成 1×1 碎砖（需求 §三.5 禁止为达标机械拆分大砖）。
REFINE_MAX_BRICK_AREA = 8
# 受控细分追加轮次的独立时间上限（秒）：避免为了择优把求解预算吃满。
REFINE_EXTRA_S = 15.0

# 目标块数驱动铺法：单块覆盖体素数上限阶梯。
# 每档给出该上限下的实测平均单块面积（体素/块）。来源：tools/scale_tiling_calib.py
# 离线复算历史已交付方案的同几何重铺结果。用途是把「目标块数」翻译成「单块该多大」，
# 让候选方案直接落在目标块数区间附近，而不是先铺完再花时间找更接近的。
# 注意：上限压到 3 格及以下时部分几何会因零件库存/支撑约束直接铺不满，故阶梯从 4 起。
BRICK_AREA_LADDER = ((16, 7.63), (12, 7.12), (8, 6.14), (6, 5.10), (4, 3.60))
# 默认单块覆盖体素数上限（大砖优先，与 scale_plan.DEFAULT_MAX_BRICK_AREA 同值）。
DEFAULT_MAX_BRICK_AREA = 16


def _color_stats(placed, target_color):
    """统计单层实际使用颜色分布；无设计色旧模型返回 None。"""
    if target_color is None:
        return None
    used = {}
    for part_id, *_ in placed:
        name = PART_MAP[part_id]["colorName"]
        used[name] = used.get(name, 0) + 1
    return used


def _layer_has_design_color(layer):
    """整层色或逐体素色都算有设计色。空 colorRows 不算。"""
    if layer.get("color"):
        return True
    rows = layer.get("colorRows")
    if not isinstance(rows, list):
        return False
    return any(isinstance(row, str) and any(ch not in ". " for ch in row) for row in rows)


def _finalize(parts, layers, adj=None):
    """由零件记录生成拓扑连续排序的 steps、usage、颜色统计及索引对齐的预拼子组件列表。"""
    raw_clusters = suspension.find_hanging_clusters(parts, adj)[0] if adj is not None else []
    order, clusters = suspension.topological_part_order(parts, raw_clusters)

    old_to_step_idx = {old_i: new_i for new_i, old_i in enumerate(order)}
    steps, usage = [], {}
    for step_idx, old_i in enumerate(order):
        po = parts[old_i]
        p = PART_MAP[po["piece"]]
        w, d = (p["d"], p["w"]) if po["rot"] else (p["w"], p["d"])
        steps.append({"layer": po["layer"], "piece": po["piece"], "x": po["x"], "z": po["z"],
                      "rotate": po["rot"], "w": w, "d": d, "step": step_idx + 1})
        usage[po["piece"]] = usage.get(po["piece"], 0) + 1

    color_by_layer = {L["y"]: (L.get("color") or None) for L in layers}
    # 逐体素配色只有 colorRows、没有整层 color。这种层也要计入颜色分布，
    # 否则方案 colors 恒为 {}，历史配色条全部是空的。没有设计色的旧模型仍然跳过。
    colored_layers = {L["y"] for L in layers if _layer_has_design_color(L)}
    per_layer = {}
    for po in parts:
        name = PART_MAP[po["piece"]]["colorName"]
        row = per_layer.setdefault(po["layer"], {})
        row[name] = row.get(name, 0) + 1
    colors_total, fallbacks = {}, []
    for y, used in sorted(per_layer.items()):
        if y not in colored_layers:
            continue
        for name, cnt in used.items():
            colors_total[name] = colors_total.get(name, 0) + cnt
        target = color_by_layer.get(y)
        if not target:
            continue
        off = {name: cnt for name, cnt in used.items() if name != target}
        if off:
            fallbacks.append({"layer": y, "target": target, "used": off})

    subassemblies = []
    for i, c in enumerate(clusters):
        mapped_bricks = sorted(old_to_step_idx[pi] for pi in c["bricks"])
        mapped_hang = sorted(old_to_step_idx[pi] for pi in c["hanging"])
        mapped_anc = sorted(old_to_step_idx[pi] for pi in c["anchors"])
        subassemblies.append({
            "id": f"sub{i + 1}",
            "bricks": mapped_bricks,
            "hangingBricks": mapped_hang,
            "anchorBricks": mapped_anc,
            "steps": [bi + 1 for bi in mapped_bricks],
        })
    return steps, usage, colors_total, fallbacks, subassemblies


def _failure(kind, message, layer=None, cells=None, offer=None, window_cells=None, info=None):
    """构造结构化失败字典。window_cells 是补丁窗口的全量种子，不替代提示用的 cells。

    info 是工作包 B 的结构失败补全：support 原因码分组 / disconnected 组件界面格与两侧
    组件摘要 / suspension 锁扣与子组件坐标；只放已经算出的坐标，不编造位置。
    """
    out = {"kind": kind, "message": message, "layer": layer,
           "cells": cells or [], "offer": offer}
    if window_cells is not None:
        out["window_cells"] = window_cells
    if info:
        out["info"] = info
    return out


def public_failure(failure):
    """复制一份对外失败，去掉内部重铺快照 offer。不改求解器仍持有的原字典。

    offer 只在 solve_with_budget 循环内复用。它的 stud_owner 用坐标元组当键，
    写进任务结果后，查询和历史落盘的 json.dumps 会直接断开。
    """
    if not isinstance(failure, dict) or "offer" not in failure:
        return failure
    out = dict(failure)
    out.pop("offer", None)
    return out


def _snapshot(y, inventory, parts, adj, stud_owner):
    """保存第 y 层尚未铺砖时的求解器完整快照，供定向重铺复用下层。"""
    return {"layer": y, "inventory": dict(inventory),
            "parts": [dict(p, parents=set(p["parents"])) for p in parts],
            "adj": [set(s) for s in adj],
            "stud_owner": dict(stud_owner)}


def _report_progress(on_progress, payload):
    """层开始前上报进度。回调失败只记日志，不能把一次正常求解打成失败。"""
    if on_progress is None:
        return
    try:
        on_progress(payload)
    except Exception as exc:  # noqa: BLE001 - 进度是旁路，求解本身必须继续
        print(f"[tiler] 进度上报失败（不影响求解）：{exc}", flush=True)


def _layer_budget(deadline, layers_left, now=None):
    """逐层时间预算：按**剩余层数均分**剩余时间（需求 §4.5 M09）。

    原来的做法是「每层拿剩余时间的一半」，那是几何递减：层数一多（14 层），
    最后几层几乎拿不到时间，必然以「求解时间预算用尽」失败（上一轮 M09 快速、
    M12 高保真即如此：coverage 失败 / rounds=2、budget_exhausted）。

    返回该层的截止时刻；deadline 为 None 时返回 None（不限制）。
    """
    if deadline is None:
        return None
    now = time.monotonic() if now is None else float(now)
    rem = max(0.0, float(deadline) - now)
    layers_left = max(1, int(layers_left))
    return now + max(0.5, rem / float(layers_left))


def _attempt(house, layers, seed, merge_first=None, deadline=None, reuse=None,
             should_stop=None, log=print, border_first=False, on_progress=None,
             round_index=1, round_total=1, max_area=None, min_hang_studs=1):
    """执行一次逐层铺砖尝试 + 多步单调局部图修复，返回 (solution|None, failure|None)。

    on_progress 在每一层开始铺之前调用，参数是当前层序号、总层数和轮次。
    不从铺完后的日志正文反推。
    max_area 给定时限制单块积木覆盖的体素数（受控细分）：同一几何用更小的砖
    铺可以提高块数上限，但不会退化成 1×1 碎砖。
    """
    if reuse:
        inventory = dict(reuse["inventory"])
        parts = [dict(p, parents=set(p["parents"])) for p in reuse["parts"]]
        adj = [set(s) for s in reuse["adj"]]
        stud_owner = dict(reuse["stud_owner"])
        start = reuse["layer"]
    else:
        inventory = {p["id"]: p["count"] for p in PART_MAP.values()}
        parts, adj, stud_owner, start = [], [], {}, 0

    snapshots = {}
    out_of_time = False
    interior = interior_cells(house)
    main_color = _main_color(layers)

    for idx in range(start, len(layers)):
        L = layers[idx]
        y = L["y"]
        if should_stop is not None and should_stop():
            raise TilerCancelled()
        if deadline is not None and time.monotonic() >= deadline:
            out_of_time = True
            break
        _report_progress(on_progress, {
            "layer": idx + 1, "y": y, "total": len(layers),
            "round": round_index, "rounds": round_total,
        })
        snapshots[y] = _snapshot(y, inventory, parts, adj, stud_owner)
        target_color = L.get("color") or None
        if target_color and target_color not in COLORS:
            return None, _failure("internal", f"y={y} 层颜色 {target_color!r} 不在颜色表中", layer=y)
        typed = _typed_cells(L)
        cell_color = None
        if L.get("colorRows"):
            cell_color = voxel_color_map(L["rows"], L["colorRows"], target_color)
            missing = [pos for pos, c in cell_color.items() if not c]
            if missing:
                return None, _failure("internal",
                                      f"y={y} 层逐体素颜色不完整（{missing[:3]} 缺颜色）", layer=y)
            for (ix, iy, iz) in interior:
                if iy == y and (ix, iz) in cell_color:
                    cell_color[(ix, iz)] = None

        below = None if idx == 0 else set(stud_owner.keys())
        owners = None if idx == 0 else dict(stud_owner)
        comps = None if idx == 0 else _components(parts, adj)
        above_solid = set(_typed_cells(layers[idx + 1])) if idx + 1 < len(layers) else set()
        hang_ok = set()
        if idx == 0 and above_solid and (set(typed) - above_solid):
            # 定理：多层模型的 y=0 砖必须至少有 1 格位于 y=1 实体下方，否则在连接图中度数为 0。
            # 当 y=0 存在外露台阶且均可伸入 y=1 锚定时，直接将 above_solid 作为 y=0 必交锚定集。
            if not find_unsupported(typed, {c: "#" for c in above_solid}, cell_color):
                below = above_solid
        elif idx > 0:
            below_solid = set(_typed_cells(layers[idx - 1]))
            hang_ok = {c for c in typed if c not in below_solid and c in above_solid}

        below_solid = (set(_typed_cells(layers[idx - 1])) if idx > 0 else None)
        support_err = precheck_support(typed, below, cell_color, above=above_solid,
                                       below_solid=below_solid)
        if support_err:
            below_typed = None if below is None else {c: "#" for c in below}
            bad = find_unsupported(typed, below_typed, cell_color, above=above_solid)
            window = [(x, y, z) for x, z, _reason in bad]
            log(f"[tiler] y={y} 支撑不可行：无支撑 {len(window)} 格，提示格 {min(64, len(typed))}")
            return None, _failure(
                "support",
                f"y={y} 层支撑不可行：{support_err}——请在悬臂根部增设托架/支撑柱或向内侧延伸锚定",
                layer=y, cells=[(x, y, z) for x, z in sorted(typed)][:64],
                offer=snapshots[y] if y > 0 else None,
                window_cells=window,
                info={"supportReasons": reason_buckets([(y, issue) for issue in bad])},
            )

        layer_deadline = _layer_budget(deadline, len(layers) - idx)
        placed = None
        border_first = bool((reuse or {}).get("border_first")) or border_first
        # 不同重铺轮次翻转奇偶主轴相位，提升异形边界的搜索多样性
        primary_axis = ("z" if (y + (seed // 2)) % 2 == 0 else "x")

        def _search(bt, rst, allow_fb, seed_off, dl=None):
            nonlocal placed
            placed = solve_layer(
                typed, below, inventory, random.Random(seed * 1000 + y + seed_off),
                target_color=target_color, allow_fallback=allow_fb,
                below_owners=owners, below_components=comps, merge_first=merge_first,
                cell_color=cell_color, max_backtrack=bt, restarts=rst,
                deadline=(layer_deadline if dl is None else dl),
                border_first=border_first, should_stop=should_stop,
                hang_ok=hang_ok, primary_axis=primary_axis, default_color=main_color,
                max_area=max_area, min_hang_studs=min_hang_studs,
            )
            return placed is not None

        def _exact(allow_fb, dl=None):
            nonlocal placed
            placed = solve_layer_exact(
                typed, below, inventory, target_color=target_color,
                allow_fallback=allow_fb, cell_color=cell_color,
                deadline=(layer_deadline if dl is None else dl),
                below_owners=owners, below_components=comps, should_stop=should_stop,
                hang_ok=hang_ok, default_color=main_color, max_area=max_area,
                min_hang_studs=min_hang_studs,
            )
            if placed is None:
                return False
            for (pid, _r, _x, _z) in placed:
                inventory[pid] = inventory.get(pid, 0) - 1
            return True

        def _time_left():
            return layer_deadline is None or time.monotonic() < layer_deadline

        # 精确求解器保留窗口：层预算被启发式吃光时，仍给精确求解器留一点时间。
        # 精确求解（MRV 完整覆盖）在同一层上往往几十毫秒就能出解，启发式回溯却可能
        # 把整层预算耗光——此时若直接判「铺不满」，就是把预算饥饿误报成几何不可行
        # （需求 §4.5 M09/M12 的同类缺陷）。保留窗口取自全局预算，不延长截止时间。
        def _exact_deadline():
            if deadline is None:
                return layer_deadline
            now = time.monotonic()
            reserve_end = now + EXACT_RESERVE_S
            if layer_deadline is not None:
                reserve_end = min(reserve_end, max(layer_deadline, now))
            return min(deadline, reserve_end)

        for allow in (False, True):
            if placed is not None or not _time_left():
                break
            dl = min(layer_deadline, time.monotonic() + 1.0) if layer_deadline is not None else None
            _search(SEARCH_LADDER[0][0], SEARCH_LADDER[0][1], allow, 0, dl=dl)
        # 精确求解优先于加深的启发式档位：它是有界且完备的，启发式不是。
        if placed is None:
            _exact(False, dl=_exact_deadline())
        if placed is None:
            _exact(True, dl=_exact_deadline())
        for tier, (bt, rst) in enumerate(SEARCH_LADDER[1:], start=1):
            if placed is not None or not _time_left():
                break
            for allow in (False, True):
                if placed is not None:
                    break
                _search(bt, rst, allow, tier * 7919)

        if placed is None:
            kind = "coverage"
            if layer_deadline is None or time.monotonic() < layer_deadline:
                inv_inf = {pid: 10 ** 9 for pid in inventory}
                res_inf = solve_layer_exact(
                    typed, below, inv_inf, target_color=target_color,
                    allow_fallback=True, cell_color=cell_color,
                    deadline=layer_deadline, hang_ok=hang_ok, default_color=main_color,
                    min_hang_studs=min_hang_studs,
                )
                if res_inf is not None:
                    kind = "inventory"
            slope_cnt = sum(1 for ch in typed.values() if ch != "#")
            color_txt = "，逐体素配色" if cell_color else (f"，设计色 {target_color}" if target_color else "")
            msg = f"y={y} 层无法在「支撑 + 凸点 + 库存」约束下铺满（{len(typed)} 体素，斜面 {slope_cnt}{color_txt}）"
            msg += ("——请检查无支撑悬挑或奇数长反斜坡段" if kind == "coverage"
                    else "——可用颜色库存不足，请换用库存充足颜色")
            return None, _failure(kind, msg, layer=y,
                                  cells=[(x, y, z) for x, z in sorted(typed)][:64],
                                  offer=snapshots[y] if y > 0 else None)

        layer_indices = []
        for piece, rot, x, z in placed:
            p = PART_MAP[piece]
            w, d = (p["d"], p["w"]) if rot else (p["w"], p["d"])
            cells = [(x + i, z + j) for i in range(w) for j in range(d)]
            parents = {owners[c] for c in cells if owners and c in owners}
            parts.append({"layer": y, "piece": piece, "rot": rot, "x": x, "z": z,
                          "cells": cells, "parents": parents})
            pi = len(parts) - 1
            adj.append(set(parents))
            for par in parents:
                adj[par].add(pi)
            layer_indices.append(pi)
        stud_owner = {}
        for pi in layer_indices:
            po = parts[pi]
            for cell in stud_cells(PART_MAP[po["piece"]], po["x"], po["z"], po["rot"]):
                stud_owner[cell] = pi
        n_slope = sum(1 for piece, *_ in placed if "slope" in PART_MAP[piece])
        used = _color_stats(placed, target_color)
        log(f"[tiler] y={y}: {len(placed)} 块（斜面 {n_slope}，颜色 {used or '默认'}）")

    if out_of_time:
        return None, _failure("coverage", "求解时间预算在本轮内用尽", layer=None)

    final_comps = _components(parts, adj)
    if len(set(final_comps.values())) > 1:
        local_repair(
            parts, adj, house, layers, inventory, seed,
            max_steps=MAX_REPAIR_STEPS, deadline=deadline,
            should_stop=should_stop, solve_layer_fn=solve_layer,
            min_hang_studs=min_hang_studs,
        )
        final_comps = _components(parts, adj)
        if len(set(final_comps.values())) > 1:
            groups = {}
            for pi, cid in final_comps.items():
                groups.setdefault(cid, []).append(pi)
            main_group = max(groups.values(), key=len)
            loose = [pi for g in groups.values() if g is not main_group for pi in g]
            samples = [
                f"y={parts[pi]['layer']} x={min(c[0] for c in parts[pi]['cells'])}..{max(c[0] for c in parts[pi]['cells'])} "
                f"z={min(c[1] for c in parts[pi]['cells'])}..{max(c[1] for c in parts[pi]['cells'])}"
                for pi in loose[:5]
            ]
            loose_cells = [(c[0], parts[pi]["layer"], c[1]) for pi in loose[:8] for c in parts[pi]["cells"]]
            window_cells = [(c[0], parts[pi]["layer"], c[1]) for pi in loose for c in parts[pi]["cells"]]
            log(f"[tiler] 断连窗口：游离零件 {len(loose)}，全量 {len(window_cells)} 格，"
                f"提示 {len(loose_cells[:64])} 格")
            min_loose_layer = min(parts[pi]["layer"] for pi in loose)
            offer_layer = min_loose_layer if min_loose_layer > 0 else 1
            offer = snapshots.get(offer_layer) if 0 < offer_layer < len(layers) else None
            if offer is not None:
                offer = dict(offer, border_first=True)
            info = analyze_disconnected(house, window_cells) or {}
            # 结构交付性度量：零件级游离砖数/组数写入失败信息，供候选判断「桥接是否有进展」。
            info = dict(info, looseBrickCount=len(loose), looseGroupCount=len(groups) - 1,
                        mainBricks=len(main_group))
            return None, _failure(
                "disconnected",
                f"零件级连接图不连通：主结构 {len(main_group)} 块之外，还有 {len(groups) - 1} 组共 "
                f"{len(loose)} 块零件没连到主体（例如 {'；'.join(samples)}）——"
                f"请用跨缝砖压住交界处或延伸与主体的上下叠合",
                layer=min_loose_layer, cells=loose_cells[:64], offer=offer,
                window_cells=window_cells, info=info,
            )

    steps, usage, colors_total, fallbacks, subassemblies = _finalize(parts, layers, adj=adj)
    solution = {
        "model": "exact-tiler (正交错缝精确覆盖 + 多格正/反斜坡 + 单调局部图修复)",
        "valid": True,
        "attempts": 1,
        "strategy": "程序化精确铺贴：奇偶层正交扫描、无参字典序错缝择优，多格正/反斜坡按真实模具铺贴，"
                    "内部骨架色通配，悬吊簇提取为完整预拼子组件，断缝执行多步单调局部拆并修复。",
        "steps": steps,
        "usage": usage,
        "colors": colors_total,
        "colorFallbacks": fallbacks,
        "residualErrors": [],
        "subassemblies": subassemblies,
    }
    return solution, None


_COORD_RE = re.compile(r"\(x=(\d+),y=(\d+),z=(\d+)\)")


def _suspension_positions(report, solution):
    """从统一校验报告与方案步骤取悬吊锁扣/子组件坐标（工作包 B）。

    锁扣只来自校验已经算过的 suspensionWindow；子组件坐标由报告里的簇成员索引到
    solution.steps 的体素，只保留与失败窗口相交的簇。没有坐标时返回空，不编造。
    """
    lock = [tuple(int(v) for v in c) for c in (report.get("suspensionWindow") or [])]
    steps = (solution or {}).get("steps") or []
    sub = []
    for cluster in report.get("subassemblies") or []:
        cells = []
        for bi in cluster.get("bricks") or []:
            if not isinstance(bi, int) or not (0 <= bi < len(steps)):
                continue
            step = steps[bi]
            for (x, z) in step_cells(step):
                cells.append((int(x), int(step.get("layer") or 0), int(z)))
        if lock and not (set(cells) & set(lock)):
            continue  # 只保留失败窗口命中的簇（窗口是该簇的锁扣或子组件坐标）
        sub.extend(cells)
        if len(sub) >= 512:
            break
    return lock, sub[:512]


def _validation_failure(report, solution=None):
    """将统一校验失败报告映射为求解器结构化失败字典（悬吊附带锁扣/子组件坐标）。"""
    errs = report.get("errors") or []
    if any("库存" in e for e in errs):
        kind = "inventory"
    elif any(k in e for e in errs for k in ("吊挂", "倾覆", "锁扣", "悬浮", "质心", "预拼")):
        kind = "suspension"
    else:
        kind = "validation"
    cells = [
        (int(m.group(1)), int(m.group(2)), int(m.group(3)))
        for e in errs[:8] for m in _COORD_RE.finditer(e)
    ]
    # 悬吊的锁扣/子组件坐标只来自校验已经算过的 suspensionWindow 与簇成员。没有坐标时不编。
    window = report.get("suspensionWindow") if kind == "suspension" else None
    if not window:
        window = None
    info = {}
    if kind == "suspension":
        lock, sub = _suspension_positions(report, solution)
        if lock or sub:
            info = {"lockCells": [list(c) for c in lock]}
            if sub:
                info["subassemblyCells"] = [list(c) for c in sub]
    return _failure(kind, "统一校验未通过：" + "；".join(errs[:3]),
                    layer=None, cells=cells[:64], window_cells=window, info=info)


def solve_with_budget(house, layers, deadline=None, rounds=None, validate_fn=None, log=print,
                      should_stop=None, border_first=False, merge_first_all=False,
                      on_progress=None, target_blocks=None, target_area=None,
                      max_area=None, min_hang_studs=1):
    """带时间与轮数预算的求解主循环：自动换铺法并通过 validate_fn 候选验收。

    border_first/merge_first_all 是 solution 空间候选（只改铺法、不改模型）用的铺法变体开关，
    默认关闭，与既有行为一致。

    max_area 显式给定时，所有常规轮次都用该「单块覆盖体素数上限」铺砖
    （None = 沿用现状：大砖优先）。它是受控细分的对外入口。

    target_blocks 给定时启用「目标块数择优」（需求 §三.5）：
      * 候选方案照旧必须通过统一校验；只有都合格时才用块数偏差做选择依据；
      * 由几何体量与目标块数反推「目标单块面积」，首轮之后立刻做一次定向重铺，
        让候选直接落在目标区间附近（省掉长时间盲搜，命中更准）；
      * 首个合格方案落在目标区间 [0.70N, 1.30N] 内时立即返回（不额外花时间）；
      * 不在区间内则保留该方案继续找更接近的候选，绝不因为后续搜索而丢掉可交付方案；
      * 全部搜索都在原有 deadline 内完成，不额外延长预算（需求 §三.5：避免后续搜索
        超时导致原本可交付的任务失败）；
      * 1×1 碎砖占比超过上限的候选不计入合格解（禁止机械拆分大砖凑数）。
    """
    if rounds is None:
        rounds = ROUNDS + CROSS_SEAM_ROUNDS
    reuse = None
    last_reuse_layer = -1
    last_failure = None
    used_rounds = 0
    best_sol = None      # 已通过统一校验的候选（保留，绝不丢弃）
    best_dist = None     # 到目标块数区间的距离（越小越好）
    best_meta = None
    refine_deadline = None
    plan_area = _target_area(house, target_blocks, target_area)
    plan_caps = _cap_chain(plan_area)
    targeted_done = False
    for r in range(rounds):
        used_rounds = r + 1
        if should_stop is not None and should_stop():
            raise TilerCancelled()
        if deadline is not None and time.monotonic() >= deadline:
            break
        # 受控细分：只在有目标块数且已进入后半段轮次时收紧单块上限
        round_max_area = max_area
        round_deadline = deadline
        # 受控细分上限只在「已有通过统一校验的候选」时启用：没有合格解时收紧上限并设
        # refine_deadline 会提前截断搜索，把预算内可解误报成 disconnected（M09 实测 32.5s/60s
        # 就停、剩 27s 未用）。没有 best_sol 时继续按完整 deadline 搜索。
        if target_blocks and r >= ROUNDS and best_sol is not None:
            round_max_area = REFINE_MAX_BRICK_AREA
            if refine_deadline is None:
                remain = (deadline - time.monotonic()) if deadline is not None else REFINE_EXTRA_S
                refine_deadline = time.monotonic() + max(0.0, min(REFINE_EXTRA_S, remain))
            round_deadline = refine_deadline
            if time.monotonic() >= refine_deadline:
                log("[tiler] 受控细分时间上限用尽，停止追加候选")
                break
        solution, failure = _attempt(
            house, layers, seed=r,
            merge_first=(True if (r >= ROUNDS or merge_first_all) else None),
            deadline=round_deadline, reuse=reuse, should_stop=should_stop, log=log,
            border_first=border_first, on_progress=on_progress,
            round_index=r + 1, round_total=rounds, max_area=round_max_area,
            min_hang_studs=min_hang_studs,
        )
        if solution is not None:
            if validate_fn is not None:
                report = validate_fn(house, solution)
                if report.get("ok"):
                    solution["validation"] = report
                    solution["attempts"] = used_rounds
                    # 1×1 碎砖占比：按需求 §三.5「记录…异常增长必须说明用途」留证。
                    # 普通候选不因碎砖被否（细部结构本来就可能需要小砖）；
                    # 只有「为了凑块数而做的定向细分」才受上限约束（见下方定向重铺）。
                    unit_v = _unit_ratio_violation(solution)
                    if unit_v is not None:
                        solution["unitRatioCheck"] = unit_v["detail"]
                    dist = _target_distance(solution, target_blocks)
                    if dist is None:
                        # 没有目标块数：沿用既有行为——首个合格候选立即返回
                        return solution, None
                    if dist <= 0:
                        # 已落在目标区间：立即返回，不额外花时间
                        solution["targetSelection"] = {"round": used_rounds,
                                                      "bricks": len(solution.get("steps") or []),
                                                      "distance": 0.0, "inBand": True}
                        return solution, None
                    if best_dist is None or dist < best_dist:
                        best_dist = dist
                        best_sol = solution
                        best_meta = {"round": used_rounds,
                                     "bricks": len(solution.get("steps") or []),
                                     "distance": round(dist, 4), "inBand": False}
                        log(f"[tiler] 第 {r + 1}/{rounds} 轮候选已通过统一校验但未落在目标块数"
                            f"区间（{best_meta['bricks']} 块），暂留并继续找更接近的候选")
                    # 定向重铺：按目标单块面积依次试相邻档位，让块数直接靠近目标区间
                    # （不必盲搜多轮，也不延长预算）。定向细分得到的候选必须满足
                    # 1×1 碎砖上限——那才是「为凑块数机械拆砖」的高风险路径。
                    if target_blocks and not targeted_done and plan_caps:
                        targeted_done = True
                        for cap in plan_caps:
                            if deadline is not None and time.monotonic() >= deadline:
                                break
                            alt, alt_fail = _attempt(
                                house, layers, seed=r * 1000 + cap,
                                merge_first=True,
                                deadline=round_deadline, reuse=None,
                                should_stop=should_stop, log=log,
                                border_first=border_first, on_progress=on_progress,
                                round_index=r + 1, round_total=rounds, max_area=cap,
                                min_hang_studs=min_hang_studs,
                            )
                            if alt is None:
                                log(f"[tiler] 目标块数定向重铺（单块上限 {cap} 格）失败"
                                    f"（{(alt_fail or {}).get('kind')}），尝试下一档")
                                continue
                            alt_report = validate_fn(house, alt)
                            if not alt_report.get("ok"):
                                log(f"[tiler] 目标块数定向重铺（单块上限 {cap} 格）"
                                    f"未通过统一校验，尝试下一档")
                                continue
                            alt_unit = _unit_ratio_violation(alt)
                            if alt_unit is not None:
                                log(f"[tiler] 目标块数定向重铺（单块上限 {cap} 格）"
                                    f"1×1 碎砖占比 "
                                    f"{alt_unit['detail']['unitRatio']:.1%} 超限，不采用")
                                continue
                            alt["validation"] = alt_report
                            alt["attempts"] = used_rounds
                            alt_dist = _target_distance(alt, target_blocks)
                            if alt_dist is None:
                                break
                            log(f"[tiler] 目标块数定向重铺（单块上限 {cap} 格）："
                                f"{len(alt.get('steps') or [])} 块，区间距离 {round(alt_dist, 4)}")
                            if alt_dist <= 0:
                                alt["targetSelection"] = {
                                    "round": used_rounds, "targeted": True,
                                    "maxBrickArea": cap,
                                    "bricks": len(alt.get("steps") or []),
                                    "distance": 0.0, "inBand": True,
                                }
                                return alt, None
                            if best_dist is None or alt_dist < best_dist:
                                best_dist = alt_dist
                                best_sol = alt
                                best_meta = {
                                    "round": used_rounds, "targeted": True,
                                    "maxBrickArea": cap,
                                    "bricks": len(alt.get("steps") or []),
                                    "distance": round(alt_dist, 4), "inBand": False,
                                }
                    reuse = None  # 继续找时整模重铺，不复用旧快照
                    continue
                failure = _validation_failure(report, solution)
                log(f"[tiler] 第 {r + 1}/{rounds} 轮候选未通过统一校验（{failure['kind']}）")
            else:
                solution["attempts"] = used_rounds
                return solution, None
        else:
            log(f"[tiler] 第 {r + 1}/{rounds} 轮失败（{failure['kind']}）：{failure['message'][:200]}")
        last_failure = dict(failure)
        offer = failure.get("offer")
        if offer and failure["kind"] != "internal" and offer.get("layer", 0) > last_reuse_layer:
            reuse = offer
            last_reuse_layer = offer["layer"]
        else:
            reuse = None
        if failure["kind"] == "internal":
            if best_sol is not None:
                return _finish_best(best_sol, best_meta, used_rounds, log)
            return None, last_failure
    if best_sol is not None:
        return _finish_best(best_sol, best_meta, used_rounds, log)
    # 悬吊单锁扣兜底（第四轮）：默认铺法允许吊挂砖只咬 1 个上方凸点，最后被统一校验
    # 判 suspension（M12 三桅船、M20 航天飞机实测）。仅在原铺法已失败且错误为悬吊时，
    # 在同一 deadline 内按「吊挂砖至少 2 个上方咬合凸点」严格重铺一次；默认不改，
    # 避免把原本可通过的案例（M06 小树）反而变成悬吊失败。
    if (last_failure is not None and last_failure.get("kind") == "suspension"
            and int(min_hang_studs or 1) < 2
            and (deadline is None or time.monotonic() < deadline - 1.0)):
        log("[tiler] 悬吊单锁扣失败：同一预算内按严格吊挂（≥2 个上方咬合凸点）重试")
        strict_used = 0
        # 目标块数已知时按目标单块面积阶梯选砖（M20 高保真 cap=4 → 310/320 块；
        # M12 快速 cap=4/6 铺不满，cap=8 → 192/260 块，均直接落进目标区间）。
        strict_caps = [max_area] if max_area is not None else [None]
        if target_blocks:
            _plan_area = _target_area(house, target_blocks, target_area)
            _caps = _cap_chain(_plan_area)
            if _caps:
                strict_caps = list(_caps)
        strict_best = None
        strict_best_meta = None
        for r in range(min(ROUNDS, 4)):
            if strict_best is not None and strict_best_meta and strict_best_meta.get("inBand"):
                break
            if should_stop is not None and should_stop():
                raise TilerCancelled()
            if deadline is not None and time.monotonic() >= deadline:
                break
            cap = strict_caps[r % len(strict_caps)]
            strict_used += 1
            solution, failure = _attempt(
                house, layers, seed=100 + (r // len(strict_caps)) * 2, merge_first=None,
                deadline=deadline, reuse=None, should_stop=should_stop, log=log,
                border_first=border_first, on_progress=on_progress,
                round_index=r + 1, round_total=ROUNDS, max_area=cap,
                min_hang_studs=2,
            )
            if solution is not None and validate_fn is not None:
                report = validate_fn(house, solution)
                if not report.get("ok"):
                    failure = _validation_failure(report, solution)
                    solution = None
                else:
                    solution["validation"] = report
                    solution["attempts"] = used_rounds + strict_used
                    solution["strictHangRetry"] = {"rounds": strict_used,
                                                   "minHangStuds": 2, "maxBrickArea": cap}
                    dist = _target_distance(solution, target_blocks)
                    if dist is None or dist <= 0:
                        if dist is not None:
                            solution["targetSelection"] = {
                                "round": used_rounds + strict_used,
                                "strictHangRetry": True, "maxBrickArea": cap,
                                "bricks": len(solution.get("steps") or []),
                                "distance": 0.0, "inBand": True,
                            }
                        return solution, None
                    meta = {"round": used_rounds + strict_used, "strictHangRetry": True,
                            "maxBrickArea": cap,
                            "bricks": len(solution.get("steps") or []),
                            "distance": round(dist, 4), "inBand": False}
                    if strict_best_meta is None or dist < strict_best_meta["distance"]:
                        strict_best, strict_best_meta = solution, meta
            elif solution is not None:
                solution["attempts"] = used_rounds + strict_used
                return solution, None
            if failure is not None:
                last_failure = dict(failure)
            log(f"[tiler] 严格吊挂第 {strict_used} 次（cap={cap}）未成功："
                f"{(failure or {}).get('kind')}")
        if strict_best is not None:
            strict_best["targetSelection"] = strict_best_meta
            return strict_best, None
    if last_failure is None:
        last_failure = _failure("coverage", "求解预算内未找到有效铺法")
    last_failure = dict(last_failure, rounds=used_rounds)
    if deadline is not None and time.monotonic() >= deadline:
        last_failure["budget_exhausted"] = True
    return None, last_failure


def _target_area(house, target_blocks, target_area=None):
    """目标单块面积（体素/块）：由几何体量与目标块数反推。

    target_area 显式给出时优先；否则用模型实体格数 ÷ 目标块数。
    """
    try:
        from . import scale_plan
        if target_area:
            return float(target_area)
        n = scale_plan._as_int(target_blocks)
        if not n or n <= 0:
            return None
        voxels = int((house or {}).get("totalVoxels") or 0)
        if not voxels:
            voxels = sum(len(L.get("rows") or []) and sum(
                1 for row in (L.get("rows") or []) if isinstance(row, str)
                for ch in row if ch not in (" ", ".", "\u3000", "0"))
                for L in (house.get("layers") or []))
        if voxels <= 0:
            return None
        return voxels / float(n)
    except Exception:  # noqa: BLE001
        return None


def _cap_for_area(area):
    """按目标单块面积选「单块覆盖体素数上限」；返回 None 表示用默认（大砖优先）。

    阶梯按上限从小到大给出实测平均单块面积；取平均面积最接近目标值的一档
    （同距时取更大的上限：块数更少、结构更稳）。
    """
    try:
        if not area or area <= 0:
            return None
        best = None
        best_gap = None
        for cap, avg in sorted(BRICK_AREA_LADDER, key=lambda t: t[0]):
            gap = abs(avg - area)
            if best_gap is None or gap <= best_gap + 1e-9:
                best, best_gap = cap, gap
            else:
                break
        return best
    except Exception:  # noqa: BLE001
        return None


def _cap_chain(area, limit=3):
    """按目标单块面积给出「单块覆盖体素数上限」的尝试顺序。

    第一档取平均单块面积最接近目标值的一档；随后依次试更细的档位（块数更多）
    与更粗的档位（块数更少）。相邻档位能覆盖「最接近的那一档恰好铺不满」的情况
    （历史实测里 M16 高保真就是 cap=12 铺不满、cap=6 才落进区间）。
    """
    try:
        if not area or area <= 0:
            return []
        ladder = sorted(BRICK_AREA_LADDER, key=lambda t: t[0])
        best = _cap_for_area(area)
        if best is None:
            return []
        caps = [c for c, _ in ladder]
        idx = caps.index(best)
        finer = list(reversed(caps[:idx]))          # 更小的上限 → 更多块
        coarser = caps[idx + 1:]                    # 更大的上限 → 更少块
        chain = [best] + finer + coarser
        return [c for c in chain if c < DEFAULT_MAX_BRICK_AREA][:limit]
    except Exception:  # noqa: BLE001
        return []


def _unit_ratio_violation(solution):
    """1×1 碎砖占比超限的违规条目（None = 合规）。"""
    try:
        from . import scale_plan
        return scale_plan.unit_ratio_violation(solution)
    except Exception:  # noqa: BLE001
        return None


def _target_distance(solution, target_blocks):
    """候选方案到目标块数区间的距离；没有目标块数时返回 None（沿用既有行为）。"""
    if not target_blocks:
        return None
    from . import scale_plan
    bricks = len((solution or {}).get("steps") or [])
    return scale_plan.band_distance(bricks, target_blocks)


def _finish_best(best_sol, best_meta, used_rounds, log=print):
    """返回择优后的合格方案（保留方案与择优依据，不丢可交付结果）。"""
    best_sol = dict(best_sol)
    best_sol["attempts"] = used_rounds
    if best_meta:
        best_sol["targetSelection"] = best_meta
        log(f"[tiler] 目标块数择优：返回第 {best_meta.get('round')} 轮候选"
            f"（{best_meta.get('bricks')} 块，区间距离 {best_meta.get('distance')}）")
    return best_sol, None
