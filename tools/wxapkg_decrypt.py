#!/usr/bin/env python3
"""Decrypt PC/WMPF V1MMWX wxapkg (AES first 1023B + single-byte XOR remainder).

XOR key is auto-derived: brute-force the byte that makes the entry table scan valid.
"""
import sys, struct, hashlib
from Crypto.Cipher import AES

SALT = b"saltiest"
IV = b"the iv: 16 bytes"


def derive_key(password: str) -> bytes:
    return hashlib.pbkdf2_hmac("sha1", password.encode(), SALT, 1000, 32)


def _scan(data: bytes):
    """Count contiguous valid entries (u32 nameLen + name + u32 off + u32 size)."""
    p, n = 0x12, 0
    while p + 12 <= len(data):
        nl = struct.unpack(">I", data[p:p+4])[0]
        if not (0 < nl < 1024):
            return n
        try:
            name = data[p+4:p+4+nl].decode("utf-8")
        except UnicodeDecodeError:
            return n
        if not all(32 <= ord(c) < 127 for c in name):
            return n
        p += 4 + nl
        if p + 8 > len(data):
            return n
        off, size = struct.unpack(">II", data[p:p+8])
        p += 8
        if off + size > len(data) or size == 0:
            return n
        n += 1
    return n


def decrypt(path: str, password: str) -> bytes:
    raw = open(path, "rb").read()
    assert raw[:6] == b"V1MMWX", f"bad magic: {raw[:6]!r}"
    key = derive_key(password)
    first = AES.new(key, AES.MODE_CBC, IV).decrypt(raw[6:6 + 1024])
    best_k, best_n = 0x00, _scan(first[:1023])
    for k in range(256):
        rest = bytes(b ^ k for b in raw[1030:])
        n = _scan(first[:1023] + rest)
        if n > best_n:
            best_k, best_n = k, n
    print(f"[*] xor_key=0x{best_k:02x} entries={best_n}")
    return first[:1023] + bytes(b ^ best_k for b in raw[1030:])


def looks_valid(data: bytes) -> bool:
    return data[:1] == b"\xbe" and _scan(data) > 5


if __name__ == "__main__":
    pkg, out = sys.argv[1], sys.argv[2]
    candidates = ["wx2082cbdc25b3b8e6", "wx2082cbdc25b3b8e6.wxapkg", "saltiest", "miniapp", "wxapp"]
    for pw in candidates:
        try:
            data = decrypt(pkg, pw)
        except Exception as e:
            print(f"[!] {pw}: {e}")
            continue
        if looks_valid(data):
            open(out, "wb").write(data)
            print(f"[+] password={pw!r} -> {out}")
            break
        print(f"[-] {pw}: scan invalid")
    else:
        print("[-] no candidate worked")
