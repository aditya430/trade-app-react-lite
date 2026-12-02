"""Independent, incremental market reference; never backfill inside a page request."""
import csv
import fcntl
import gzip
import json
import logging
import threading
import time
from pathlib import Path
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[3]/'data'/'weekly_momentum'
DATA = Path(__file__).resolve().parents[2]/'data'
_LOCK = threading.Lock()
_STATUS = {}
LOG = logging.getLogger(__name__)


def reference(nifty500):
    filename = 'nifty500_constituents.csv' if nifty500 else 'cash_v2_total_market_sectors.csv'
    with (DATA/filename).open(encoding='utf-8-sig') as stream:
        symbols = sorted({r['Symbol'].strip().upper() for r in csv.DictReader(stream) if r.get('Symbol')})
    return dict(symbols=symbols, name='Nifty 500' if nifty500 else 'Nifty 750',
                instrument_key='NSE_INDEX|Nifty 500' if nifty500 else 'NSE_INDEX|NIFTY TOTAL MKT',
                source=filename)


def load(nifty500, root=None):
    try:
        with ((root or ROOT)/f"reference-{'500' if nifty500 else '750'}.json.gz").open('rb') as file:
            with gzip.open(file, 'rt') as stream: return json.load(stream)
    except (OSError, ValueError): return {}


def fresh(rows, previous, minimum=1):
    return len(rows or []) >= minimum and str(rows[-1][0])[:10] == previous.isoformat()


def refresh(now, previous, nifty500, universe, *, shared=None, root=None, fetcher=None):
    root=root or ROOT;root.mkdir(parents=True,exist_ok=True)
    with (root/f'reference-{500 if nifty500 else 750}.lock').open('a') as lock:
        try:fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        except BlockingIOError:return load(nifty500,root)
        return _refresh(now,previous,nifty500,universe,shared=shared,root=root,fetcher=fetcher)


def _refresh(now, previous, nifty500, universe, *, shared=None, root=None, fetcher=None):
    from app.services.pnf_cash_breadth import fetch_breadth
    from app.services.broker_request_control import DAILY_CLOSE
    ref=reference(nifty500); root=root or ROOT; saved=load(nifty500,root)
    histories=dict(saved.get('histories') or {})
    for symbol,rows in (shared or {}).get('histories',{}).items():
        if fresh(rows,previous,253): histories[symbol]=rows
    wanted=set(ref['symbols'])|set(universe)
    missing=sorted(s for s in wanted if not fresh(histories.get(s),previous))
    # Fresh constituent data is reused. Only missing/stale stocks are requested.
    if missing or not fresh(saved.get('index_history'),previous,253):
        report={'date':previous.isoformat(),'stocks':[{'symbol':s} for s in missing]}
        market=(fetcher or fetch_breadth)(report,include_history=True,budget=DAILY_CLOSE,index_key=ref['instrument_key'])
        if market.get('session_date') != previous.isoformat(): raise ValueError('Latest completed reference session unavailable')
        for symbol,row in market.get('rows',{}).items():
            rows=row.get('daily_closes') or []
            if fresh(rows,previous): histories[symbol]=rows
        index=(market.get('index') or {}).get('daily_closes') or []
    else: index=saved.get('index_history',[])
    payload=dict(histories={s:histories.get(s,[]) for s in sorted(wanted)},index_history=index,
                 through=previous.isoformat(),updated_at=now.isoformat(),reference=ref)
    # Partial coverage is saved for incremental retries, and still blocks the gate.
    root.mkdir(parents=True,exist_ok=True);path=root/f"reference-{'500' if nifty500 else '750'}.json.gz"
    temporary=path.with_name(path.name+'.'+uuid4().hex+'.tmp')
    try:
        with gzip.open(temporary,'wt') as stream:json.dump(payload,stream,allow_nan=False)
        temporary.replace(path)
    finally:temporary.unlink(missing_ok=True)
    return payload


def request_refresh(now,previous,nifty500,universe,shared):
    key=bool(nifty500)
    saved=load(nifty500);wanted=set(reference(nifty500)['symbols'])|set(universe)
    if fresh(saved.get('index_history'),previous,253) and all(fresh(saved.get('histories',{}).get(s),previous) for s in wanted):
        return dict(status='complete',session=previous.isoformat(),message=f'Reference and F&O completed closes are current through {previous}')
    with _LOCK:
        status=_STATUS.get(key,{})
        if status.get('status')=='refreshing' or (status.get('session')==previous.isoformat() and time.monotonic()-status.get('attempt',0)<60):
            return {k:v for k,v in status.items() if k!='attempt'}
        _STATUS[key]=dict(status='refreshing',session=previous.isoformat(),attempt=time.monotonic(),
                          message=f"Updating {'Nifty 500' if nifty500 else 'Nifty 750'} reference and F&O daily history")
    def work():
        try:
            payload=refresh(now,previous,nifty500,universe,shared=shared)
            count=sum(fresh(rows,previous) for rows in payload['histories'].values())
            total=len(payload['histories'])
            result=dict(status='complete' if count==total and fresh(payload['index_history'],previous,253) else 'waiting',
                        message=f'{count}/{total} stocks have completed closes through {previous}; missing history will retry')
        except Exception as exc:
            from app.services.daily_trend.data import input_error
            LOG.exception('Weekly Momentum reference history refresh failed')
            result=dict(status='retrying',message='Reference history: '+input_error(exc))
        with _LOCK:_STATUS[key].update(result)
    threading.Thread(target=work,daemon=True,name=f'weekly-reference-{500 if nifty500 else 750}').start()
    return dict(status='refreshing',session=previous.isoformat(),message=_STATUS[key]['message'])
