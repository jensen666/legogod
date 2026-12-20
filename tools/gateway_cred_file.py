# -*- coding: utf-8 -*-
"""为长跑批准备网关凭据文件（供 `LEGOGOD_API_KEY_FILE` 惰性读取）。

**为什么需要**：桌面端 OAuth accessToken 有效期约 8 小时（`expiresAtMs`），
第 3 轮 86 题在慢端点上需要数小时。跑批进程若在启动时把 token 固化进环境变量，
中途过期会让任务 401 失败，把「环境过期」误记成产品缺陷。

做法：把当前 token 写到一个**本地临时文件**，跑批进程用
`LEGOGOD_API_KEY_FILE` 指向它；legogod 每次请求前重读该文件，
桌面端刷新 `auth.json` 后可用一个轻量刷新器把新 token 同步过去。

**不打印任何凭据**；文件权限尽量收紧（Windows 下按用户目录存放）。

用法：
    python tools/gateway_cred_file.py --write          # 写 token 到默认路径
    python tools/gateway_cred_file.py --refresh        # 从 auth.json 重新同步
    python tools/gateway_cred_file.py --path           # 只打印路径
"""
import argparse
import io
import json
import os
import re
import sys

HOME = os.path.expanduser("~")
MINIMAX_DIR = os.path.join(HOME, ".minimax")
AUTH_JSON = os.path.join(MINIMAX_DIR, "auth", "prod", "cn", "mcode-public", "auth.json")
DEFAULT_PATH = os.path.join(MINIMAX_DIR, "run", "legogod-gateway-token.txt")


def load_token():
    with io.open(AUTH_JSON, encoding="utf-8") as fh:
        data = json.load(fh)
    for rec in (data.get("records") or {}).values():
        if isinstance(rec, dict) and rec.get("accessToken"):
            return rec["accessToken"], rec.get("expiresAtMs")
    return None, None


def write_token(path, token):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with io.open(path, "w", encoding="utf-8", newline="\n") as fh:
        fh.write(token)
    try:
        os.chmod(path, 0o600)  # POSIX；Windows 上是尽力而为
    except OSError:
        pass


def main(argv=None):
    ap = argparse.ArgumentParser(description="网关凭据文件（惰性读取用）")
    ap.add_argument("--path", default=DEFAULT_PATH)
    ap.add_argument("--write", action="store_true", help="写入当前 token")
    ap.add_argument("--refresh", action="store_true", help="从 auth.json 重新同步")
    ap.add_argument("--show", action="store_true", help="只打印文件路径")
    args = ap.parse_args(argv)

    if args.show:
        print(args.path)
        return 0

    if args.write or args.refresh:
        token, expires = load_token()
        if not token:
            print("❌ auth.json 里没有 accessToken")
            return 2
        write_token(args.path, token)
        left = ((int(expires) - int(__import__("time").time() * 1000)) / 60000.0
                if expires else None)
        print("凭据已写入：%s" % args.path)
        print("（token 值不显示；剩余有效 %s 分钟）" % (round(left, 1) if left else "未知"))
        print("跑批环境变量：LEGOGOD_API_KEY_FILE=%s" % args.path)
        return 0

    # 默认：只报状态
    exists = os.path.isfile(args.path)
    token, expires = load_token()
    left = ((int(expires) - int(__import__("time").time() * 1000)) / 60000.0
            if expires else None)
    print("凭据文件：%s（存在=%s）" % (args.path, exists))
    print("auth.json 剩余有效：%s 分钟" % (round(left, 1) if left else "未知"))
    return 0


if __name__ == "__main__":
    sys.exit(main())
