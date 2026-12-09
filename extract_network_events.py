#!/usr/bin/env python3
"""从 WMPFDebugger (WMPF_PROTOCOL_DEBUG=1) 协议日志提取 Network CDP 事件。

用法:
    python3 extract_network_events.py /tmp/wmpf_debug.log [输出目录]

输出:
    <输出目录>/network_events_raw.json   全部 Network 事件 (requestWillBeSent/responseReceived/...)
    <输出目录>/gas_zrds_requests.json    按 requestId+时间关联后的业务请求 (95007.com)
"""
import json
import re
import sys
from pathlib import Path

PAYLOAD_PAT = re.compile(r"payload: '(\{.*\})',\s*$")


def load_events(log_path: str) -> list:
    events = []
    with open(log_path, "r", errors="ignore") as f:
        for line in f:
            if '"method":"Network.' not in line:
                continue
            m = PAYLOAD_PAT.search(line)
            if not m:
                continue
            try:
                e = json.loads(m.group(1).encode().decode("unicode_escape"))
            except Exception:
                try:
                    e = json.loads(m.group(1))
                except Exception:
                    continue
            events.append(e)
    return events


def correlate(events: list) -> list:
    """requestId 跨连接复用, 按 requestTime 顺序匹配 response。"""
    pending = {}
    for e in events:
        rid = e["params"].get("requestId")
        if e["method"] == "Network.requestWillBeSent":
            pending.setdefault(rid, []).append(e)
        elif e["method"] == "Network.responseReceived":
            cands = pending.get(rid, [])
            rt = e["params"]["response"].get("requestTime") or 0
            best = None
            for r in cands:
                t = r["params"]["request"].get("timestamp") or 0
                if rt and t <= rt:
                    best = r
                elif best is None:
                    best = r
            if best is not None:
                best["__resp"] = e["params"]["response"]
    out = []
    for lst in pending.values():
        for r in lst:
            item = {
                "url": r["params"]["request"].get("url", ""),
                "method": r["params"]["request"].get("method"),
                "headers": r["params"]["request"].get("headers"),
                "postData": r["params"]["request"].get("postData"),
                "ts": r["params"]["request"].get("timestamp"),
            }
            if "__resp" in r:
                resp = r["__resp"]
                item["status"] = resp.get("status")
                item["respHeaders"] = resp.get("headers")
            out.append(item)
    out.sort(key=lambda x: x["ts"] or 0)
    return out


def main():
    log_path = sys.argv[1] if len(sys.argv) > 1 else "/tmp/wmpf_debug.log"
    outdir = Path(sys.argv[2] if len(sys.argv) > 2 else "captures")
    outdir.mkdir(parents=True, exist_ok=True)

    events = load_events(log_path)
    print(f"[*] Network events: {len(events)}")
    json.dump(events, open(outdir / "network_events_raw.json", "w"), ensure_ascii=False, indent=1)

    biz = [e for e in correlate(events) if "95007.com" in e["url"]]
    print(f"[*] business (95007.com) requests: {len(biz)}")
    json.dump(biz, open(outdir / "gas_zrds_requests.json", "w"), ensure_ascii=False, indent=1)
    for b in biz:
        print(f"    {b['method']} {b['url'].replace('https://zrds.95007.com', '')[:90]}")


if __name__ == "__main__":
    main()
