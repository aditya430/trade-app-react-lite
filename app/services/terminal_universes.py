"""Small, versioned display universes. No runtime network or strategy changes."""
from functools import lru_cache
from pathlib import Path
import hashlib
import json

ROOT=Path(__file__).resolve().parents[1]/'data'/'terminal_universes'
LABELS={'nifty500':'Nifty 500','nifty100':'Nifty 100','nifty50':'Nifty 50'}
MARKET_LABELS={'all':'All stocks','cash':'Cash only (non-F&O)','fno':'F&O only'}


@lru_cache(maxsize=3)
def _read(path,stamp):
    values=json.loads(path.read_text())
    if not isinstance(values,list) or not values or any(not isinstance(s,str) or not s.strip() for s in values):
        raise ValueError('Invalid saved Terminal constituent list')
    symbols=tuple(sorted({s.strip().upper() for s in values}))
    return symbols,hashlib.sha256(json.dumps(symbols).encode()).hexdigest()[:20]


def constituents(universe):
    if universe not in LABELS:raise ValueError('Choose Nifty 500, Nifty 100 or Nifty 50')
    path=ROOT/f'{universe}.json'
    try:return _read(path,path.stat().st_mtime_ns)
    except (OSError,ValueError) as exc:
        raise RuntimeError(f'{LABELS[universe]} saved constituent list is unavailable. Ask Admin to restore it.') from exc


@lru_cache(maxsize=1)
def _reference_fno(path,stamp):
    values=json.loads(path.read_text())
    if not isinstance(values,dict) or not values:raise ValueError('Saved F&O membership is unavailable')
    return frozenset(values)


def market_members(symbols,market):
    """Optional membership filter from saved reference data only; never fetch."""
    if market not in MARKET_LABELS:raise ValueError('Choose All stocks, Cash only or F&O only')
    if market=='all':return symbols,'all'
    from .screener_terminal import passive_instruments
    _,futures,_=passive_instruments()
    members=frozenset(futures)
    if not members:
        path=ROOT.parent/'fo_symbol_sectors.json'
        try:members=_reference_fno(path,path.stat().st_mtime_ns)
        except (OSError,ValueError) as exc:raise RuntimeError('Saved F&O membership is unavailable. Ask Admin to restore it.') from exc
    version=hashlib.sha256(json.dumps(sorted(members)).encode()).hexdigest()[:20]
    return tuple(symbol for symbol in symbols if (symbol in members)==(market=='fno')),version
