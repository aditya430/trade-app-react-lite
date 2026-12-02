"""Transparent monthly 15-stock momentum portfolio for Nifty Total Market."""
from __future__ import annotations
import gzip, json
from pathlib import Path

ROOT=Path(__file__).resolve().parents[2]
HISTORY=ROOT/'.pnf_cash/cash-optimization-history-through-2026.json.gz'
# Refreshed after every session by cash_daily_history; same {'histories': {sym: [[date, close], ...]}} shape.
LIVE_HISTORY=ROOT/'.pnf_cash/live-daily-history.json.gz'

def _load(path):
    with gzip.open(path,'rt',encoding='utf-8') as f: return json.load(f)

def _latest_histories():
    # The research file stops at its build date; prefer the live daily closes when newer.
    best=None
    for path in (LIVE_HISTORY,HISTORY):
        if not path.exists(): continue
        try: data=_load(path)
        except (OSError,ValueError): continue
        bars=next(iter((data.get('histories') or {}).values()),[])
        last=str(bars[-1][0]) if bars else ''
        if best is None or last>best[0]: best=(last,data)
    return best[1] if best else None

def _ema(values, period):
    a=2/(period+1); value=values[0]
    for item in values[1:]: value=a*item+(1-a)*value
    return value

def scan_growth_momentum_15(path=None, *, limit: int | None = 15, symbols: set[str] | None = None):
    if path is not None:
        if not path.exists(): return {'status':'History unavailable','rows':[]}
        histories=_load(path)
    else:
        histories=_latest_histories()
        if histories is None: return {'status':'History unavailable','rows':[]}
    ranked=[]
    for symbol,bars in (histories.get('histories') or {}).items():
        if symbols is not None and symbol.upper() not in symbols: continue
        if len(bars)<260: continue
        closes=[float(x[1]) for x in bars]; close=closes[-1]
        if close<20: continue
        r6=close/closes[-126]-1; r12=close/closes[-252]-1
        ema50=_ema(closes[-100:],50); ema200=_ema(closes[-260:],200)
        high=max(closes[-252:]); drawdown=close/high-1
        if close<=ema50 or ema50<=ema200 or drawdown<-0.20: continue
        score=0.55*r6+0.45*r12+0.10*(close/ema50-1)-0.15*abs(drawdown)
        ranked.append({'Symbol':symbol,'Price':round(close,2),'6M return %':round(r6*100,2),'12M return %':round(r12*100,2),'Drawdown from 52W high %':round(drawdown*100,2),'Momentum score':round(score*100,2),'Entry':'Monthly rebalance close','Exit':'Falls from top 15 at month-end rebalance','Data through':str(bars[-1][0])})
    ranked.sort(key=lambda x:(-x['Momentum score'],x['Symbol']))
    shown = ranked if limit is None else ranked[:max(0, limit)]
    for i,row in enumerate(shown,1): row['Rank']=i
    return {'status':'ok','rows':shown,'universe':len(histories.get('histories') or {}),'through':ranked[0]['Data through'] if ranked else None,'rules':'6M/12M momentum, close > EMA50 > EMA200, within 20% of 52-week high; monthly review.'}
