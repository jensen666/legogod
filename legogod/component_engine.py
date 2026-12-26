"""Fast component candidate. Commit nothing to the main design until all checks pass."""
import json
import re

from . import llm, part_binding, plan_scale, requirement_shape
from . import run_observability as obs
from . import structure_candidates as repair
from . import tiler
from .component_catalog import CATALOG, GUIDE
from .component_graph import Graph
from .validate import validate_solution
from .workflow_log import solver_progress


def _unique_fields(pairs):
    data = dict(pairs)
    if len(data) != len(pairs):
        raise ValueError("duplicate component field")
    return data


def _plan(chain, deadline, meta):
    chain.begin_phase("components")
    chain.phase_requests = 1
    response = chain.chat_fn([{"role": "user", "content": GUIDE + chain.desc}],
                             max_tokens=2048, deadline=min(deadline, chain.clock()+35),
                             disable_thinking=True, verbose=False)
    chain.check_cancel()
    if response.get("finish") not in ("stop", "end_turn", None):
        raise ValueError("component response incomplete")
    text = response.get("content")
    if not isinstance(text, str) or len(text) > 32768:
        raise ValueError("invalid component response")
    data = json.loads(text.strip().removeprefix("```json").removesuffix("```"),
                      object_pairs_hook=_unique_fields)
    if not isinstance(data, dict) or not set(data) <= {"parts", "custom"}:
        raise ValueError("unsupported component request")
    graph = Graph(data.get("parts"), data.get("custom"))
    meta["definitions"] = data.get("custom") or {}
    _check_coverage(chain.desc, graph)
    return graph


def requested_wheels(desc):
    match = re.search(r"(?<!\d)([四六八468])(?:个|只)?车?轮(?!驱动|驱)", desc)
    if match:
        return int(match[1].translate(str.maketrans("四六八", "468")))


def _check_coverage(desc, graph):
    # Literal catalog nouns are a conservative guard, not a full language parser.
    names = {s.name for s in graph.custom.values()}
    wheels = requested_wheels(desc)
    if wheels and ("wheel" not in graph.nodes or graph.nodes["wheel"][2] != wheels):
        raise ValueError("wrong wheel count")
    for key, spec in CATALOG.items():
        if key in graph.nodes:
            continue
        labels = spec.name.split("或")
        if key == "base":
            labels.append("底座")
        for name in labels:
            if len(name) < 2 or name not in desc or any(name in n for n in names):
                continue
            if re.search(r"(不要|不带|无需|不含|没有|无)[^，。；]{0,10}" + re.escape(name), desc):
                continue
            raise ValueError(f"missing named part: {name}")


def _repairs(graph, model, bound, failure):
    """Use the existing failure-specific candidates; persist additions as replayable ops."""
    root = next(k for k, v in graph.nodes.items() if v[0] == "ground")
    fixes = repair.generate_model_candidates(model, failure, bound["parts"], bound["assign"], root)
    for fix in fixes[:3]:
        adds = fix.get("adds") or []
        if not adds or len(adds) > min(64, max(4, model["totalVoxels"]//10)):
            continue
        ops = []
        for item in adds:
            x, y, z = item["cell"]
            key = item.get("part") or root
            ops.append(dict(op="box", x=x, y=y, z=z, w=1, h=1, d=1,
                            part=key, color=graph.nodes[key][3]))
        yield fix["family"], ops


def _solve(chain, model, target, deadline, log):
    failure = None
    # Short, independent packing attempts prevent a single refinement using all the budget.
    for cap in (None, 6, 4):
        chain.check_cancel()
        now = chain.clock()
        if now >= deadline:
            break
        kwargs = dict(deadline=min(deadline, now+7), validate_fn=validate_solution,
                      should_stop=chain.cancel.is_set, log=lambda s: chain.emit("solver", s),
                      on_progress=solver_progress(chain.log_fn))
        if target:
            kwargs["target_blocks"] = target
        if cap:
            kwargs["max_area"] = cap
        sol, reason = chain.solve_fn(model, model["layers"], **kwargs)
        chain.check_cancel()
        count = len(sol["steps"]) if sol else None
        log.append(dict(maxArea=cap, bricks=count, failure=(reason or {}).get("kind")))
        if sol and (not target or 0.7*target <= count <= 1.3*target):
            report = validate_solution(model, sol)
            if not report["ok"]:
                raise ValueError("component solution failed validation")
            sol["validation"] = report
            return sol, None
        if reason and not reason.get("budget_exhausted"):
            failure = reason
    return None, failure


def _candidate(chain, graph, deadline, meta):
    target = plan_scale.parse_target_blocks(chain.desc)
    title = chain.desc.split("：")[0].strip()[:64] or "积木模型"
    obligations = requirement_shape.compile_obligations(chain.desc)
    graph.layout()
    meta.update(plan=graph.nodes, custom=sorted(graph.custom), moves=graph.moves)
    chain.begin_phase("component_solve")
    candidates = [("initial", [])]
    for family, extra in candidates:
        chain.check_cancel()
        if chain.clock() >= deadline:
            raise ValueError("component time budget exhausted")
        info = {"family": family, "added": len(extra), "packing": []}
        meta["attempts"].append(info)
        try:
            model, bound, gate, pre = graph.compile(title, extra)
        except ValueError as exc:
            info["rejected"] = str(exc)[:160]
            continue
        if not gate["ok"] or part_binding.parts_binding_errors(bound["parts"], model):
            info["rejected"] = "part gate"
            continue
        if pre["kind"]:
            failure = dict(kind=pre["kind"], cells=pre["error_cells"],
                           info={"supportReasons": pre["support_reasons"]})
        else:
            quality = requirement_shape.check_obligations(model, bound["assign"], bound["parts"], obligations)
            if not quality["ok"]:
                info["rejected"] = quality["hard_failed_ids"]
                continue
            sol, failure = _solve(chain, model, target, deadline, info["packing"])
            if sol and chain.clock() < deadline:
                return model, bound, sol, quality
        info["rejected"] = (failure or {}).get("kind", "scale or budget")
        if not extra and failure and repair.candidates_enabled():
            candidates.extend(_repairs(graph, model, bound, failure))
    raise ValueError("no validated component candidate")


def attempt(chain, cancelled_cls):
    chain.check_cancel()
    started = chain.clock()
    deadline = min(started+56, chain.model_deadline)
    if deadline <= started:
        return None
    meta = {"version": 1, "attempts": [], "accepted": False}
    obs.record_route_meta(chain, {"route": "A", "componentEngine": meta})
    try:
        graph = _plan(chain, deadline, meta)
        model, bound, sol, quality = _candidate(chain, graph, deadline, meta)
    except (llm.LLMCancelled, tiler.TilerCancelled):
        raise cancelled_cls() from None
    except Exception as exc:
        # The candidate has no side effects on messages, design, revisions or disk.
        chain.check_cancel()
        if isinstance(exc, cancelled_cls):
            raise
        meta["fallback"] = type(exc).__name__
        if isinstance(exc, ValueError) and not isinstance(exc, json.JSONDecodeError):
            meta["reason"] = str(exc)[:180]
        chain.emit("info", f"部件方案未通过，使用原工作流（{meta['fallback']}）")
        return None
    finally:
        meta["elapsedS"] = round(chain.clock()-started, 3)

    chain.check_cancel()
    chain.model, chain.parts_norm, chain.assignment = model, bound["parts"], bound["assign"]
    chain.ops, chain.track = model["ops"], "ops"
    chain.layers = model["layers"]
    chain.shape_quality = quality
    chain.plan = dict(grid=model["grid"], layers=len(model["layers"]),
                      targetBlocks=plan_scale.parse_target_blocks(chain.desc),
                      parts=[{"id": p["id"], "name": p["name"]} for p in chain.parts_norm])
    chain._record_parts()
    meta["accepted"] = True
    chain.emit("plan", f"部件组合通过：{len(graph.nodes)} 个部件，{len(sol['steps'])} 块")
    return sol
