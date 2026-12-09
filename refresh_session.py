#!/usr/bin/env python3
"""中燃在线会话凭证刷新。

从 WMPFDebugger 协议日志 (/tmp/wmpf_debug.log) 提取最新的
userId / accessToken / x-mas-app-info，经 checkMasInfo 验证后写入
captures/session.json。gas_replay.py 启动时自动读取该文件。

最快用法 (token 失效后):
    1. 微信里打开小程序「中燃在线」→ 进燃气服务页 (自动静默登录)
    2. python3 refresh_session.py

常驻用法 (打开小程序即自动更新, 不用敲命令):
    python3 refresh_session.py --watch
"""
import argparse
import hashlib
import json
import os
import re
import sys
import time
from datetime import datetime
from pathlib import Path
from urllib.parse import quote

import requests

BASE = "https://zrds.95007.com"
DEFAULT_LOG = "/tmp/wmpf_debug.log"
SESSION_FILE = Path(__file__).resolve().parent / "captures" / "session.json"
MAX_CANDIDATES = 20

TOKEN_RE = re.compile(r'"accessToken":"([0-9a-fA-F]{32})"')
UID_RE = re.compile(r'"userId":"(\d+)"')
XMAS_RE = re.compile(r'"x-mas-app-info":"([^"]+)"')


def parse_line(line: str):
    """从一行协议日志里提取业务请求的会话头。Node 截断只砍尾部, headers 在头部, 可解析。"""
    if "zrds.95007.com" not in line or '"method":"Network.requestWillBeSent"' not in line:
        return None
    m_t, m_u, m_x = TOKEN_RE.search(line), UID_RE.search(line), XMAS_RE.search(line)
    if not (m_t and m_u and m_x):
        return None
    return {
        "userId": m_u.group(1),
        "accessToken": m_t.group(1),
        "x-mas-app-info": m_x.group(1),
        "accessFrom": "yphpaymp",
    }


def scan_tail(path: str, tail_mb: int):
    """顺序扫日志尾部, 返回按出现顺序去重的候选凭证 (最后一个最新)。"""
    size = os.path.getsize(path)
    start = max(0, size - tail_mb * 1024 * 1024)
    candidates = []
    with open(path, "rb") as f:
        if start:
            f.seek(start)
            f.readline()  # 丢弃半行
        for raw in f:
            cred = parse_line(raw.decode("utf-8", "ignore"))
            if cred and (not candidates or candidates[-1]["accessToken"] != cred["accessToken"]):
                candidates.append(cred)
    return candidates[-MAX_CANDIDATES:]


def _sort_keys(obj):
    if isinstance(obj, dict):
        return {k: _sort_keys(obj[k]) for k in sorted(obj)}
    return obj


def _header_sign(params: dict, xmas: str, ts: str) -> str:
    compact = json.dumps(_sort_keys(params), separators=(",", ":"))
    return hashlib.md5((quote(compact, safe="-_.!~*'()") + xmas + ts).encode()).hexdigest()


def verify(cred: dict, timeout: int = 10) -> bool:
    """调 checkMasInfo 验证凭证是否仍有效。"""
    ts = str(int(time.time() * 1000))
    headers = {
        "platform": "mp-weixin",
        "content-type": "application/json",
        "accessFrom": "yphpaymp",
        "userId": cred["userId"],
        "accessToken": cred["accessToken"],
        "x-mas-app-info": cred["x-mas-app-info"],
        "timeStamp": ts,
        "signature": _header_sign({}, cred["x-mas-app-info"], ts),
    }
    try:
        r = requests.post(BASE + "/wisdom/auth/checkMasInfo", headers=headers, data="{}", timeout=timeout)
        return bool(r.json().get("success"))
    except Exception:
        return False


def save(cred: dict):
    SESSION_FILE.parent.mkdir(parents=True, exist_ok=True)
    out = dict(cred)
    out["captured_at"] = datetime.now().astimezone().isoformat(timespec="seconds")
    out["source"] = "wmpf-log"
    tmp = SESSION_FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")
    os.chmod(tmp, 0o600)
    os.replace(tmp, SESSION_FILE)
    print(f"[+] session 已更新 -> {SESSION_FILE}")
    print(f"    userId={cred['userId']}  accessToken={cred['accessToken'][:8]}...  "
          f"sid={cred['x-mas-app-info'].split('/')[-1][:24]}...")


def refresh(args) -> int:
    if not os.path.exists(args.log):
        print(f"[-] 日志不存在: {args.log}")
        return 1
    creds = scan_tail(args.log, args.tail_mb)
    if not creds:
        print("[-] 日志里没找到带凭证的 95007 请求。")
        print("    先在微信打开小程序燃气页 (会自动静默登录), 再重试。")
        return 1
    print(f"[*] 找到 {len(creds)} 个候选 token, 从新到旧验证...")
    for cred in reversed(creds):
        if args.no_verify or verify(cred):
            save(cred)
            return 0
        print(f"    token {cred['accessToken'][:8]}... 已失效, 继续向前找")
    print("[-] 候选 token 全部失效。先在微信打开小程序燃气页, 再重试。")
    return 1


def watch(args) -> int:
    if not os.path.exists(args.log):
        print(f"[-] 日志不存在: {args.log}")
        return 1
    try:
        last = json.loads(SESSION_FILE.read_text(encoding="utf-8")).get("accessToken")
    except Exception:
        last = None
    pos = os.path.getsize(args.log)
    print(f"[*] 监听 {args.log} (每 {args.poll}s; 当前 session token={str(last)[:8]}...)")
    print("    现在打开小程序燃气页, 新 token 会自动落盘。Ctrl-C 退出。")
    while True:
        try:
            size = os.path.getsize(args.log)
            if size < pos:
                pos = 0  # 日志被轮换/清空
            if size > pos:
                with open(args.log, "rb") as f:
                    f.seek(pos)
                    lines = f.readlines()
                    pos = f.tell()
                for raw in lines:
                    cred = parse_line(raw.decode("utf-8", "ignore"))
                    if not cred or cred["accessToken"] == last:
                        continue
                    if args.no_verify or verify(cred):
                        save(cred)
                        last = cred["accessToken"]
                    else:
                        print(f"[-] 新候选 {cred['accessToken'][:8]}... 验证失败, 忽略")
            time.sleep(args.poll)
        except KeyboardInterrupt:
            print("\n[*] 停止监听")
            return 0


def main():
    ap = argparse.ArgumentParser(description="从中燃在线 WMPF 协议日志刷新会话凭证")
    ap.add_argument("--log", default=DEFAULT_LOG, help=f"协议日志路径 (默认 {DEFAULT_LOG})")
    ap.add_argument("--tail-mb", type=int, default=200, help="一次性模式扫描的日志尾部大小 (MB, 默认 200)")
    ap.add_argument("--watch", action="store_true", help="常驻监听, 新登录自动更新")
    ap.add_argument("--poll", type=float, default=2.0, help="监听轮询间隔秒数 (默认 2)")
    ap.add_argument("--no-verify", action="store_true", help="跳过 checkMasInfo 验证")
    args = ap.parse_args()
    sys.exit(watch(args) if args.watch else refresh(args))


if __name__ == "__main__":
    main()
