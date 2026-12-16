# ============================================================
# 造型路线实验 B / C 的造型生成器（仅实验入口调用；不修改生产默认路径）。
#
# B 程序化参数化建模：
#   LLM 输出带 repeat / mirror_pair 受限参数化表达的算子列表（不执行任意代码），
#   程序展开为标准算子闭集后交给统一编译/门禁；
# C 分部件建模：
#   第 1 步 LLM 只定整体包围盒、部件比例盒、颜色与连接位置（layout）；
#   第 2 步按部件分批在部件局部坐标内细化算子；程序平移到全局并合并；
#   合并结果仍交统一编译/部位绑定/门禁。
# ============================================================
import json

from . import shape_ops
from .parts_library import COLORS
from .prompts import OPS_TOOL_DOC, _BASE_SYSTEM

MAX_B_CALLS = 3       # B 路线单次尝试内最多模型调用数（含一次保存格式修复）
C_MAX_LAYOUT_CALLS = 2
C_MAX_REFINE_BATCHES = 3
C_MAX_BATCH_CALLS = 2

B_ADDENDUM = """

## 路线 B：程序化参数化建模（当前实验）
在标准算子闭集之上，本次允许以下两种受限参数化构造（程序展开为标准算子，不接受任意代码或自定义 op）：
1. `repeat`：`{"op":"repeat","axis":"x|y|z","count":1..16,"step":非零整数,"ops":[子算子…]}`
   —— 把子算子沿指定轴复制 count 份，第 k 份整体平移 k*step 格；子算子可嵌套 repeat，但内部不得再用 mirror/mirror_pair。
2. `mirror_pair`：`{"op":"mirror_pair","axis":"x|z","ops":[子算子…]}` —— 同时写入原子算子与其关于网格中轴的镜像副本。
要求：
- 凡是有重复/等距结构的特征（垛口、窗户、栏杆立柱、台阶、车轮、锯齿、柱列、桅杆、栏杆、脚/腿等），
  必须优先用 `repeat` 显式表达数量、轴向与间距，而不是逐个手写坐标；
- 左右/前后对称的结构优先用 `mirror`（标准算子，仅写镜像侧）或 `mirror_pair`（原侧+镜像一次写出）；
- 参数化构造必须真实落到规划网格内；数量、间距、比例要符合需求原文；
- 其余造型规则、部位契约、颜色与结构规则与系统提示一致；每个实体算子必须带 `part` 与 `color`。
"""

C_ADDENDUM = """

## 路线 C：分部件建模（当前实验）
本次造型分两步完成，输出格式覆盖系统提示中的 action 清单：
- 第 1 步（布局）：只输出 `{"layout": {"bbox":{"w":W,"d":D,"h":H}, "defaultPart":"部位id",
  "parts":[{"id":"部位id","box":{"x":X,"y":Y,"z":Z,"w":W,"d":D,"h":H},"color":"颜色",
  "connect":["连接到的部位id"],"note":"比例/连接说明"}]}}`
  —— 先定整体包围盒，再定每个部位的全局包围盒（比例）、颜色与连接位置；parts 必须覆盖规划的全部部位，
  按“落地主体 → 上层/附属部位”顺序排列；至少一个部位 y=0；y>0 的部位必须用 connect 指明它坐落在哪些部位上，
  连接处允许包围盒重叠/紧贴以便后续咬合；surface 部位用很小的盒（1~2 格厚）。
- 第 2 步（分部件细化）：按批次为指定部件输出局部坐标算子 `{"ops":[…]}`；
  局部坐标原点为部件盒最小角：局部 x∈[0,box.w)、y∈[0,box.h)、z∈[0,box.d)，
  程序会整体平移到全局 (box.x, box.y, box.z) 后合并；不得使用 mirror，不得输出 save_design3 外壳；
  每个算子必须带 `part`（只用本批部件 id）与 `color`；可在局部坐标用 paint 刻画细节；
  根部向 connect 部位方向延伸 1~2 格做真实咬合，避免悬空与散件。
"""


def _system(addendum):
    return _BASE_SYSTEM + OPS_TOOL_DOC + addendum


def _parts_view(chain):
    return [{"id": p["id"], "name": p["name"], "required": bool(p["required"]),
             "source": p["source"], "role": p.get("role") or "solid"}
            for p in (chain.parts_norm or [])]


def _plan_view(chain):
    plan = chain.plan or {}
    grid = plan.get("grid") or {}
    return {"desc": chain.desc,
            "grid": {"w": grid.get("w"), "d": grid.get("d"), "layers": plan.get("layers")},
            "features": list(plan.get("features") or []),
            "structure": plan.get("structure") or "",
            "estimatedVoxels": plan.get("estimatedVoxels"),
            "parts": _parts_view(chain),
            "colors": list(COLORS)}


def _extract_design(obj):
    """从模型 JSON 中取出 save_design3 args（兼容 {"action":..,"args":..} 或直接 args）。"""
    if not isinstance(obj, dict):
        raise ValueError("顶层 JSON 必须是对象")
    if obj.get("action") == "save_design3" and isinstance(obj.get("args"), dict):
        return dict(obj["args"])
    if isinstance(obj.get("args"), dict) and "ops" in obj["args"]:
        return dict(obj["args"])
    if "ops" in obj or "design" in obj:
        return dict(obj)
    raise ValueError("缺少 save_design3 的 args（需含 ops）")


def _design_messages(chain, addendum, extra):
    payload = _plan_view(chain)
    user = ("阶段：造型（一次性输出完整设计）。\n\n"
            "用户需求原文：\n" + chain.desc + "\n\n"
            "规划（必须严格遵守网格、层数、部位清单与部位 id）：\n"
            + json.dumps(payload, ensure_ascii=False) + "\n\n"
            + extra + "\n\n"
            "只输出一个 JSON 对象：{\"action\":\"save_design3\",\"args\":{\"name\":\"中文名\","
            "\"slug\":\"ascii-id\",\"notes\":\"…\",\"features\":[\"…\"],\"defaultPart\":\"部位id\","
            "\"ops\":[…完整算子列表…]}}。不要 markdown 代码块，不要额外解释。")
    return [{"role": "system", "content": _system(addendum)},
            {"role": "user", "content": user}]


def build_route_b(chain, helpers, feedback="", attempt=1):
    """路线 B：LLM 输出带 repeat/mirror_pair 的算子 → 程序展开为标准算子。"""
    grid = ((chain.plan or {}).get("grid") or {})
    gw, gd = int(grid.get("w") or 0), int(grid.get("d") or 0)
    extra = ("路线 B 要求：凡有重复/等距/对称结构，用 repeat / mirror_pair / mirror 显式表达数量、轴向、间距与比例；"
             "其余部位仍须完整建模。若上次反馈非空，先逐条修正。")
    last_err = ""
    calls = 0
    raw_ops_n = 0
    dsl_stats = {}
    for i in range(MAX_B_CALLS):
        fb = feedback if (i == 0 and feedback) else (
            "上一次输出未通过解析或参数化校验：" + last_err if last_err else "")
        msgs = _design_messages(chain, B_ADDENDUM, extra + ("\n\n上次反馈：\n" + fb if fb else ""))
        resp = helpers.chat("route_draw_b", msgs)
        calls += 1
        try:
            obj = helpers.parse_json(resp, "route_draw_b")
            args = _extract_design(obj)
            raw_ops = args.get("ops")
            if not isinstance(raw_ops, list) or not raw_ops:
                raise ValueError("args.ops 缺失或为空")
            raw_ops_n = len(raw_ops)
            errs, expanded, dsl_stats = shape_ops.expand_dsl_ops(raw_ops, grid=(gw, gd))
            if errs:
                raise ValueError("；".join(errs[:6]))
            args["ops"] = expanded
            return args, {"calls": calls, "rawOps": raw_ops_n, "expandedOps": len(expanded),
                          "dsl": dsl_stats}
        except ValueError as exc:
            last_err = str(exc)
            helpers.emit("error", f"路线 B 第 {i + 1} 次输出不可用：{last_err[:200]}")
    return ({"__feedback__": "路线 B 上次输出未通过参数化/算子校验：" + last_err},
            {"calls": calls, "rawOps": raw_ops_n, "dsl": dsl_stats, "failed": True})


def _c_layout_prompt(chain, feedback):
    payload = _plan_view(chain)
    user = ("阶段：整体布局（路线 C 第 1 步 / 共 2 步）。只做布局，不画算子。\n\n"
            "用户需求原文：\n" + chain.desc + "\n\n"
            "规划（网格、层数、部位清单必须严格遵守）：\n"
            + json.dumps(payload, ensure_ascii=False) + "\n\n"
            "要求：\n"
            "1. 先定整体包围盒 bbox（w≤网格宽、d≤网格深、h≤层数，坐标原点在角上，y=0 为地面）；\n"
            "2. 再为规划里每个部位给出全局 box（比例与位置）、color、connect（连接位置：它坐在/连接到哪些部位）；\n"
            "3. 至少一个部位 y=0 落地；y>0 的部位 connect 不得为空；连接处包围盒应重叠或紧贴至少 1 格；\n"
            "4. 立体部位 box 要有真实三维体量（不要全 1 格厚墙皮）；surface 部位只占 1~2 格厚的小表面；\n"
            "5. parts 按“落地主体 → 上层/附属部位”顺序排列，defaultPart 取主体部位 id。\n"
            + ("\n上次反馈：\n" + feedback if feedback else "") + "\n\n"
            "只输出 JSON：{\"layout\":{\"bbox\":{\"w\":W,\"d\":D,\"h\":H},\"defaultPart\":\"部位id\","
            "\"parts\":[{\"id\":\"部位id\",\"box\":{\"x\":X,\"y\":Y,\"z\":Z,\"w\":W,\"d\":D,\"h\":H},"
            "\"color\":\"颜色\",\"connect\":[\"部位id\"],\"note\":\"比例/连接说明\"}]}}。不要额外解释。")
    return [{"role": "system", "content": _system(C_ADDENDUM)}, {"role": "user", "content": user}]


def _c_refine_prompt(chain, layout, batch, feedback):
    payload = _plan_view(chain)
    parts_by_id = {p["id"]: p for p in layout["parts"]}
    batch_view = [{"id": p["id"], "name": next((q["name"] for q in payload["parts"] if q["id"] == p["id"]), ""),
                   "role": next((q["role"] for q in payload["parts"] if q["id"] == p["id"]), "solid"),
                   "source": next((q["source"] for q in payload["parts"] if q["id"] == p["id"]), ""),
                   "box": p["box"], "color": p["color"], "connect": p["connect"], "note": p["note"]}
                  for p in batch]
    others = [{"id": p["id"], "box": p["box"], "color": p["color"]}
              for p in layout["parts"] if p["id"] not in {b["id"] for b in batch}]
    user = ("阶段：分部件细化（路线 C 第 2 步）。本次只为下列部件生成本地算子，之后程序会平移到全局并与其他部件合并。\n\n"
            "用户需求原文：\n" + chain.desc + "\n\n"
            "规划：\n" + json.dumps(payload, ensure_ascii=False) + "\n\n"
            "整体布局（全局坐标，已冻结）：\n" + json.dumps(layout, ensure_ascii=False) + "\n\n"
            "本批部件（请只为本批部件写算子）：\n" + json.dumps(batch_view, ensure_ascii=False) + "\n\n"
            "其他部件布局（用于对齐连接位置）：\n" + json.dumps(others, ensure_ascii=False) + "\n\n"
            "局部坐标约定：原点=部件盒最小角；局部 x∈[0,box.w)、y∈[0,box.h)、z∈[0,box.d)；"
            "程序平移 (box.x, box.y, box.z) 后合并。\n"
            "要求：\n"
            "1. 每个算子带 part（仅本批部件 id）与 color；可用 paint 在局部坐标刻画细节；不要使用 mirror；\n"
            "2. 造型必须落实需求特征（轮廓/比例/开口/悬挑/细节），立体部位要有真实三维凸出或阶跃，不能只是贴皮；\n"
            "3. 与 connect 部位咬合：在其连接方向把根部延伸 1~2 格（可越出部件盒边，最终由全局网格校验）；\n"
            "4. 部件内部避免悬空：y>0 的格子下方尽量有支撑，或与上方/相邻部位跨接；\n"
            "5. 输出只含本批部件，不要重复其他部件。" + ("\n\n上次反馈：\n" + feedback if feedback else "")
            + "\n\n只输出 JSON：{\"ops\":[…完整局部算子列表…]}。不要 markdown，不要额外解释。")
    return [{"role": "system", "content": _system(C_ADDENDUM)}, {"role": "user", "content": user}]


def _batches(parts, limit):
    """把布局部件按顺序分成至多 limit 个连续批次（每批至少 1 个部件）。"""
    n = len(parts)
    k = max(1, min(limit, n))
    size = -(-n // k)
    return [parts[i:i + size] for i in range(0, n, size)]


def _parse_ops_only(helpers, resp, phase):
    obj = helpers.parse_json(resp, phase)
    ops = obj.get("ops") if isinstance(obj, dict) else None
    if not isinstance(ops, list) or not ops:
        raise ValueError(f"{phase} 输出缺少非空 ops 列表")
    return ops


def build_route_c(chain, helpers, feedback="", attempt=1):
    """路线 C：先布局（bbox/部件比例/连接位置）→ 分部件局部细化 → 平移合并 → 统一门禁。"""
    layout = getattr(helpers, "layout", None)
    meta = {"route": "C", "calls": 0, "layout": layout, "layoutCalls": 0, "batches": []}
    layout_feedback = feedback if not layout else ""
    if layout is None:
        last_err = ""
        for i in range(C_MAX_LAYOUT_CALLS):
            msgs = _c_layout_prompt(chain, layout_feedback if i == 0 else last_err)
            resp = helpers.chat("route_layout_c", msgs)
            meta["calls"] += 1
            meta["layoutCalls"] += 1
            try:
                obj = helpers.parse_json(resp, "route_layout_c")
                raw = obj.get("layout") if isinstance(obj, dict) else None
                errs, norm = shape_ops.validate_part_layout(
                    raw, chain.parts_norm, (chain.plan["grid"]["w"], chain.plan["grid"]["d"]),
                    chain.plan["layers"])
                if errs:
                    raise ValueError("；".join(errs[:6]))
                layout = norm
                helpers.layout = layout
                meta["layout"] = layout
                break
            except ValueError as exc:
                last_err = str(exc)
                helpers.emit("error", f"路线 C 布局第 {i + 1} 次不可用：{last_err[:200]}")
        if layout is None:
            return ({"__feedback__": "路线 C 布局未通过校验：" + last_err},
                    {**meta, "failed": True, "stage": "layout"})
    parts = layout["parts"]
    batches = _batches(parts, C_MAX_REFINE_BATCHES)
    merged = []
    for bi, batch in enumerate(batches, 1):
        batch_ids = [p["id"] for p in batch]
        batch_err = ""
        batch_ops_ok = None
        for ci in range(C_MAX_BATCH_CALLS):
            fb = feedback if (bi == 1 and ci == 0 and attempt > 1 and feedback) else batch_err
            msgs = _c_refine_prompt(chain, layout, batch, fb)
            resp = helpers.chat("route_refine_c", msgs)
            meta["calls"] += 1
            try:
                local_ops = _parse_ops_only(helpers, resp, "route_refine_c")
                # 局部 Schema：只允许本批部件，不允许 mirror（局部平移语义会把镜像写偏）
                errs = []
                for op in local_ops:
                    if isinstance(op, dict) and op.get("op") == "mirror":
                        errs.append("局部细化不支持 mirror，请直接写出两侧/对称几何")
                errs += shape_ops.validate_local_ops(local_ops, batch_ids,
                                                     first_part=batch_ids[0])
                if errs:
                    raise ValueError("；".join(errs[:6]))
                batch_ops_ok = local_ops
                break
            except ValueError as exc:
                batch_err = str(exc)
                helpers.emit("error",
                             f"路线 C 第 {bi}/{len(batches)} 批第 {ci + 1} 次不可用：{batch_err[:200]}")
        if batch_ops_ok is None:
            meta["batches"].append({"batch": bi, "parts": batch_ids, "outcome": "failed",
                                    "error": batch_err})
            return ({"__feedback__": f"路线 C 第 {bi} 批部件 {batch_ids} 细化失败：{batch_err}"},
                    {**meta, "failed": True, "stage": "refine"})
        # 批内按部件盒原点平移；loft 缺省中心按局部盒中心物化
        shifted_all = []
        for p in batch:
            pid = p["id"]
            own = [op for op in batch_ops_ok
                   if isinstance(op, dict) and (op.get("part") or batch_ids[0]) == pid]
            if not own:
                continue
            box = p["box"]
            center = ((box["w"] - 1) / 2.0, (box["d"] - 1) / 2.0)
            errs, shifted = shape_ops.shift_ops(own, box["x"], box["y"], box["z"],
                                                implicit_center=center)
            if errs:
                return ({"__feedback__": f"路线 C 部件 {pid} 平移失败：" + "；".join(errs[:4])},
                        {**meta, "failed": True, "stage": "merge"})
            shifted_all += shifted
        merged += shifted_all
        meta["batches"].append({"batch": bi, "parts": batch_ids, "outcome": "ok",
                                "ops": len(batch_ops_ok), "shiftedOps": len(shifted_all)})
        helpers.emit("info", f"路线 C 第 {bi}/{len(batches)} 批合并完成：部件 {batch_ids}，"
                             f"局部算子 {len(batch_ops_ok)} → 全局算子 {len(shifted_all)}")
    args = {"name": "乐高模型", "slug": "shape-route-c",
            "features": list((chain.plan or {}).get("features") or []),
            "notes": "路线 C 分部件建模实验产物（布局→分部件细化→合并）",
            "defaultPart": layout["defaultPart"], "ops": merged}
    meta["mergedOps"] = len(merged)
    return args, meta
