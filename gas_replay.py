#!/usr/bin/env python3
"""中燃在线 (wx2082cbdc25b3b8e6) 查询类接口 Python 复现。

签名算法 (逆向自 app-service.js L 函数):
    signature = md5(seed + "yph1234567890" + timeStamp)
    seed 取值优先级: autoSrvId > custCode > compcode > compCode > userId > mobile

余额字段 (来自燃气缴费-去充值页面, 已对照页面模板源码):
    账户余额 = newCountMoney (为空时 countMoney + awardMoney - oweMoney), 来自 findCustInfoByCustCodeAndCustName
    表内余额 = effeGas, 来自 queryLatestMeterInfo.do (icCardCode = findCustInfo 响应的 cardNo)

仅复现只读查询接口。下单/支付等写接口一律不实现。
会话凭证 (userId/accessToken/x-mas-app-info) 由 refresh_session.py / import_session.py 维护在
captures/session.json, 可用环境变量 ZRDS_SESSION_FILE 覆盖路径。
"""
import argparse
import hashlib
import json
import os
import sqlite3
import sys
import time
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path

import requests

BASE = "https://zrds.95007.com"
SALT = "yph1234567890"
SEED_PRIORITY = ["autoSrvId", "custCode", "compcode", "compCode", "userId", "mobile"]
TZ = timezone(timedelta(hours=8))

_DEFAULT_SESSION_FILE = Path(__file__).resolve().parent / "captures" / "session.json"
_SESSION_FILE = Path(os.environ.get("ZRDS_SESSION_FILE", str(_DEFAULT_SESSION_FILE))).expanduser()
_DEFAULT_DATA_DIR = Path(__file__).resolve().parent / "data"

# 不在代码里内置任何真实凭证; 会话由 refresh_session.py / import_session.py 写入
# captures/session.json (该文件已 gitignore, 不要提交到仓库)
_FALLBACK_SESSION = {
    "userId": "",
    "accessToken": "",
    "x-mas-app-info": "",
    "accessFrom": "yphpaymp",
}


def _load_session() -> dict:
    try:
        s = json.loads(_SESSION_FILE.read_text(encoding="utf-8"))
        if s.get("accessToken") and s.get("x-mas-app-info"):
            return {k: s[k] for k in ("userId", "accessToken", "x-mas-app-info", "accessFrom") if k in s}
    except Exception:
        pass
    return _FALLBACK_SESSION


SESSION = _load_session()

HEADERS = {
    "platform": "mp-weixin",
    "content-type": "application/x-www-form-urlencoded",
    "userId": SESSION["userId"],
    "accessToken": SESSION["accessToken"],
    "x-mas-app-info": SESSION["x-mas-app-info"],
    "accessFrom": SESSION["accessFrom"],
    "User-Agent": "Mozilla/5.0 (iPhone; CPU iPhone OS 16_6 like Mac OS X) AppleWebKit/605.1.15 MicroMessenger",
}

def _log(msg: str) -> None:
    print(msg, file=sys.stderr)


def _now_iso() -> str:
    return datetime.now(TZ).isoformat(timespec="seconds")


def sign(params: dict, seed=None) -> dict:
    """复刻 app-service.js 的 L(): 无 timeStamp 时追加 timeStamp+signature。

    seed 显式指定签名种子值 (如 getNotices 用登录 userId); 不传则走回退链。
    """
    p = dict(params)
    if p.get("timeStamp"):
        return p
    p["timeStamp"] = str(int(time.time() * 1000))
    seed_value = str(seed) if seed else next((str(p[k]) for k in SEED_PRIORITY if p.get(k)), None)
    if seed_value:
        p["signature"] = hashlib.md5((seed_value + SALT + p["timeStamp"]).encode()).hexdigest()
    return p


def post(path: str, params: dict, signed: bool = True, json_body: bool = False) -> dict:
    """POST 接口。signed=False 原样发送; json_body=True 以 JSON 体发送。"""
    url = BASE + path
    data = sign(params) if signed else params
    headers = dict(HEADERS)
    if json_body:
        headers["content-type"] = "application/json"
        # 保持 \uXXXX 转义: 服务端 fastjson 2.0.64 对原始 UTF-8 中文会 500
        body = json.dumps(data)
    else:
        body = data
    r = requests.post(url, data=body, headers=headers, timeout=10)
    _log(f"[{r.status_code}] POST {path}")
    if r.status_code != 200:
        _log(f"    body: {r.text[:200]}")
        return {}
    return r.json() if "json" in r.headers.get("content-type", "") else {"raw": r.text[:500]}


# ---------------- 查询接口 (只读) ----------------

def get_bind_gas_cust_list(state: int = 1) -> list:
    """绑定户列表。返回 data 数组, 每项含 custCode/custName/address/orgCode 等。"""
    resp = post("/crm_controller/user/getBindGasCustList",
                {"userId": SESSION["userId"], "state": state})
    return resp.get("data") or []


def find_cust_info(cust_code: str, cust_name: str) -> dict:
    """户号+姓名查客户信息。data 为对象: cardNo/newCountMoney/oweMoney/qtyBalance 等。"""
    resp = post("/crm_controller/user/findCustInfoByCustCodeAndCustName",
                {"custCode": cust_code, "custName": cust_name})
    return resp.get("data") or {}


def query_latest_meter(ic_card_code: str) -> dict:
    """查表计最新信息。表内余量字段: effeGas (元或方, 按表类型)。此接口不签名。"""
    return post("/zrmgr_iot/meterInfo/queryLatestMeterInfo.do",
                {"icCardCode": ic_card_code}, signed=False)


def query_balance(cust_code: str, cust_name: str) -> dict:
    """账户余额 + 表内余额 (燃气缴费-去充值页展示的两个余额)。"""
    out = {"custCode": cust_code}
    cust = find_cust_info(cust_code, cust_name)
    ncm, cm, aw, owe = cust.get("newCountMoney"), cust.get("countMoney"), cust.get("awardMoney"), cust.get("oweMoney")
    if ncm is not None:
        out["账户余额(元)"] = f"{Decimal(ncm):.2f}"
    else:
        v = Decimal(str(cm or 0)) + Decimal(str(aw or 0)) - Decimal(str(owe or 0))
        out["账户余额(元)"] = f"{v:.2f}"
    out["欠费(oweMoney)"] = str(owe)
    card = cust.get("cardNo")
    out["icCardCode"] = card
    if card:
        meter = query_latest_meter(card)
        m = meter.get("data") or {}
        out["表内余额(effeGas)"] = str(m.get("effeGas"))
        out["累计气量(gas)"] = str(m.get("gas"))
        out["上报时间(dataTime)"] = str(m.get("dataTime"))
    return out


def get_payment_log(cust_code: str, start_date: str, end_date: str) -> list:
    """缴费记录。日期格式 YYYYMMDD。"""
    resp = post("/crm_controller/payfee/getPaymentLogForHsh",
                {"custCode": cust_code, "startTime": start_date, "endTime": end_date})
    return resp.get("data") or []


def get_gas_consumption(cust_code: str, cust_name: str, start_ym: str, end_ym: str) -> list:
    """抄表用气记录 (JSON body)。start_ym/end_ym 格式 YYYYMM。"""
    resp = post("/crm_controller/user/getGasConsumption",
                {"custCode": cust_code, "custName": cust_name,
                 "startTime": start_ym, "endTime": end_ym},
                json_body=True)
    data = resp.get("data")
    if isinstance(data, dict):
        return data.get("gasConsumptionList") or []
    return data if isinstance(data, list) else []


def get_price_tiers(cust_code: str) -> list:
    """阶梯气价表。返回 data[]: gasPrice/fromCal/endCal/zoneid。"""
    resp = post("/crm_controller/iccz/getUserPriceInfoForHsh", {"custCode": cust_code})
    return resp.get("data") or []


def get_tier_usage(cust_code: str, card_no: str, envir: str = "", amount: int = 100) -> dict:
    """当年阶梯累计 / 购气试算。data: gasQtyUsed/avgGasPrice/lstTieredPricingInfo/acctBal。"""
    resp = post("/controller/iccz/getCustBuyGasTierListByAmount.do",
                {"custCode": cust_code, "amount": amount,
                 "cardNo": card_no or "", "envir": envir or ""})
    return resp.get("data") or {}


def get_messages() -> list:
    """站内消息 (JSON body, 无签名)。"""
    resp = post("/crm_controller/wechatPublishInfo/getMessageList",
                {"userId": SESSION["userId"]}, signed=False, json_body=True)
    return resp.get("data") or []


def get_message_count_no_read() -> int:
    """未读消息数 (JSON body, 无签名)。"""
    resp = post("/crm_controller/wechatPublishInfo/getMessageCountNoRead",
                {"userId": ""}, signed=False, json_body=True)
    data = resp.get("data")
    return int(data) if isinstance(data, (int, float)) else 0


def get_notices(org_code: str) -> list:
    """公众号公告列表。签名种子用登录 userId (与客户端一致)。"""
    params = sign({"orgCodes": str(org_code)}, seed=SESSION["userId"])
    resp = post("/crm_controller/wechatPublishInfo/getWechatPublishInfoListByOrgCode",
                params, signed=False)
    return resp.get("data") or []


# ---------------- 快照组装 ----------------

def _num(value):
    if value is None or value == "":
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _to_float(value):
    try:
        return float(Decimal(str(value)))
    except Exception:
        return None


def _round(value, nd: int = 2):
    return round(value, nd) if isinstance(value, (int, float)) else None


def _norm_month(value):
    """202612 -> 2026-12"""
    text = str(value or "").strip()
    if len(text) == 6 and text.isdigit():
        return f"{text[:4]}-{text[4:]}"
    return text or None


def _is_money_meter(card_type, sub_card_type) -> bool:
    """复刻小程序 utils.isMoneyMeter: 金额型表 True (effeGas 单位=元)。"""
    ct = str(card_type or "").strip()
    st = str(sub_card_type or "").strip()
    return (
        ct in {"14", "29", "3100", "3200", "3400", "42", "46", "507", "5200", "81", "8400", "9100"}
        or (ct == "1900" and st in {"7", "8"})
        or (ct == "9000" and st in {"31", "41"})
        or (ct == "7100" and st == "8")
    )


def _parse_dt(value):
    if not value:
        return None
    text = str(value)
    for fmt, size in (("%Y-%m-%d %H:%M:%S", 19), ("%Y-%m-%d", 10)):
        try:
            return datetime.strptime(text[:size], fmt).replace(tzinfo=TZ)
        except ValueError:
            pass
    return None


def _shift_month(dt: datetime, delta: int) -> datetime:
    index = dt.year * 12 + (dt.month - 1) + delta
    return datetime(index // 12, index % 12 + 1, 1, tzinfo=dt.tzinfo)


def _fetch(section: str, fn, *args, **kwargs):
    at = _now_iso()
    try:
        return fn(*args, **kwargs), {"at": at, "ok": True}
    except Exception as exc:
        _log(f"[!] {section} 抓取失败: {exc}")
        return None, {"at": at, "ok": False, "error": str(exc)}


# ---------------- 每日采样 (SQLite) ----------------

_SAMPLE_DDL = """
CREATE TABLE IF NOT EXISTS daily_samples (
    date TEXT NOT NULL,
    sampled_at TEXT NOT NULL,
    reading_m3 REAL,
    meter_value REAL,
    meter_unit TEXT,
    account_balance_cny REAL,
    arrears_cny REAL,
    cust_code TEXT NOT NULL,
    meter_no TEXT,
    PRIMARY KEY (date, cust_code)
)
"""

_DAILY_COLUMNS = (
    "date", "sampled_at", "reading_m3", "meter_value", "meter_unit",
    "account_balance_cny", "arrears_cny", "cust_code", "meter_no",
)


def _db_path(db_path=None) -> Path:
    if db_path:
        return Path(db_path).expanduser()
    data_dir = Path(os.environ.get("ZRDS_DATA_DIR", str(_DEFAULT_DATA_DIR))).expanduser()
    return data_dir / "daily_samples.db"


def _connect_db(db_path, query_only: bool = False) -> sqlite3.Connection:
    """SQLite 连接。写连接开 WAL; 读连接 (API) 设 query_only 只读红线。"""
    path = Path(db_path)
    if query_only and not path.exists():
        raise FileNotFoundError(str(path))
    conn = sqlite3.connect(str(path), timeout=5, isolation_level=None)
    conn.execute("PRAGMA busy_timeout=5000")
    if query_only:
        conn.execute("PRAGMA query_only=ON")
    else:
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA synchronous=NORMAL")
    return conn


def _ensure_daily_samples_schema(conn) -> None:
    """确保 daily_samples 为复合主键 (date, cust_code); 旧库原地迁移, 幂等。

    旧表主键只有 date, 两个户同一天采样会互相覆盖; 迁移保留全部旧行,
    缺失户号的记录归入 'unknown'。
    """
    conn.execute(_SAMPLE_DDL)
    columns = conn.execute("PRAGMA table_info(daily_samples)").fetchall()
    pk = [row[1] for row in sorted((c for c in columns if c[5]), key=lambda c: c[5])]
    if pk == ["date", "cust_code"]:
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_daily_samples_cust_date ON daily_samples(cust_code, date)")
        return
    conn.execute("BEGIN IMMEDIATE")
    try:
        conn.execute("ALTER TABLE daily_samples RENAME TO daily_samples_old")
        conn.execute(_SAMPLE_DDL)
        conn.execute(
            """INSERT OR REPLACE INTO daily_samples
               (date, sampled_at, reading_m3, meter_value, meter_unit,
                account_balance_cny, arrears_cny, cust_code, meter_no)
               SELECT date, sampled_at, reading_m3, meter_value, meter_unit,
                      account_balance_cny, arrears_cny,
                      COALESCE(NULLIF(TRIM(cust_code), ''), 'unknown'), meter_no
               FROM daily_samples_old"""
        )
        conn.execute("DROP TABLE daily_samples_old")
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_daily_samples_cust_date ON daily_samples(cust_code, date)")
        conn.execute("COMMIT")
    except Exception:
        conn.execute("ROLLBACK")
        raise
    _log("[+] daily_samples 已迁移为复合主键 (date, cust_code)")


def _parse_iso(value):
    try:
        return datetime.fromisoformat(str(value))
    except Exception:
        return None


def _sampled_hour(value):
    dt = _parse_iso(value)
    if dt is None:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=TZ)
    return dt.astimezone(TZ).hour


def _save_daily_sample(record: dict, db_path) -> str:
    """写入当天样本 (按 date+cust_code)。策略: 每户保留每天 08:00 后的第一份样本; 08:00 前只留最晚一份。"""
    path = Path(db_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    cust = str(record.get("cust_code") or "unknown")
    conn = _connect_db(path)
    try:
        _ensure_daily_samples_schema(conn)
        conn.execute("BEGIN IMMEDIATE")
        try:
            row = conn.execute(
                "SELECT sampled_at FROM daily_samples WHERE date=? AND cust_code=?",
                (record["date"], cust),
            ).fetchone()
            new_hour = _sampled_hour(record["sampled_at"])
            action = "inserted"
            if row:
                old_at = row[0]
                old_hour = _sampled_hour(old_at)
                replace = False
                if old_hour is not None and old_hour >= 8:
                    replace = False
                elif new_hour is not None and new_hour >= 8:
                    replace = True
                elif old_at and record["sampled_at"] > old_at:
                    replace = True
                if replace:
                    conn.execute(
                        """UPDATE daily_samples SET sampled_at=?, reading_m3=?, meter_value=?, meter_unit=?,
                           account_balance_cny=?, arrears_cny=?, cust_code=?, meter_no=?
                           WHERE date=? AND cust_code=?""",
                        (record["sampled_at"], record["reading_m3"], record["meter_value"], record["meter_unit"],
                         record["account_balance_cny"], record["arrears_cny"], cust,
                         record["meter_no"], record["date"], cust),
                    )
                    action = "replaced"
                else:
                    action = "kept"
            else:
                conn.execute(
                    """INSERT INTO daily_samples
                       (date, sampled_at, reading_m3, meter_value, meter_unit,
                        account_balance_cny, arrears_cny, cust_code, meter_no)
                       VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                    (record["date"], record["sampled_at"], record["reading_m3"], record["meter_value"],
                     record["meter_unit"], record["account_balance_cny"], record["arrears_cny"],
                     cust, record["meter_no"]),
                )
            conn.execute("COMMIT")
        except Exception:
            conn.execute("ROLLBACK")
            raise
    finally:
        conn.close()
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass
    return action


def _load_daily_samples(db_path, cust_code=None, query_only: bool = False) -> list:
    path = Path(db_path)
    if not path.exists():
        return []
    conn = _connect_db(path, query_only=query_only)
    try:
        sql = (
            "SELECT date, sampled_at, reading_m3, meter_value, meter_unit, "
            "account_balance_cny, arrears_cny, cust_code, meter_no FROM daily_samples"
        )
        params = ()
        if cust_code is not None:
            sql += " WHERE cust_code=?"
            params = (str(cust_code),)
        sql += " ORDER BY date"
        rows = conn.execute(sql, params).fetchall()
    except sqlite3.Error:
        rows = []
    finally:
        conn.close()
    return [dict(zip(_DAILY_COLUMNS, row)) for row in rows]


def _daily_block(db_path, now: datetime, limit_days: int = 90,
                 cust_code=None, query_only: bool = False) -> dict:
    rows = _load_daily_samples(db_path, cust_code=cust_code, query_only=query_only)
    entries = []
    prev = None
    for row in rows:
        reading = row.get("reading_m3")
        prev_reading = prev.get("reading_m3") if prev else None
        usage = reading - prev_reading if reading is not None and prev_reading is not None else None
        hour = _sampled_hour(row.get("sampled_at"))
        prev_hour = _sampled_hour(prev.get("sampled_at")) if prev else None
        strict = usage is not None and hour is not None and prev_hour is not None and hour >= 8 and prev_hour >= 8
        entry = {
            "date": row.get("date"),
            "sampled_at": row.get("sampled_at"),
            "reading_m3": _round(reading),
            "usage_m3": _round(usage),
            "meter_balance_value": _round(row.get("meter_value")),
            "meter_balance_unit": row.get("meter_unit"),
            "account_balance_cny": _round(row.get("account_balance_cny")),
            "arrears_cny": _round(row.get("arrears_cny")),
            "confidence": "strict" if strict else ("early" if usage is not None else "unknown"),
            "source": "local_sample",
        }
        entries.append(entry)
        prev = row

    yesterday_date = (now - timedelta(days=1)).strftime("%Y-%m-%d")
    yesterday = next((e for e in entries if e.get("date") == yesterday_date), None)
    yesterday_usage = yesterday.get("usage_m3") if yesterday and yesterday.get("confidence") == "strict" else None
    strict_usages = [e["usage_m3"] for e in entries if e.get("usage_m3") is not None and e.get("confidence") == "strict"]
    avg7 = _round(sum(strict_usages[-7:]) / len(strict_usages[-7:])) if strict_usages else None
    return {
        "daily": entries[-limit_days:],
        "yesterday_usage_m3": _round(yesterday_usage),
        "yesterday_usage_date": yesterday_date,
        "yesterday_usage_confidence": (yesterday or {}).get("confidence", "missing") if yesterday else "missing",
        "avg_daily_usage_7d_m3": avg7,
    }


def sample_daily(cust_code: str = None, cust_name: str = None, db_path=None) -> dict:
    """采样一次 (表读数/表余额/账户余额) 写入每日历史。"""
    now = datetime.now(TZ)
    custs = get_bind_gas_cust_list()
    selected = None
    if cust_code:
        selected = next((c for c in custs if str(c.get("custCode")) == str(cust_code)), None)
    elif custs:
        selected = custs[0]
    if selected:
        cust_code = cust_code or selected.get("custCode")
        cust_name = cust_name or selected.get("custName") or ""
    if not cust_code:
        raise RuntimeError("未取到绑定户 (凭证过期? 用 refresh_session.py 刷新会话)")

    cust = find_cust_info(str(cust_code), cust_name or "")
    card_no = cust.get("cardNo")
    meter_raw = query_latest_meter(card_no) if card_no else {}
    data = (meter_raw or {}).get("data") or {}
    balance = _balance_block(cust, now.isoformat(timespec="seconds"))
    money_meter = _is_money_meter(cust.get("cardType"), cust.get("subCardType"))
    record = {
        "date": now.strftime("%Y-%m-%d"),
        "sampled_at": now.isoformat(timespec="seconds"),
        "reading_m3": _num(data.get("gas")),
        "meter_value": _num(data.get("effeGas")),
        "meter_unit": "cny" if money_meter else "m3",
        "account_balance_cny": balance.get("account_balance_cny"),
        "arrears_cny": balance.get("arrears_cny"),
        "cust_code": str(cust.get("custCode") or cust_code),
        "meter_no": cust.get("meterNo"),
    }
    action = _save_daily_sample(record, _db_path(db_path))
    return {"action": action, "record": record}


def _flatten_consumption(groups) -> list:
    records = []
    for group in groups or []:
        if isinstance(group, list):
            records.extend(x for x in group if isinstance(x, dict))
        elif isinstance(group, dict):
            records.append(group)
    return records


def _consumption_map(records) -> list:
    out = []
    for r in records:
        out.append({
            "date": r.get("thisYmd"),
            "reading_m3": _num(r.get("thisRead")),
            "previous_reading_m3": _num(r.get("lastMrNum")),
            "usage_m3": _num(r.get("thisReadGq")),
            "remaining_meter_value": _num(r.get("remainGas")),
            "month": _norm_month(r.get("amtYm")),
            "event_type": r.get("eventType"),
        })
    return out


def _account_block(selected: dict, cust: dict) -> dict:
    selected = selected or {}
    return {
        "cust_code": cust.get("custCode") or selected.get("custCode"),
        "cust_name": cust.get("custName") or selected.get("custName"),
        "address": cust.get("address") or selected.get("address"),
        "org_code": cust.get("orgCode") or selected.get("orgCode"),
        "comp_name": cust.get("compName"),
        "group_name": selected.get("groupName"),
        "meter": {
            "meter_no": cust.get("meterNo"),
            "ic_card_code": cust.get("cardNo"),
            "meter_type": cust.get("metertype"),
            "card_type": cust.get("cardType"),
            "meter_form_name": cust.get("meterFormName"),
            "sub_card_type": cust.get("subCardType"),
            "max_gas_m3": _num(cust.get("maxGas")),
            "cal_type": cust.get("calType"),
            "envir": cust.get("envir"),
        },
    }


def _balance_block(cust: dict, generated_at: str) -> dict:
    ncm = cust.get("newCountMoney")
    if ncm not in (None, ""):
        account_balance = _to_float(ncm)
    else:
        cm = _to_float(cust.get("countMoney") or 0) or 0.0
        aw = _to_float(cust.get("awardMoney") or 0) or 0.0
        owe = _to_float(cust.get("oweMoney") or 0) or 0.0
        account_balance = cm + aw - owe
    return {
        "account_balance_cny": _round(account_balance),
        "arrears_cny": _round(_to_float(cust.get("oweMoney"))),
        "prepaid_cny": _round(_to_float(cust.get("countMoney"))),
        "award_cny": _round(_to_float(cust.get("awardMoney"))),
        "new_owe_cny": _round(_to_float(cust.get("newOweMoney"))),
        "qty_balance_raw": cust.get("qtyBalance"),
        "qty_meter_balance_raw": cust.get("qtyMeterBalance"),
        "as_of": generated_at,
    }


def _meter_block(meter_data: dict, cust: dict, price_cny_per_m3=None) -> dict:
    data = meter_data or {}
    reading_at = str(data.get("dataTime") or "")
    dt = _parse_dt(reading_at)
    lag = round((datetime.now(TZ) - dt).total_seconds() / 86400, 2) if dt else None
    meter_value = _num(data.get("effeGas"))
    money_meter = _is_money_meter(cust.get("cardType"), cust.get("subCardType"))
    if money_meter:
        remaining_unit = "cny"
        remaining_gas = (meter_value / price_cny_per_m3) if meter_value is not None and price_cny_per_m3 else None
    else:
        remaining_unit = "m3"
        remaining_gas = meter_value
    if remaining_gas is not None:
        remaining_gas = max(remaining_gas, 0)
    return {
        "reading_m3": _num(data.get("gas")),
        "reading_at": reading_at or None,
        "reading_lag_days": lag,
        "remaining_meter_value": meter_value,
        "remaining_meter_unit": remaining_unit,
        "remaining_gas_m3": _round(remaining_gas),
        "remaining_gas_unit": "m3",
        "last_billed_reading_m3": _num(cust.get("lastRecord")),
        "last_billed_reading_date": cust.get("lastRecordTime"),
        "unbilled_usage_m3": _round(
            (_num(data.get("gas")) - _num(cust.get("lastRecord")))
            if _num(data.get("gas")) is not None and _num(cust.get("lastRecord")) is not None else None
        ),
        "valve_state": data.get("valveState"),
        "voltage_v": _num(data.get("volt")),
        "temperature_c": _num(data.get("temperature")),
        "pressure_kpa": _num(data.get("pressure")),
    }


def _build_tier(tiers_raw, billing_usage) -> dict:
    tiers = []
    for t in tiers_raw or []:
        to_val = _num(t.get("endCal"))
        if to_val is not None and to_val >= 999_999_999_999:  # 服务端用 999999999999 表示无上限
            to_val = None
        tiers.append({
            "tier": t.get("zoneid"),
            "price_cny_per_m3": _num(t.get("gasPrice")),
            "from_m3": _num(t.get("fromCal")),
            "to_m3": to_val,
        })
    tiers.sort(key=lambda x: x["from_m3"] if x["from_m3"] is not None else 0)
    current = None
    if billing_usage is not None:
        for t in tiers:
            start = t["from_m3"] if t["from_m3"] is not None else 0
            if billing_usage >= start:
                current = t
    remaining = None
    if current and current["to_m3"] is not None and billing_usage is not None:
        remaining = current["to_m3"] - billing_usage
    return {
        "billing_year": datetime.now(TZ).year,
        "ytd_billing_usage_m3": _round(billing_usage),
        "current_tier": current["tier"] if current else None,
        "current_price_cny_per_m3": current["price_cny_per_m3"] if current else None,
        "tier_start_m3": current["from_m3"] if current else None,
        "tier_end_m3": current["to_m3"] if current else None,
        "remaining_to_next_tier_m3": _round(remaining),
        "tiers": tiers,
    }


def _usage_block(records: list, billing_usage, now: datetime, history_months: int) -> dict:
    buckets = {}
    for r in records:
        month = _norm_month(r.get("month"))
        if not month:
            continue
        b = buckets.setdefault(month, {"usage": 0.0, "readings": 0})
        usage = r.get("usage_m3")
        if usage is not None:
            b["usage"] += usage
        b["readings"] += 1

    months = sorted(buckets)
    current_month = now.strftime("%Y-%m")
    last_month = _shift_month(now, -1).strftime("%Y-%m")
    prev_month = _shift_month(now, -2).strftime("%Y-%m")

    current_usage = _round(buckets[current_month]["usage"]) if current_month in buckets else None
    last_usage = _round(buckets[last_month]["usage"]) if last_month in buckets else None
    prev_usage = _round(buckets[prev_month]["usage"]) if prev_month in buckets else None

    mom_change = None
    if last_usage is not None and prev_usage not in (None, 0):
        mom_change = round((last_usage - prev_usage) / prev_usage * 100, 2)

    ytd_values = [b["usage"] for m, b in buckets.items() if m.startswith(str(now.year))]
    ytd_readings = _round(sum(ytd_values)) if ytd_values else None

    complete_months = [m for m in months if m < current_month]
    window = complete_months[-history_months:]
    window_total = _round(sum(buckets[m]["usage"] for m in window)) if window else None
    window_avg = _round(window_total / len(window)) if window and window_total is not None else None

    monthly = [
        {
            "month": m,
            "usage_m3": _round(buckets[m]["usage"]),
            "readings": buckets[m]["readings"],
            "partial": m == current_month,
        }
        for m in months
    ]
    readings = sorted(records, key=lambda x: x.get("date") or "")

    return {
        "summary": {
            "current_month": current_month,
            "current_month_usage_m3": current_usage,
            "last_month": last_month,
            "last_month_usage_m3": last_usage,
            "previous_month_usage_m3": prev_usage,
            "mom_change_pct": mom_change,
            "ytd_usage_readings_m3": ytd_readings,
            "ytd_usage_billing_m3": _round(billing_usage),
            "last_12_months_total_m3": window_total,
            "last_12_months_window": f"{window[0]}..{window[-1]}" if window else None,
            "avg_monthly_usage_12m_m3": window_avg,
        },
        "monthly": monthly,
        "readings": readings,
        "daily": [],
    }


def _payments_block(records: list, now: datetime) -> dict:
    history = []
    for p in records or []:
        history.append({
            "payment_no": p.get("paymentno"),
            "amount_cny": _round(_to_float(p.get("amount"))),
            "month": _norm_month(p.get("recordmonth")),
            "quantity_m3": _round(_to_float(p.get("qty"))),
            "unit_price_cny": _round(_to_float(p.get("icprice"))),
            "before_deposit_cny": _round(_to_float(p.get("beforedeposit"))),
            "after_deposit_cny": _round(_to_float(p.get("afterdeposit"))),
            "paid_at": p.get("timeope"),
            "channel": p.get("paytypedesc"),
            "type": p.get("paytypecode"),
            "description": p.get("paydesc"),
        })
    ordered = sorted(history, key=lambda h: (h.get("month") or "", h.get("paid_at") or ""), reverse=True)
    current_month = now.strftime("%Y-%m")

    def total(items):
        return _round(sum((h.get("amount_cny") or 0) for h in items))

    return {
        "currency": "CNY",
        "current_month_total_cny": total([h for h in ordered if h.get("month") == current_month]),
        "ytd_total_cny": total([h for h in ordered if str(h.get("month") or "").startswith(str(now.year))]),
        "last_12_months_total_cny": total(ordered),
        "last_payment": ordered[0] if ordered else None,
        "history": ordered,
    }


def _notices_block(messages: list, unread, notices: list) -> dict:
    return {
        "unread_count": int(unread or 0),
        "recent_messages": [
            {
                "title": m.get("title"),
                "date": str(m.get("createTime") or "")[:10],
                "type": m.get("msgType"),
                "read": bool(m.get("readTime")),
            }
            for m in (messages or [])[:5]
        ],
        "recent_notices": [
            {
                "date": str(n.get("sentTime") or "")[:10],
                "group": n.get("groupName"),
                "title": n.get("title"),
                "url": n.get("contentUrl"),
            }
            for n in (notices or [])[:5]
        ],
    }


def _analysis_block(readings: list, remaining, billing_usage, tier: dict) -> dict:
    readings = sorted(readings, key=lambda x: x.get("date") or "")
    avg = None
    method = "insufficient_data"
    if len(readings) >= 2:
        recent = readings[-6:]
        d0 = _parse_dt(recent[0].get("date"))
        d1 = _parse_dt(recent[-1].get("date"))
        if d0 and d1 and (d1 - d0).days > 0:
            usage_sum = sum((r.get("usage_m3") or 0) for r in recent[1:])
            avg = usage_sum / (d1 - d0).days
            method = "recent_reading_periods"
    remaining = max(remaining, 0) if remaining is not None else None
    days = remaining / avg if remaining is not None and avg else None
    progress = None
    if billing_usage is not None and tier.get("tier_end_m3"):
        progress = billing_usage / tier["tier_end_m3"] * 100
    return {
        "avg_daily_usage_recent_m3": _round(avg),
        "avg_daily_method": method,
        "days_of_supply_at_recent_rate": _round(days),
        "tier_progress_pct": _round(progress),
        "current_month_projection_m3": None,
        "projection_note": "需要日级采样才能可靠预测",
        "low_balance": False,
        "anomalies": [],
    }


def collect_snapshot(cust_code: str = None, cust_name: str = None, history_months: int = 12,
                     db_path=None, bind_list=None) -> dict:
    """抓取单个户的全量快照 (原始值 + 派生指标)。

    bind_list 传入已取到的绑定户列表时不再重复请求 (批量循环场景省 N 次调用)。
    """
    now = datetime.now(TZ)
    generated_at = now.isoformat(timespec="seconds")
    sources = {}
    missing = []

    if bind_list is not None:
        custs = bind_list
        sources["bind_list"] = {"at": _now_iso(), "ok": True}
    else:
        custs, sources["bind_list"] = _fetch("bind_list", get_bind_gas_cust_list)
    custs = custs or []
    selected = None
    if cust_code:
        selected = next((c for c in custs if str(c.get("custCode")) == str(cust_code)), None)
    elif custs:
        selected = custs[0]
    if selected:
        cust_code = cust_code or selected.get("custCode")
        cust_name = cust_name or selected.get("custName") or ""
    if not cust_code:
        raise RuntimeError("未取到绑定户 (凭证过期? 用 refresh_session.py 刷新会话)")

    cust, sources["cust_info"] = _fetch("cust_info", find_cust_info, str(cust_code), cust_name or "")
    cust = cust or {}
    card_no = cust.get("cardNo")

    if card_no:
        meter_raw, sources["meter"] = _fetch("meter", query_latest_meter, card_no)
        meter_data = (meter_raw or {}).get("data") or {}
    else:
        meter_data = {}
        sources["meter"] = {"at": _now_iso(), "ok": False, "error": "cardNo 缺失"}
        missing.append("meter")

    start_ym = _shift_month(now, -history_months).strftime("%Y%m")
    end_ym = now.strftime("%Y%m")
    groups, sources["consumption"] = _fetch(
        "consumption", get_gas_consumption, str(cust_code), cust_name or "", start_ym, end_ym)
    consumption_records = _consumption_map(_flatten_consumption(groups))

    tiers_raw, sources["tiers"] = _fetch("tiers", get_price_tiers, str(cust_code))
    tier_usage_raw, sources["tier_usage"] = _fetch(
        "tier_usage", get_tier_usage, str(cust_code), card_no or "", cust.get("envir") or "")
    billing_usage = _num((tier_usage_raw or {}).get("gasQtyUsed"))

    pay_start = _shift_month(now, -history_months).strftime("%Y%m%d")
    pay_end = now.strftime("%Y%m%d")
    payments_raw, sources["payments"] = _fetch(
        "payments", get_payment_log, str(cust_code), pay_start, pay_end)

    messages_raw, sources["messages"] = _fetch("messages", get_messages)
    unread, sources["unread_count"] = _fetch("unread_count", get_message_count_no_read)

    org_code = cust.get("orgCode") or (selected or {}).get("orgCode")
    if org_code:
        notices_raw, sources["notices"] = _fetch("notices", get_notices, str(org_code))
    else:
        notices_raw = []
        sources["notices"] = {"at": _now_iso(), "ok": False, "error": "orgCode 缺失"}
        missing.append("notices")

    balance = _balance_block(cust, generated_at)
    tier = _build_tier(tiers_raw, billing_usage)
    meter = _meter_block(meter_data or {}, cust, tier.get("current_price_cny_per_m3"))
    usage = _usage_block(consumption_records, billing_usage, now, history_months)
    daily = _daily_block(_db_path(db_path), now, cust_code=str(cust_code))
    usage["daily"] = daily["daily"]
    payments = _payments_block(payments_raw, now)
    notices = _notices_block(messages_raw, unread, notices_raw)
    analysis = _analysis_block(consumption_records, meter.get("remaining_gas_m3"), billing_usage, tier)
    meter_value = meter.get("remaining_meter_value")
    analysis["low_balance"] = bool(
        (balance.get("account_balance_cny") is not None and balance["account_balance_cny"] <= 0)
        or (balance.get("arrears_cny") or 0) > 0
        or (meter_value is not None and meter_value <= 0)
    )
    analysis["yesterday_usage_m3"] = daily["yesterday_usage_m3"]
    analysis["yesterday_usage_date"] = daily["yesterday_usage_date"]
    analysis["yesterday_usage_confidence"] = daily["yesterday_usage_confidence"]
    analysis["avg_daily_usage_7d_m3"] = daily["avg_daily_usage_7d_m3"]

    if not usage["readings"]:
        missing.append("consumption")
    if len(daily["daily"]) < 2:
        missing.append("daily_history")
    for section, meta in sources.items():
        if not meta.get("ok"):
            missing.append(section)

    return {
        "schema_version": "1.0",
        "generated_at": generated_at,
        "timezone": "Asia/Shanghai",
        "units": {"money": "CNY", "gas": "m3"},
        "account": _account_block(selected, cust),
        "balance": balance,
        "meter": meter,
        "tier": tier,
        "usage": usage,
        "payments": payments,
        "notices": notices,
        "analysis": analysis,
        "meta": {
            "sources": sources,
            "missing": sorted(set(missing)),
            "notes": [
                "effeGas 单位由表具类型决定: 金额型表(cardType 5200 等)为元, 气量型为方; remaining_gas_m3 对金额表按 表内余额÷当前阶梯价 折算",
                "阶梯匹配用 ytd_billing_usage_m3, 趋势分析用 readings 口径",
                "daily 来自本地采样器 (--sample); 每天 08:00 后首个样本为严格值",
                "账户余额取 newCountMoney, 为空时 countMoney+awardMoney-oweMoney",
            ],
        },
    }


# ---------------- CLI ----------------

def _sample_record_from_snapshot(snap: dict) -> dict:
    """从完整快照提取每日采样行, 复用已抓到的数据, 避免重复请求接口。"""
    account = snap.get("account") or {}
    meter = snap.get("meter") or {}
    balance = snap.get("balance") or {}
    generated_at = str(snap.get("generated_at") or _now_iso())
    return {
        "date": generated_at[:10],
        "sampled_at": generated_at,
        "reading_m3": meter.get("reading_m3"),
        "meter_value": meter.get("remaining_meter_value"),
        "meter_unit": meter.get("remaining_meter_unit"),
        "account_balance_cny": balance.get("account_balance_cny"),
        "arrears_cny": balance.get("arrears_cny"),
        "cust_code": str(account.get("cust_code") or "unknown"),
        "meter_no": (account.get("meter") or {}).get("meter_no"),
    }


def _save_snapshot(snap: dict, directory: str) -> Path:
    out_dir = Path(directory).expanduser()
    out_dir.mkdir(parents=True, exist_ok=True)
    cust = str((snap.get("account") or {}).get("cust_code") or "unknown")
    cust = "".join(ch if ch.isalnum() or ch in "_-" else "_" for ch in cust) or "unknown"
    path = out_dir / f"{cust}.json"
    tmp = out_dir / f".{path.name}.tmp"
    try:
        with open(tmp, "w", encoding="utf-8") as fh:
            fh.write(json.dumps(snap, ensure_ascii=False, indent=2))
            fh.flush()
            os.fsync(fh.fileno())
        try:
            os.chmod(tmp, 0o600)
        except OSError:
            pass
        os.replace(tmp, path)
    finally:
        try:
            if tmp.exists():
                tmp.unlink()
        except OSError:
            pass
    _log(f"[+] 快照已保存: {path}")
    return path


def _human_default() -> None:
    custs = get_bind_gas_cust_list()
    if not custs:
        _log("[-] 未取到绑定户 (凭证过期? 用 refresh_session.py 刷新会话)")
        sys.exit(1)
    print(f"[+] 绑定户 {len(custs)} 个:")
    for c in custs:
        print(f"    {c.get('custCode')}  {c.get('custName')}  {str(c.get('address', ''))[:30]}")
    print()
    c = custs[0]
    bal = query_balance(c["custCode"], c.get("custName", ""))
    print(json.dumps(bal, ensure_ascii=False, indent=2))


def _select_targets(args):
    custs = get_bind_gas_cust_list()
    if args.account:
        matched = [c for c in custs if str(c.get("custCode")) == str(args.account)]
        return matched or [{"custCode": args.account, "custName": args.name or ""}]
    if args.all_accounts:
        return custs
    return custs[:1]


def main():
    ap = argparse.ArgumentParser(description="中燃在线查询复现 / 全量快照 / 每日采样")
    ap.add_argument("--json", action="store_true", help="输出完整快照 JSON")
    ap.add_argument("--save", metavar="DIR", help="按时间归档快照到目录 (配合 --sample 时同时更新每日历史)")
    ap.add_argument("--sample", action="store_true", help="采样一次并写入每日历史 (配合 --save 抓完整快照)")
    ap.add_argument("--db", metavar="PATH", help="每日采样数据库 (默认 data/daily_samples.db)")
    ap.add_argument("--account", metavar="CUST_CODE", help="指定户号")
    ap.add_argument("--name", metavar="CUST_NAME", help="配合 --account 指定户名 (不在绑定列表时)")
    ap.add_argument("--all-accounts", action="store_true", help="输出所有绑定户")
    ap.add_argument("--history-months", type=int, default=12, help="用气历史窗口 (月, 默认 12)")
    args = ap.parse_args()

    if args.sample:
        targets = _select_targets(args)
        if not targets:
            _log("[-] 未取到绑定户 (凭证过期? 用 refresh_session.py 刷新会话)")
            sys.exit(1)
        failed = 0
        for c in targets:
            try:
                if args.save:
                    # 一次抓取: 完整快照落盘 + 从快照提取每日行, 不重复调接口
                    snap = collect_snapshot(c.get("custCode"), c.get("custName") or "",
                                            args.history_months, args.db, bind_list=targets)
                    _save_snapshot(snap, args.save)
                    rec = _sample_record_from_snapshot(snap)
                    action = _save_daily_sample(rec, _db_path(args.db))
                else:
                    res = sample_daily(c.get("custCode"), c.get("custName") or "", args.db)
                    rec, action = res["record"], res["action"]
                print(f"[{action}] {rec['date']} reading={rec['reading_m3']} m3 "
                      f"meter_balance={rec['meter_value']} {rec['meter_unit']} "
                      f"account={rec['account_balance_cny']} CNY")
            except Exception as exc:
                failed += 1
                _log(f"[-] sample {c.get('custCode')}: {exc}")
        if failed:
            sys.exit(1)
        return

    snapshot_mode = args.json or args.save or args.account or args.all_accounts
    if not snapshot_mode:
        _human_default()
        return

    targets = _select_targets(args)
    if not targets:
        _log("[-] 未取到绑定户 (凭证过期? 用 refresh_session.py 刷新会话)")
        sys.exit(1)

    snapshots = []
    for c in targets:
        try:
            snap = collect_snapshot(c.get("custCode"), c.get("custName") or "", args.history_months,
                                    args.db, bind_list=targets)
        except Exception as exc:
            _log(f"[-] {c.get('custCode')}: {exc}")
            continue
        snapshots.append(snap)
        if args.save:
            _save_snapshot(snap, args.save)

    if not snapshots:
        sys.exit(1)
    if args.json or not args.save:
        payload = snapshots[0] if len(snapshots) == 1 else snapshots
        print(json.dumps(payload, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
