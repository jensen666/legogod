# -*- coding: utf-8 -*-
"""断言链纯附加性校验：证明改动断言源文件没有改变任何逐题判定。

用途：断言链（tools/e2e_assert*.py）改动会改变冻结清单里的断言版本号
（m-assert-v1-<hash>）。如果改动是**纯附加**（只新增字段、不改任何判定），
就可以合法地重新冻结清单与测量重放产物；如果判定变了，就必须重新跑基线。

做法（不改动仓库任何文件）：
  1. 把 git 里的原始（HEAD）断言文件写到临时目录；
  2. 在子进程里把这些模块**预注册**进 sys.modules，使后续 import 使用旧代码，
     再跑基线复算 → 得到「旧判定」；
  3. 用当前工作区代码跑同一复算 → 得到「新判定」；
  4. 逐题比较真实判定字段（machinePass / reasons / 块数比 / 断言结论 / 交付状态）；
  5. **正对照**：另跑一份注入了哨兵补丁的影子代码，必须与新版出现差异——
     否则说明影子机制没生效或差异检不出来，「0 差异」不可信；
  6. 另对 R 组（压力复核）历史产物逐例比较断言结果，确认公共断言文件的改动
     没有改变 R 组判定（只改变版本号）。

用法：
    python -m tools.assert_additive_check          # M 组 + 正对照 + R 组
    python -m tools.assert_additive_check --skip-r # 跳过 R 组
退出码：0 = 判定逐题一致（可再冻结）；1 = 有差异或正对照失败（需人工复核并重跑基线）
"""
import json
import os
import pathlib
import subprocess
import sys
import tempfile

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

# 参与断言版本哈希的源文件（与 tools/shape_manifest.ASSERT_*_FILES 同口径）
FILES = ("tools/e2e_assert.py", "tools/e2e_assert_20.py", "tools/e2e_assert_g.py",
         "tools/e2e_assert_new20.py", "tools/e2e_assert_mode20.py",
         "tools/e2e_cases_20.py", "tools/e2e_cases_g.py", "tools/e2e_cases_new20.py",
         "tools/e2e_cases_mode20.py")

BASELINE_ROUND = "artifacts/e2e-20/shape-baseline-m"

# 正对照补丁：让 M 组断言在影子副本里必然失败，用于验证「影子代码确实生效、
# 且判定差异能被检出」。只作用于临时目录里的影子副本，不触碰仓库。
SENTINEL_FILE = "tools/e2e_assert_mode20.py"
SENTINEL_ANCHOR = "    errors = generic_errors + requirement_errors + mode_errors"
SENTINEL_PATCH = ('    errors = ["SHADOW_SENTINEL"] + generic_errors '
                  '+ requirement_errors + mode_errors')

BOOTSTRAP = '''# -*- coding: utf-8 -*-
"""把 HEAD 版断言模块预注册进 sys.modules，再执行指定的评估入口。"""
import importlib.util
import os
import sys

SHADOW = os.environ["ASSERT_SHADOW_DIR"]
FILES = %(files)r
MODE = os.environ.get("ASSERT_MODE", "m")

import tools  # noqa: F401  先导入父包，子模块注册才有归属

for _rel in FILES:
    _name = _rel[:-3].replace("/", ".")
    _path = os.path.join(SHADOW, *_rel.split("/"))
    _spec = importlib.util.spec_from_file_location(_name, _path)
    _mod = importlib.util.module_from_spec(_spec)
    sys.modules[_name] = _mod
    _spec.loader.exec_module(_mod)

if MODE == "m":
    import tools.shape_accept as sa
    sys.exit(sa.main(["--baseline-only", "--out-dir", sys.argv[1]]))
else:
    import tools.e2e_assert_r as ar
    _out_dir = os.environ.get("ASSERT_OUT_DIR", ".")
    os.makedirs(_out_dir, exist_ok=True)
    _code = 0
    for _run in sys.argv[1:]:
        _name = os.path.basename(os.path.dirname(_run)) + "_" + os.path.basename(_run)
        _code = ar.main([_run, "--json", os.path.join(_out_dir, _name)]) or _code
    sys.exit(_code)
'''


def _git_show_bytes(rel):
    proc = subprocess.run(["git", "show", f"HEAD:{rel}"], cwd=ROOT, capture_output=True, check=True)
    return proc.stdout


def _write_shadow(tmp, sentinel=False):
    """把 HEAD 版断言文件写到临时目录，返回该目录。"""
    shadow = tmp / ("shadow_sentinel" if sentinel else "shadow")
    for rel in FILES:
        data = _git_show_bytes(rel)
        if sentinel and rel == SENTINEL_FILE:
            text = data.decode("utf-8")
            if text.count(SENTINEL_ANCHOR) != 1:
                raise RuntimeError("正对照补丁锚点未唯一命中，无法验证影子机制")
            data = text.replace(SENTINEL_ANCHOR, SENTINEL_PATCH).encode("utf-8")
        target = shadow / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)
    return shadow


def _run(cmd, env_extra=None):
    env = {**os.environ, "PYTHONIOENCODING": "utf-8", "PYTHONPATH": str(ROOT)}
    if env_extra:
        env.update(env_extra)
    return subprocess.run(cmd, cwd=ROOT, env=env, capture_output=True, text=True,
                          encoding="utf-8", errors="replace", timeout=1800)


def _verdicts(data):
    """从基线评估 JSON 提取逐题**真实判定**字段。

    注意：评估 JSON 的结构是 tasks[].{qualified, targetBlock, assertion, ...}，
    不存在 requirement_tier 顶层字段（那是断言器内部结构），早期版本按
    requirement_tier 取值会得到空字典，比较结果毫无意义。
    """
    out = {}
    for t in (data or {}).get("tasks") or []:
        key = f"{t.get('case')}:{t.get('mode') or t.get('arm')}"
        q = t.get("qualified") or {}
        tb = t.get("targetBlock") or {}
        a = t.get("assertion") or {}
        out[key] = {
            "machinePass": q.get("machinePass"),
            "qualified": q.get("qualified"),
            "status": q.get("status"),
            "reasons": list(q.get("reasons") or []),
            "target": tb.get("target"),
            "actual": tb.get("actual"),
            "ratio": tb.get("ratio"),
            "thresholdMet": tb.get("thresholdMet"),
            "recordedAssertionOk": a.get("recordedAssertionOk"),
            "freshAssertionOk": a.get("freshAssertionOk"),
            "replayMatch": a.get("replayMatch"),
            "assertionError": a.get("error"),
            "taskOk": t.get("taskOk"),
            "delivered": t.get("delivered"),
            "digital": t.get("digital"),
        }
    return out


def _eval_m_new(out_dir):
    proc = _run([sys.executable, "-m", "tools.shape_accept", "--baseline-only",
                 "--baseline-round", BASELINE_ROUND, "--out-dir", str(out_dir)])
    for p in sorted(out_dir.glob("*.json")):
        try:
            data = json.loads(p.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if isinstance(data, dict) and data.get("tasks"):
            return data, proc
    return None, proc


def _eval_m_old(shadow, out_dir):
    boot = shadow.parent / f"bootstrap_{shadow.name}.py"
    boot.write_text(BOOTSTRAP % {"files": FILES}, encoding="utf-8")
    proc = _run([sys.executable, str(boot), str(out_dir)],
                {"ASSERT_SHADOW_DIR": str(shadow), "ASSERT_MODE": "m"})
    for p in sorted(out_dir.glob("*.json")):
        try:
            data = json.loads(p.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if isinstance(data, dict) and data.get("tasks"):
            return data, proc
    return None, proc


def _r_runs():
    """R 组历史产物里的 run 文件（只读）。"""
    return sorted((ROOT / "artifacts" / "e2e-20").glob("*/R??.json"))


def _r_verdict(path):
    """R 组单例判定摘要（只取影响通过与否的字段）。"""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        return {"readError": f"{type(exc).__name__}"}
    return {
        "assertion_ok": data.get("assertion_ok"),
        "assertion_errors": list(data.get("assertion_errors") or []),
        "bricks": data.get("bricks"),
        "bricks_ratio": data.get("bricks_ratio"),
        "target_blocks": data.get("target_blocks"),
        "final_gate_ok": data.get("final_gate_ok"),
        "validation_ok": data.get("validation_ok"),
        "review_overall": data.get("review_overall"),
        "task_ok": data.get("task_ok"),
    }


def _check_r(shadow, tmp):
    """R 组：旧代码（预注册）与当前代码分别对历史产物断言，逐例比较。"""
    runs = _r_runs()
    if not runs:
        print("[R] 没有找到历史 R 组产物，跳过。")
        return 0
    old_dir = tmp / "r_old"
    old_dir.mkdir(parents=True, exist_ok=True)
    boot = shadow.parent / f"bootstrap_{shadow.name}_r.py"
    boot.write_text(BOOTSTRAP % {"files": FILES}, encoding="utf-8")
    proc = _run([sys.executable, str(boot)] + [str(p) for p in runs],
                {"ASSERT_SHADOW_DIR": str(shadow), "ASSERT_MODE": "r",
                 "ASSERT_OUT_DIR": str(old_dir)})
    diffs = []
    for path in runs:
        old_file = old_dir / (path.parent.name + "_" + path.name)
        new_file = tmp / "r_new" / (path.parent.name + "_" + path.name)
        new_file.parent.mkdir(parents=True, exist_ok=True)
        _run([sys.executable, "-m", "tools.e2e_assert_r", str(path), "--json", str(new_file)])
        old = _r_verdict(old_file) if old_file.exists() else {"missing": True}
        new = _r_verdict(new_file) if new_file.exists() else {"missing": True}
        if old != new:
            diffs.append((path.parent.name + "/" + path.name, old, new))
    print(f"[R] 历史产物 {len(runs)} 例，判定差异 {len(diffs)} 例"
          + (f"（旧版运行退出码 {proc.returncode}）" if proc.returncode else ""))
    for name, old, new in diffs[:5]:
        print(f"  {name}:\n    旧={json.dumps(old, ensure_ascii=False)[:240]}"
              f"\n    新={json.dumps(new, ensure_ascii=False)[:240]}")
    return len(diffs)


def main():
    skip_r = "--skip-r" in sys.argv[1:]
    tmp = pathlib.Path(tempfile.mkdtemp(prefix="assert-additive-"))
    shadow = _write_shadow(tmp, sentinel=False)
    ctrl_shadow = _write_shadow(tmp, sentinel=True)

    old_data, old_proc = _eval_m_old(shadow, tmp / "m_old")
    new_data, new_proc = _eval_m_new(tmp / "m_new")
    ctrl_data, ctrl_proc = _eval_m_old(ctrl_shadow, tmp / "m_ctrl")
    if old_data is None or new_data is None or ctrl_data is None:
        print("基线复算失败，无法比较。")
        for label, proc in (("旧", old_proc), ("新", new_proc), ("正对照", ctrl_proc)):
            print(f"  {label}：", (proc.stderr or proc.stdout or "")[-600:])
        return 1

    old = _verdicts(old_data)
    new = _verdicts(new_data)
    ctrl = _verdicts(ctrl_data)
    keys = sorted(set(old) | set(new))

    ctrl_diffs = [k for k in keys if ctrl.get(k) != new.get(k)]
    shadow_ok = len(ctrl_diffs) > 0
    print(f"正对照（影子注入哨兵后应检出差异）：差异 {len(ctrl_diffs)} 题 → "
          + ("影子机制生效、差异可被检出" if shadow_ok else "影子机制可疑，判定不可信"))
    if not shadow_ok:
        print("结论：正对照未检出差异，不能证明「0 差异」，判定失败。")
        return 1

    diffs = [(k, old.get(k), new.get(k)) for k in keys if old.get(k) != new.get(k)]
    print(f"逐题判定对比：共 {len(keys)} 题，差异 {len(diffs)} 题")
    for k, o, n in diffs[:10]:
        print(f"  {k}:\n    旧={json.dumps(o, ensure_ascii=False)[:300]}"
              f"\n    新={json.dumps(n, ensure_ascii=False)[:300]}")
    print("结论：" + ("判定完全一致（纯附加改动，可再冻结）" if not diffs
                     else "判定有差异，必须重跑基线后再冻结"))

    r_diffs = 0
    if not skip_r:
        r_diffs = _check_r(shadow, tmp)
        if r_diffs:
            print("结论：R 组判定有差异，必须重跑 R 组基线后再冻结。")
    return 0 if (not diffs and not r_diffs) else 1


if __name__ == "__main__":
    raise SystemExit(main())
