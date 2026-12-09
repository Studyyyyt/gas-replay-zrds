#!/usr/bin/env python3
"""Unpack raw (already-decrypted) wxapkg. Greedy entry scan, tolerant of header variants."""
import sys, os, struct

def parse_entries(data: bytes, start: int):
    """Yield (name, off, size) while entries look sane; stop at first garbage."""
    p = start
    out = []
    while p + 12 <= len(data):
        name_len = struct.unpack(">I", data[p:p+4])[0]
        if not (0 < name_len < 1024):
            break
        try:
            name = data[p+4:p+4+name_len].decode("utf-8")
        except UnicodeDecodeError:
            break
        if not all(32 <= ord(c) < 127 for c in name):
            break
        p += 4 + name_len
        if p + 8 > len(data):
            break
        off, size = struct.unpack(">II", data[p:p+8])
        p += 8
        if off + size > len(data) or size == 0:
            break
        out.append((name, off, size))
    return out


def unpack(path: str, outdir: str):
    data = open(path, "rb").read()
    assert data[0] == 0xBE, f"not raw wxapkg: {data[:4].hex()}"
    # auto-locate entry table start: first offset whose scan yields >= 3 entries
    entries = []
    for start in range(1, 64):
        cand = parse_entries(data, start)
        if len(cand) >= 3:
            entries = cand
            break
    if not entries:
        raise SystemExit("[-] no entry table found")
    for i, (name, off, size) in enumerate(entries):
        print(f"  [{i}] {name} off={off} size={size}")
        fp = os.path.join(outdir, name.lstrip("/"))
        os.makedirs(os.path.dirname(fp) or outdir, exist_ok=True)
        with open(fp, "wb") as f:
            f.write(data[off:off+size])
    print(f"[*] unpacked {len(entries)} files -> {outdir}")

if __name__ == "__main__":
    unpack(sys.argv[1], sys.argv[2])
