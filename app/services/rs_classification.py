"""Versioned stock classifications for Relative Strength, independent of trade gates.

The constituent CSV's historical `Industry` heading actually contains NSE sectors.
Never reuse that field as an industry, or infer an industry from a company name.
"""
import csv
from functools import lru_cache
import hashlib
import json
from pathlib import Path

DATA = Path(__file__).resolve().parents[1] / 'data'
INDUSTRIES = DATA / 'rs_industry_classifications.json'
THEMES = DATA / 'rs_themes.json'
SECTOR_FILES = (DATA / 'cash_v2_total_market_sectors.csv', DATA / 'nifty500_constituents.csv')
UNKNOWN = 'Unclassified'


def _signature():
    return tuple((str(p), p.stat().st_mtime_ns, p.stat().st_size) for p in (*SECTOR_FILES, INDUSTRIES, THEMES))


@lru_cache(maxsize=2)
def _load(signature):
    sectors, isins = {}, {}
    for file in SECTOR_FILES:
        with file.open(encoding='utf-8-sig', newline='') as handle:
            for row in csv.DictReader(handle):
                symbol = row['Symbol'].strip().upper()
                sectors.setdefault(symbol, row['Industry'].strip())
                if row.get('ISIN Code'):
                    isins.setdefault(symbol, row['ISIN Code'].strip())
    payload = json.loads(INDUSTRIES.read_text(encoding='utf-8'))
    records = payload['records']
    by_isin = {r['isin']: r for r in records.values() if r.get('isin')}
    theme_payload = json.loads(THEMES.read_text(encoding='utf-8'))
    theme_map = {}
    for theme in theme_payload['themes']:
        for symbol in theme['symbols']:
            theme_map.setdefault(symbol, []).append(theme['name'])
    version = hashlib.sha256(INDUSTRIES.read_bytes() + THEMES.read_bytes() + b''.join(p.read_bytes() for p in SECTOR_FILES)).hexdigest()[:16]
    # Keep immutable metadata and mappings in the same cache generation.
    for symbol, names in theme_map.items():
        theme_map[symbol] = sorted(set(names))
    return sectors, isins, records, by_isin, {
        'version': version, 'as_of': payload['as_of'], 'sources': payload['sources'],
        'sector_source': 'Installed NSE constituent lists (their Industry column contains the sector)',
        'note': 'Current classification snapshot, also used for historical date ranges. Industry mappings are provider reference data unless an exchange source is identified.',
        'themes': {k: v for k, v in theme_payload.items() if k != 'themes'},
        'theme_definitions': [{k: v for k, v in t.items() if k != 'symbols'} for t in theme_payload['themes']],
        '_theme_map': theme_map,
    }


def classification_metadata():
    return {k: v for k, v in _load(_signature())[-1].items() if not k.startswith('_')}


def classify_stock(symbol):
    sectors, isins, records, by_isin, metadata = _load(_signature())
    symbol = str(symbol).strip().upper()
    record = records.get(symbol) or by_isin.get(isins.get(symbol)) or {}
    sector = sectors.get(symbol) or record.get('sector') or UNKNOWN
    industry = record.get('industry') or UNKNOWN
    source = metadata['sources'].get(record.get('source'), {})
    return {
        'sector': sector, 'industry': industry, 'basic_industry': record.get('basic_industry'),
        'themes': list(metadata['_theme_map'].get(symbol, [])),
        'classification_status': 'Mapped' if industry != UNKNOWN else 'Industry mapping unavailable',
        'classification_source': source.get('name') or (metadata['sector_source'] if sector != UNKNOWN else None),
        'classification_as_of': source.get('as_of') if industry != UNKNOWN else None,
    }
