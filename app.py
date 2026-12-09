#!/usr/bin/env python3
"""单容器入口: 定时采样/快照调度 + 只读 HTTP API。

容器内只装运行环境, 业务代码由 bind mount 提供:
    /app      仓库代码 (只读, gas_replay.py 在这里)
    /data     读写: daily_samples.db + snapshots/ + archive/
    /session  只读目录: session.json

gas_replay.py 改动下一轮子进程自动生效; 本文件改动需要 restart 容器。
API 只读: 不提供任何下单/支付/写接口。
"""
import json
import os
import re
import secrets
import signal
import sqlite3
import subprocess
import sys
import threading
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

from flask import Flask, Response, jsonify, request
from waitress import serve as waitress_serve

_REPO_ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(_REPO_ROOT))

import gas_replay  # noqa: E402

TZ = timezone(timedelta(hours=8))
GAS_SCRIPT = _REPO_ROOT / "gas_replay.py"

DATA_DIR = Path(os.environ.get("ZRDS_DATA_DIR", str(_REPO_ROOT / "data"))).expanduser()
SNAPSHOT_DIR = Path(os.environ.get("ZRDS_SNAPSHOT_DIR", str(DATA_DIR / "snapshots"))).expanduser()
ARCHIVE_DIR = Path(os.environ.get("ZRDS_ARCHIVE_DIR", str(DATA_DIR / "archive"))).expanduser()
DB_PATH = DATA_DIR / "daily_samples.db"
STATE_DIR = DATA_DIR / ".state"
HEARTBEAT_FILE = STATE_DIR / "heartbeat"
SNAPSHOT_MARKER = STATE_DIR / "last_snapshot_date"
SAMPLE_MARKER = STATE_DIR / "last_sample_slot"
TICK_SECONDS = 30           # 定时检查粒度 (CPU 开销可忽略)
RETRY_SECONDS = 600         # 失败后至少隔 10 分钟再试, 避免反复打接口
HEARTBEAT_MIN_SECONDS = 300 # 心跳最多每 5 分钟落一次盘, 避免频繁唤醒 NAS 硬盘

CUST_RE = re.compile(r"^[0-9A-Za-z_-]{1,32}$")
SNAP_RE = re.compile(r"^snapshot_([0-9A-Za-z_-]{1,32})_(\d{8}T\d{6})\.json$")
TIME_RE = re.compile(r"^([01]\d|2[0-3]):[0-5]\d$")


def _env_int(name: str, default: int, minimum=None) -> int:
    raw = os.environ.get(name, "").strip()
    try:
        value = int(raw) if raw else default
    except ValueError:
        value = default
    if minimum is not None:
        value = max(value, minimum)
    return value


def _parse_times(raw: str) -> list:
    """解析逗号分隔的 HH:MM 列表, 去重并排序; 非法项忽略。"""
    out = []
    for part in raw.split(","):
        part = part.strip()
        if part and TIME_RE.match(part) and part not in out:
            out.append(part)
    return sorted(out)


API_PORT = _env_int("API_PORT", 8787, minimum=1)
API_TOKEN = os.environ.get("API_TOKEN", "").strip()
SNAPSHOT_TIME = os.environ.get("SNAPSHOT_TIME", "08:10").strip()
if not TIME_RE.match(SNAPSHOT_TIME):
    SNAPSHOT_TIME = "08:10"
SAMPLE_TIMES = _parse_times(os.environ.get("SAMPLE_TIMES", "") or "08:20") or ["08:20"]
HISTORY_MONTHS = _env_int("HISTORY_MONTHS", 12, minimum=1)


def _log(msg: str) -> None:
    print(f"[{datetime.now(TZ).isoformat(timespec='seconds')}] {msg}", file=sys.stderr, flush=True)


def _now_iso() -> str:
    return datetime.now(TZ).isoformat(timespec="seconds")


# ---------------- 调度 ----------------

def _write_atomic(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, path)


def _touch_heartbeat(force: bool = False) -> None:
    if not force:
        try:
            if time.time() - HEARTBEAT_FILE.stat().st_mtime < HEARTBEAT_MIN_SECONDS:
                return
        except OSError:
            pass
    try:
        _write_atomic(HEARTBEAT_FILE, _now_iso())
    except OSError as exc:
        _log(f"heartbeat 写入失败: {exc}")


def _run_gas(args: list, label: str, timeout: int = 600) -> bool:
    cmd = [sys.executable, str(GAS_SCRIPT)] + args
    _log(f"[{label}] {' '.join(cmd)}")
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        _log(f"[{label}] 超时 ({timeout}s)")
        return False
    except OSError as exc:
        _log(f"[{label}] 启动失败: {exc}")
        return False
    for line in (proc.stdout or "").strip().splitlines()[-20:]:
        _log(f"[{label}] {line}")
    for line in (proc.stderr or "").strip().splitlines()[-40:]:
        _log(f"[{label}] {line}")
    if proc.returncode != 0:
        _log(f"[{label}] exit={proc.returncode}")
        return False
    return True


def _run_sample(slot_dir: Path) -> bool:
    """采样点任务: 抓完整快照落盘到 slot_dir, 同时更新每日表。"""
    return _run_gas([
        "--all-accounts", "--sample", "--save", str(slot_dir),
        "--history-months", str(HISTORY_MONTHS),
    ], "sample")


def _run_snapshot() -> bool:
    SNAPSHOT_DIR.mkdir(parents=True, exist_ok=True)
    return _run_gas(
        ["--all-accounts", "--save", str(SNAPSHOT_DIR),
         "--history-months", str(HISTORY_MONTHS)],
        "snapshot",
    )


def _read_marker(path: Path):
    try:
        return path.read_text(encoding="utf-8").strip() or None
    except OSError:
        return None


def _write_marker(path: Path, day: str) -> None:
    _write_atomic(path, day + "\n")


def _last_snapshot_date():
    return _read_marker(SNAPSHOT_MARKER)


def _last_sample_slot():
    return _read_marker(SAMPLE_MARKER)


def _latest_due_slot(now: datetime):
    """今天已到点的采样点里取最后一个; 未到点返回 None。"""
    hhmm = now.strftime("%H:%M")
    due = [t for t in SAMPLE_TIMES if t <= hhmm]
    return due[-1] if due else None


def _has_snapshots() -> bool:
    try:
        return next(SNAPSHOT_DIR.glob("snapshot_*.json"), None) is not None
    except OSError:
        return False


_attempt_at = {"sample": 0.0, "snapshot": 0.0}


def _throttled(kind: str) -> bool:
    """失败重试节流: 同类任务 10 分钟内不重复打接口。"""
    now = time.time()
    if now - _attempt_at[kind] < RETRY_SECONDS:
        return True
    _attempt_at[kind] = now
    return False


def _maybe_sample(now: datetime) -> bool:
    """到点且该槽今天未采过才采; 存档目录按 日期/时间点 分文件夹。"""
    slot = _latest_due_slot(now)
    if not slot:
        return False
    key = f"{now.strftime('%Y-%m-%d')} {slot}"
    if _last_sample_slot() == key:
        return False
    if _throttled("sample"):
        return False
    slot_dir = ARCHIVE_DIR / now.strftime("%Y-%m-%d") / slot.replace(":", "")
    _log(f"到达采样点 {slot}, 抓取并存档到 {slot_dir}")
    if _run_sample(slot_dir):
        _write_marker(SAMPLE_MARKER, key)
        return True
    return False


def _maybe_snapshot(now: datetime) -> bool:
    today = now.strftime("%Y-%m-%d")
    if now.strftime("%H:%M") < SNAPSHOT_TIME or _last_snapshot_date() == today:
        return False
    if _throttled("snapshot"):
        return False
    _log(f"到达快照时间 {SNAPSHOT_TIME}, 生成完整快照")
    if _run_snapshot():
        _write_marker(SNAPSHOT_MARKER, today)
        return True
    return False


def scheduler_loop(stop_event: threading.Event) -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    _log(f"调度启动: 每日采样点={','.join(SAMPLE_TIMES)} "
         f"快照时间={SNAPSHOT_TIME} 存档目录={ARCHIVE_DIR}")

    _touch_heartbeat(force=True)
    _maybe_sample(datetime.now(TZ))   # 已过今天的采样点才补采, marker 防重复

    if not _has_snapshots():
        _log("尚无快照, 启动补采一次")
        if _run_snapshot():
            now = datetime.now(TZ)
            if now.strftime("%H:%M") >= SNAPSHOT_TIME:
                # 已过快照时间, 这次补采就当今天的快照, 防止循环立刻重拍
                _write_marker(SNAPSHOT_MARKER, now.strftime("%Y-%m-%d"))
    _touch_heartbeat(force=True)

    while not stop_event.is_set():
        if stop_event.wait(TICK_SECONDS):
            break
        _touch_heartbeat()
        now = datetime.now(TZ)
        _maybe_sample(now)
        _maybe_snapshot(now)


# ---------------- API ----------------

app = Flask(__name__)
app.json.ensure_ascii = False
app.json.sort_keys = False


@app.after_request
def _no_store(resp):
    resp.headers["Cache-Control"] = "no-store"
    return resp


def _authorize():
    if not API_TOKEN:
        return jsonify(error="api_token_not_configured"), 503
    header = request.headers.get("Authorization", "")
    token = header[7:].strip() if header.startswith("Bearer ") else ""
    if not token or not secrets.compare_digest(token, API_TOKEN):
        return jsonify(error="unauthorized"), 401
    return None


def _cust_code_arg():
    code = (request.args.get("cust_code") or "").strip()
    return code if CUST_RE.match(code) else None


def _snapshot_files() -> list:
    try:
        files = [p for p in SNAPSHOT_DIR.glob("snapshot_*.json") if SNAP_RE.match(p.name)]
    except OSError:
        files = []
    files.sort(key=lambda p: p.name)
    return files


def _latest_snapshot_path(cust_code: str):
    latest = None
    for path in _snapshot_files():
        m = SNAP_RE.match(path.name)
        if m and m.group(1) == cust_code:
            latest = path
    return latest


def _db_account_rows() -> dict:
    """{cust_code: {"latest_sample_date", "latest_sample_at"}}"""
    if not DB_PATH.exists():
        return {}
    try:
        conn = gas_replay._connect_db(DB_PATH, query_only=True)
    except Exception:
        return {}
    try:
        rows = conn.execute(
            "SELECT cust_code, MAX(date), MAX(sampled_at) FROM daily_samples GROUP BY cust_code"
        ).fetchall()
    except sqlite3.Error:
        rows = []
    finally:
        conn.close()
    out = {}
    for code, last_date, last_at in rows:
        out[str(code or "unknown")] = {
            "latest_sample_date": last_date,
            "latest_sample_at": last_at,
        }
    return out


def _snapshot_codes() -> set:
    codes = set()
    for path in _snapshot_files():
        m = SNAP_RE.match(path.name)
        if m:
            codes.add(m.group(1))
    return codes


@app.route("/healthz")
def healthz():
    db = {"ok": False, "rows": 0, "last_sample_at": None}
    if DB_PATH.exists():
        try:
            conn = gas_replay._connect_db(DB_PATH, query_only=True)
            try:
                rows = conn.execute(
                    "SELECT COUNT(*), MAX(sampled_at) FROM daily_samples").fetchone()
                db = {"ok": True, "rows": int(rows[0] or 0), "last_sample_at": rows[1]}
            finally:
                conn.close()
        except Exception:
            pass
    files = _snapshot_files()
    latest_at = None
    if files:
        try:
            latest_at = datetime.fromtimestamp(
                files[-1].stat().st_mtime, TZ).isoformat(timespec="seconds")
        except OSError:
            latest_at = None
    heartbeat_age = None
    try:
        hb = datetime.fromisoformat(HEARTBEAT_FILE.read_text(encoding="utf-8").strip())
        if hb.tzinfo is None:
            hb = hb.replace(tzinfo=TZ)
        heartbeat_age = round((datetime.now(TZ) - hb).total_seconds(), 1)
    except (OSError, ValueError):
        pass
    return jsonify({
        "status": "ok" if (db["ok"] or files) else "degraded",
        "time": _now_iso(),
        "db": db,
        "snapshots": {"ok": bool(files), "count": len(files), "latest_at": latest_at},
        "heartbeat_age_s": heartbeat_age,
        "session_present": gas_replay._SESSION_FILE.exists(),
    })


@app.route("/api/v1/accounts")
def api_accounts():
    denied = _authorize()
    if denied:
        return denied
    accounts = {}
    for code, info in _db_account_rows().items():
        accounts[code] = {
            "cust_code": code,
            "cust_name": None,
            "address": None,
            "org_code": None,
            "latest_sample_date": info.get("latest_sample_date"),
            "latest_sample_at": info.get("latest_sample_at"),
            "latest_snapshot_at": None,
            "snapshot_file": None,
        }
    for path in _snapshot_files():
        m = SNAP_RE.match(path.name)
        if not m:
            continue
        code = m.group(1)
        entry = accounts.setdefault(code, {
            "cust_code": code,
            "cust_name": None,
            "address": None,
            "org_code": None,
            "latest_sample_date": None,
            "latest_sample_at": None,
            "latest_snapshot_at": None,
            "snapshot_file": None,
        })
        try:
            snap = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            snap = {}
        acct = snap.get("account") or {}
        entry["cust_name"] = acct.get("cust_name") or entry["cust_name"]
        entry["address"] = acct.get("address") or entry["address"]
        entry["org_code"] = acct.get("org_code") or entry["org_code"]
        entry["latest_snapshot_at"] = snap.get("generated_at") or entry["latest_snapshot_at"]
        entry["snapshot_file"] = path.name
    return jsonify({
        "generated_at": _now_iso(),
        "accounts": [accounts[k] for k in sorted(accounts)],
    })


@app.route("/api/v1/daily")
def api_daily():
    denied = _authorize()
    if denied:
        return denied
    cust = _cust_code_arg()
    if not cust:
        return jsonify(error="invalid_cust_code"), 400
    raw_days = (request.args.get("days") or "90").strip()
    try:
        days = int(raw_days)
    except ValueError:
        return jsonify(error="invalid_days"), 400
    if days < 1 or days > 3650:
        return jsonify(error="invalid_days"), 400
    if cust not in set(_db_account_rows()) | _snapshot_codes():
        return jsonify(error="account_not_found"), 404
    block = gas_replay._daily_block(
        DB_PATH, datetime.now(TZ), limit_days=days, cust_code=cust, query_only=True)
    payload = {"cust_code": cust, "generated_at": _now_iso(), "days": days}
    payload.update(block)
    return jsonify(payload)


@app.route("/api/v1/snapshots/latest")
def api_snapshot_latest():
    denied = _authorize()
    if denied:
        return denied
    cust = _cust_code_arg()
    if not cust:
        return jsonify(error="invalid_cust_code"), 400
    path = _latest_snapshot_path(cust)
    if not path:
        return jsonify(error="snapshot_not_found"), 404
    try:
        body = path.read_text(encoding="utf-8")
        json.loads(body)
    except (OSError, ValueError):
        return jsonify(error="snapshot_not_found"), 404
    return Response(body, mimetype="application/json",
                    headers={"X-Snapshot-File": path.name})


@app.route("/api/v1/summary")
def api_summary():
    denied = _authorize()
    if denied:
        return denied
    cust = _cust_code_arg()
    if not cust:
        return jsonify(error="invalid_cust_code"), 400
    path = _latest_snapshot_path(cust)
    if not path:
        return jsonify(error="snapshot_not_found"), 404
    try:
        snap = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return jsonify(error="snapshot_not_found"), 404
    daily = gas_replay._daily_block(
        DB_PATH, datetime.now(TZ), limit_days=30, cust_code=cust, query_only=True)
    account = snap.get("account") or {}
    balance = snap.get("balance") or {}
    meter = snap.get("meter") or {}
    tier = snap.get("tier") or {}
    usage_summary = (snap.get("usage") or {}).get("summary") or {}
    payments = snap.get("payments") or {}
    last_payment = payments.get("last_payment") or {}
    return jsonify({
        "cust_code": cust,
        "cust_name": account.get("cust_name"),
        "address": account.get("address"),
        "generated_at": _now_iso(),
        "snapshot_available": True,
        "snapshot_file": path.name,
        "snapshot_generated_at": snap.get("generated_at"),
        "account_balance_cny": balance.get("account_balance_cny"),
        "arrears_cny": balance.get("arrears_cny"),
        "meter_balance_value": meter.get("remaining_meter_value"),
        "meter_balance_unit": meter.get("remaining_meter_unit"),
        "remaining_gas_m3": meter.get("remaining_gas_m3"),
        "tier_price_cny_per_m3": tier.get("current_price_cny_per_m3"),
        "tier_remaining_m3": tier.get("remaining_to_next_tier_m3"),
        "year_usage_m3": tier.get("ytd_billing_usage_m3"),
        "last_month_usage_m3": usage_summary.get("last_month_usage_m3"),
        "meter_reading_m3": meter.get("reading_m3"),
        "reading_at": meter.get("reading_at"),
        "reading_lag_days": meter.get("reading_lag_days"),
        "unbilled_usage_m3": meter.get("unbilled_usage_m3"),
        "yesterday_usage_m3": daily.get("yesterday_usage_m3"),
        "yesterday_usage_date": daily.get("yesterday_usage_date"),
        "yesterday_usage_confidence": daily.get("yesterday_usage_confidence"),
        "avg_daily_usage_7d_m3": daily.get("avg_daily_usage_7d_m3"),
        "payment_last_cny": last_payment.get("amount_cny"),
        "payment_last_at": last_payment.get("paid_at"),
        "payment_month_cny": payments.get("current_month_total_cny"),
        "low_balance": (snap.get("analysis") or {}).get("low_balance"),
    })


def _serve_api() -> None:
    _log(f"API 启动: 0.0.0.0:{API_PORT} "
         f"(token {'已配置' if API_TOKEN else '未配置 -> /api/* 返回 503'})")
    waitress_serve(app, host="0.0.0.0", port=API_PORT, threads=8, _quiet=True)


def main() -> None:
    stop_event = threading.Event()

    def _handle_signal(signum, _frame):
        _log(f"收到信号 {signum}, 准备退出")
        stop_event.set()

    signal.signal(signal.SIGTERM, _handle_signal)
    signal.signal(signal.SIGINT, _handle_signal)

    threading.Thread(target=_serve_api, name="api", daemon=True).start()
    try:
        scheduler_loop(stop_event)
    finally:
        _log("调度已退出")


if __name__ == "__main__":
    main()
