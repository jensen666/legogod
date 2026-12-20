# -*- coding: utf-8 -*-
"""层数上限（LEGOGOD_MAX_LAYERS）回归测试。

覆盖：
1. layer_limit 解析：缺省 32、显式 14 可回退旧基线、非法/越界回退默认并留说明；
2. 默认进程：prompts.AGENT_SYSTEM / agent / plan_scale / workflow_schema /
   scale_detail 全链一致取 32，33 层被拒绝（2026-12-20 实验通过后集成）；
3. 显式 LEGOGOD_MAX_LAYERS=14：恢复旧 14 层基线，32 层被拒绝（回退通道有效）；
4. 规划网格只随层数轴变化：tall 吃满 32 层、radial 轮面直径取 24、wide 不变；
5. e2e_round --max-layers 环境注入/继承剥离、环境快照与逐题生效值回填。

不调用真实模型：全部走纯计算与子进程导入。
"""
import json
import os
import subprocess
import sys
import unittest
from types import SimpleNamespace
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from legogod import layer_limit  # noqa: E402

DESC_TOWER = ("一座埃菲尔铁塔：四条向外张开的塔腿、三层观景平台、逐层收尖的塔身、"
              "顶部天线，目标约 320 块积木")

_PARTS = [
    {"id": "tower_body", "name": "塔身", "required": True, "source": "塔身", "role": "solid"},
    {"id": "legs", "name": "塔腿", "required": True, "source": "塔腿", "role": "solid"},
    {"id": "platforms", "name": "观景平台", "required": True,
     "source": "观景平台", "role": "solid"},
    {"id": "antenna", "name": "天线", "required": True, "source": "顶部天线", "role": "solid"},
]


def _run_py(code, max_layers=None):
    """在独立进程里执行片段并按 JSON 打印结果（环境变量在导入前设置）。"""
    env = dict(os.environ)
    env["PYTHONIOENCODING"] = "utf-8"
    env.pop("LEGOGOD_MAX_LAYERS", None)
    env["LEGOGOD_SCALE_DETAIL"] = "on"
    if max_layers is not None:
        env["LEGOGOD_MAX_LAYERS"] = str(max_layers)
    proc = subprocess.run([sys.executable, "-c", code], cwd=ROOT, env=env,
                          capture_output=True, text=True, encoding="utf-8",
                          errors="replace", timeout=120)
    if proc.returncode != 0:
        raise AssertionError("子进程失败（%s）：\nSTDOUT:\n%s\nSTDERR:\n%s"
                             % (proc.returncode, proc.stdout[-2000:], proc.stderr[-2000:]))
    lines = [ln for ln in proc.stdout.strip().splitlines() if ln.strip()]
    return json.loads(lines[-1])


_SUBPROCESS_PROBE = r"""
import json
from types import SimpleNamespace
from legogod import agent, prompts, scale_detail, scale_plan, workflow_schema

DESC = "一座埃菲尔铁塔：四条向外张开的塔腿、三层观景平台、逐层收尖的塔身、顶部天线，目标约 320 块积木"
PARTS = [
    {"id": "tower_body", "name": "塔身", "required": True, "source": "塔身", "role": "solid"},
    {"id": "legs", "name": "塔腿", "required": True, "source": "塔腿", "role": "solid"},
    {"id": "platforms", "name": "观景平台", "required": True, "source": "观景平台", "role": "solid"},
    {"id": "antenna", "name": "天线", "required": True, "source": "顶部天线", "role": "solid"},
]

out = {"cap": prompts.MAX_LAYERS, "agentCap": agent.MAX_LAYERS,
       "schemaCap": workflow_schema.MAX_LAYERS, "scaleDetailCap": scale_detail.MAX_LAYERS,
       "tall": scale_plan.plan_grid(320, "tall"),
       "wide": scale_plan.plan_grid(260, "wide"),
       "radial": scale_plan.plan_grid(280, "radial")}

def _layers(n):
    return [{"module": "塔身", "color": "深棕", "rows": ["##", "##"]} for _ in range(n)]

out["validate32"] = agent.validate_design_syntax({"features": ["塔身"], "layers": _layers(32)})[0]
out["validate33"] = agent.validate_design_syntax({"features": ["塔身"], "layers": _layers(33)})[0]

plan = {"grid": {"w": 11, "d": 11}, "layers": 32, "estimatedVoxels": 1280,
        "estimatedParts": 320,
        "features": ["塔腿", "观景平台", "塔身", "天线"],
        "subject": {"mainParts": ["tower_body"],
                    "attachments": ["legs", "platforms", "antenna"], "shape": "tall"},
        "parts": PARTS}
plan16 = dict(plan, grid={"w": 16, "d": 16}, layers=14)
ch = SimpleNamespace(desc=DESC)
out["plan32"] = workflow_schema.check_plan_schema(ch, plan)
out["plan33"] = workflow_schema.check_plan_schema(ch, dict(plan, layers=33))
out["plan14"] = workflow_schema.check_plan_schema(ch, plan16)

ch2 = SimpleNamespace(desc=DESC, mode="fast", plan=plan)
scale_detail.prepare_plan(ch2)
out["guidance"] = scale_detail.plan_guidance(ch2)
out["afterPlan"] = scale_detail.after_plan(ch2, plan)[0]
print(json.dumps(out, ensure_ascii=False))
"""


class LayerLimitParseTest(unittest.TestCase):
    """LEGOGOD_MAX_LAYERS 文本解析与回退。"""

    def test_default_and_valid_values(self):
        self.assertEqual(layer_limit.DEFAULT_MAX_LAYERS, 32)
        self.assertEqual(layer_limit.parse_max_layers(None)[0], 32)
        self.assertEqual(layer_limit.parse_max_layers("")[0], 32)
        self.assertEqual(layer_limit.parse_max_layers("14")[0], 14)
        self.assertEqual(layer_limit.parse_max_layers("32")[0], 32)
        self.assertEqual(layer_limit.parse_max_layers(" 2 ")[0], 2)
        self.assertEqual(layer_limit.parse_max_layers("32")[1], None)

    def test_invalid_and_out_of_range_fall_back_with_note(self):
        for raw in ("abc", "1", "33", "0", "-5", "14.5"):
            value, note = layer_limit.parse_max_layers(raw)
            self.assertEqual(value, 32, raw)
            self.assertTrue(note, "非法值必须留下回退说明：%r" % (raw,))

    def test_max_layers_reads_env(self):
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("LEGOGOD_MAX_LAYERS", None)
            self.assertEqual(layer_limit.max_layers(), 32)
            self.assertTrue(layer_limit.is_default())
        with mock.patch.dict(os.environ, {"LEGOGOD_MAX_LAYERS": "32"}, clear=False):
            self.assertEqual(layer_limit.max_layers(), 32)
            self.assertTrue(layer_limit.is_default())
        with mock.patch.dict(os.environ, {"LEGOGOD_MAX_LAYERS": "14"}, clear=False):
            self.assertEqual(layer_limit.max_layers(), 14)
            self.assertFalse(layer_limit.is_default())


class LayerCapChainTest(unittest.TestCase):
    """默认 32 层在提示词/校验/规划全链一致；显式 14 可回退旧基线。"""

    def test_default_is_32_across_chain(self):
        out = _run_py(_SUBPROCESS_PROBE, max_layers=None)
        self.assertEqual(out["cap"], 32)
        self.assertEqual(out["agentCap"], 32)
        self.assertEqual(out["schemaCap"], 32)
        self.assertEqual(out["scaleDetailCap"], 32)
        self.assertEqual(out["tall"]["layers"], 32)
        self.assertEqual(out["validate32"], [])
        self.assertEqual(out["validate33"], ["层数 33 超过 32"])
        self.assertEqual(out["plan32"], [])
        self.assertEqual(out["plan33"], ["层数 33 不合法（2..32）"])
        self.assertEqual(out["plan14"], [])
        self.assertEqual(out["afterPlan"]["layerCap"], 32)
        self.assertEqual(out["afterPlan"]["plannedGrid"],
                         {"w": 11, "d": 11, "layers": 32})
        self.assertIn("吃满 32 层", out["guidance"])

    def test_explicit_14_restores_old_baseline(self):
        out = _run_py(_SUBPROCESS_PROBE, max_layers=14)
        self.assertEqual(out["cap"], 14)
        self.assertEqual(out["agentCap"], 14)
        self.assertEqual(out["schemaCap"], 14)
        self.assertEqual(out["tall"]["layers"], 14)
        self.assertEqual(out["validate32"], ["层数 32 超过 14"])
        self.assertEqual(out["plan32"], ["层数 32 不合法（2..14）"])
        self.assertEqual(out["plan14"], [])
        self.assertEqual(out["afterPlan"]["layerCap"], 14)
        self.assertIn("吃满 14 层", out["guidance"])
        self.assertIn("16×16×14", out["guidance"])

    def test_env_32_reaches_every_layer_limit_consumer(self):
        out = _run_py(_SUBPROCESS_PROBE, max_layers=32)
        self.assertEqual(out["cap"], 32)
        self.assertEqual(out["agentCap"], 32)
        self.assertEqual(out["schemaCap"], 32)
        self.assertEqual(out["scaleDetailCap"], 32)
        self.assertEqual(out["validate32"], [])
        self.assertEqual(out["validate33"], ["层数 33 超过 32"])
        self.assertEqual(out["plan32"], [])
        self.assertEqual(out["plan33"], ["层数 33 不合法（2..32）"])
        self.assertEqual(out["plan14"], [])
        self.assertEqual(out["afterPlan"]["layerCap"], 32)
        self.assertEqual(out["afterPlan"]["plannedGrid"],
                         {"w": 11, "d": 11, "layers": 32})
        self.assertIn("吃满 32 层", out["guidance"])
        self.assertIn("11×11×32", out["guidance"])
        self.assertNotIn("吃满 14 层", out["guidance"])

    def test_only_layer_axis_changes(self):
        out = _run_py(_SUBPROCESS_PROBE, max_layers=32)
        # 高耸主体：层数吃满 32，底面按同一预算公式收窄（16→11）
        self.assertEqual((out["tall"]["w"], out["tall"]["d"], out["tall"]["layers"]),
                         (11, 11, 32))
        self.assertLessEqual(out["tall"]["w"], 24)
        self.assertEqual(out["tall"]["budget"]["voxels"], 1280)  # MAX_VOX 不联动
        # 轮/环主体：轮面直径 x 宽 ≈ 层数 = 24（受 MAX_WD=24 限制），深 z=6
        self.assertEqual((out["radial"]["w"], out["radial"]["d"], out["radial"]["layers"]),
                         (24, 6, 24))
        # wide（歌剧院类）：预算决定的层数不受 14→32 影响（仍 24×15×10）
        self.assertEqual((out["wide"]["w"], out["wide"]["d"], out["wide"]["layers"]),
                         (24, 15, 10))

    def test_prompt_states_32_layer_cap_and_same_voxel_cap(self):
        out = _run_py(
            "import json\nfrom legogod import prompts\n"
            "print(json.dumps({'system': prompts.AGENT_SYSTEM, 'vox': prompts.MAX_VOX,"
            " 'wd': prompts.MAX_WD}))", max_layers=32)
        self.assertIn("24×24 网格、32 层、5800 体素", out["system"])
        self.assertNotIn("24×24 网格、14 层、5800 体素", out["system"])
        self.assertEqual(out["vox"], 5800)
        self.assertEqual(out["wd"], 24)


class E2ERoundLayerCapTest(unittest.TestCase):
    """tools.e2e_round 的 --max-layers 注入与证据回填。"""

    @classmethod
    def setUpClass(cls):
        from tools import e2e_round
        cls.er = e2e_round

    def _args(self, **overrides):
        data = {"label": "unit", "out": "out", "cases": "M16-M18", "concurrency": 3,
                "timeout": 2100, "port": 8611, "frozen_note": "", "budget": None,
                "experiment": False, "max_layers": None, "scale_detail": "on",
                "record_usage": True, "variant": "new"}
        data.update(overrides)
        return SimpleNamespace(**data)

    def test_service_env_injects_and_strips_max_layers(self):
        args = self._args()
        with mock.patch.dict(os.environ, {"LEGOGOD_MAX_LAYERS": "32"}, clear=False):
            inherited = self.er._service_env(args, None)
            self.assertNotIn("LEGOGOD_MAX_LAYERS", inherited)
            explicit = self.er._service_env(self._args(max_layers=14), None)
            self.assertEqual(explicit["LEGOGOD_MAX_LAYERS"], "14")
            treatment = self.er._service_env(self._args(max_layers=32), None)
            self.assertEqual(treatment["LEGOGOD_MAX_LAYERS"], "32")

    def test_environment_snapshot_records_layer_cap(self):
        with mock.patch.object(self.er, "_git", return_value="stub"):
            env = self.er.environment_snapshot(self._args(max_layers=32), "t0",
                                               routes=None, started_service=True)
        lc = env["layerCap"]
        self.assertEqual(lc["envVar"], "LEGOGOD_MAX_LAYERS")
        self.assertEqual(lc["requested"], 32)
        self.assertTrue(lc["injected"])
        self.assertIsNone(lc["effective"])
        self.assertEqual(lc["allowedRange"], [2, 32])
        self.assertIn("LEGOGOD_MAX_LAYERS", env["experimentEnv"])

        with mock.patch.object(self.er, "_git", return_value="stub"):
            env2 = self.er.environment_snapshot(self._args(), "t0", routes=None,
                                                started_service=True)
        self.assertIsNone(env2["layerCap"]["requested"])
        self.assertFalse(env2["layerCap"]["injected"])

    def test_effective_cap_backfilled_from_run_records(self):
        recs = {("M16", "fast"): {"runRecord": {"scalePlan": {"layerCap": 32}}},
                ("M17", "fast"): {"result": {"scalePlan": {"layerCap": 32}}}}
        value, note, values = self.er._layer_cap_effective(recs)
        self.assertEqual(value, 32)
        self.assertIn("2 例逐题取值一致", note)
        self.assertEqual(len(values), 2)
        self.assertEqual(self.er._layer_cap_effective({})[0], None)
        mixed, note2, _ = self.er._layer_cap_effective(
            {"M16": {"runRecord": {"scalePlan": {"layerCap": 14}}},
             "M17": {"runRecord": {"scalePlan": {"layerCap": 32}}}})
        self.assertEqual(mixed, "mixed")
        self.assertIn("不一致", note2)


if __name__ == "__main__":
    unittest.main()
