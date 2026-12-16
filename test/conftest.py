# -*- coding: utf-8 -*-
"""pytest 全局夹具：旧机制回归测试默认按旧行为（LEGOGOD_SHAPE_IMPROVE=off）运行。

生产默认启用造型质量改进（见 legogod/shape_improve.py）；本夹具只用于让既有
「旧固定主链/画图预算/几何契约/结构候选」等脚本化夹具保持旧行为，避免新增
需求几何义务改变它们的脚本响应序列。新造型改进行为的测试在用例内显式设置
LEGOGOD_SHAPE_IMPROVE=on，见 test/test_shape_improve.py。

内部证据隔离：公开/干净检出没有 artifacts/ 下的内部基线证据时，只读证据回归用例
不参与收集（不静默跳过）；私有仓库本地有证据时照常收集执行。
"""
import os

import pytest

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_BASELINE = os.path.join(_ROOT, "artifacts", "e2e-20", "shape-baseline-m")
_BASELINE_EVAL = os.path.join(_ROOT, "artifacts", "shape-eval", "baseline-m.json")
_HAS_BASELINE_EVIDENCE = os.path.isdir(_BASELINE) and os.path.isfile(_BASELINE_EVAL)
_HAS_PAIRED_EVIDENCE = os.path.isdir(
    os.path.join(_ROOT, "artifacts", "e2e-20", "20261114-1332-mode20-paired"))

if not _HAS_PAIRED_EVIDENCE:
    collect_ignore = ["test_shape_review.py"]


def pytest_configure(config):
    """注册内部证据标记：只读内部 artifacts 的回归用例（无证据时不收集）。"""
    config.addinivalue_line(
        "markers", "internal_evidence: 读取内部 artifacts 基线证据的回归用例（缺少证据时不收集）")


def pytest_collection_modifyitems(config, items):
    if _HAS_BASELINE_EVIDENCE:
        return
    items[:] = [item for item in items if item.get_closest_marker("internal_evidence") is None]


@pytest.fixture(autouse=True)
def _legacy_shape_improve_default(monkeypatch):
    """未显式指定开关时，测试进程默认关闭造型改进（等价旧行为）。"""
    if "LEGOGOD_SHAPE_IMPROVE" not in os.environ:
        monkeypatch.setenv("LEGOGOD_SHAPE_IMPROVE", "off")
