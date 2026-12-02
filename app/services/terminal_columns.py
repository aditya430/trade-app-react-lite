"""Terminal display columns and scalar projection fields, shared with the UI."""
import hashlib
import json
from pathlib import Path

_CONTENT=(Path(__file__).resolve().parents[1]/'data'/'terminal_columns.json').read_bytes()
CATALOG=json.loads(_CONTENT)
SCHEMA_VERSION=hashlib.sha256(_CONTENT).hexdigest()[:16]
NATIVE_FIELDS={identity:tuple(column['key'].removeprefix('watchlist:')
    for column in schema['columns']+schema.get('details',[]) if isinstance(column,dict) and column['key'].startswith('watchlist:'))
    for identity,schema in CATALOG['scanners'].items()}
ALL_NATIVE_FIELDS=frozenset(field for fields in NATIVE_FIELDS.values() for field in fields)


def pnf_display_fields(row):
    """Label recorded scalar evidence; never compute indicators or trading rules."""
    def pair(first, second, positive, negative, neither='Neither flagged'):
        a,b=row.get(first),row.get(second)
        if a is True and b is True:return 'Mixed'
        if a is True:return positive
        if b is True:return negative
        return neither if a is False and b is False else None

    breakout=None
    if row.get('ttb_breakout') is True:breakout='Triple-top buy'
    elif row.get('above_dtb') is True:breakout='Double-top buy'
    elif row.get('breakout_below_dbs') is True:breakout='Double-bottom sell'
    else:
        side=str(row.get('side') or '').upper()
        level=row.get('dtb_level' if side=='LONG' else 'dbs_level' if side=='SHORT' else '')
        if type(level) in (int,float) and level>0:
            breakout='Double-top buy · watching' if side=='LONG' else 'Double-bottom sell · watching'
    return {
        'pnf_breakout_type':breakout,
        'momentum_trend':pair('momentum_ok','momentum_bear','Bullish','Bearish'),
        'rsi_trend':pair('rsi_rising','rsi_falling','Rising','Falling'),
        'rsi_zone':pair('rsi_overbought','rsi_oversold','Overbought','Oversold'),
        'rsi_crossover':pair('rsi_positive_crossover','rsi_negative_crossover','Positive','Negative'),
    }
