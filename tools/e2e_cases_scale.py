# -*- coding: utf-8 -*-
"""半目标（规模对照）案例单源：S16 / S17 / S18。

用途（依据 2026-12-17 规模精细化需求 §4.1）：
验证「同样主体、只改目标块数」时，高目标作品是否真的用上了更多零件并带来可见的
造型细节改进。

冻结口径：
  * 需求原文由 tools/e2e_cases_mode20.py 的冻结 M 原文**只改目标数字**生成，
    其余逐字不变（用正则替换结尾的「目标约 N 块积木」，并在生成后断言其余部分
    完全一致）。不得改写、补充或删标点。
  * 目标块数 N 取 M 原文目标的一半：M16 320→160、M17 260→130、M18 280→140。
  * require_parts 与 checks 原样复用 M 组（主体与造型要求不变，规模变小了）。
  * S 组不进入正式 40 题分母；跑批必须用独立输出目录。

用法：
    python -m tools.e2e_cases_scale --list     # 案例摘要
    python -m tools.e2e_cases_scale --audit    # 结构自检
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from tools.e2e_cases_mode20 import M_CASES, parse_target_blocks  # noqa: E402

# 半目标对照组：M 案例 id → 半目标案例 id 与目标块数。
SCALE_PAIRS = (
    ("M16", "S16", 160),
    ("M17", "S17", 130),
    ("M18", "S18", 140),
)

# 冻结原文里的目标句式：结尾的「目标约 N 块积木」。
_TARGET_TAIL_RE = re.compile(r"目标约\s*[0-9]{1,6}\s*块积木\s*$")


def _m_case(case_id):
    for c in M_CASES:
        if c["id"] == case_id:
            return c
    return None


def _half_desc(desc, half_target):
    """把冻结 M 原文的目标数字换成半目标值；其余部分必须逐字不变。"""
    m = _TARGET_TAIL_RE.search(desc)
    if not m:
        raise ValueError(f"冻结原文没有可替换的目标句式：{desc!r}")
    head = desc[:m.start()]
    new = head + f"目标约 {half_target} 块积木"
    if new[:m.start()] != desc[:m.start()]:
        raise ValueError("替换目标数字时改动了原文其它部分")
    return new


def _build():
    out = []
    for m_id, s_id, half in SCALE_PAIRS:
        src = _m_case(m_id)
        if src is None:
            raise ValueError(f"找不到冻结 M 案例：{m_id}")
        desc = _half_desc(src["desc"], half)
        parsed = parse_target_blocks(desc)
        if parsed != half:
            raise ValueError(f"{s_id} 需求原文解析出的目标块数 {parsed} != {half}")
        out.append({
            "id": s_id,
            "name": f"{src['name']}（半目标 {half}）",
            "tier": src.get("tier"),
            "desc": desc,
            "target_blocks": half,
            "source_case": m_id,
            "full_target_blocks": src.get("target_blocks"),
            "notes": f"半目标对照：{m_id} 原文只改目标数字（{src.get('target_blocks')}→{half}），"
                     f"其余逐字不变；不计入正式 40 题分母",
            "require_parts": list(src.get("require_parts") or []),
            "checks": list(src.get("checks") or []),
        })
    return out


SCALE_CASES = _build()
SCALE_EXPECTED_IDS = [s_id for _m, s_id, _t in SCALE_PAIRS]


def all_scale_cases():
    """全部半目标案例（供浏览器执行器合并案例池）。"""
    return list(SCALE_CASES)


def find_scale_case(case_id):
    """按 id 查半目标案例；查不到返回 None。"""
    for c in SCALE_CASES:
        if c["id"].upper() == str(case_id or "").upper():
            return c
    return None


def desc_sha256(desc):
    return hashlib.sha256((desc or "").encode("utf-8")).hexdigest()


def audit_scale_cases():
    """结构自检：数量、id、目标一致、原文只改了数字、checks 非空。"""
    problems = []
    if len(SCALE_CASES) != len(SCALE_PAIRS):
        problems.append(f"案例数 {len(SCALE_CASES)} != 预期 {len(SCALE_PAIRS)}")
    if [c["id"] for c in SCALE_CASES] != SCALE_EXPECTED_IDS:
        problems.append(f"案例 id 顺序异常：{[c['id'] for c in SCALE_CASES]}")
    for case in SCALE_CASES:
        src = _m_case(case["source_case"])
        if src is None:
            problems.append(f"{case['id']} 缺少来源 M 案例")
            continue
        if parse_target_blocks(case["desc"]) != case["target_blocks"]:
            problems.append(f"{case['id']} 目标块数与原文不一致")
        if case["target_blocks"] * 2 != src.get("target_blocks"):
            problems.append(f"{case['id']} 目标 {case['target_blocks']} 不是 "
                            f"{src.get('target_blocks')} 的一半")
        if not case["desc"].endswith(f"目标约 {case['target_blocks']} 块积木"):
            problems.append(f"{case['id']} 原文结尾不是目标句式")
        if not case["checks"]:
            problems.append(f"{case['id']} checks 为空")
        if not case["require_parts"]:
            problems.append(f"{case['id']} require_parts 为空")
        if case.get("tier") != src.get("tier"):
            problems.append(f"{case['id']} tier 与来源不一致")
    return problems


def main():
    argv = sys.argv[1:]
    if "--audit" in argv:
        problems = audit_scale_cases()
        if problems:
            for p in problems:
                print(f"[FAIL] {p}")
            return 1
        print(f"[OK] 半目标案例 {len(SCALE_CASES)} 个自检通过："
              + "、".join(f"{c['id']}({c['target_blocks']})" for c in SCALE_CASES))
        return 0
    if "--list" in argv:
        for c in SCALE_CASES:
            print(f"{c['id']}\t{c['tier']}\t{c['target_blocks']}\t{c['name']}\t{c['desc']}")
        return 0
    print(json.dumps(SCALE_CASES, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
