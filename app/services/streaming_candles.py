"""Compatibility entry points for the persistent shared market-data runtime."""
from datetime import datetime,timezone
from .market_data_store import STORE,IST

STREAM_STATUS_KEY='upstox_stream_status_comp_v1'
STREAM_FRESH_SECONDS=90


def get_stream_candle_snapshot(instrument_key):
    now=STORE.clock();day=datetime.fromtimestamp(now,IST).date()
    with STORE.connect() as db:
        row=db.execute('SELECT MAX(observed) FROM candles WHERE instrument=? AND source="stream"',(instrument_key,)).fetchone()
    observed=row[0] if row else None
    return {'payload':{'data':{'candles':STORE.candles(instrument_key,day,complete=True)}},
        'received_at':datetime.fromtimestamp(observed,timezone.utc).isoformat() if observed else None,
        'verified_shared':True,'fresh':bool(observed and 0<=now-observed<=STREAM_FRESH_SECONDS)}


def start_streaming_candle_worker():
    from .market_data_runtime import start_market_data_worker
    return start_market_data_worker()
