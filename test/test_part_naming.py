# -*- coding: utf-8 -*-
"""部位命名可识别性归一化的确定性回归（真实 E2E 缺陷：M01 快速「部位清单缺少墙体」）。"""
from __future__ import annotations

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from legogod import part_naming  # noqa: E402


def test_wall_synonym_replaced_in_name():
    parts = [{"id": "house_body", "name": "两层四壁主体（含白色腰线层）",
              "source": "两层四壁", "role": "solid"}]
    out, records = part_naming.normalize_parts(parts)
    assert out[0]["name"] == "两层墙体主体（含白色腰线层）"
    assert "墙" in out[0]["name"]
    assert out[0]["id"] == "house_body"          # id 不动
    assert out[0]["source"] == "两层四壁"          # source 不动
    assert out[0]["role"] == "solid"              # role 不动
    assert len(records) == 1


def test_name_already_has_wall_token_untouched():
    parts = [{"id": "walls", "name": "两层墙体", "source": "两层四壁"}]
    out, records = part_naming.normalize_parts(parts)
    assert out[0]["name"] == "两层墙体"
    assert records == []


def test_id_has_wall_token_untouched():
    parts = [{"id": "house_body_wall", "name": "两层主体", "source": "两层四壁"}]
    out, records = part_naming.normalize_parts(parts)
    assert out[0]["name"] == "两层主体"
    assert records == []


def test_synonym_only_in_source_appends_canonical():
    parts = [{"id": "body", "name": "两层主体", "source": "两层四壁"}]
    out, records = part_naming.normalize_parts(parts)
    assert "墙" in out[0]["name"]
    assert out[0]["name"].startswith("两层主体")
    assert len(records) == 1


def test_unrelated_parts_untouched():
    parts = [{"id": "roof", "name": "红色坡屋顶", "source": "红色坡屋顶"},
             {"id": "door", "name": "底层门", "source": "一扇门"}]
    out, records = part_naming.normalize_parts(parts)
    assert [p["name"] for p in out] == ["红色坡屋顶", "底层门"]
    assert records == []


def test_body_is_not_treated_as_wall():
    """「车身/body」是合法类别词，不能被当成墙体改名。"""
    parts = [{"id": "car_body", "name": "车身主体", "source": "车身"}]
    out, records = part_naming.normalize_parts(parts)
    assert out[0]["name"] == "车身主体"
    assert records == []


def test_empty_input_is_safe():
    assert part_naming.normalize_parts(None) == ([], [])
    assert part_naming.normalize_parts([]) == ([], [])
