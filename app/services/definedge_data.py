"""DefineEdge read-only adapter. No order/account endpoints or automatic downloads."""

import csv
import io
import json
import math
import threading
import sqlite3
from functools import lru_cache
from uuid import uuid4
import time
import zipfile
from datetime import datetime, timedelta
from pathlib import Path
from urllib.parse import unquote
from zoneinfo import ZoneInfo

import requests

IST = ZoneInfo("Asia/Kolkata")
MASTER = Path(__file__).resolve().parents[2] / ".definedge-master.sqlite3"
_LOCK = threading.RLock()
_REFRESH_LOCK = threading.Lock()
BASE = "https://integrate.definedgesecurities.com/dart/v1"
INDEX_ALIASES = {
    "NIFTY50": "NIFTY",
    "NIFTYBANK": "BANKNIFTY",
    "NIFTYFINSERVICE": "FINNIFTY",
    "NIFTYMIDSELECT": "MIDCPNIFTY",
}


def index_name(value):
    key = str(value).upper().replace(" ", "")
    return INDEX_ALIASES.get(key, key)


def master_status():
    try:
        return {"saved": True, "updated_at": datetime.fromtimestamp(MASTER.stat().st_mtime, IST).isoformat()}
    except OSError:
        return {"saved": False}


def identity(row):
    segment = row.get("SEGMENT", "")
    if row.get("ISIN") and row.get("INSTRUMENT TYPE") in ("EQ", "EQT", "EQUITY"):
        return (segment, "EQ", row["ISIN"])
    expiry = row.get("EXPIRY", "")
    if expiry:
        try:
            expiry = datetime.strptime(expiry, "%d%m%Y").date().isoformat()
        except ValueError:
            return None
        kind = "FUT" if row.get("INSTRUMENT TYPE", "").upper().startswith("FUT") else row.get("OPTIONTYPE")
        if kind not in ("FUT", "CE", "PE"):
            return None
        strike = 0.0
        if kind in ("CE", "PE"):
            strike = float(row["STRIKE"]) / (float(row["MULTIPLIER"]) * 10 ** int(row["PRICEPREC"]))
        return (segment, kind, row["SYMBOL"], expiry, strike)
    return (segment, "INDEX", index_name(row.get("SYMBOL", "")))


def canonical_identity(row):
    segment = row.get("segment") or str(row.get("instrument_key", "")).split("|")[0]
    exchange = "BSE" if segment.startswith("BSE") else "NSE"
    if segment.endswith("_EQ"):
        return (exchange, "EQ", row.get("isin") or row.get("instrument_key", "").split("|")[-1])
    if segment.endswith("_INDEX"):
        return (
            exchange,
            "INDEX",
            index_name(row.get("trading_symbol") or row.get("name") or row["instrument_key"].split("|")[-1]),
        )
    if segment.endswith("_FO"):
        expiry = row.get("expiry")
        if isinstance(expiry, (float, int)):
            expiry = datetime.fromtimestamp(expiry / 1000, IST).date().isoformat()
        kind = row.get("instrument_type", "")
        kind = kind if kind in ("CE", "PE") else "FUT" if kind.startswith("FUT") else None
        return (
            "BFO" if exchange == "BSE" else "NFO",
            kind,
            row.get("underlying_symbol") or row.get("asset_symbol") or row.get("name"),
            str(expiry)[:10],
            float(row.get("strike_price") or 0) if kind != "FUT" else 0.0,
        )
    return None


def refresh_master():
    from .instrument_master import stored_master_rows

    if not _REFRESH_LOCK.acquire(blocking=False):
        raise ValueError("DefineEdge mapping refresh is already running")
    temp = MASTER.with_name(MASTER.name + "." + uuid4().hex + ".tmp")
    try:
        with sqlite3.connect(temp) as db:
            db.execute("PRAGMA cache_size=-1024")
            db.execute("PRAGMA temp_store=FILE")
            db.execute(
                "CREATE TABLE vendor(signature TEXT, segment TEXT, token TEXT, PRIMARY KEY(signature,segment,token))"
            )
            fields = [
                "SEGMENT",
                "TOKEN",
                "SYMBOL",
                "TRADINGSYM",
                "INSTRUMENT TYPE",
                "EXPIRY",
                "TICKSIZE",
                "LOTSIZE",
                "OPTIONTYPE",
                "STRIKE",
                "PRICEPREC",
                "MULTIPLIER",
                "ISIN",
                "PRICEMULT",
                "COMPANY",
            ]
            for name in ("nsecash", "nsefno", "bsecash", "bsefno"):
                with requests.get(
                    "https://app.definedgesecurities.com/public/" + name + ".zip", timeout=30, stream=True
                ) as response:
                    response.raise_for_status()
                    raw = io.BytesIO()
                    for chunk in response.iter_content(65536):
                        raw.write(chunk)
                        if raw.tell() > 16_000_000:
                            raise ValueError("DefineEdge catalogue exceeds the configured size bound")
                with zipfile.ZipFile(raw) as archive:
                    for info in archive.infolist():
                        if not info.filename.lower().endswith((".csv", ".txt")) or info.file_size > 64_000_000:
                            continue
                        batch = []
                        with archive.open(info) as stream:
                            for values in csv.reader(io.TextIOWrapper(stream, encoding="utf-8-sig")):
                                row = dict(zip(fields, (v.strip() for v in values)))
                                try:
                                    ident = identity(row)
                                    if ident:
                                        batch.append((json.dumps(ident), row["SEGMENT"], row["TOKEN"]))
                                except (ValueError, KeyError, ZeroDivisionError):
                                    continue
                                if len(batch) >= 500:
                                    db.executemany("INSERT OR IGNORE INTO vendor VALUES (?,?,?)", batch)
                                    batch.clear()
                        db.executemany("INSERT OR IGNORE INTO vendor VALUES (?,?,?)", batch)
            db.execute("CREATE TABLE canonical(key TEXT PRIMARY KEY,signature TEXT)")
            batch = []
            for row in stored_master_rows():
                try:
                    ident = canonical_identity(row)
                    if ident:
                        batch.append((row["instrument_key"], json.dumps(ident)))
                except (KeyError, ValueError, TypeError, OverflowError):
                    continue
                if len(batch) >= 500:
                    db.executemany("INSERT OR REPLACE INTO canonical VALUES (?,?)", batch)
                    batch.clear()
            db.executemany("INSERT OR REPLACE INTO canonical VALUES (?,?)", batch)
            db.execute("CREATE TABLE mappings(key TEXT PRIMARY KEY,segment TEXT,token TEXT)")
            db.execute(
                "INSERT INTO mappings SELECT c.key,v.segment,v.token FROM canonical c JOIN vendor v ON c.signature=v.signature GROUP BY c.key HAVING COUNT(*)=1"
            )
            count = db.execute("SELECT COUNT(*) FROM mappings").fetchone()[0]
            if not count:
                raise ValueError("No exact mappings; prepare the saved instrument catalogue first")
            db.execute("DROP TABLE vendor")
            db.execute("DROP TABLE canonical")
            db.commit()
            db.execute("VACUUM")
        temp.chmod(0o600)
        temp.replace(MASTER)
        _resolve_version.cache_clear()
        return {"mapped": count, **master_status()}
    finally:
        temp.unlink(missing_ok=True)
        _REFRESH_LOCK.release()


@lru_cache(maxsize=2048)
def _resolve_version(version, key):
    with sqlite3.connect(f"file:{MASTER}?mode=ro", uri=True) as db:
        row = db.execute("SELECT segment,token FROM mappings WHERE key=?", (key,)).fetchone()
    if not row:
        raise ValueError("No unambiguous DefineEdge mapping for " + key)
    return tuple(row)


def resolve(key):
    try:
        version = MASTER.stat().st_mtime_ns
    except OSError:
        raise ValueError("DefineEdge catalogue is unavailable; refresh mappings in Admin") from None
    return _resolve_version(version, key)


def number(v):
    try:
        value = float(v)
        return value if math.isfinite(value) else None
    except (ValueError, TypeError):
        return None


def parse_candles(text, interval):
    raw = {}
    for values in csv.reader(io.StringIO(text)):
        if len(values) < 6:
            continue
        at = None
        for fmt in ("%d%m%Y%H%M", "%d%m%Y%H%M%S", "%d-%m-%Y %H:%M:%S", "%Y-%m-%d %H:%M:%S"):
            try:
                at = datetime.strptime(values[0].strip(), fmt).replace(tzinfo=IST)
                break
            except ValueError:
                pass
        nums = [number(v) for v in values[1:7]]
        if at is not None and len(nums) >= 5 and all(v is not None for v in nums[:5]):
            raw[at] = nums
    rows = {}
    for original, nums in sorted(raw.items()):
        at = original
        minutes = (
            int(interval[:-6])
            if interval.endswith("minute")
            else int(interval[:-4]) * 60
            if interval.endswith("hour")
            else 1
        )
        if interval in ("day", "week", "month"):
            at = at.replace(hour=0, minute=0, second=0)
            if interval == "week":
                at -= timedelta(days=at.weekday())
            if interval == "month":
                at = at.replace(day=1)
        elif minutes > 1:
            anchor = at.replace(hour=9, minute=15, second=0)
            delta = math.floor((at - anchor).total_seconds() / 60 / minutes) * minutes
            at = anchor + timedelta(minutes=delta)
        key = at.isoformat()
        if key not in rows:
            rows[key] = [key, *nums[:5], nums[5] if len(nums) > 5 else None]
        else:
            bar = rows[key]
            bar[2], bar[3], bar[4], bar[5] = max(bar[2], nums[1]), min(bar[3], nums[2]), nums[3], bar[5] + nums[4]
            bar[6] = nums[5] if len(nums) > 5 else None
    return [rows[k] for k in sorted(rows, reverse=True)]


def history(client, path):
    parts = path.strip("/").split("/")
    start = parts.index("historical-candle") + 1
    intraday = parts[start] == "intraday"
    if intraday:
        start += 1
    key = unquote(parts[start])
    rest = parts[start + 1 :]
    if rest[0] in ("days", "minutes", "hours", "weeks", "months"):
        interval = {"days": "day", "weeks": "week", "months": "month"}.get(rest[0]) or rest[1] + (
            "hour" if rest[0] == "hours" else "minute"
        )
        rest = rest[2:]
    else:
        interval, rest = rest[0], rest[1:]
    last = datetime.now(IST).date() if intraday else datetime.fromisoformat(rest[0]).date()
    first = last if intraday or len(rest) < 2 else datetime.fromisoformat(rest[1]).date()
    segment, token = resolve(key)
    url = "https://data.definedgesecurities.com/sds/history/{}/{}/{}/{}/{}".format(
        segment,
        token,
        "day" if interval in ("day", "week", "month") else "minute",
        first.strftime("%d%m%Y") + "0000",
        last.strftime("%d%m%Y") + "2359",
    )
    response = client._http_session().get(
        url, headers={"Authorization": client.access_token.removeprefix("DE:")}, timeout=30
    )
    response.raise_for_status()
    if response.text.lstrip().startswith(("{", "<")):
        raise ValueError("DefineEdge did not return candle CSV; check data access and session")
    payload = {"status": "success", "data": {"candles": parse_candles(response.text, interval)}}
    # The canonical ingestion path remains independent of raw packet archives.
    from .market_archive import capture_rest

    capture_rest(
        ("/v3" + path if any("/" + u + "/" in path for u in ("days", "minutes", "hours", "weeks", "months")) else path),
        payload,
        observed_at=time.time(),
        received_at=time.time(),
    )
    return payload


def quotes(client, keys):
    from .broker_request_control import CONTROL

    data = {}
    for key in dict.fromkeys(keys):
        segment, token = resolve(key)

        def fetch():
            response = client._http_session().get(
                BASE + "/quotes/" + segment + "/" + token,
                headers={"Authorization": client.access_token.removeprefix("DE:")},
                timeout=15,
            )
            response.raise_for_status()
            raw = response.json()
            if raw.get("status") != "SUCCESS":
                raise ValueError("DefineEdge quote unavailable")
            # REST has only a time-of-day last trade, no timestamped BBO.
            # Keep display prices, never invent fresh executable quote evidence.
            return {
                "instrument_token": key,
                "last_price": number(raw.get("ltp")),
                "volume": number(raw.get("volume")),
                "ohlc": {
                    "open": number(raw.get("day_open")),
                    "high": number(raw.get("day_high")),
                    "low": number(raw.get("day_low")),
                },
                "source": "definedge_rest",
                "last_trade_time": raw.get("last_trade_time"),
            }

        data[key] = CONTROL.get(
            client.access_token,
            "GET",
            "/market-quote/definedge/" + segment + "/" + token,
            {},
            fetch,
            budget=getattr(client, "budget_family", None),
        )
    return {"status": "success", "data": data}
