# -*- coding: utf-8 -*-
"""门槛通过后：把目标规模功能改为**默认启用**，并留下可审计的启用记录。

前置闸门：必须提供 `tools/check_gates.py` 产出的门槛判定 JSON，且
`allowDefaultEnable == true`。否则**拒绝执行**（退出码 3）——
需求 §五 第 5 项「所有门槛通过后才默认启用」。

执行内容：
  1. `legogod/scale_detail.py`：新增 `DEFAULT_ENABLED` 常量，`enabled()` 改为
     「显式 on → 开 / 显式 off → 关 / 未设置 → 取默认值」。**回退方式不变**：
     `LEGOGOD_SCALE_DETAIL=off` 仍然即时关掉，无需回滚代码。
  2. `test/test_scale_plan.py`：把「默认关闭」的断言改为「默认启用 + 显式 off 仍可回退」。
  3. 跑受影响测试，结果写进启用记录（不通过就不算启用成功）。
  4. 写 `artifacts/e2e-20/scale-default-enable.json`（含门槛判定引用、改动摘要、测试结果）。

用法：
    python -m tools.apply_scale_default_on --gates <gates.json>
    python -m tools.apply_scale_default_on --gates <gates.json> --dry-run   # 只检查不落盘
    python -m tools.apply_scale_default_on --gates <gates.json> --force     # 门槛未过也强制（留证说明）
"""
from __future__ import annotations

import argparse
import io
import json
import os
import subprocess
import sys
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)
PY = sys.executable

TARGET = os.path.join(ROOT, "legogod", "scale_detail.py")
TEST_TARGET = os.path.join(ROOT, "test", "test_scale_plan.py")
RECORD = os.path.join(ROOT, "artifacts", "e2e-20", "scale-default-enable.json")

OLD_ENABLED = '''def enabled():
    """是否启用目标规模规划与画稿校验（默认关；显式开启才改变行为）。"""
    raw = (os.environ.get(ENV_SCALE_DETAIL) or "").strip().lower()
    return raw in _ON_VALUES'''

NEW_ENABLED = '''# 默认启用状态（需求 §五 第 5 项：全部门槛通过后才默认启用）。
# 由 tools/apply_scale_default_on.py 在门槛通过后置为 True；
# 回退方式不变：显式设置 LEGOGOD_SCALE_DETAIL=off 即刻关闭，无需回滚代码。
DEFAULT_ENABLED = True
_OFF_VALUES = ("0", "off", "false", "no")


def enabled():
    """是否启用目标规模规划与画稿校验。

    判定顺序：显式真值 → 显式假值 → 默认值（DEFAULT_ENABLED）。
    """
    raw = (os.environ.get(ENV_SCALE_DETAIL) or "").strip().lower()
    if raw in _ON_VALUES:
        return True
    if raw in _OFF_VALUES:
        return False
    return DEFAULT_ENABLED'''

OLD_TEST = '''    def test_default_is_disabled(self):
        os.environ.pop("LEGOGOD_SCALE_DETAIL", None)
        self.assertFalse(scale_detail.enabled())'''

NEW_TEST = '''    def test_default_is_enabled(self):
        """门槛通过后默认启用（需求 §五 第 5 项）；显式 off 仍是回退方式。"""
        os.environ.pop("LEGOGOD_SCALE_DETAIL", None)
        self.assertTrue(scale_detail.enabled())
        os.environ["LEGOGOD_SCALE_DETAIL"] = "off"
        try:
            self.assertFalse(scale_detail.enabled())
        finally:
            os.environ.pop("LEGOGOD_SCALE_DETAIL", None)'''

OLD_DOC = "  6. 开关兼容：LEGOGOD_SCALE_DETAIL 默认关闭，关闭时行为与旧版一致。"
NEW_DOC = ("  6. 开关兼容：LEGOGOD_SCALE_DETAIL 门槛通过后默认启用；显式关闭时行为与旧版一致。")

TESTS = ["test/test_scale_plan.py", "test/test_scale_workflow.py",
         "test/test_scale_guard_and_coverage.py", "test/test_e2e_env_retry_disclosure.py",
         "test/test_scale_review_split_modes.py"]


def _load(path):
    with io.open(path, encoding="utf-8") as fh:
        return json.load(fh)


def _write(path, text):
    with io.open(path, "w", encoding="utf-8", newline="\n") as fh:
        fh.write(text)


def main(argv=None):
    ap = argparse.ArgumentParser(description="门槛通过后默认启用目标规模功能")
    ap.add_argument("--gates", required=True, help="tools/check_gates.py 产出的门槛判定 JSON")
    ap.add_argument("--dry-run", action="store_true", help="只检查前置与改动计划，不落盘")
    ap.add_argument("--force", action="store_true", help="门槛未通过也强制执行（会在记录里标注）")
    args = ap.parse_args(argv)

    gates_path = args.gates if os.path.isabs(args.gates) else os.path.join(ROOT, args.gates)
    if not os.path.isfile(gates_path):
        print("❌ 找不到门槛判定文件：%s" % args.gates)
        return 2
    gates = _load(gates_path)
    allow = bool(gates.get("allowDefaultEnable"))
    print("门槛判定：必过项 %s/%s 达成；allowDefaultEnable=%s"
          % (gates.get("必过项通过"), gates.get("必过项总数"), allow))
    if not allow and not args.force:
        print("❌ 门槛未全部通过，按需求 §五 第 5 项**不得默认启用**。")
        for b in gates.get("blockers") or []:
            print("   - %s" % b)
        return 3

    with io.open(TARGET, encoding="utf-8") as fh:
        src = fh.read()
    already = "DEFAULT_ENABLED" in src
    plan = []
    if already:
        plan.append("legogod/scale_detail.py：已有 DEFAULT_ENABLED（按当前值保持）")
    elif OLD_ENABLED in src:
        plan.append("legogod/scale_detail.py：enabled() 改为「显式 on/off + 默认值」")
    else:
        print("❌ 未找到 enabled() 的预期源码，放弃修改（请人工确认）")
        return 4
    with io.open(TEST_TARGET, encoding="utf-8") as fh:
        tsrc = fh.read()
    if OLD_TEST in tsrc:
        plan.append("test/test_scale_plan.py：默认关闭断言 → 默认启用 + 显式 off 可回退")
    elif "test_default_is_enabled" in tsrc:
        plan.append("test/test_scale_plan.py：已是默认启用断言（保持）")
    else:
        print("❌ 未找到默认关闭断言，放弃修改（请人工确认）")
        return 4
    if OLD_DOC in tsrc:
        plan.append("test/test_scale_plan.py：文件头「开关兼容」说明同步更新")
    print("改动计划：")
    for p in plan:
        print("  - %s" % p)
    if args.dry_run:
        print("--dry-run：未落盘。")
        return 0

    if not already:
        _write(TARGET, src.replace(OLD_ENABLED, NEW_ENABLED, 1))
        print("已修改 legogod/scale_detail.py")
    if OLD_TEST in tsrc:
        tsrc = tsrc.replace(OLD_TEST, NEW_TEST, 1)
    if OLD_DOC in tsrc:
        tsrc = tsrc.replace(OLD_DOC, NEW_DOC, 1)
    _write(TEST_TARGET, tsrc)
    print("已修改 test/test_scale_plan.py")

    env = dict(os.environ, PYTHONIOENCODING="utf-8", PYTHONPATH=ROOT)
    proc = subprocess.run([PY, "-m", "pytest"] + TESTS + ["-q"], cwd=ROOT,
                          capture_output=True, text=True, encoding="utf-8",
                          errors="replace", env=env)
    tail = [ln for ln in (proc.stdout or "").splitlines() if ln.strip()]
    print("受影响测试：exit=%d  %s" % (proc.returncode, tail[-1] if tail else ""))

    record = {
        "schemaVersion": "scale-default-enable/1",
        "generatedAt": time.strftime("%Y-%m-%dT%H:%M:%S"),
        "gatesFile": os.path.relpath(gates_path, ROOT).replace(os.sep, "/"),
        "gatesAllowDefaultEnable": allow,
        # 门槛判定里的豁免项要随启用记录一起留痕（谁、为什么豁免了哪一项）
        "gatesWaiver": gates.get("waiver"),
        "forced": bool(args.force and not allow),
        "forcedNote": ("--force：门槛未通过仍强制默认启用（属违背验收纪律，已留证）"
                       if (args.force and not allow) else None),
        "changes": plan,
        "tests": {"files": TESTS, "exit": proc.returncode,
                  "summary": tail[-1] if tail else None},
        "rollback": "设置 LEGOGOD_SCALE_DETAIL=off 即刻关闭（无需回滚代码）",
        "nextStep": ("跑两个真实生产入口冒烟：1 个快速 + 1 个高保真，"
                     "关闭实验开关后从普通用户入口进入"),
        "ok": proc.returncode == 0,
    }
    os.makedirs(os.path.dirname(RECORD), exist_ok=True)
    with io.open(RECORD, "w", encoding="utf-8", newline="\n") as fh:
        fh.write(json.dumps(record, ensure_ascii=False, indent=1))
    print("启用记录：%s" % os.path.relpath(RECORD, ROOT))
    if proc.returncode != 0:
        print("❌ 受影响测试未通过，默认启用视为未完成（请先修复）")
        return 5
    print("✅ 默认启用完成。下一步：跑两个真实生产入口冒烟（1 快速 + 1 高保真）。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
