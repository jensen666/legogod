# -*- coding: utf-8 -*-
"""网关凭据自动续期守护进程（供长跑批使用）。

**为什么需要**：桌面端 OAuth accessToken 有效期约 8 小时，而第 3 轮 86 题
按第 1 轮实测推算需 7–15 小时。凭据过期会让请求返回 401，
把「环境过期」误记成产品缺陷 → **污染验收数据**。

做法：守护进程定期从 `auth.json` 读最新 accessToken，同步到
`LEGOGOD_API_KEY_FILE` 指向的文件。legogod 每次请求前重读该文件，
因此跑批进程自动用上新凭据。

**不打印任何凭据**；只打印时间戳与剩余有效期。

用法：
    python tools/gateway_cred_watch.py --interval 300          # 前台跑
    python tools/gateway_cred_watch.py --interval 300 --once   # 只同步一次
"""
import argparse
import io
import json
import os
import sys
import time

HOME = os.path.expanduser("~")
MINIMAX_DIR = os.path.join(HOME, ".minimax")
AUTH_JSON = os.path.join(MINIMAX_DIR, "auth", "prod", "cn", "mcode-public", "auth.json")
DEFAULT_PATH = os.path.join(MINIMAX_DIR, "run", "legogod-gateway-token.txt")


def read_token():
    """从 auth.json 读当前 accessToken 与过期时间（token 值不打印）。"""
    with io.open(AUTH_JSON, encoding="utf-8") as fh:
        data = json.load(fh)
    for rec in (data.get("records") or {}).values():
        if isinstance(rec, dict) and rec.get("accessToken"):
            expires = rec.get("expiresAtMs")
            left = ((int(expires) - int(time.time() * 1000)) / 60000.0
                    if expires else None)
            return rec["accessToken"], left
    return None, None


def sync(path):
    """把当前 token 写入凭据文件；内容没变则不动文件（避免无谓写盘）。"""
    token, left = read_token()
    if not token:
        return None, "auth.json 里没有 accessToken"
    old = None
    if os.path.isfile(path):
        try:
            with io.open(path, encoding="utf-8") as fh:
                old = fh.read().strip()
        except OSError:
            old = None
    if old != token:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with io.open(path, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(token)
        try:
            os.chmod(path, 0o600)
        except OSError:
            pass
        return left, "已更新"
    return left, "未变化"


def main(argv=None):
    ap = argparse.ArgumentParser(description="网关凭据自动续期守护")
    ap.add_argument("--path", default=DEFAULT_PATH)
    ap.add_argument("--interval", type=float, default=300.0)
    ap.add_argument("--once", action="store_true", help="只同步一次就退出")
    args = ap.parse_args(argv)

    print("凭据文件：%s" % args.path)
    print("同步间隔：%.0f 秒" % args.interval)
    while True:
        left, state = sync(args.path)
        stamp = time.strftime("%H:%M:%S")
        if left is None:
            print("[%s] %s（有效期未知）" % (stamp, state))
        else:
            print("[%s] %s（剩余 %.0f 分钟）" % (stamp, state, left))
        if args.once:
            return 0
        time.sleep(max(30.0, args.interval))


if __name__ == "__main__":
    sys.exit(main())
