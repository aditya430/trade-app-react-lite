"""Shared Upstox complete instrument master loader with in-memory caching."""
from __future__ import annotations

import gzip
import hashlib
import io
import json
import csv
import os
import threading
import time
from contextvars import ContextVar
from functools import wraps
from pathlib import Path
from datetime import date
from functools import lru_cache
from typing import Any

import requests

UPSTOX_COMPLETE_MASTER_URL = "https://assets.upstox.com/market-quote/instruments/exchange/complete.json.gz"
_DISPLAY = ContextVar('display_instruments',default=False)
from app.lite_paths import STATE
_DISK = STATE / 'instrument-master.json.gz'
_SAVED = None
_REFRESH_LOCK = threading.Lock()
_NEXT_REFRESH = 0.0
_STRICT_LOCK = threading.Lock()
_STRICT_RETRY = 0.0
_SAVED_LOCK = threading.RLock()
_REFERENCE_LOCK = threading.Lock()
_REFERENCE_SOURCE = None
_REFERENCE_INDEX = None


def _decode_catalogue(raw):
    # These low-cardinality strings repeat across hundreds of thousands of
    # contracts. Share their immutable values without dropping any contracts.
    shared = {}
    fields = ('segment','exchange','instrument_type','underlying_symbol','underlying_key',
              'underlying_type','asset_symbol','asset_key','asset_type','option_type')
    def compact(row):
        for key in fields:
            value = row.get(key)
            if isinstance(value, str) and len(shared) < 20000:
                row[key] = shared.setdefault(value, value)
        return row
    return json.loads(raw, object_hook=compact)


def _stored_snapshot(*, warm=True):
    global _SAVED
    with _SAVED_LOCK:
        if _SAVED is None:
            try:_SAVED=_decode_catalogue(gzip.decompress(_DISK.read_bytes()))
            except (OSError,ValueError,TypeError):_SAVED={}
        saved=_SAVED
    if warm and saved.get('day')!=str(date.today()):warm_master()
    return saved


def _reference_index():
    global _REFERENCE_SOURCE,_REFERENCE_INDEX
    rows=_stored_snapshot().get('rows') or ()
    with _REFERENCE_LOCK:
        if _REFERENCE_INDEX is not None and _REFERENCE_SOURCE is rows:return _REFERENCE_INDEX
        cash=[];symbols=set()
        for row in rows:
            if row.get('segment')=='NSE_EQ':cash.append(row)
            if row.get('segment')!='NSE_FO':continue
            kind=str(row.get('underlying_type') or '').upper();key=str(row.get('underlying_key') or row.get('asset_key') or '')
            if kind and kind not in ('EQUITY','EQ') or key and not key.startswith('NSE_EQ|'):continue
            symbol=str(row.get('underlying_symbol') or row.get('asset_symbol') or row.get('name') or '').upper()
            if symbol and symbol not in FO_NON_EQUITY_UNDERLYINGS:symbols.add(symbol)
        _REFERENCE_SOURCE=rows
        _REFERENCE_INDEX=(tuple(cash),tuple(sorted(symbols)))
        return _REFERENCE_INDEX


def display_read(fn):
    """Display requests never download the catalogue. Execution stays strict."""
    @wraps(fn)
    def wrapped(*args,**kwargs):
        token=_DISPLAY.set(True)
        try:return fn(*args,**kwargs)
        finally:_DISPLAY.reset(token)
    return wrapped


def display_mode():return _DISPLAY.get()


def warm_master():
    global _NEXT_REFRESH
    if time.monotonic()<_NEXT_REFRESH or not _REFRESH_LOCK.acquire(blocking=False):return
    _NEXT_REFRESH=time.monotonic()+60
    def work():
        try:get_master_rows_strict()
        except Exception:pass
        finally:_REFRESH_LOCK.release()
    threading.Thread(target=work,name='instrument-catalogue',daemon=True).start()


def stored_master_rows():
    return list(_stored_snapshot().get('rows') or [])


def display_cash_rows():
    rows=_reference_index()[0]
    if rows:return list(rows)
    # Published ISIN mappings are reference data, not fabricated market prices.
    out={}
    for name in ('cash_v2_total_market_sectors.csv','nifty500_constituents.csv'):
        with (Path(__file__).resolve().parents[1]/'data'/name).open(encoding='utf-8-sig') as file:
            for row in csv.DictReader(file):
                isin=row.get('ISIN Code');symbol=row.get('Symbol')
                if isin and symbol:out[symbol]={'segment':'NSE_EQ','instrument_type':'EQ','trading_symbol':symbol,'instrument_key':'NSE_EQ|'+isin}
    return list(out.values())


def display_fno_symbols():
    symbols=_reference_index()[1]
    if symbols:return list(symbols)
    return sorted(json.loads((Path(__file__).resolve().parents[1]/'data'/'fo_symbol_sectors.json').read_text()))


def display_catalogue_status():
    saved=_SAVED or {}
    return {'as_of':saved.get('day'),'current':saved.get('day')==str(date.today()) and bool(saved.get('rows')),
            'note':'Saved/reference instrument mappings are used for display while the current catalogue warms. Execution still requires current contract metadata.'}

STOCK_SYMBOL_ALIASES = {
    "KOTAK": "KOTAKBANK",
    "INDUSIND": "INDUSINDBK",
    "MAHINDRA": "M&M",
    "BAJAJFL": "BAJFINANCE",
    "MSIL": "MARUTI",
}

# Index and commodity underlyings present in F&O master but not individual equities.
FO_NON_EQUITY_UNDERLYINGS = frozenset(
    {
        "NIFTY",
        "BANKNIFTY",
        "FINNIFTY",
        "MIDCPNIFTY",
        "NIFTY MID SELECT",
        "SENSEX",
        "BANKEX",
        "CRUDEOIL",
        "CRUDE",
        "NATURALGAS",
        "COPPER",
    }
)


@lru_cache(maxsize=1)
def _load_master_rows(day_ordinal: int) -> tuple[dict[str, Any], ...]:
    """Download and cache the complete Upstox instrument master for one calendar day."""
    del day_ordinal
    response = requests.get(UPSTOX_COMPLETE_MASTER_URL, timeout=30)
    response.raise_for_status()
    payload = gzip.GzipFile(fileobj=io.BytesIO(response.content)).read().decode("utf-8")
    rows = _decode_catalogue(payload)
    global _SAVED
    with _SAVED_LOCK:
        _SAVED={'day':str(date.today()),'rows':rows if isinstance(rows,list) else []}
    try:
        tmp=_DISK.with_name(_DISK.name+'.'+str(os.getpid())+'.tmp')
        tmp.write_bytes(gzip.compress(json.dumps(_SAVED,separators=(',',':')).encode()))
        tmp.replace(_DISK)
    except OSError:pass  # The permanent archive still retains the original.
    from app.services.market_archive import capture
    capture('instrument_master',response.content,source='upstox_master',dataset=date.today().isoformat(),media='application/gzip',event_id='master:'+date.today().isoformat()+':'+hashlib.sha256(response.content).hexdigest())
    return tuple(rows if isinstance(rows, list) else [])


def get_master_rows() -> list[dict[str, Any]]:
    if _DISPLAY.get():return stored_master_rows() or display_cash_rows()
    return get_master_rows_strict()


def get_master_rows_strict() -> list[dict[str, Any]]:
    global _SAVED,_STRICT_RETRY
    with _STRICT_LOCK:
        with _SAVED_LOCK:
            if _SAVED is None:
                try:_SAVED=_decode_catalogue(gzip.decompress(_DISK.read_bytes()))
                except (OSError,ValueError,TypeError):_SAVED={}
            if _SAVED.get('day')==str(date.today()) and _SAVED.get('rows'):return list(_SAVED['rows'])
        if time.monotonic()<_STRICT_RETRY:raise ValueError('Instrument catalogue refresh is cooling down; current contracts are unavailable')
        try:return list(_load_master_rows(date.today().toordinal()))
        except Exception:
            _STRICT_RETRY=time.monotonic()+60
            raise


def get_fo_underlyings() -> list[str]:
    underlyings: set[str] = set()
    for row in get_master_rows():
        segment = str(row.get("segment") or "").upper()
        if segment not in {"NSE_FO", "BSE_FO"}:
            continue
        underlying = row.get("underlying_symbol") or row.get("asset_symbol") or row.get("name") or ""
        underlying_str = str(underlying).strip().upper()
        if underlying_str:
            underlyings.add(underlying_str)
    return sorted(underlyings)


def get_equity_fo_underlyings() -> list[str]:
    """Return F&O underlyings excluding indices and commodities."""
    symbols = set()
    for row in get_master_rows():
        if str(row.get('segment') or '').upper() not in {'NSE_FO', 'BSE_FO'}: continue
        kind = str(row.get('underlying_type') or '').upper()
        key = str(row.get('underlying_key') or row.get('asset_key') or '').upper()
        # New index contracts (e.g. NIFTYFPI) must not require a hardcoded-name update.
        if kind and kind not in {'EQUITY', 'EQ'}: continue
        if key and not key.startswith(('NSE_EQ|', 'BSE_EQ|')): continue
        symbol = str(row.get('underlying_symbol') or row.get('asset_symbol') or row.get('name') or '').strip().upper()
        if symbol and symbol not in FO_NON_EQUITY_UNDERLYINGS: symbols.add(symbol)
    return sorted(symbols)
