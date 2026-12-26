# ============================================================
# 工作包 B：结构候选完整验收
#
# 本模块是 workflow_phases.try_structural_candidates 的实现体：
#   1. 结构失败信息补全：disconnected/connectivity 给组件界面格、两侧组件摘要、
#      可连接邻域；suspension 只搬运校验已算出的锁扣与子组件坐标，没有就不编；
#   2. allowedCells 按「到最近可靠支撑的距离」有界扩展（默认不整模放开）；
#   3. 候选框架：模型空间候选（逐格补丁）与 solution 空间候选（只改铺法）分开；
#      候选在副本执行，编译/绑定/核心/门禁/预检不得退化；class2 必须真实调用求解器
#      并通过统一校验才算救回；候选数/求解时间/取消语义有上限并记录。
# support 稳定原因码（A.3.5）在 support_reasons.py，本模块按原因码分流候选。
# 依赖方向：顶层只依赖 geometry/parts_library/support_reasons，其余模块延迟导入。
# ============================================================
import os
import re
import time

from .geometry import solid_cells_of_model
from .tiler_repair import analyze_disconnected
from .support_reasons import (REASON_BRICK, REASON_COLOR, REASON_GROUND,
                              REASON_SLOPE_ROOT)

# 候选数与时间上限：候选数、单次求解时间、总候选时间都有硬上限（防候选爆炸/取消失效）。
MAX_MODEL_CANDIDATES = 3
# 覆盖失败按「候选锚点逐个试」搜索（M06 25 格 y=0 层只有个别锚点可行），最多试 24 个。
MAX_COVERAGE_CANDIDATES = 24
MAX_ADDED_CELLS = 160
# 求解预算（2026-12-19 第四轮）：真实失败里大量「候选已改善/可解，但 15s 不够用」被误拒
# （M14 高保真断连、M12/M20 悬吊候选全落 solve_timeout）。候选求解单次放宽到 45s、
# 总预算 90s，仍受全局 hard_deadline 约束；只在原有失败路径上追加，不影响成功任务耗时。
MAX_CANDIDATE_SOLVE_S = 45.0
MAX_TOTAL_CANDIDATE_S = 90.0
# 模型空间候选在 class2 只改桥接/锚点：允许「部分进展」提交并回主循环重求解的最大次数
# （每次必须让游离零件数严格下降或把失败类型推进到下一类，避免原地打转）。
MAX_MODEL_COMMITS = 4
# solution 空间候选只改铺法：整轮开启跨缝合并优先 / 只开合并优先（不产生模型补丁）。
SOLUTION_VARIANTS = ({"border_first": True, "merge_first_all": True},
                     {"merge_first_all": True})


# ---------- 候选生成（模型空间） ----------

def _failure_cells(failure):
    """失败的全量窗口优先，退回提示格；统一成 (x, y, z) 元组。"""
    raw = (failure or {}).get("window_cells")
    if raw is None:
        raw = (failure or {}).get("cells") or []
    out, seen = [], set()
    for c in raw:
        if isinstance(c, (list, tuple)) and len(c) == 3:
            cell = (int(c[0]), int(c[1]), int(c[2]))
            if cell not in seen:
                seen.add(cell)
                out.append(cell)
    return out


def generate_model_candidates(model, failure, parts_norm=None, assignment=None,
                              default_part=None):
    """按失败类型与 support 原因码分流生成模型空间候选（只新增实体格，不删格）。

    support：对可修复原因码（斜坡根部/普通砖块/接地不可达）在错误格正下方补接地支撑柱；
             颜色碎片与反斜坡奇偶不生成几何候选（需要换色/改段长，交给模型修订）。
    disconnected/connectivity：在组件界面格正上方空位补跨缝桥接格。
    suspension：在锁扣凸点正上方空位补加宽咬合面（只加宽，不改吊挂形状）。
    """
    kind = (failure or {}).get("kind")
    solid = solid_cells_of_model(model)
    grid = model.get("grid") or {}
    width, depth = int(grid.get("w") or 0), int(grid.get("d") or 0)
    n_layers = len(model.get("layers") or [])
    out = []
    if kind == "support":
        info = (failure or {}).get("info") or {}
        reasons = info.get("supportReasons")
        if not reasons:
            from .agent import support_reasons_for_cells
            reasons = support_reasons_for_cells(model, _failure_cells(failure)) or {}
        # color_fragment 的根因同属「悬挑格下方没有可承托实体」：补接地支撑柱后该格可自撑，
        # 1×1 同色砖即可铺；ground_reachability 同理。只补空列、不改已有几何/弧度/颜色。
        codes = [c for c in (REASON_SLOPE_ROOT, REASON_BRICK, REASON_COLOR, REASON_GROUND)
                 if c in reasons]
        if codes:
            adds, seen = [], set()
            for code in codes:
                for raw in reasons[code].get("cells") or []:
                    x, y, z = int(raw[0]), int(raw[1]), int(raw[2])
                    if (x, y, z) not in solid:
                        continue
                    column, yy = [], y - 1
                    while yy >= 0 and (x, yy, z) not in solid:
                        column.append((x, yy, z))
                        yy -= 1
                    part = (assignment or {}).get((x, y, z)) or default_part
                    for cell in column:
                        if cell in seen:
                            continue
                        seen.add(cell)
                        adds.append({"cell": cell, "part": part, "reasonCode": code})
                        if len(adds) >= MAX_ADDED_CELLS:
                            break
                    if len(adds) >= MAX_ADDED_CELLS:
                        break
                if len(adds) >= MAX_ADDED_CELLS:
                    break
            if adds:
                out.append({"space": "model", "family": "support_column", "adds": adds,
                            "description": f"按原因码 {codes} 在 {len(adds)} 个无支撑格正下方补接地支撑柱"})
    elif kind in ("disconnected", "connectivity"):
        info = (failure or {}).get("info") or {}
        if not info.get("connectableCells"):
            info = analyze_disconnected(
                model, (failure or {}).get("window_cells") or (failure or {}).get("cells")) or {}
        adds = []
        for raw in info.get("connectableCells") or []:
            cell = (int(raw[0]), int(raw[1]), int(raw[2]))
            if cell in solid or not (0 <= cell[1] < n_layers):
                continue
            # 跨缝桥接格优先归到它正下方承托格所属部位（该砖压在谁上面就归谁），
            # 否则集中塞进 default_part 容易把大部位的门禁轮廓撑坏（M01 第二轮
            # gate_regressed 的主因）；下方无归属时回退默认部位。
            owner = (assignment or {}).get((cell[0], cell[1] - 1, cell[2]))
            adds.append({"cell": cell, "part": owner or default_part, "reasonCode": None})
            if len(adds) >= MAX_ADDED_CELLS:
                break
        if adds:
            out.append({"space": "model", "family": "interface_bridge", "adds": adds,
                        "description": f"在组件界面格上方补 {len(adds)} 格跨缝桥接"})
    elif kind == "suspension":
        info = (failure or {}).get("info") or {}
        locks = info.get("lockCells") or (failure or {}).get("window_cells") or []
        # 首选：把吊挂核心砖从下方接地（在锁扣格正下方补支撑柱，直到底部已有实体），
        # 让该簇不再进入「顶部悬吊」判定。M12 三桅船、M20 航天飞机实测 3–4 格即可救回。
        ground, seen_g = [], set()
        for raw in locks:
            x, y, z = int(raw[0]), int(raw[1]), int(raw[2])
            owner = (assignment or {}).get((x, y, z)) or default_part
            yy = y - 1
            while yy >= 0 and (x, yy, z) not in solid:
                cell = (x, yy, z)
                if cell not in seen_g:
                    seen_g.add(cell)
                    ground.append({"cell": cell, "part": owner, "reasonCode": "ground_hanging"})
                yy -= 1
                if len(ground) >= MAX_ADDED_CELLS:
                    break
            if len(ground) >= MAX_ADDED_CELLS:
                break
        if ground:
            out.append({"space": "model", "family": "ground_hanging", "adds": ground,
                        "description": f"在悬吊锁扣格 {len(locks)} 处正下方补接地支撑柱 "
                                       f"{len(ground)} 格，让吊挂核心砖改为落地承托"})
        # 兼容回退：锁扣格正下方已有实体/无法补柱时，尝试加宽咬合面
        adds, seen = [], set()
        for raw in locks:
            x, y, z = int(raw[0]), int(raw[1]), int(raw[2])
            for dx, dz in ((0, 0), (1, 0), (-1, 0), (0, 1), (0, -1)):
                cell = (x + dx, y + 1, z + dz)
                if (0 <= cell[0] < width and 0 <= cell[2] < depth
                        and 0 <= cell[1] < n_layers and cell not in solid and cell not in seen):
                    seen.add(cell)
                    adds.append({"cell": cell, "part": default_part, "reasonCode": None})
                    if len(adds) >= MAX_ADDED_CELLS:
                        break
            if len(adds) >= MAX_ADDED_CELLS:
                break
        if adds:
            out.append({"space": "model", "family": "lock_widen", "adds": adds,
                        "description": f"在锁扣凸点上方补 {len(adds)} 格加宽咬合面"})
    elif kind == "coverage":
        # 覆盖失败：逐格尝试在上层（y+1）补一个锚点/连接格，给铺砖器更多可承托放置。
        # M06 小树 y=0 的 25 格根盘只有个别锚点（实测 (2,4)）能让精确覆盖可解。
        fy = (failure or {}).get("layer")
        if isinstance(fy, int) and 0 <= fy + 1 < n_layers and 0 <= fy < n_layers:
            below_typed = {}
            for L in model.get("layers") or []:
                if L.get("y") == fy:
                    for z, row in enumerate(L.get("rows") or []):
                        for x, ch in enumerate(row):
                            if ch != ".":
                                below_typed[(x, z)] = ch
            coords = sorted(below_typed)
            # 优先试内部/有上方空位且不是边角的格子，保持确定性顺序
            for (x, z) in coords[:MAX_COVERAGE_CANDIDATES]:
                cell = (x, fy + 1, z)
                if cell in solid:
                    continue
                owner = (assignment or {}).get((x, fy, z)) or default_part
                out.append({"space": "model", "family": "coverage_anchor",
                            "adds": [{"cell": cell, "part": owner, "reasonCode": "coverage_anchor"}],
                            "description": f"在 y={fy} 失败层上方 (x={x},z={z}) 补 1 格锚点"})
            if out:
                return out[:MAX_COVERAGE_CANDIDATES]
    return out[:MAX_MODEL_CANDIDATES]


# ---------- 候选验收（编译/绑定/核心/门禁/预检） ----------

def _new_cell_color(model, y, x, z):
    """新增实体格的颜色名：正上方被支撑格 → 同层邻格 → 正下方列 → 层色 → 主色。

    第四轮：优先取「正上方被修复错误格」的颜色（支撑柱/桥接格与它要承托的格同色），
    避免补柱取邻格异色把剩余错误格推成新的 color_fragment（M13 r003）。
    """
    from .parts_library import voxel_color_map
    layers = model.get("layers") or []
    if not (0 <= y < len(layers)):
        return None
    layer = layers[y]
    cmap = voxel_color_map(layer.get("rows") or [], layer.get("colorRows"), layer.get("color")) or {}
    if y + 1 < len(layers):
        upper = layers[y + 1]
        up_map = voxel_color_map(upper.get("rows") or [], upper.get("colorRows"),
                                 upper.get("color")) or {}
        if up_map.get((x, z)):
            return up_map.get((x, z))
    for cand in ((x, z), (x, z - 1), (x, z + 1), (x - 1, z), (x + 1, z)):
        if cmap.get(cand):
            return cmap[cand]
    for yy in range(y - 1, -1, -1):
        lower = layers[yy]
        cm = voxel_color_map(lower.get("rows") or [], lower.get("colorRows"), lower.get("color")) or {}
        if cm.get((x, z)):
            return cm[(x, z)]
    if layer.get("color"):
        return layer["color"]
    names = [name for name in cmap.values() if name]
    if names:
        return max(set(names), key=names.count)  # 逐体素配色层：新增格用该层主色
    return None


def build_model_candidate(model, parts_norm, assignment, default_part, frozen, candidate):
    """把模型空间候选应用到副本，依次跑编译/绑定/核心/门禁/预检。

    返回 (built|None, reasons)。built = {"model","parts","assignment","gateErrors","precheck"}；
    编译/绑定/核心硬失败返回 None 与原因；门禁/预检结果留给调用方比较是否退化。
    """
    from . import design_contract as dc, part_binding as pb, part_gate as pg
    from .agent import model_plan, precheck_details, validate_design_syntax
    plan = model_plan(model)
    edits = []
    for item in candidate.get("adds") or []:
        x, y, z = item["cell"]
        edit = {"x": x, "y": y, "z": z, "voxel": "#"}
        if item.get("part"):
            edit["part"] = item["part"]
        color = _new_cell_color(model, y, x, z)
        if color:
            edit["color"] = color
        edits.append(edit)
    errs, new_layers = dc.apply_edits(plan["layers"], edits)
    if errs:
        return None, ["编译失败：" + errs[0]]
    errs, new_model, _warns = validate_design_syntax(
        {"name": plan["name"], "slug": plan["slug"], "notes": plan["notes"],
         "features": plan["features"], "layers": new_layers}, require_layer_color=False)
    if errs:
        return None, ["编译失败：" + errs[0]]
    new_solid = solid_cells_of_model(new_model)
    new_assign = {c: pid for c, pid in (assignment or {}).items() if c in new_solid}
    for item in candidate.get("adds") or []:
        new_assign[item["cell"]] = item.get("part") or default_part
    frozen_map = None
    if frozen is not None:
        frozen_map = {p["id"]: set(p.get("core_cells") or set())
                      for p in parts_norm if p.get("required")}
    berrs, bound = pb.rebuild_parts(parts_norm, new_assign, new_model, frozen=frozen_map)
    if berrs:
        return None, ["绑定失败：" + berrs[0]]
    gate_errors, _cells = pg.check_parts(new_model, bound["parts"])
    return {"model": new_model, "parts": bound["parts"], "assignment": bound["assign"],
            "bindingErrors": [], "gateErrors": list(gate_errors),
            "precheck": precheck_details(new_model)}, []


def baseline_checks(model, parts_norm):
    """当前有效稿的检查基线：绑定、门禁、预检（判断候选是否让已通过的检查重新失败）。"""
    from . import part_binding as pb, part_gate as pg
    from .agent import precheck_details
    berrs = pb.parts_binding_errors(parts_norm, model)
    gate_errors, _cells = pg.check_parts(model, parts_norm)
    return {"bindingErrors": list(berrs), "gateErrors": list(gate_errors),
            "precheck": precheck_details(model)}


def _regressions(base, built):
    """已通过的检查不得重新失败：绑定/门禁/预检新增错误一律拒绝。"""
    reasons = []
    if not base["bindingErrors"] and built["bindingErrors"]:
        reasons.append("binding_regressed")
    if [e for e in built["gateErrors"] if e not in base["gateErrors"]]:
        reasons.append("gate_regressed")
    base_cells = {tuple(c) for c in (base["precheck"].get("error_cells") or [])}
    if any(tuple(c) not in base_cells for c in (built["precheck"].get("error_cells") or [])):
        reasons.append("precheck_new_cells:" + str(built["precheck"].get("kind")))
    return reasons


def evaluate_model_candidate(model, parts_norm, assignment, default_part, frozen, candidate, base):
    """模型空间候选验收：编译/绑定/核心/门禁不得退化，预检立即重跑。

    预检仍有错误→precheck_still_failing（只记中间改善，不算接受）；出现基线没有的新错误格
    →precheck_new_cells（已通过的检查重新失败，拒绝）。
    """
    built, reasons = build_model_candidate(model, parts_norm, assignment, default_part,
                                           frozen, candidate)
    if built is None:
        return None, reasons
    reasons = _regressions(base, built)
    if reasons:
        return None, reasons
    if built["precheck"].get("errors"):
        return None, ["precheck_still_failing"]
    return built, []


# ---------- 候选编排（workflow_phases.try_structural_candidates 实现体） ----------

def candidates_enabled():
    """LEGOGOD_STRUCT_CANDIDATES=on|off，默认 on；关闭时与原行为完全一致。"""
    raw = os.environ.get("LEGOGOD_STRUCT_CANDIDATES", "on").strip().lower()
    return raw not in ("off", "0", "false", "no")


def _now():
    return time.monotonic()


def _emit(chain, kind, text, meta=None):
    emit = getattr(chain, "emit", None)
    if callable(emit):
        try:
            emit(kind, text, meta) if meta else emit(kind, text)
        except Exception:  # noqa: BLE001 - 日志失败不得改变候选判定
            pass


def _state(chain):
    """chain.structural_candidates 累计器：{attempted, accepted, rejected, results}。"""
    state = getattr(chain, "structural_candidates", None)
    if not isinstance(state, dict) or not isinstance(state.get("results"), list):
        state = {"attempted": 0, "accepted": 0, "rejected": 0, "results": []}
        try:
            setattr(chain, "structural_candidates", state)
        except Exception:  # noqa: BLE001
            return {"attempted": 0, "accepted": 0, "rejected": 0, "results": []}
    state["attempted"] = len(state["results"])
    state["accepted"] = int(state.get("accepted") or 0)
    state["rejected"] = int(state.get("rejected") or 0)
    return state


def _record(state, cls, failure, space, family, outcome, reason, elapsed):
    """记一次候选尝试结果（接受数/拒绝数与修订调用数分开记录）。"""
    item = {"cls": cls, "kind": (failure or {}).get("kind"), "space": space,
            "family": family, "outcome": outcome, "reason": reason,
            "elapsedS": round(float(elapsed), 2)}
    state["results"].append(item)
    state["attempted"] = len(state["results"])
    if outcome == "accepted":
        state["accepted"] += 1
    elif outcome == "rejected":
        state["rejected"] += 1
    return item


def _candidate_deadline(chain):
    now = _now()
    deadline = now + MAX_TOTAL_CANDIDATE_S
    hard = getattr(chain, "hard_deadline", None)
    if isinstance(hard, (int, float)):
        deadline = min(deadline, hard - 30.0)
    return deadline


def _should_stop(chain):
    cancel = getattr(chain, "cancel", None)
    is_set = getattr(cancel, "is_set", None)
    return is_set if callable(is_set) else (lambda: False)


def _raise_cancel(chain):
    check = getattr(chain, "check_cancel", None)
    if callable(check):
        check()  # 正常会抛 CancelledError，由主链统一转取消
    from .tiler import TilerCancelled
    raise TilerCancelled()


def _target_blocks_for(chain):
    """目标块数 N（仅在目标规模开关开启时参与求解择优；失败返回 None）。"""
    try:
        from . import scale_detail
        if not scale_detail.enabled(chain):
            return None
        return scale_detail.target_blocks_for(chain)
    except Exception:  # noqa: BLE001 - 目标解析失败不得影响候选求解
        return None


def _solve(chain, model, deadline, variant=None, budget_s=None):
    """真实调用求解器（带预算/取消），返回 (sol|None, reason)。"""
    sol, reason, _fail = _solve_ex(chain, model, deadline, variant=variant, budget_s=budget_s)
    return sol, reason


def _solve_ex(chain, model, deadline, variant=None, budget_s=None):
    """同 _solve，额外返回求解失败对象（供部分进展判断读取游离零件数）。"""
    from . import tiler
    from .validate import validate_solution
    solve_fn = getattr(chain, "solve_fn", None) or tiler.solve_with_budget
    end = min(deadline, _now() + (MAX_CANDIDATE_SOLVE_S if budget_s is None else float(budget_s)))
    if end <= _now():
        return None, "solve_timeout", None
    kwargs = {"deadline": end, "validate_fn": validate_solution,
              "log": lambda s: _emit(chain, "solver", s),
              "should_stop": _should_stop(chain),
              "on_progress": lambda info: _emit(chain, "progress", "", dict(info or {}))}
    target_blocks = _target_blocks_for(chain)
    if target_blocks is not None:
        kwargs["target_blocks"] = target_blocks
    if variant and solve_fn is tiler.solve_with_budget:
        kwargs.update(variant)
    layers = sorted(model.get("layers") or [], key=lambda item: item["y"])
    try:
        sol, fail = solve_fn(model, layers, **kwargs)
    except tiler.TilerCancelled:
        _raise_cancel(chain)
        return None, "cancelled", None
    if sol is not None:
        if (sol.get("validation") or {}).get("ok"):
            return sol, None, None
        return None, "solution_unvalidated", None
    message = str((fail or {}).get("message") or "")
    if (fail or {}).get("budget_exhausted") or "预算" in message:
        return None, "solve_timeout", fail
    return None, "solve_failed:" + str((fail or {}).get("kind") or "unknown"), fail


def _loose_bricks(failure):
    """游离零件块数（结构交付性进展度量）：优先取 tiler 写入的 looseBrickCount。"""
    info = (failure or {}).get("info") if isinstance(failure, dict) else None
    if isinstance(info, dict) and isinstance(info.get("looseBrickCount"), int):
        return info.get("looseBrickCount")
    msg = str((failure or {}).get("message") or "")
    m = re.search(r"共\s*(\d+)\s*块零件", msg)
    if m:
        try:
            return int(m.group(1))
        except ValueError:
            return None
    return None


def _scale_violations(chain, model, parts=None, assignment=None):
    """候选模型的目标规模校验（体量上限/比例护栏/关键部位配额）。

    返回 (violations, checked)：开关关闭、无目标或校验异常时 violations 为空、
    checked 为 False（表示本次未做规模判定，不阻断候选验收）。
    """
    try:
        from . import scale_detail
        if not scale_detail.enabled(chain):
            return [], False
        violations, _result = scale_detail.evaluate_candidate(
            chain, model, stage="structure_candidate", parts=parts,
            assignment=assignment)
        if violations is None:
            return [], False
        return list(violations), True
    except Exception as exc:  # noqa: BLE001 - 规模校验异常按不通过处理（fail-closed）
        # 无法确认体量合规时不得放行候选（与 scale_detail.evaluate_candidate 的
        # fail-closed 语义一致）：否则校验器自身故障会变成绕过体量上限的旁路。
        return [{"kind": "scale_error",
                 "message": f"规模校验异常，无法确认体量合规：{exc}"}], True


def _commit_model(chain, built, note):
    """模型空间候选接受后写入链状态：递增版本并保存设计产物（修订只增不减）。"""
    layers = []
    for layer in built["model"].get("layers") or []:
        module = layer.get("module")
        layers.append({"module": module[0] if isinstance(module, (list, tuple)) and module
                       else (module or "层"),
                       "color": layer.get("color"), "rows": list(layer["rows"]),
                       "colorRows": list(layer["colorRows"]) if layer.get("colorRows") else None})
    chain.layers = layers
    chain.model = built["model"]
    chain.assignment = built["assignment"]
    chain.parts_norm = built["parts"]
    if getattr(chain, "track", None) == "ops":
        chain.ops = None
    record_parts = getattr(chain, "_record_parts", None)
    if callable(record_parts):
        record_parts()
    version = getattr(chain, "_version_design", None)
    if callable(version):
        version(note=note)
    else:
        chain.revision = int(getattr(chain, "revision", 0) or 0) + 1


def _largest_part(parts_norm):
    if not parts_norm:
        return None
    return max(parts_norm, key=lambda p: len(p.get("cells") or []))["id"]


def try_candidates(chain, cls, failure):
    """结构候选入口（契约见 workflow_phases.try_structural_candidates）。

    返回 None=未接受（调用方走原修订）；{"accepted":True,"sol":sol}=solution 空间已救回且
    统一校验通过（调用方直接 finish_success）；{"accepted":True,"model_changed":True}=
    模型空间候选已应用且 class1 预检通过（调用方继续循环重求解）。
    """
    if not candidates_enabled():
        return None
    state = _state(chain)
    model = getattr(chain, "model", None)
    parts_norm = getattr(chain, "parts_norm", None)
    kind = (failure or {}).get("kind")
    if model is None or not parts_norm:
        _record(state, cls, failure, None, None, "rejected", "no_model", 0.0)
        return None
    if kind not in ("support", "connectivity", "disconnected", "suspension", "coverage"):
        _record(state, cls, failure, None, None, "rejected", "unsupported_kind", 0.0)
        return None
    partial_done = int(state.get("modelCommits") or 0)
    if partial_done >= MAX_MODEL_COMMITS and kind in ("disconnected", "connectivity"):
        _record(state, cls, failure, None, None, "rejected", "commit_budget_exhausted", 0.0)
        return None
    deadline = _candidate_deadline(chain)
    if deadline <= _now():
        _record(state, cls, failure, None, None, "rejected", "no_time", 0.0)
        return None
    info = dict((failure or {}).get("info") or {})
    if kind in ("disconnected", "connectivity") and not info.get("connectableCells"):
        info.update(analyze_disconnected(
            model, (failure or {}).get("window_cells") or (failure or {}).get("cells")) or {})
    if kind == "suspension":
        info.setdefault("lockCells", (failure or {}).get("window_cells") or [])
    enriched = dict(failure or {}, info=info)
    assignment = dict(getattr(chain, "assignment", None) or {})
    default_part = getattr(chain, "default_part", None) or _largest_part(parts_norm)
    frozen = set(getattr(chain, "frozen_cells", None) or []) \
        if getattr(chain, "cores_frozen", False) else None
    base = baseline_checks(model, parts_norm)
    candidates = generate_model_candidates(model, enriched, parts_norm, assignment, default_part)
    _emit(chain, "info", f"结构候选：{cls}/{kind} 生成 {len(candidates)} 个模型空间候选"
                         f"（单次求解上限 {MAX_CANDIDATE_SOLVE_S:.0f}s，总上限 {MAX_TOTAL_CANDIDATE_S:.0f}s）")
    for candidate in candidates:
        started = _now()
        if started >= deadline:
            _record(state, cls, failure, "model", candidate["family"], "rejected", "no_time", 0.0)
            continue
        built, reasons = evaluate_model_candidate(
            model, parts_norm, assignment, default_part, frozen, candidate, base)
        if built is None:
            reason = ";".join(reasons)[:200]
            _record(state, cls, failure, "model", candidate["family"], "rejected", reason,
                    _now() - started)
            _emit(chain, "info", f"结构候选未接受（模型空间 {candidate['family']}）：{reason}")
            continue
        # 需求特征保留：结构补丁只应补支撑/连接，不得抹掉已通过的需求几何义务
        after_shape = None
        try:
            from . import shape_improve
            regs, _before_shape, after_shape = shape_improve.revision_regression(
                chain, built["model"], built["assignment"], built["parts"])
        except Exception:  # noqa: BLE001 - 检查异常不阻断既有候选验收
            regs = []
        if regs:
            detail = "、".join(str(r.get("label") or r.get("id") or r) for r in regs[:4])
            reason = f"shape_regressed:{detail}"[:200]
            _record(state, cls, failure, "model", candidate["family"], "rejected", reason,
                    _now() - started)
            _emit(chain, "info", f"结构候选未接受（模型空间 {candidate['family']}）："
                                 f"会抹掉已通过的需求特征（{detail}）")
            continue
        # 目标规模护栏：结构补丁只应补支撑/连接，不得把体量撑出目标规模上限
        # （需求 §三.1/§三.3：块数是设计目标，不能靠放大体量凑块数）。
        # 画稿路径（workflow_ops.apply_ops_candidate）已有同类校验，此处补齐，
        # 否则「结构候选救回」会成为绕过体量上限的旁路。
        scale_violations, scale_checked = _scale_violations(
            chain, built["model"], parts=built["parts"], assignment=built["assignment"])
        if scale_violations:
            detail = "、".join(str(v.get("message") or v.get("kind") or "") for v in scale_violations[:3])
            reason = f"scale_violated:{detail}"[:200]
            _record(state, cls, failure, "model", candidate["family"], "rejected", reason,
                    _now() - started)
            _emit(chain, "info", f"结构候选未接受（模型空间 {candidate['family']}）："
                                 f"超出目标规模体量上限（{detail}）")
            continue
        if cls == "class1":
            _commit_model(chain, built, "结构候选（模型空间，class1 预检已重跑）")
            if after_shape is not None:
                chain.shape_quality = after_shape
            _record(state, cls, failure, "model", candidate["family"], "accepted", None,
                    _now() - started)
            _emit(chain, "info", f"结构候选接受（模型空间 {candidate['family']}）："
                                 f"编译/绑定/核心/门禁未退化，class1 预检已重跑通过")
            return {"accepted": True, "model_changed": True}
        # class2：模型空间候选也必须真实求解并通过统一校验才算救回
        budget_s = 12.0 if candidate.get("family") == "coverage_anchor" else None
        sol, reason, sub_fail = _solve_ex(chain, built["model"], deadline,
                                           budget_s=budget_s)
        if sol is not None:
            _commit_model(chain, built, "结构候选（模型空间 + 真实求解，统一校验通过）")
            if after_shape is not None:
                chain.shape_quality = after_shape
            _record(state, cls, failure, "model", candidate["family"], "accepted", None,
                    _now() - started)
            _emit(chain, "info", f"结构候选救回（模型空间 {candidate['family']}）：真实求解通过统一校验")
            return {"accepted": True, "sol": sol, "model_changed": True}
        # 部分进展提交：桥接后游离零件数严格下降（或失败类型已推进到下一类），
        # 先把补丁写回模型/版本，主循环随后重新预检+求解，再基于新失败继续生成候选。
        # 这是 M14 高保真（55→23→14→0 块游离）等大模型断连可救回的关键；必须有次数上限。
        progress_reason = None
        if int(state.get("modelCommits") or 0) < MAX_MODEL_COMMITS:
            old_loose = _loose_bricks(failure)
            new_loose = _loose_bricks(sub_fail)
            new_kind = (sub_fail or {}).get("kind")
            if kind in ("disconnected", "connectivity") and new_kind in ("disconnected", "connectivity"):
                if old_loose is not None and new_loose is not None and new_loose < old_loose:
                    progress_reason = f"partial_loose:{old_loose}->{new_loose}"
            elif kind in ("disconnected", "connectivity") and new_kind in ("support", "coverage", "suspension"):
                progress_reason = f"kind_advanced:{new_kind}"
        if progress_reason:
            _commit_model(chain, built, f"结构候选（模型空间部分进展：{progress_reason}）")
            if after_shape is not None:
                chain.shape_quality = after_shape
            state["modelCommits"] = int(state.get("modelCommits") or 0) + 1
            _record(state, cls, failure, "model", candidate["family"], "accepted",
                    progress_reason, _now() - started)
            _emit(chain, "info", f"结构候选部分进展（模型空间 {candidate['family']}）："
                                 f"{progress_reason}，已提交并回主循环重求解")
            return {"accepted": True, "model_changed": True}
        _record(state, cls, failure, "model", candidate["family"], "rejected", reason,
                _now() - started)
        _emit(chain, "info", f"结构候选未接受（模型空间 {candidate['family']}）：{reason}")
    if cls != "class1":
        for variant in SOLUTION_VARIANTS:
            started = _now()
            if started >= deadline:
                _record(state, cls, failure, "solution", "retile_variant", "rejected",
                        "no_time", 0.0)
                continue
            sol, reason = _solve(chain, model, deadline, variant)
            if sol is not None:
                _record(state, cls, failure, "solution", "retile_variant", "accepted", None,
                        _now() - started)
                _emit(chain, "info", "结构候选救回（solution 空间重铺变体）：只改铺法，统一校验通过")
                return {"accepted": True, "sol": sol}
            _record(state, cls, failure, "solution", "retile_variant", "rejected", reason,
                    _now() - started)
            _emit(chain, "info", f"结构候选未接受（solution 空间重铺变体）：{reason}")
    if not candidates:
        _record(state, cls, failure, None, None, "rejected", "no_candidate", 0.0)
    _emit(chain, "info", f"结构候选未接受（{cls}/{kind}）：保留原修订路径")
    return None
