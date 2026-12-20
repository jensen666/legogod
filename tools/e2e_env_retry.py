# -*- coding: utf-8 -*-
"""环境原因失败（模型端点 HTTP 429 限流）的同条件复跑助手。

背景：真实 E2E 跑批时，模型端点会按速率限流。命中限流的任务会**立刻失败**
（`内部异常: HTTP Error 429: Too Many Requests`），这是**环境原因**，不是产品缺陷。
按验收纪律：环境类失败可同条件复跑并披露；产品类失败一律不重跑。

本脚本：
  1. 扫描轮次目录里的逐题记录，找出 429 限流失败的任务；
  2. 把这些任务的失败记录归档为 `<CASE>/<arm>/env-failed-<stamp>.json`（不丢证据）；
  3. 移除原记录（这样 --resume 才会重跑它们），并写 `env-retries.json` 留痕；
  4. 可选：用与原轮次**相同**的参数（服务端口、开关、并发、时限、记录用量）复跑这些任务
     —— 复跑走 `tools.e2e_round`，会按原轮次配置重新起服务，参数从 environment.json 读取。

用法：
    python -m tools.e2e_env_retry --round artifacts/e2e-20/20261219-scale-new --cooldown 240 --rerun
"""
from __future__ import annotations

import argparse
import glob
import json
import os
import shutil
import subprocess
import sys
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from tools.e2e_browser_20 import is_rate_limited  # noqa: E402


def _load(path):
    try:
        with open(path, encoding="utf-8") as fh:
            return json.load(fh)
    except (OSError, ValueError):
        return None


def find_rate_limited(round_dir):
    """返回 [(record_path, record, case, arm)]：429 限流失败的逐题记录。"""
    out = []
    for path in sorted(glob.glob(os.path.join(round_dir, "*", "*", "*.json"))):
        stem = os.path.splitext(os.path.basename(path))[0]
        if not (stem[:1].isalpha() and stem[1:].isdigit()):
            continue
        rec = _load(path)
        if not isinstance(rec, dict):
            continue
        if not is_rate_limited(rec):
            continue
        arm = os.path.basename(os.path.dirname(path))
        case = os.path.basename(os.path.dirname(os.path.dirname(path)))
        out.append((path, rec, case, arm))
    return out


def _rel(path):
    """相对仓库根的路径；跨盘符时回退为绝对路径（relpath 在 Windows 上会抛 ValueError）。"""
    try:
        return os.path.relpath(path, ROOT).replace(os.sep, "/")
    except ValueError:
        return path.replace(os.sep, "/")


def archive_and_clear(round_dir, hits, stamp):
    """归档失败记录并移除原记录（保留证据，同时让 --resume 重新跑这些任务）。"""
    log = []
    for path, rec, case, arm in hits:
        backup = os.path.join(os.path.dirname(path), "env-failed-%s.json" % stamp)
        shutil.copy2(path, backup)
        os.remove(path)
        log.append({
            "case": case, "arm": arm, "runKey": rec.get("runKey") or "%s-%s" % (case, arm),
            "status": rec.get("status"), "outcome": rec.get("outcome"),
            "error": str((rec.get("result") or {}).get("error") or rec.get("error") or "")[:200],
            "archived": _rel(backup),
        })
    return log


def build_command(round_dir, env, cases, modes, concurrency, stagger, note_suffix):
    """按原轮次参数拼出复跑命令（单变量对照口径不变：同一开关、同一断言、同一模型）。"""
    scale = (env.get("scaleDetail") or {}).get("requested") or "off"
    cmd = [sys.executable, "-m", "tools.e2e_round",
           "--cases", ",".join(cases),
           "--modes", modes,
           "--out", round_dir,
           "--resume",
           "--label", str(env.get("label") or "env-retry"),
           "--port", str(env.get("port") or 8611),
           "--concurrency", str(concurrency),
           "--timeout", str(env.get("timeoutS") or 2100),
           "--scale-detail", scale,
           "--frozen-note", (str(env.get("frozenNote") or "") + note_suffix).strip()]
    if env.get("variant"):
        cmd += ["--variant", str(env["variant"])]
    if env.get("recordUsage"):
        cmd += ["--record-usage"]
    if env.get("routes"):
        cmd += ["--routes", str(env["routes"])]
    if env.get("skipBoundaries"):
        cmd += ["--skip-boundaries"]
    return cmd


def retry_env(env):
    """复跑时的子进程环境：**必须重放原轮次的模型**，否则会掉回 .env 的默认模型。

    口径要求「同条件复跑」。若不重放 `LEGOGOD_MODEL`，
    服务会用 `.env` 里的默认模型（本项目当前是 deepseek-v4.1-flash，
    其周额度已用尽），复跑就会以 429 失败——**看起来像限流复跑无效，
    其实是模型换了**，会把环境类失败误判成产品类失败。
    """
    child = dict(os.environ)
    model = (env.get("actualModel") or env.get("modelConfigured")
             or env.get("modelEnvVar"))
    if model:
        child["LEGOGOD_MODEL"] = str(model)
        allowed = child.get("LEGOGOD_ALLOWED_MODELS") or ""
        names = [n.strip() for n in allowed.split(",") if n.strip()]
        if str(model) not in names:
            names.append(str(model))
        child["LEGOGOD_ALLOWED_MODELS"] = ",".join(names)
    return child


def main(argv=None):
    ap = argparse.ArgumentParser(description="429 限流失败任务的同条件复跑助手")
    ap.add_argument("--round", required=True, help="轮次目录")
    ap.add_argument("--modes", default=None, help="模式（fast,fidelity）；缺省按失败记录里的臂")
    ap.add_argument("--cooldown", type=float, default=240.0, help="复跑前冷却秒数")
    ap.add_argument("--rerun", action="store_true", help="归档后立即复跑这些任务")
    ap.add_argument("--concurrency", type=int, default=1)
    ap.add_argument("--stagger", type=float, default=30.0)
    ap.add_argument("--rounds", type=int, default=1, help="最多复跑轮数（每轮只跑仍限流的任务）")
    args = ap.parse_args(argv)

    round_dir = os.path.abspath(args.round)
    env = _load(os.path.join(round_dir, "environment.json")) or {}
    total_retried = []
    for rnd in range(1, max(1, args.rounds) + 1):
        hits = find_rate_limited(round_dir)
        if not hits:
            print("没有 429 限流失败的任务，无需复跑。")
            break
        stamp = time.strftime("%Y%m%d-%H%M%S")
        log = archive_and_clear(round_dir, hits, stamp)
        cases = sorted({item["case"] for item in log})
        arms = sorted({item["arm"] for item in log})
        modes = args.modes or ",".join(arms)
        note = ";env-retry=%d(rate-limited-429,case=%s)" % (rnd, ",".join(cases))
        out_log = os.path.join(round_dir, "env-retries.json")
        entry = {"pass": rnd, "stamp": stamp, "count": len(log), "cases": cases,
                 "items": [{"case": i["case"], "arm": i["arm"], "status": i["status"],
                            "archived": i["archived"]} for i in log]}
        total_retried.append(entry)
        payload = {"round": _rel(round_dir),
                   "pass": rnd, "stamp": stamp, "count": len(log), "cases": cases,
                   "items": log,
                   "policy": "环境原因（模型端点 429 限流）同条件复跑并披露；产品类失败不重跑",
                   "rounds": total_retried}
        with open(out_log, "w", encoding="utf-8") as fh:
            json.dump(payload, fh, ensure_ascii=False, indent=2)
        print("已归档 %d 个 429 限流失败任务（案例：%s）→ %s"
              % (len(log), ",".join(cases), os.path.relpath(out_log, ROOT)))
        if not args.rerun:
            print("未加 --rerun，只归档不复跑。")
            break
        cmd = build_command(round_dir, env, cases, modes, args.concurrency, args.stagger, note)
        print("冷却 %ss 后复跑：%s" % (args.cooldown, " ".join(cmd)))
        time.sleep(max(0.0, args.cooldown))
        proc = subprocess.run(cmd, cwd=ROOT, env=retry_env(env))
        print("复跑退出码：%s" % proc.returncode)
        if proc.returncode not in (0, 1, 2):
            break
    return 0


def payload_round(payload):
    """单轮复跑的精简留痕（供报告披露）。"""
    return {"pass": payload.get("pass"), "stamp": payload["stamp"],
            "count": payload["count"], "cases": payload["cases"],
            "items": [{"case": i["case"], "arm": i["arm"], "status": i["status"],
                       "archived": i["archived"]} for i in payload["items"]]}


if __name__ == "__main__":
    raise SystemExit(main())
