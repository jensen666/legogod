"""No credentials: exercise real layout, solver, gates and artifact writing."""
import json
import threading

import pytest

from legogod import cli, component_engine, fallback, llm, scale_detail, workflow
from legogod.component_catalog import CATALOG, GUIDE
from legogod.component_graph import Graph
from legogod.workflow_artifacts import model_hash
from tools import component_ab as ab


@pytest.fixture(autouse=True)
def isolated(tmp_path, monkeypatch):
    monkeypatch.setattr(workflow, "ARTIFACTS_DIR", str(tmp_path))
    monkeypatch.setattr(workflow, "VIZ_DIR", str(tmp_path))
    monkeypatch.setattr(ab, "ARTIFACTS_DIR", str(tmp_path))
    monkeypatch.delenv("LEGOGOD_SCALE_DETAIL", raising=False)


def reply(data):
    return {"content": json.dumps(data), "finish": "stop", "requests": 1}


def quiet(*_):
    pass


BASE = ["ground", "flat", 1, "浅灰"]


def test_cli_description_selects_fast_automatic_mode(monkeypatch):
    calls = []

    def run(desc, **kw):
        calls.append(kw)
        return {"ok": False, "error": "test stop"}

    monkeypatch.setattr(cli, "_run_cancelable", run)
    cli.main(["--desc", "test"])
    assert calls[0]["mode"] == "fast" and not calls[0]["interactive"]
    cli.main(["--desc", "test", "--fidelity"])
    assert calls[1]["mode"] == "fidelity"


@pytest.mark.parametrize("key", sorted(CATALOG))
def test_catalog_compiles_on_suitable_parent(key):
    nodes = {}
    mounted = key
    while mounted != "ground":
        spec = CATALOG[mounted]
        parent = spec.parent or ("ground" if spec.root else "base")
        parent = {"axle": "tower", "wheel": "body", "wing": "body",
                  "outrigger": "body"}.get(mounted, parent)
        slot = "slim" if mounted == "body" and key in ("wing", "engine") else spec.slots.split()[0]
        nodes[mounted] = [parent, slot, spec.counts[0], "黄色"]
        mounted = parent
    model, gate, _ = Graph(nodes).compose("test")
    assert gate["ok"], gate
    assert set(nodes) == {part["id"] for part in model["parts"]}
    assert all(part["voxels"] > 0 for part in model["parts"])


def test_dynamic_ops_single_call_and_artifacts(tmp_path, monkeypatch):
    plan = {"parts": {"base": BASE, "vase": ["base", "center", 1, "白色"]},
            "custom": {"vase": {"name": "花瓶", "ops": [
                ["cylinder", 0, 0, 0, 3, 3], ["box", 0, 3, 0, 2, 2, 2, "红色"]]}}}
    calls = []

    def chat(messages, **kw):
        calls.append(messages)
        assert kw["disable_thinking"] and len(messages) == 1
        return reply(plan)

    out = fallback.run_with_fallback("底座上的花瓶", mode="fast", chat_fn=chat, log=quiet)
    assert out["outcome"] == "fast_success"
    assert out["ok"] and len(calls) == 1, out.get("error")
    meta = out["run_record"]["routeExperiment"]["componentEngine"]
    assert meta["accepted"] and meta["custom"] == ["vase"]
    assert out["finalGateReplay"]["ok"] and out["revision"] == 1
    assert model_hash(ab.load(tmp_path/out["model_path"])) == out["model_hash"]
    assert ab.load(tmp_path/out["solution_path"])["validation"]["ok"]
    assert (tmp_path/out["md_path"]).is_file() and (tmp_path/out["viz_file"]).is_file()


@pytest.mark.parametrize("ops", [
    [], [["delete", 0, 0, 0, 1, 1, 1]], [["box", 0, 1, 0, 2, 2, 1]],
    [["box", 0, 0, 0, 999999999, 1, 1]], [["cylinder", 0, 0, 0, 13, 1]],
    [["box", 0, 0, 0, True, 1, 1]], [["box", 0, 0, 0, 1, 1, 1]]*13,
])
def test_dynamic_bounds(ops):
    with pytest.raises(ValueError):
        Graph({"unknown": ["ground", "center", 1, "白色"]}, {"unknown": {"name": "件", "ops": ops}})


def test_collision_moves_whole_subtree():
    graph = Graph({"base": BASE, "mast": ["base", "center", 1, "浅灰"],
                   "column": ["base", "center", 1, "棕色"], "flag": ["mast", "center", 1, "红色"]})
    graph.attach("column")
    graph.attach("flag")
    assert graph.moves and graph.moves[0]["part"] == "mast"
    assert graph.mounts["mast"].z == graph.mounts["flag"].z != 0


def test_bad_mount_rejected():
    with pytest.raises(ValueError, match="collision"):
        Graph({"base": BASE, "axle": ["base", "face", 1, "白色"]}).layout()


def test_missing_named_part_and_root_normalization():
    graph = Graph({"body": ["ground", "center", 1, "橙色"]})
    assert graph.nodes["body"][1] == "wide"
    component_engine._check_coverage("橙色车身，不要天线", graph)
    with pytest.raises(ValueError, match="missing named part"):
        component_engine._check_coverage("橙色车身，上方有天线", graph)
    with pytest.raises(ValueError, match="missing named part"):
        component_engine._check_coverage("车身下方有底座", graph)
    with pytest.raises(ValueError, match="wheel count"):
        component_engine._check_coverage("四轮黄色车身", graph)
    with pytest.raises(ValueError, match="duplicate"):
        json.loads('{"parts":{},"parts":{}}', object_pairs_hook=component_engine._unique_fields)


def test_ab_checks_geometry_and_model_content(tmp_path):
    plan = {"parts": {"body": ["ground", "wide", 1, "黄色"],
                      "wheel": ["body", "below", 4, "黑色"], "cab": ["body", "front", 1, "黄色"],
                      "beacon": ["cab", "center", 1, "红色"]}}
    item = ab.manifest()[0]
    result = workflow.run_generation(item["desc"], log=quiet,
                                     chat_fn=lambda *a, **kw: reply(plan))
    assert ab.grade(item, result) == []
    assert ab.grade(dict(item, wheels=6), result) == ["expected 6 separate wheels"]
    path = tmp_path/result["model_path"]
    ab.save(path, dict(ab.load(path), name="changed"))
    assert "modelHash" in ab.grade(item, result)[0]


def test_precheck_repair_recompiled():
    graph = Graph({"base": BASE, "panel": ["base", "center", 1, "蓝色"]})
    graph.layout()
    model, bound, _, pre = graph.compile("test")
    assert pre["kind"] == "support"
    family, ops = next(component_engine._repairs(graph, model, bound, {
        "kind": "support", "cells": pre["error_cells"], "info": {"supportReasons": pre["support_reasons"]}}))
    fixed, _, gate, check = graph.compile("test", ops)
    assert family == "support_column" and gate["ok"] and check["kind"] is None
    assert fixed["totalVoxels"] == model["totalVoxels"] + len(ops)
    assert len(graph.ops) + len(ops) == len(fixed["ops"])


@pytest.mark.parametrize("enabled,mode,context,interactive,expected", [
    (None, "fast", None, False, 1), (False, "fast", None, False, 0),
    (True, "fast", None, False, 1), (True, "fidelity", None, False, 0),
    (True, "fast", "retry", False, 0), (True, "fast", None, True, 0),
])
def test_switch_and_clean_fallback(monkeypatch, enabled, mode, context, interactive, expected):
    calls, states = [], []

    def chat(messages, **kw):
        calls.append(messages)
        return reply({"unsupported": True})

    def legacy(chain):
        states.append((chain.model, chain.plan, chain.revision, chain.messages, dict(chain.artifacts)))
        raise workflow.GenerationFailure("legacy")

    monkeypatch.setattr(workflow.wph, "plan_and_draw", legacy)
    out = workflow.run_generation("test", component_engine=enabled, mode=mode, interactive=interactive,
                                  review_context=context, chat_fn=chat, log=quiet)
    assert len(calls) == expected and out["error"] == "legacy"
    assert states[0][:3] == (None, None, 0) and not states[0][4]
    assert GUIDE not in str(states[0][3])


def test_default_fallback_preserves_target_and_ignores_retired_contract(monkeypatch):
    monkeypatch.setenv("LEGOGOD_GEOMETRY_CONTRACT", "1")
    calls = []
    responses = [
        {"unsupported": True},
        {"action": "plan_design", "args": {
            "features": ["方形塔身"], "structure": "实心塔", "grid": {"w": 6, "d": 6},
            "layers": 4, "targetBlocks": 12, "estimatedVoxels": 50, "estimatedParts": 12,
            "subject": {"shape": "compact", "mainParts": ["tower"], "attachments": []},
            "parts": [{"id": "tower", "name": "塔身", "required": True, "source": "塔身"}]}},
        {"action": "save_design3", "args": {
            "name": "测试塔", "slug": "small-tower", "notes": "", "features": ["方形塔身"],
            "defaultPart": "tower", "ops": [
                {"op": "box", "x": 1, "y": 0, "z": 1, "w": 2, "d": 2, "h": 4,
                 "part": "tower", "color": "浅灰"}]}},
    ]

    def chat(messages, **kw):
        calls.append(str(messages))
        return reply(responses.pop(0))

    out = workflow.run_generation("方形塔身，目标约 12 块积木", chat_fn=chat, log=quiet)
    assert out["ok"] and len(calls) == 3, out.get("error")
    assert "目标规模规划" in calls[1] and "custom" not in calls[1]
    record = out["run_record"]
    assert record["routeExperiment"]["componentEngine"]["fallback"]
    assert record["contractChecks"] == [] and record["scalePlan"]["targetBlocks"] == 12
    assert out["revision"] == 1 and out["finalGateReplay"]["ok"]


def test_scale_planning_depends_on_task_not_previous_request():
    fast = workflow._Chain("目标 120 块")
    assert scale_detail.enabled(fast)
    assert not scale_detail.enabled(workflow._Chain(fast.desc, mode="fidelity"))
    assert not scale_detail.enabled(workflow._Chain("红色小车"))
    assert fast._target_blocks() == 120


def test_cancel_does_not_invoke_fallback():
    event = threading.Event()
    calls = []

    def chat(messages, **kw):
        calls.append(messages)
        event.set()
        return reply({"parts": {"base": BASE}})

    out = workflow.run_generation("test", cancel=event, chat_fn=chat, log=quiet)
    assert out["status"] == "cancelled" and len(calls) == 1


def test_usage_switch_is_not_global(monkeypatch):
    calls = []

    def request(body, *args):
        calls.append(body)
        return "{}", "", "stop", 1

    monkeypatch.setattr(llm, "_chat_block", request)
    monkeypatch.setattr(llm, "_current_protocol", lambda: "openai")
    for name, disable in [("deepseek-test", True), ("deepseek-test", False), ("other", True)]:
        llm.chat([], model=name, disable_thinking=disable, verbose=False)
    assert calls[0]["thinking"] == {"type": "disabled"}
    assert all("thinking" not in b for b in calls[1:])


def test_ab_partial_no_false_launch_and_resume(tmp_path, monkeypatch):
    items = ab.manifest()
    assert len(items) == 100
    calls = []

    def run(item, arm, deadline):
        calls.append(arm)
        return dict(case=item["id"], arm=arm, run="fake", seconds=1, passed=True, delivered=True,
                    fastPass=True, listCost=None, component=None)

    monkeypatch.setattr(llm, "config", lambda: dict(model="test", protocol="openai"))
    monkeypatch.setattr(ab, "run_one", run)
    monkeypatch.setattr(ab, "render_pair", lambda *_: None)
    monkeypatch.setenv("LEGOGOD_RECORD_USAGE", "0")
    folder = tmp_path/"batch"
    for _ in range(2):
        ab.execute(folder, items, {"H001"}, 300)
    assert len(calls) == 2
    report = ab.report(folder)
    assert report["meetsTargets"] is None and report["paired"] == 1
    assert report["visual"]["pending"] == 1
    assert report["arms"]["components"]["listCost"] is None
    ab.save(folder/"votes.json", {"H001": "tie"})
    assert ab.report(folder)["visual"]["tie"] == 1
    with pytest.raises(ValueError):
        ab.execute(folder, items, {"H001"}, 301)


def test_ab_full_gate_requires_speed_and_blind_votes(tmp_path):
    items = ab.manifest()
    ab.save(tmp_path/"manifest.json", {"cases": items})
    ab.save(tmp_path/"order.json", {c["id"]: "components" for c in items})
    for i, item in enumerate(items):
        for arm in ab.ARMS:
            ab.save(tmp_path/f"{item['id']}-{arm}.json",
                    dict(seconds=1 if i < 90 else 60, passed=True, delivered=True,
                         fastPass=i < 90, listCost=None, component=None))
    assert ab.report(tmp_path)["meetsTargets"] is None
    votes = {c["id"]: "tie" for c in items}
    ab.save(tmp_path/"votes.json", votes)
    assert ab.report(tmp_path)["meetsTargets"] is True
    ab.save(tmp_path/"votes.json", dict(votes, H001="right"))
    assert ab.report(tmp_path)["meetsTargets"] is False
    ab.save(tmp_path/"votes.json", votes)
    path = tmp_path/"H001-components.json"
    ab.save(path, dict(ab.load(path), fastPass=False, seconds=60))
    assert ab.report(tmp_path)["meetsTargets"] is False
