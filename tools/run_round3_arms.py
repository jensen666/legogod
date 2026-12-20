# -*- coding: utf-8 -*-
"""第 3 轮（20261219c）三臂真实 E2E 的启动器（独立进程 + 端点预检）。

要点：
  * 端点预检：启动前先探一次 MiniMax，仍 429 就**不启动**（避免再造一轮污染数据）；
  * 独立进程：三臂各起一个 detached 进程，父进程退出后仍继续跑，产物落盘不丢；
  * 单变量对照：三臂共用同一份代码与同一模型，唯一变量是 LEGOGOD_SCALE_DETAIL；
  * 环境类失败：启用内置同条件复跑（--env-retry-rounds），只复跑不排除，分母不变；
  * 并发与错峰：每臂并发 1 + 臂内错峰，臂间再错开，降低模型端点瞬时压力。

用法：
    python tools/run_round3_arms.py --out-suffix 20261219c
    python tools/run_round3_arms.py --status        # 查看进程是否存活
    python tools/run_round3_arms.py --stop          # 停掉三臂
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
sys.path.insert(0, ROOT)

ART = os.path.join(ROOT, "artifacts", "e2e-20")
STATE = os.path.join(ART, "round3-arms.json")
PY = sys.executable
MODEL = "MiniMax-M3.1-Flash"
ALLOWED = ("deepseek-v4.1-flash,hy4-flash,mimo-v2.6-flash,glm-5.3-flash,"
           "qwen3.8-flash,MiniMax-M3.1-Flash")

DETACHED = 0x00000008 | 0x00000200  # DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP


def load_dotenv():
    """读 .env（只取需要的键，不打印密钥）。"""
    out = {}
    path = os.path.join(ROOT, ".env")
    if not os.path.isfile(path):
        return out
    with io.open(path, encoding="utf-8") as fh:
        for line in fh:
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            k, v = line.split("=", 1)
            out[k.strip()] = v.strip().strip('"').strip("'")
    return out


def probe_endpoint(key, model=MODEL, base=None, protocol="openai"):
    """探一次端点：(status, 摘要)；status=None 表示网络错误。

    Anthropic 协议走 `/messages`（桌面端网关只开放该协议，OpenAI 兼容的
    `/chat/completions` 返回 50115 direct_route_not_configured）。
    """
    import urllib.error
    import urllib.request
    base = base or os.environ.get("LEGOGOD_API_BASE") or "https://api.earnrmb.online/v1"
    anthropic = protocol == "anthropic"
    url = base.rstrip("/") + ("/messages" if anthropic else "/chat/completions")
    if anthropic:
        body = json.dumps({"model": model, "max_tokens": 32,
                           "messages": [{"role": "user", "content": "hi"}]}).encode("utf-8")
    else:
        body = json.dumps({"model": model,
                           "messages": [{"role": "user", "content": "hi"}],
                           "max_tokens": 8}).encode("utf-8")
    # 端点前置 Cloudflare 会拦截 Python-urllib 默认 UA（HTTP 403 error code 1010），
    # 预检与真实跑批（legogod.llm 自带 UA）口径保持一致。
    headers = {"Content-Type": "application/json",
               "User-Agent": "legogod-e2e-round/1.0"}
    if key:
        headers["Authorization"] = "Bearer " + key
    if anthropic:
        headers["anthropic-version"] = "2023-06-01"
    req = urllib.request.Request(url, data=body, method="POST", headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=60) as r:
            return r.status, "ok"
    except urllib.error.HTTPError as e:
        raw = e.read()[:300].decode("utf-8", "replace")
        try:
            msg = json.loads(raw)["error"].get("message") or raw
        except Exception:  # noqa: BLE001
            msg = raw
        return e.code, msg[:200]
    except Exception as exc:  # noqa: BLE001
        return None, str(exc)[:200]


def gateway_settings():
    """读桌面端网关设置（base / token / 凭据文件），供 Anthropic 协议跑批使用。

    凭据**惰性读取**：把 token 落到本地文件并用 `LEGOGOD_API_KEY_FILE` 指向它，
    legogod 每次请求前重读 → 桌面端刷新后跑批自动用上新 token，
    不会因 8 小时过期而把「环境过期」误记成产品缺陷。
    """
    sys.path.insert(0, ROOT)
    from tools import gateway_cred_watch
    base = ""
    try:
        import io as _io
        import re as _re
        cfg = os.path.join(os.path.expanduser("~"), ".minimax", "config.yaml")
        with _io.open(cfg, encoding="utf-8") as fh:
            m = _re.search(r"^\s*baseURL:\s*(\S+)\s*$", fh.read(), _re.M)
        base = m.group(1).rstrip("/") if m else ""
    except Exception:  # noqa: BLE001
        base = ""
    cred_path = gateway_cred_watch.DEFAULT_PATH
    try:
        gateway_cred_watch.sync(cred_path)
    except Exception:  # noqa: BLE001
        pass
    return base, cred_path


def arms(suffix, concurrency=1, stagger=180, timeout=2100,
         retry_rounds=3, retry_cooldown=240, model=MODEL, resume=False):
    # 代码版本随产品改动递增：impl3 = 规模护栏/coverage 修复后（c 轮 20261219c 用）；
    # impl4 = 缺陷 3 修复后（`workflow_ops` 位置传参 → keyword-only，d 轮 20261219d 用）。
    note = ("code=worktree-20261219-round4;assertion=m-assert-v1-41f9df000a16;"
            "model=%s;cases=M01-M20;single-variable=scale-detail;"
            "concurrency=%d;stagger=%d;env-retry=%d;resume=%d;"
            "note=round4-subject-metrics-and-structure-delivery;prev-round=20261219d"
            % (model, concurrency, stagger, retry_rounds, 1 if resume else 0))
    half_note = ("code=worktree-20261219-round4;assertion=m-assert-v1-41f9df000a16;"
                 "model=%s;cases=S16-S18;single-variable=scale-detail;half-target=1;"
                 "concurrency=%d;stagger=%d;env-retry=%d;resume=%d;"
                 "note=round4-subject-metrics-and-structure-delivery"
                 % (model, concurrency, stagger, retry_rounds, 1 if resume else 0))
    base = [PY, "-m", "tools.e2e_round", "--record-usage",
            "--concurrency", str(concurrency), "--stagger", str(stagger),
            "--timeout", str(timeout),
            "--env-retry-rounds", str(retry_rounds),
            "--env-retry-cooldown", str(retry_cooldown)]
    if resume:
        # 断点续跑：跳过本轮已完成的 (题号, 模式)，不重跑已交付的题（省额度、留原记录）
        base.append("--resume")
    return [
        {"name": "old", "port": 8632,
         "cmd": base + ["--cases", "M01-M20", "--modes", "fast,fidelity",
                        "--scale-detail", "off", "--variant", "old",
                        "--label", "scale-old", "--out",
                        os.path.join(ART, "%s-scale-old" % suffix),
                        "--port", "8632", "--frozen-note", note]},
        {"name": "new", "port": 8633,
         "cmd": base + ["--cases", "M01-M20", "--modes", "fast,fidelity",
                        "--scale-detail", "on", "--variant", "new",
                        "--label", "scale-new", "--out",
                        os.path.join(ART, "%s-scale-new" % suffix),
                        "--port", "8633", "--frozen-note", note]},
        {"name": "half", "port": 8634,
         "cmd": base + ["--cases", "S16-S18", "--modes", "fast,fidelity",
                        "--scale-detail", "on", "--variant", "new",
                        "--label", "scale-half", "--out",
                        os.path.join(ART, "%s-scale-half" % suffix),
                        "--port", "8634", "--frozen-note", half_note]},
    ]


def start(suffix, arms_filter=None, start_delay=180.0, model=MODEL, **kw):
    dotenv = load_dotenv()
    protocol = (os.environ.get("LEGOGOD_API_PROTOCOL") or "openai").strip().lower()
    key = os.environ.get("LEGOGOD_API_KEY") or dotenv.get("LEGOGOD_API_KEY", "")
    base = os.environ.get("LEGOGOD_BASE_URL") or dotenv.get("LEGOGOD_BASE_URL", "")
    cred_file = os.environ.get("LEGOGOD_API_KEY_FILE", "")
    if protocol == "anthropic":
        gw_base, gw_cred = gateway_settings()
        base = base or gw_base
        cred_file = cred_file or gw_cred
        if not key and cred_file and os.path.isfile(cred_file):
            with io.open(cred_file, encoding="utf-8") as fh:
                key = fh.read().strip()
    if not key:
        print("❌ 未找到 LEGOGOD_API_KEY（.env、环境变量或凭据文件）")
        return 2
    status, msg = probe_endpoint(key, model, base=base, protocol=protocol)
    print("端点预检：%s [%s] %s" % (model, protocol, msg))
    if status != 200:
        print("❌ 端点仍不可用（HTTP %s），本轮不启动，避免再产出污染数据。"
              " 稍后重试即可。" % status)
        return 3
    env = dict(os.environ)
    env["PYTHONIOENCODING"] = "utf-8"
    env["PYTHONPATH"] = ROOT
    env["LEGOGOD_MODEL"] = model
    env["LEGOGOD_ALLOWED_MODELS"] = ALLOWED
    env["LEGOGOD_API_KEY"] = key
    if base:
        env["LEGOGOD_BASE_URL"] = base
    if cred_file:
        # 惰性凭据：跑批进程每次请求前重读该文件，token 过期不会中途 401
        env["LEGOGOD_API_KEY_FILE"] = cred_file
    if protocol != "openai":
        env["LEGOGOD_API_PROTOCOL"] = protocol
    picked = arms_filter or ["old", "new", "half"]
    launched = []
    for arm in arms(suffix, model=model, **kw):
        if arm["name"] not in picked:
            continue
        log = os.path.join(ART, "runner_%s.log" % arm["name"])
        err = os.path.join(ART, "runner_%s.err.log" % arm["name"])
        os.makedirs(ART, exist_ok=True)
        fh_out = open(log, "w", encoding="utf-8")
        fh_err = open(err, "w", encoding="utf-8")
        proc = subprocess.Popen(arm["cmd"], cwd=ROOT, env=env,
                                stdout=fh_out, stderr=fh_err,
                                creationflags=DETACHED)
        arm["pid"] = proc.pid
        arm["log"] = os.path.relpath(log, ROOT).replace(os.sep, "/")
        arm["errLog"] = os.path.relpath(err, ROOT).replace(os.sep, "/")
        arm["out"] = os.path.relpath(arm["cmd"][arm["cmd"].index("--out") + 1],
                                     ROOT).replace(os.sep, "/")
        launched.append(arm)
        print("▶ %s 臂已启动 pid=%s port=%s out=%s"
              % (arm["name"], proc.pid, arm["port"], arm["out"]))
        if start_delay > 0 and arm is not launched[-1]:
            time.sleep(start_delay)  # 臂间错开，避免多臂同时打端点
    payload = {"suffix": suffix, "startedAt": time.strftime("%Y-%m-%dT%H:%M:%S"),
               "model": model, "kwargs": kw, "arms": launched}
    with io.open(STATE, "w", encoding="utf-8", newline="\n") as fh:
        fh.write(json.dumps(payload, ensure_ascii=False, indent=1))
    print("状态文件：%s" % os.path.relpath(STATE, ROOT))
    return 0


def process_alive(pid):
    """进程是否存活。

    **不能用 `os.kill(pid, 0)`**：Windows 上 Python 的 os.kill 对任意信号都走
    TerminateProcess，sig=0 会**真的把进程杀掉**——用它查状态会直接干掉三臂。
    这里改用 tasklist 的 CSV 输出做只读判断。
    """
    try:
        out = subprocess.run(
            ["tasklist", "/FI", "PID eq %d" % int(pid), "/FO", "CSV", "/NH"],
            capture_output=True, text=True, errors="replace")
    except Exception:  # noqa: BLE001
        return False
    return ('"%d"' % int(pid)) in (out.stdout or "")


def status():
    if not os.path.isfile(STATE):
        print("没有状态文件")
        return 1
    with io.open(STATE, encoding="utf-8") as fh:
        payload = json.load(fh)
    for arm in payload.get("arms", []):
        pid = arm.get("pid")
        alive = process_alive(pid) if pid else False
        print("%-5s pid=%-8s %s out=%s" % (arm.get("name"), pid,
                                           "存活" if alive else "已退出",
                                           arm.get("out")))
    return 0


def stop():
    if not os.path.isfile(STATE):
        print("没有状态文件")
        return 1
    with io.open(STATE, encoding="utf-8") as fh:
        payload = json.load(fh)
    for arm in payload.get("arms", []):
        pid = arm.get("pid")
        if not pid:
            continue
        try:
            subprocess.run(["taskkill", "/PID", str(pid), "/T", "/F"],
                           capture_output=True)
            print("已停止 %s 臂 pid=%s" % (arm.get("name"), pid))
        except Exception as exc:  # noqa: BLE001
            print("停止 %s 臂失败：%s" % (arm.get("name"), exc))
    return 0


def main(argv=None):
    ap = argparse.ArgumentParser(description="第 3 轮三臂真实 E2E 启动器")
    ap.add_argument("--out-suffix", default="20261219c")
    ap.add_argument("--model", default=MODEL, help="要使用的模型（默认 %s）" % MODEL)
    ap.add_argument("--arms", default="old,new,half",
                    help="要启动的臂（old/new/half，逗号分隔）")
    ap.add_argument("--start-delay", type=float, default=180.0,
                    help="臂间启动错开秒数（降低端点瞬时压力）")
    ap.add_argument("--concurrency", type=int, default=1)
    ap.add_argument("--stagger", type=float, default=180.0)
    ap.add_argument("--timeout", type=int, default=2100)
    ap.add_argument("--retry-rounds", type=int, default=3)
    ap.add_argument("--retry-cooldown", type=float, default=240.0)
    ap.add_argument("--status", action="store_true")
    ap.add_argument("--stop", action="store_true")
    ap.add_argument("--resume", action="store_true",
                    help="断点续跑：跳过本轮已完成的 (题号, 模式) 任务（额度恢复后续跑用）")
    args = ap.parse_args(argv)
    if args.status:
        return status()
    if args.stop:
        return stop()
    picked = [a.strip() for a in (args.arms or "").split(",") if a.strip()] or None
    return start(args.out_suffix, arms_filter=picked, start_delay=args.start_delay,
                 model=args.model,
                 concurrency=args.concurrency, stagger=args.stagger,
                 timeout=args.timeout, retry_rounds=args.retry_rounds,
                 retry_cooldown=args.retry_cooldown, resume=args.resume)


if __name__ == "__main__":
    raise SystemExit(main())
