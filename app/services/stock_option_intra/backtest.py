"""Isolated minute replay. Never calls the live ledger or emits trade alerts."""
from __future__ import annotations
from bisect import bisect_left,bisect_right
from datetime import date,datetime,time,timedelta
from dataclasses import asdict
from collections import Counter
from hashlib import sha256
from pathlib import Path
import calendar,csv,gzip,json,uuid
from .engine import Settings,advance,evaluate,choose_contract,_stamp,IST,VERSION
from .data import contract_rows,five_minutes,sector_contexts
from .research_data import DATA_VERSION,ResearchDataError,history,request,provider_error

ROOT=Path(__file__).resolve().parents[3]/'data'/'stock_option_intra_research'
REPLAY_VERSION='opening-oi-session-v3'


def regular_day(day):
    from app.services.market_hours import is_trading_day
    return is_trading_day(date.fromisoformat(day) if isinstance(day,str) else day)


def json_write(path,value):
    path.parent.mkdir(parents=True,exist_ok=True)
    temporary=path.with_suffix('.tmp')
    with gzip.open(temporary,'wt',encoding='utf-8') as f:json.dump(value,f,allow_nan=False)
    temporary.replace(path)


def load_json(path):
    with gzip.open(path,'rt',encoding='utf-8') as f:return json.load(f)


def expired_catalog(client,key,month,*,symbol=None):
    response=request(client,'/expired-instruments/expiries',stage='expired expiries',symbol=symbol,params={'instrument_key':key})
    dates=[str(d) for d in response.get('data',[]) if str(d).startswith(month)]
    if not dates:return []
    expiry=max(dates);out=[]
    for typ,path in [('FUT','future'),(None,'option')]:
        response=request(client,f'/expired-instruments/{path}/contract',stage=f'expired {path} catalog',symbol=symbol,params={'instrument_key':key,'expiry_date':expiry})
        for row in response.get('data',[]):
            kind=str(row.get('instrument_type') or row.get('option_type') or '').upper()
            side=typ or ('CE' if 'CE' in kind else 'PE' if 'PE' in kind else None)
            # Upstox returns the expiry-qualified key under instrument_key.
            token=row.get('expired_instrument_key') or row.get('instrument_key')
            if side and token:
                out.append({'instrument_key':token,'option_type':side,'expiry':expiry,'strike':float(row.get('strike_price') or 0),
                            'lot_size':row.get('lot_size'),'contract':row.get('trading_symbol'),'expired':True})
    return out


class DownloadBundle:
    def __init__(self,month,*,symbols=None,root=ROOT,progress=lambda value:None):
        from app.services.upstox_client import UpstoxClient
        from app.services.instrument_master import get_equity_fo_underlyings
        from app.services.fetcher import get_instrument_key
        self.client=UpstoxClient()
        if not self.client.is_authenticated():raise ValueError('Connect Upstox on the data machine before running this replay')
        first=datetime.strptime(month,'%Y-%m').date().replace(day=1);now=datetime.now(IST)
        if first>now.date():raise ValueError('Future months cannot be replayed')
        from app.services.cash_daily_history import completed_exchange_session
        from app.services.market_hours import is_market_hours
        through=now.date() if is_market_hours(now) else completed_exchange_session(now)
        self.start=first;self.end=min(through,date(first.year,first.month,calendar.monthrange(first.year,first.month)[1]))
        self.cutoff=now if self.end==now.date() else datetime.combine(self.end,time(15,30),IST)
        self.root=Path(root)/month;self.progress=progress;self.errors=[];self.sources={};self.symbols={};self.master={}
        all_symbols=sorted(set(get_equity_fo_underlyings()))
        if not all_symbols:raise ValueError('F&O instrument universe unavailable. Refresh the instrument master before running research.')
        requested=sorted(set(symbols or all_symbols))
        if any(s not in all_symbols for s in requested):raise ValueError('Symbols must belong to the current F&O universe')
        # The broad cohort is needed for sector context even for a single-stock study.
        self.cohort=all_symbols;self.requested=requested
        self.index=self.fetch('NSE_INDEX|Nifty 50','5minute',first-timedelta(days=45),self.end,stage='Nifty session history')
        if not any(first.isoformat()<=r['time'][:10]<=self.end.isoformat() for r in self.index):
            raise ResearchDataError('No Nifty minute candles returned for the selected month. No replay can be evaluated.',stage='Nifty session history')
        session_days=sorted(d for d in {r['time'][:10] for r in self.index} if regular_day(d))
        # Test selected contracts first: a shared permission/authentication error
        # must stop promptly rather than repeat for the entire F&O universe.
        ordered=requested+[s for s in self.cohort if s not in requested]
        for i,symbol in enumerate(ordered):
            progress({'phase':'cash history','done':i,'total':len(self.cohort),'symbol':symbol})
            stage='underlying instrument'
            try:
                key=get_instrument_key(symbol)
                contracts=[];future=None
                if symbol in requested:
                    stage='contract catalog'
                    contracts=contract_rows(symbol,first)
                    # Today's master cannot supply expired keys/lot sizes for
                    # older months. Never reuse a recycled current instrument key.
                    if month<now.strftime('%Y-%m') or (contracts and max(c['expiry'] for c in contracts)<now.date().isoformat()):
                        contracts=expired_catalog(self.client,key,month,symbol=symbol)
                    futures=sorted([c for c in contracts if c['option_type']=='FUT'],key=lambda c:c['expiry'])
                    future=futures[0] if futures else None
                    if not future:raise ResearchDataError('Current-month futures contract unavailable. Refresh the instrument master, or check expired-contract access for a past month.',stage=stage,symbol=symbol)
                    if not any(c['option_type'] in ('CE','PE') and c.get('lot_size') for c in contracts):
                        raise ResearchDataError('No option contracts with historical lot sizes available for this month.',stage=stage,symbol=symbol)
                stage='cash minute history'
                minutes=self.fetch(key,'5minute',first-timedelta(days=45 if symbol in requested else 7),self.end,stage=stage,symbol=symbol)
                if not any(first.isoformat()<=r['time'][:10]<=self.end.isoformat() for r in minutes):
                    raise ResearchDataError('No cash minute candles returned for the selected month.',stage=stage,symbol=symbol)
                self.symbols[symbol]={'minutes':minutes,'bars':five_minutes([r for r in minutes if r['time'][:10] in session_days],session_days,native=True),'key':key}
                # Published daily bars preserve the preceding actual session's
                # H/L/close even after a shortened / Muhurat session. They are
                # never used for today's signal or 09:20 OI.
                stage='previous daily cash history'
                self.symbols[symbol]['daily']=self.fetch(key,'day',first-timedelta(days=10),self.end,stage=stage,symbol=symbol)
                if symbol in requested:
                    stage='futures OI history'
                    fut=self.fetch(future['instrument_key'],'5minute',first-timedelta(days=10),min(self.end,date.fromisoformat(future['expiry'])),expired=future.get('expired',False),stage=stage,symbol=symbol)
                    self.symbols[symbol].update(contracts=[c for c in contracts if c['option_type'] in ('CE','PE')],future=fut,oi_contract=future['instrument_key'] if future else None)
                    stage='previous daily futures OI'
                    self.symbols[symbol]['future_daily']=self.fetch(future['instrument_key'],'day',first-timedelta(days=10),min(self.end,date.fromisoformat(future['expiry'])),expired=future.get('expired',False),stage=stage,symbol=symbol)
                    if not any(r.get('oi') and r['oi']>0 for r in fut):
                        raise ResearchDataError('Futures history returned no positive OI. Exact 09:20 and previous-close OI are required; no fills will be fabricated.',stage=stage,symbol=symbol)
            except ResearchDataError as exc:
                self.errors.append(exc.detail)
                if exc.fatal:raise
            except Exception as exc:
                # Never persist the exception string: URLs may carry credentials.
                self.errors.append(provider_error(exc,stage=stage,symbol=symbol).detail)
        progress({'phase':'replay','done':0,'total':len(requested)})
    def fetch(self,key,interval,start,end,expired=False,*,stage='minute history',symbol=None):
        signature=sha256(f'{DATA_VERSION}|{key}|{interval}|{start}|{end}|{expired}'.encode()).hexdigest()
        path=self.root/'market'/f'{signature}.json.gz'
        # Today's forming data must be refreshed, not locked into an old file.
        use_cache=path.exists() and end<datetime.now(IST).date()
        if use_cache:rows=load_json(path)
        else:
            rows=history(self.client,key,interval,start,end,expired=expired,stage=stage,symbol=symbol)
            if rows:json_write(path,rows)
        self.sources[signature]=sha256(json.dumps(rows,sort_keys=True).encode()).hexdigest()
        return rows
    def option(self,contract,day):
        return self.fetch(contract['instrument_key'],'5minute',day,day,expired=contract.get('expired',False),stage='option execution history',symbol=contract.get('contract') or contract['instrument_key'])


class Series:
    def __init__(self,rows):
        self.rows=sorted(rows,key=lambda r:r['time']);self.stamps=[_stamp(r['time']) for r in self.rows];self.by_time={r['time']:r for r in self.rows}
    def before(self,now,minutes=5):
        return self.rows[:bisect_right(self.stamps,now-timedelta(minutes=minutes))]
    def window(self,start,now,minutes=5):
        return self.rows[bisect_left(self.stamps,start):bisect_right(self.stamps,now-timedelta(minutes=minutes))]
    def last(self,now,minutes=5):
        i=bisect_right(self.stamps,now-timedelta(minutes=minutes))-1
        return self.rows[i] if i>=0 else None


def replay(bundle,settings=Settings(),capital=500000,progress=lambda value:None):
    if not capital or capital<=0:raise ValueError('Capital for the return calculation must be positive')
    prepared={s:{**r,'minute_series':Series(r['minutes']),'bar_series':Series(r['bars']),'future_series':Series(r.get('future',[]))} for s,r in bundle.symbols.items()}
    index=Series(bundle.index);state={};curve=[];missing=Counter();gate_failures=Counter();audit=[];options={};peak_premium=0;daily=[]
    errors=list(getattr(bundle,'errors',[]));session_count=0;ready_sessions=0
    observed_days=sorted({r['time'][:10] for r in bundle.index if bundle.start.isoformat()<=r['time'][:10]<=bundle.end.isoformat()})
    days=[d for d in observed_days if regular_day(d)]
    skipped=[{'date':d,'reason':'Not a regular 09:15 opening session (weekend / exchange holiday, including special Muhurat sessions). The 09:20 OI strategy is not evaluated.'} for d in observed_days if d not in days]
    from app.services.rs_classification import classify_stock
    for d in days:
        day=date.fromisoformat(d);previous={};base={}
        oldindex=sorted([r for r in bundle.index if r['time'][:10]<d],key=lambda r:r['time'])
        expected_previous=oldindex[-1]['time'][:10] if oldindex else None
        for symbol,r in prepared.items():
            if symbol in bundle.requested:
                expiries=[c.get('expiry','') for c in r.get('contracts',[]) if c.get('expiry')]
                if expiries and d>max(expiries):continue
                session_count+=1
            old=[b for b in r['bars'] if b['time'][:10]<d]
            prevday=expected_previous
            prev=[b for b in old if b['time'][:10]==prevday]
            prior_daily=next((b for b in r.get('daily',[]) if b['time'][:10]==prevday),None)
            # Prefer the exact completed daily bar, as in live preparation.
            # Minute reconstruction is safe only for a full regular session.
            if prior_daily is None and (len(prev)!=75 or not regular_day(prevday)):
                if symbol in bundle.requested:
                    missing['previous_cash_session']+=1
                    errors.append({'symbol':symbol,'stage':'previous cash session','date':d,'reason':f'Previous actual session {prevday or "unavailable"}: completed daily bar unavailable; {len(prev)}/75 regular five-minute candles. Special sessions require their actual daily bar. PDH/PDL and close cannot be verified.'})
                continue
            daily_reference=prior_daily or {'close':prev[-1]['close'],'high':max(b['high'] for b in prev),'low':min(b['low'] for b in prev)}
            previous[symbol]=daily_reference['close']
            if symbol not in bundle.requested:continue
            future=r['future_series'].rows
            prior_future=next((b for b in r.get('future_daily',[]) if b['time'][:10]==prevday),None)
            last=[b for b in future if b['time'][:10]==prevday and _stamp(b['time']).time()==time(15,25)] if regular_day(prevday) else []
            future_reference=prior_future or (last[-1] if last else {})
            oi=next((b for b in future if b['time'][:10]==d and _stamp(b['time']).time()==time(9,15)),{})
            base[symbol]={'previous_session':prevday,'previous_daily':daily_reference,
                          'previous_oi':future_reference.get('oi'),'previous_future_close':future_reference.get('close'),
                          'previous_oi_basis':'exact_contract_completed_daily' if prior_future else 'regular_session_15:25_5minute',
                          'oi_0920':oi.get('oi'),'future_0920_close':oi.get('close'),'oi_time':datetime.combine(day,time(9,20),IST).isoformat() if oi else None,
                          'contracts':r.get('contracts',[]),'oi_contract':r.get('oi_contract'),'previous_oi_contract':r.get('oi_contract')}
            if not base[symbol]['previous_oi'] or not base[symbol]['oi_0920']:
                missing['oi_0920_or_previous_oi']+=1
                absent=[]
                if not base[symbol]['previous_oi']:absent.append(f'{prevday} completed daily / regular-session closing candle (previous close)')
                if not base[symbol]['oi_0920']:absent.append(f'{d} 09:15 5m candle (09:20 observation)')
                errors.append({'symbol':symbol,'stage':'futures OI observations','date':d,'contract':r.get('oi_contract'),
                               'reason_code':'required_oi_unavailable','previous_session':prevday,'previous_oi':base[symbol]['previous_oi'],
                               'oi_0920':base[symbol]['oi_0920'],'oi_0920_candle_present':bool(oi),
                               'reason':'Positive same-contract OI missing at '+', '.join(absent)+'. This stock/session is blocked. '
                                        '09:15 is the start of the 5-minute candle completed at 09:20 IST. '
                                        'Check this exact futures contract\'s historical OI on the data machine; current quotes, another expiry or later candles cannot replace it.'})
            elif any(c.get('lot_size') and int(c['lot_size'])>0 for c in r.get('contracts',[])):
                ready_sessions+=1
        if oldindex:previous['NIFTY']=oldindex[-1]['close']
        start=datetime.combine(day,time(9,30),IST);end=min(datetime.combine(day,time(15,30),IST),bundle.cutoff)
        clock=start
        while clock<=end:
            quotes={};keys={}
            for symbol,r in prepared.items():
                b=r['minute_series'].last(clock)
                if b and _stamp(b['time'])+timedelta(minutes=5)==clock:
                    keys[symbol]=symbol;quotes[symbol]={'ltp':b['close'],'quoted_at':clock.isoformat()}
            ib=index.last(clock)
            if ib and _stamp(ib['time'])+timedelta(minutes=5)==clock:quotes['NSE_INDEX|Nifty 50']={'ltp':ib['close'],'quoted_at':clock.isoformat()}
            sectors=sector_contexts(quotes,previous,keys,clock,settings)
            snapshots={}
            for symbol,initial in base.items():
                r=prepared[symbol]
                # Evaluate entries at five-minute boundaries only; held positions
                # still monitor every 5m bar close (clock now steps 5 minutes).
                held=next((p for p in state.get('open_positions',[]) if p['symbol']==symbol),None)
                if clock.minute%5 and not held:continue
                snap={**initial,'minutes':r['minute_series'].window(datetime.combine(day,time(9,15),IST),clock),'bars':r['bar_series'].window(datetime.combine(day,time(9,15),IST),clock,5),'cash_quote':quotes.get(symbol,{}),
                      'sector_context':sectors.get(classify_stock(symbol)['sector'],{}),'option_quotes':{}}
                signal=evaluate(symbol,snap,clock,settings) if clock.minute%5==0 else {}
                contracts=[]
                if held:contracts += [c for c in initial['contracts'] if c['instrument_key']==held['instrument_key']]
                if signal.get('status')=='Qualified' and quotes.get(symbol):
                    c=choose_contract(initial['contracts'],signal['side'],quotes[symbol]['ltp'],clock)
                    if c:contracts.append(c)
                    else:missing['option_contract_or_lot']+=1
                for c in contracts:
                    key=(c['instrument_key'],d)
                    if key not in options:
                        try:
                            options[key]=Series(bundle.option(c,day))
                            if not options[key].rows:
                                errors.append({'symbol':symbol,'stage':'option execution history','date':d,'contract':c.get('contract') or c['instrument_key'],'reason':'No option minute candles returned. This contract/day cannot be filled.'})
                        except Exception as exc:
                            failure=exc if isinstance(exc,ResearchDataError) else provider_error(exc,stage='option execution history',symbol=symbol,date=d)
                            errors.append(failure.detail)
                            if failure.fatal:raise failure
                            options[key]=Series([])
                    # The option bar OPEN at decision time is used. No future high,
                    # low, close, OI or volume informs selection or the fill.
                    p=options[key].by_time.get(clock.isoformat())
                    if p:
                        slip=settings.slippage_pct/100
                        snap['option_quotes'][c['instrument_key']]={'ask':p['open']*(1+slip),'bid':p['open']*(1-slip),'quoted_at':clock.isoformat(),'basis':'historical next-minute option open with synthetic slippage; not bid/ask replay'}
                    else:missing['option_minute_at_execution']+=1
                snapshots[symbol]=snap
            state=advance(state,snapshots,clock,settings,research=True)
            if clock.minute%5==0:
                for signal in state.get('watchlist',[]):
                    for name,check in signal['checks'].items():
                        if check['passed'] is False:gate_failures[name]+=1
                    if signal['status'] in ('Blocked','Capacity full'):audit.append({'time':clock.isoformat(),'symbol':signal['symbol'],'status':signal['status'],'reason':'; '.join(signal['reasons'])})
            peak_premium=max(peak_premium,sum(p['entry_price']*p['quantity'] for p in state.get('open_positions',[])))
            equity=capital+sum(p['net_pnl'] for p in state.get('closed_trades',[]))+sum(p['net_pnl'] for p in state.get('open_positions',[]))
            curve.append({'time':clock.isoformat(),'equity':equity});clock+=timedelta(minutes=5)
        daily.append({'date':d,'closed_trades':sum(p['exit_time'][:10]==d for p in state.get('closed_trades',[])),
                      'net_pnl':sum(p['net_pnl'] for p in state.get('closed_trades',[]) if p['exit_time'][:10]==d)})
        progress({'phase':'replay','date':d,'trades':len(state.get('closed_trades',[]))})
    trades=state.get('closed_trades',[]);profits=[p['net_pnl'] for p in trades if p['net_pnl']>0];losses=[p['net_pnl'] for p in trades if p['net_pnl']<0]
    peak=capital;drawdown=0
    for point in curve:peak=max(peak,point['equity']);drawdown=min(drawdown,point['equity']-peak)
    total=sum(p['net_pnl'] for p in trades);open_pnl=sum(p['net_pnl'] for p in state.get('open_positions',[]))
    option_days_ready=sum(bool(s.rows) for s in options.values())
    unavailable=not days or not ready_sessions or (bool(options) and not option_days_ready)
    cohort=getattr(bundle,'cohort',list(prepared))
    partial=bool(errors or missing or len(prepared)<len(cohort))
    coverage={'status':'unavailable' if unavailable else 'partial' if partial else 'complete',
              'selected_stocks':len(bundle.requested),'cash_stocks_loaded':len(prepared),'sector_cohort_stocks':len(cohort),
              'selected_stocks_loaded':sum(s in prepared for s in bundle.requested),
              'stock_sessions_checked':session_count,'stock_sessions_with_oi_and_contracts':ready_sessions,
              'skipped_non_regular_sessions':len(skipped),
              'option_contract_days_requested':len(options),'option_contract_days_loaded':option_days_ready,
              'performance_available':not unavailable or bool(trades or state.get('open_positions'))}
    coverage['message']=('Required market data unavailable. No valid performance conclusion can be drawn from zero fills.' if unavailable else
                         'Partial data coverage. Results cover available data only; missing observations may change trade selection and returns.' if partial else
                         'Required inputs loaded for evaluated sessions. No trades can also mean the entry rules did not qualify.')
    result={'version':VERSION,'replay_version':REPLAY_VERSION,'data_version':DATA_VERSION,'coverage':coverage,'settings':asdict(settings),'month':bundle.start.strftime('%Y-%m'),'evaluation_through':bundle.cutoff.isoformat(),'selected_stocks':bundle.requested,'capital':capital,'closed_trades':trades,'open_positions':state.get('open_positions',[]),
            'summary':{'trades':len(trades),'wins':len(profits),'losses':len(losses),'win_rate_pct':len(profits)/len(trades)*100 if trades else None,
                       'net_pnl':total,'open_pnl':open_pnl,'ending_equity':capital+total+open_pnl,'return_pct':(total+open_pnl)/capital*100,
                       'profit_factor':sum(profits)/abs(sum(losses)) if losses else None,'max_profit':max(profits) if profits else None,'max_loss':min(losses) if losses else None,
                       'max_drawdown_rupees':drawdown,'peak_premium_deployed':peak_premium,'funding_shortfall':peak_premium>capital},
            'daily':daily,'equity_curve':curve,'execution_audit':audit,'missing_data':dict(missing),'data_errors':errors,'skipped_sessions':skipped,'gate_failure_evaluations':dict(gate_failures),
            'data_fingerprint':sha256(json.dumps(getattr(bundle,'sources',{}),sort_keys=True).encode()).hexdigest(),
            'limitations':['Current F&O membership, not historical membership.','Real option candles with next-minute-open/slippage approximation; not historical bid/ask fills.',
                           'Normal 09:15 opening sessions only; special sessions are excluded from entries but their actual completed daily bars remain valid previous-session references.',
                           'One lot per stock; at most five simultaneous positions by default. Capital is a reporting allocation; peak premium funding is reported separately.',
                           'Missing OI, options, lot sizes or quotes prevent fills. Partial coverage is not a validated full-universe result.','No CAGR is annualized from a partial month.']}
    if not coverage['performance_available']:
        for field in ('net_pnl','open_pnl','ending_equity','return_pct','max_drawdown_rupees','peak_premium_deployed'):
            result['summary'][field]=None
        # A flat curve / zero-return calendar must not masquerade as a completed
        # portfolio when no observations were eligible for execution.
        result['equity_curve']=[]
        for row in daily:row['net_pnl']=None
    return result


def run_month(month,*,symbols=None,capital=500000,root=ROOT,settings=Settings(),progress=lambda value:None):
    bundle=DownloadBundle(month,symbols=symbols,root=root,progress=progress)
    result=replay(bundle,settings,capital,progress)
    run_id=datetime.now(IST).strftime('%Y%m%d-%H%M%S')+'-'+uuid.uuid4().hex[:8]
    directory=Path(root)/month/'runs'/run_id;directory.mkdir(parents=True)
    result['run_id']=run_id;json_write(directory/'result.json.gz',result)
    for name,rows in [('trades',result['closed_trades']),('open-positions',result['open_positions']),('daily',result['daily']),('equity',result['equity_curve']),('execution-audit',result['execution_audit']),('data-errors',result['data_errors']),('skipped-sessions',result['skipped_sessions'])]:
        fields=list(dict.fromkeys(k for r in rows for k in r)) or ['status']
        with (directory/f'{name}.csv').open('w',newline='',encoding='utf-8-sig') as f:
            writer=csv.DictWriter(f,fields);writer.writeheader()
            writer.writerows({k:json.dumps(v) if isinstance(v,(dict,list)) else v for k,v in r.items()} for r in rows)
    (directory/'settings.json').write_text(json.dumps({'evaluation_through':result['evaluation_through'],'selected_stocks':result['selected_stocks'],'settings':result['settings'],'data_fingerprint':result['data_fingerprint'],'data_version':DATA_VERSION,'replay_version':REPLAY_VERSION,'coverage':result['coverage'],'limitations':result['limitations']},indent=2))
    return result


if __name__=='__main__':
    import argparse
    parser=argparse.ArgumentParser(description='Stock option Intra Buy — isolated real-option month replay')
    parser.add_argument('--month',default=datetime.now(IST).strftime('%Y-%m'));parser.add_argument('--symbols',default='');parser.add_argument('--capital',type=float,default=500000)
    parser.add_argument('--data-dir',type=Path,default=ROOT)
    args=parser.parse_args()
    result=run_month(args.month,symbols=[s.strip().upper() for s in args.symbols.split(',') if s.strip()] or None,capital=args.capital,root=args.data_dir,progress=lambda p:print(json.dumps(p),flush=True))
    print(json.dumps({'run_id':result['run_id'],'summary':result['summary'],'missing_data':result['missing_data']}))
