"""Admin-started stored-data research, separate from screen reads/live workers."""
import copy
import threading
import uuid
from dataclasses import asdict
from datetime import datetime,timedelta

from .engine import IST,stamp
from . import price_action_research as research

_LOCK=threading.Lock()
_ACTIVE=None
_PROGRESS={}


def status():
    with _LOCK:return copy.deepcopy(_PROGRESS)


def start(first,last,mode='underlying_proxy',profile='both'):
    global _ACTIVE,_PROGRESS
    a,b=stamp(first).date(),stamp(last).date()
    if a>=b or b>datetime.now(IST).date() or (b-a).days>3660:raise ValueError('Choose a past increasing period of at most ten years')
    if mode not in ('underlying_proxy','recorded_options') or profile not in ('both','intraday','positional'):raise ValueError('Unsupported research mode/profile')
    if profile!='positional' and mode=='underlying_proxy' and (b-a).days>366:raise ValueError('Use at most one year for intraday stored-candle research, or select Positional for the ten-year daily study')
    with _LOCK:
        if _ACTIVE:return copy.deepcopy(_PROGRESS)
        _ACTIVE=uuid.uuid4().hex;_PROGRESS={'job_id':_ACTIVE,'state':'running','phase':'loading stored data'};job=_ACTIVE
    def progress(value):
        with _LOCK:_PROGRESS.update(value)
    def run():
        global _ACTIVE
        try:
            from .service import settings
            c=settings('price_action');results=[];coverage=[]
            if mode=='recorded_options':
                from .price_action_replay import frames
                results=research.replay_options(frames(datetime.combine(a,datetime.min.time(),IST),datetime.combine(b+timedelta(days=1),datetime.min.time(),IST)),c)
                if profile!='both':results=[r for r in results if r['profile']==profile]
                coverage=['Selected-candidate/held observations only; not exhaustive historical universe coverage. Missing observations/depth cannot pass a liquidity gate.']
            else:
                from app.db import SessionLocal
                from app.services.candle_projection import read
                from app.services.daily_trend.data import catalogue
                from app.services.price_analysis import aggregate
                meta=dict(catalogue(str(datetime.now(IST).date())));meta['NIFTY']={'cash_key':'NSE_INDEX|Nifty 50'}
                daily={};intraday={};now=datetime.now(IST)
                before=datetime.combine(a-timedelta(days=180),datetime.min.time(),IST)
                until=min(now,datetime.combine(b+timedelta(days=1),datetime.min.time(),IST))
                for i,(symbol,m) in enumerate(sorted(meta.items())):
                    progress({'phase':'stored candles','done':i,'total':len(meta),'symbol':symbol})
                    d=read(m['cash_key'],['day'],before,until,factory=SessionLocal,limit=5000)
                    daily[symbol]=[{'time':stamp(r[0]).date().isoformat(),'open':r[1],'high':r[2],'low':r[3],'close':r[4],'volume':r[5] or 0}
                                   for _,r in d if stamp(r[0]).replace(hour=15,minute=30)<=now]
                    if profile!='positional':
                        # 5m-only: no stored 1-minute candles; 15m research bars use stored 15m/5m.
                        rows=read(m['cash_key'],['15minute','5minute','5minute_complete'],datetime.combine(a-timedelta(days=7),datetime.min.time(),IST),until,factory=SessionLocal,limit=160000)
                        intraday[symbol]=[{**x,'time':x['ts'].isoformat()} for x in aggregate(rows,15,until)]
                        for r in intraday[symbol]:r.pop('ts',None)
                for name,data in [('intraday',intraday),('positional',daily)]:
                    if profile not in ('both',name):continue
                    results+=research.compare_cash(data,c,profile=name,start=str(a),end=str(b),progress=progress,daily_context=daily if name=='intraday' else None)
                coverage=['Stored PostgreSQL candles only; no broker history request. Equal 1/5 funded share allocations with ₹5L/configured capital, not option lots.',
                          'Hypothetical bearish cash-price exposure; no option premium/theta/IV/expiry return is inferred.',
                          'Configured ₹500/lot-equivalent round-trip brokerage plus GST; assumed 0.1% turnover charges each side and 0.05% adverse slippage each side.',
                          'Candle approximation: next-candle trigger, gap/drift rejection and conservative stop-first collisions; no same-entry-bar target credit.']
            result={'run_id':job,'mode':mode,'period':{'start':str(a),'end':str(b)},'settings':asdict(c),
                    'results':results,'coverage':coverage,'limitations':research.BASE_LIMITATIONS,
                    'status':'evaluated' if any(r.get('metrics') for r in results) else 'unavailable'}
            for name in ('intraday','positional'):
                windows=[r.get('source_period') for r in results if r['profile']==name and r.get('source_period')]
                if windows:coverage.append(f"Actual {name} source coverage: {min(w['start'] for w in windows)} to {max(w['end'] for w in windows)}. Requested dates do not imply missing years were downloaded.")
            overview=research.save(result)
            from app.services.runtime_state import set_runtime_state
            set_runtime_state('price_action_research_run:'+job,result)
            set_runtime_state('price_action_research_latest',{'run_id':job})
            progress({'state':'complete','run_id':overview['run_id'],'phase':'complete','status':overview['status']})
        except Exception as exc:
            import logging
            logging.getLogger(__name__).exception('Price Action research failed')
            progress({'state':'failed','phase':'failed','error':type(exc).__name__+': stored research could not complete; check the shared Upstox connection in Admin'})
        finally:
            with _LOCK:_ACTIVE=None
    def isolated():
        from app.db import database_workload
        with database_workload('archive'):run()
    threading.Thread(target=isolated,name='price-action-research',daemon=True).start()
    return status()
