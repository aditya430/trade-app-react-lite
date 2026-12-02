"""Versioned shipped research attachments, separate from PostgreSQL paper trades."""
import json
from functools import lru_cache
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]/'data'/'weekly_momentum_12m'
FILES = {'cash_10y':'Weekly_Momentum_12M_10Y_Cash_Proxy_Ledger.zip',
         'futures_validation':'Weekly_Momentum_12M_Actual_Futures_Validation.zip'}


@lru_cache(maxsize=1)
def metadata():
    path=ROOT/'research.json'
    if not path.exists():return {'status':'unavailable','message':'Research attachment not installed; paper ledger remains separate.'}
    return json.loads(path.read_text())


def attachment(key):
    if key not in FILES:raise ValueError('Unknown research attachment')
    path=ROOT/FILES[key]
    if not path.is_file():raise FileNotFoundError('Research attachment not installed')
    return path
