# -*- coding: utf-8 -*-
"""两个真实生产入口冒烟（需求 §五 第 5 项：默认启用后，关闭开关再各跑 1 快 1 高保真）。

与跑批工具的区别（这是**生产入口**冒烟，不是验收跑批）：
  * 自己起真实服务（`python -m legogod <port>`），不注入任何实验开关；
  * 关闭开关时**显式**设置 `LEGOGOD_SCALE_DETAIL=off`（跑批工具的 `--scale-detail off`
    只是「移除变量」，那测的是代码默认值，不是显式回退）；
  * 用真实浏览器在 Web 创作台提交，走普通用户路径；
  * 核对每个任务：任务成功 ∧ 断言通过 ∧ **服务端实际生效值**与本轮设定一致。

用法：
    # 显式关闭开关（验证回退方式可用）
    python -m tools.run_production_smoke --mode off
    # 不设置任何开关（验证默认启用后生产入口就是开启态）
    python -m tools.run_production_smoke --mode default
"""
from __future__ import annotations

import argparse
import io
import json
import os
import subprocess
import sys
import time
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)
PY = sys.executable
ART = os.path.join(ROOT, "artifacts", "e2e-20")


def _wait_service(base_url, timeout=120):
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            with urllib.request.urlopen(base_url + "/api/parts", timeout=5) as r:
                if r.status == 200:
                    return True
        except Exception:  # noqa: BLE001
            time.sleep(1.0)
    return False


def _effective_of(record_path):
    """从单例记录里取服务端实际生效的目标规模开关值。"""
    try:
        with io.open(record_path, encoding="utf-8") as fh:
            rec = json.load(fh)
    except (OSError, ValueError):
        return None
    eff = (rec.get("scaleDetailEffective") or {}).get("value")
    if eff:
        return eff
    rr = (rec.get("result") or {}).get("run_record") or {}
    for key in ("scaleMetrics", "scale_detail"):
        block = rr.get(key)
        if isinstance(block, dict) and block.get("enabled") is not None:
            return "on" if block.get("enabled") else "off"
    return None


def main(argv=None):
    ap = argparse.ArgumentParser(description="真实生产入口冒烟（1 快速 + 1 高保真）")
    ap.add_argument("--mode", choices=("off", "default"), default="off",
                    help="off=显式关闭开关（验证回退）；default=不设置开关（验证默认启用）")
    ap.add_argument("--case", default="M01", help="冒烟题号")
    ap.add_argument("--port", type=int, default=8650)
    ap.add_argument("--timeout", type=int, default=2100)
    ap.add_argument("--suffix", default="prod-smoke")
    args = ap.parse_args(argv)

    outdir = os.path.join(ART, "%s-%s" % (args.suffix, args.mode))
    os.makedirs(outdir, exist_ok=True)
    base_url = "http://127.0.0.1:%d" % args.port

    env = dict(os.environ)
    env["PYTHONIOENCODING"] = "utf-8"
    env["PYTHONPATH"] = ROOT
    env.pop("LEGOGOD_SCALE_DETAIL", None)  # 干净起点：不含任何继承的实验开关
    if args.mode == "off":
        env["LEGOGOD_SCALE_DETAIL"] = "off"  # 显式关闭：验证回退方式
    env.pop("LEGOGOD_SHAPE_EXPERIMENT", None)
    env.pop("LEGOGOD_SHAPE_ROUTE", None)

    server_log = os.path.join(outdir, "server.log")
    print("启动真实服务 %s（LEGOGOD_SCALE_DETAIL=%s）…" % (base_url, args.mode))
    handle = open(server_log, "w", encoding="utf-8")
    proc = subprocess.Popen([PY, "-m", "legogod", str(args.port)], cwd=ROOT, env=env,
                            stdout=handle, stderr=subprocess.STDOUT)
    try:
        if not _wait_service(base_url):
            print("❌ 服务未就绪")
            return 2
        cmd = [PY, "-m", "tools.e2e_browser_20", "--base-url", base_url,
               "--cases", args.case, "--modes", "fast,fidelity",
               "--concurrency", "1", "--timeout", str(args.timeout),
               "--out", outdir, "--allow-failures"]
        print("浏览器执行器：%s" % " ".join(cmd))
        code = subprocess.call(cmd, cwd=ROOT, env=env)
        print("浏览器执行器退出码：%d" % code)
    finally:
        try:
            proc.terminate()
            proc.wait(timeout=20)
        except Exception:  # noqa: BLE001
            try:
                proc.kill()
            except Exception:  # noqa: BLE001
                pass
        handle.close()

    # 核对逐题结果
    items = []
    for mode in ("fast", "fidelity"):
        path = os.path.join(outdir, args.case, mode, "%s.json" % args.case)
        if not os.path.isfile(path):
            items.append({"mode": mode, "ok": False, "note": "无单例记录"})
            continue
        with io.open(path, encoding="utf-8") as fh:
            rec = json.load(fh)
        eff = _effective_of(path)
        expect = "off" if args.mode == "off" else "on"
        ok = bool(rec.get("taskOk")) and bool(rec.get("assertOk")) and eff == expect
        items.append({
            "mode": mode, "ok": ok, "status": rec.get("status"),
            "outcome": rec.get("outcome"), "taskOk": rec.get("taskOk"),
            "assertOk": rec.get("assertOk"),
            "elapsedS": rec.get("elapsedFinal") or rec.get("elapsedS"),
            "服务端生效值": eff, "期望生效值": expect,
        })
    record = {
        "schemaVersion": "prod-smoke/1",
        "generatedAt": time.strftime("%Y-%m-%dT%H:%M:%S"),
        "mode": args.mode, "case": args.case, "outdir": os.path.relpath(outdir, ROOT),
        "items": items,
        "ok": all(i.get("ok") for i in items) and len(items) == 2,
        "note": ("关闭开关后从普通用户入口跑 1 快速 + 1 高保真" if args.mode == "off"
                 else "不设置任何开关，从普通用户入口跑（验证默认启用生效）"),
    }
    out_json = os.path.join(outdir, "prod-smoke.json")
    with io.open(out_json, "w", encoding="utf-8", newline="\n") as fh:
        fh.write(json.dumps(record, ensure_ascii=False, indent=1))
    for item in items:
        print("  %-9s ok=%s status=%s outcome=%s 生效值=%s（期望 %s）"
              % (item.get("mode"), item.get("ok"), item.get("status"),
                 item.get("outcome"), item.get("服务端生效值"), item.get("期望生效值")))
    print("冒烟记录：%s" % os.path.relpath(out_json, ROOT))
    print("冒烟%s" % ("通过" if record["ok"] else "未通过"))
    return 0 if record["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
