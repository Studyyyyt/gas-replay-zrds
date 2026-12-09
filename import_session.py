#!/usr/bin/env python3
"""从手机/其他电脑抓到的请求导入中燃在线会话。

支持输入: cURL 命令 / HAR 文件 / 原始请求头文本 / 已有 session JSON。
提取 userId / accessToken / x-mas-app-info → checkMasInfo 验证 →
写入 captures/session.json (gas_replay.py 自动读取)。

用法:
    python3 import_session.py                    # 从 stdin 读, 自动识别
    python3 import_session.py --file x.har       # 从 HAR 文件导入
    python3 import_session.py --serve            # 局域网收件箱: 手机浏览器粘贴 cURL
    python3 import_session.py --no-verify        # 跳过验证
"""
import argparse
import json
import re
import secrets
import socket
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

from refresh_session import verify, save

TOKEN_PATTERNS = [
    re.compile(r"accessToken['\"]?\s*[:=]\s*['\"]?([0-9a-fA-F]{32})", re.IGNORECASE),
]
XMAS_RE = re.compile(r"x-mas-app-info['\"]?\s*[:=]\s*['\"]?([^'\"\s\\]+)", re.IGNORECASE)
UID_RE = re.compile(r"userId['\"]?\s*[:=]\s*['\"]?(\d+)", re.IGNORECASE)


def _cred(user_id, token, xmas, access_from="yphpaymp"):
    return {"userId": str(user_id), "accessToken": token,
            "x-mas-app-info": xmas, "accessFrom": access_from or "yphpaymp"}


def _headers_to_cred(headers):
    d = {}
    for h in headers or []:
        name = (h.get("name") or "").lower()
        if name in ("userid", "accesstoken", "x-mas-app-info", "accessfrom"):
            d[name] = h.get("value")
    if d.get("userid") and d.get("accesstoken") and d.get("x-mas-app-info"):
        return _cred(d["userid"], d["accesstoken"], d["x-mas-app-info"], d.get("accessfrom"))
    return None


def extract_candidates(text: str):
    """返回候选凭证列表 (新到旧)。"""
    text = (text or "").strip()
    if not text:
        return []

    if text[0] in "{[":
        try:
            obj = json.loads(text)
        except Exception:
            obj = None
        if obj is not None:
            try:  # HAR
                out = []
                for e in reversed(obj["log"]["entries"]):
                    c = _headers_to_cred(e.get("request", {}).get("headers"))
                    if c:
                        out.append(c)
                if out:
                    return out
            except Exception:
                pass
            if isinstance(obj, dict):
                if all(k in obj for k in ("userId", "accessToken", "x-mas-app-info")):
                    return [_cred(obj["userId"], obj["accessToken"], obj["x-mas-app-info"], obj.get("accessFrom"))]
                if isinstance(obj.get("headers"), list):
                    c = _headers_to_cred(obj["headers"])
                    if c:
                        return [c]
            if isinstance(obj, list):
                c = _headers_to_cred(obj)
                if c:
                    return [c]

    for tok_re in TOKEN_PATTERNS:
        m_t, m_u, m_x = tok_re.search(text), UID_RE.search(text), XMAS_RE.search(text)
        if m_t and m_u and m_x:
            return [_cred(m_u.group(1), m_t.group(1), m_x.group(1))]
    return []


def import_payload(text: str, do_verify: bool = True):
    """导入一段文本, 返回 (ok, message)。"""
    candidates = extract_candidates(text)
    if not candidates:
        return False, "没找到完整的三件套 (userId / accessToken / x-mas-app-info)，请确认粘的是 95007 请求"
    for cred in candidates:
        if not do_verify:
            save(cred)
            return True, f"已导入 (未验证): userId={cred['userId']} token={cred['accessToken'][:8]}..."
        if verify(cred):
            save(cred)
            return True, f"验证通过并已写入 session.json: userId={cred['userId']} token={cred['accessToken'][:8]}..."
    return False, "token 已失效，请在小程序里重新登录后再抓一次"


def _lan_ip() -> str:
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect(("8.8.8.8", 80))
        return s.getsockname()[0]
    except Exception:
        return "127.0.0.1"
    finally:
        s.close()


FORM_HTML = """<!doctype html><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>中燃会话导入</title>
<style>body{font-family:-apple-system,sans-serif;margin:16px;max-width:680px}
textarea{width:100%;height:220px;font-size:13px;font-family:monospace}
button{font-size:16px;padding:10px 24px;margin-top:8px}
pre{white-space:pre-wrap;background:#f5f5f5;padding:10px;border-radius:6px;font-size:13px}</style>
<h3>粘贴 Reqable 请求 (cURL / HAR / 请求头)</h3>
<form method="post">
<textarea name="payload" placeholder="curl --url 'https://zrds.95007.com/...' -H 'accessToken: ...' ..."></textarea>
<button type="submit">导入并验证</button>
</form>
<p style="color:#888;font-size:12px">只用于本机/可信局域网，导入后 token 会写入电脑的 session.json</p>
"""


def serve(port: int, secret: str, do_verify: bool):
    path = f"/{secret}/"

    class Handler(BaseHTTPRequestHandler):
        def _send(self, code, body, ctype="text/html; charset=utf-8"):
            data = body.encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def do_GET(self):
            if urlparse(self.path).path != path:
                self._send(404, "not found")
                return
            self._send(200, FORM_HTML)

        def do_POST(self):
            if urlparse(self.path).path != path:
                self._send(404, "not found")
                return
            n = int(self.headers.get("Content-Length") or 0)
            if n > 262144:
                self._send(413, "payload too large")
                return
            form = parse_qs(self.rfile.read(n).decode("utf-8", "ignore"))
            ok, msg = import_payload((form.get("payload") or [""])[0], do_verify)
            self._send(200 if ok else 400,
                       f"<pre>{msg}</pre><p><a href='{path}'>返回</a></p>")

        def log_message(self, *args):
            pass

    ip = _lan_ip()
    print(f"[*] 手机打开: http://{ip}:{port}{path}")
    print(f"    (仅限可信局域网; Ctrl-C 退出)")
    ThreadingHTTPServer(("0.0.0.0", port), Handler).serve_forever()


def main():
    ap = argparse.ArgumentParser(description="导入中燃在线会话 (cURL/HAR/请求头)")
    ap.add_argument("--file", help="从文件读 (cURL/HAR/JSON), 默认 stdin")
    ap.add_argument("--serve", action="store_true", help="局域网收件箱模式")
    ap.add_argument("--port", type=int, default=8765, help="收件箱端口 (默认 8765)")
    ap.add_argument("--secret", default=None, help="收件箱路径密钥 (默认随机)")
    ap.add_argument("--no-verify", action="store_true", help="跳过 checkMasInfo 验证")
    args = ap.parse_args()

    if args.serve:
        serve(args.port, args.secret or secrets.token_urlsafe(6), not args.no_verify)
        return

    if args.file:
        text = open(args.file, encoding="utf-8", errors="ignore").read()
    else:
        if sys.stdin.isatty():
            print("[*] 粘贴 cURL / HAR / 请求头, Ctrl-D 结束:", file=sys.stderr)
        text = sys.stdin.read()
    ok, msg = import_payload(text, not args.no_verify)
    print(f"[{'+' if ok else '-'}] {msg}")
    sys.exit(0 if ok else 1)


if __name__ == "__main__":
    main()
