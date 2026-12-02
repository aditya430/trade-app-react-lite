"""Isolated immutable replays. Historical BBO/depth is never inferred as verified."""
from __future__ import annotations
import calendar, copy, json, math, uuid, gzip, hashlib, fcntl, shutil
from collections import Counter
from dataclasses import asdict, replace
from datetime import date,datetime,time,timedelta
from pathlib import Path
from urllib.parse import quote
from .engine import Settings,VERSION,IST,_stamp,advance,choose_contract,ident
from .data import ROOT,INDICES,contracts,universe as current_universe
from app.services.stock_option_intra.data import five_minutes
from app.services.stock_option_intra.research_data import ResearchDataError,history,request,provider_error
from app.services.stock_option_intra.backtest import json_write,load_json,Series

VARIANTS=('underlying_only','option_only','combined','combined_vwap')
DATA_VERSION='gap-fibo-data-v2-5minute'  # v2: cached histories are broker 5m, not 1m


def validated_month(month):
    try:
        first=datetime.strptime(month,'%Y-%m').date()
        if first.strftime('%Y-%m')!=month:raise ValueError()
    except (ValueError,TypeError):raise ValueError('Month must be YYYY-MM')
    if first>datetime.now(IST).date():raise ValueError('Future months cannot be replayed')
    return first


def research_availability(month):
    """Local archive inventory only; no broker downloads or liquidity claims."""
    validated_month(month)
    paths=recorded_paths(month)
    sessions=sorted({p.name[:10] for p in paths})
    return {'month':month,'recorded_depth':{'archive_available':bool(paths),'session_count':len(sessions),'sessions':sessions,
                'files':len(paths),'bytes':sum(p.stat().st_size for p in paths),
                'status':'recorded_files_available' if paths else 'no_recorded_depth',
                'message':'Recorded files exist for these sessions. Executable quotes and selected-symbol coverage are checked during replay.' if paths else
                    'No locally recorded bid/ask and depth files exist for this month. Record future live sessions, or explicitly select candle approximation for historical research.'},
            'candle_approximation':{'available_to_request':True,'requires_broker':True,
                'message':'Downloads exact underlying and option minute candles from the connected broker. Bid/ask spread, slippage, displayed depth and fills are assumptions. Historical access and contract coverage are verified during the run.'},
            'note':'The archive inventory does not prove full-session, full-universe or executable-depth coverage. Missing data is not a measured zero return.'}


def recorded_paths(month):
    paths=[]
    for p in (ROOT/'observations').glob(month+'-*.jsonl*'):
        try:day=date.fromisoformat(p.name[:10])
        except ValueError:continue
        if day.strftime('%Y-%m')==month and p.name[10:] in ('.jsonl.gz','.jsonl') and p.is_file() and p.stat().st_size>0:paths.append(p)
    return sorted(paths)


def statistics(state,curve,capital):
    closed=state.get('closed_trades',[]);opened=state.get('open_positions',[])
    pnls=[p['realized_pnl'] for p in closed];gp=sum(max(0,p) for p in pnls);gl=-sum(min(0,p) for p in pnls)
    peak=capital;dd=0;dd_pct=0
    for row in curve:
        peak=max(peak,row['equity']);dd=min(dd,row['equity']-peak);dd_pct=min(dd_pct,(row['equity']/peak-1)*100 if peak>0 else 0)
    end=curve[-1]['equity'] if curve else capital
    return {'closed_trades':len(closed),'wins':sum(v>0 for v in pnls),'losses':sum(v<0 for v in pnls),
        'win_rate_pct':sum(v>0 for v in pnls)/len(pnls)*100 if pnls else None,'gross_profit_after_costs':gp,'gross_loss_after_costs':gl,
        'profit_factor':gp/gl if gl else None,'profit_factor_note':'No losing closed trades' if gp and not gl else None,
        'expectancy':sum(pnls)/len(pnls) if pnls else None,'net_realized_pnl':sum(p.get('realized_pnl',0) for p in closed+opened),
        'unrealized_pnl':sum(p.get('unrealized_pnl',0) for p in opened),'ending_equity':end,'return_pct':(end/capital-1)*100,
        'max_drawdown_rupees':dd,'max_drawdown_pct':dd_pct,'costs':sum(f.get('cost',0) for p in closed+opened for f in p['fills']),
        'peak_premium_exposure':max((r['premium_exposure'] for r in curve),default=0),
        'time_in_market_pct':sum(r['open_positions']>0 for r in curve)/len(curve)*100 if curve else 0,'unresolved_positions':len(opened),
        'stale_unresolved_positions':sum(bool(p.get('quote_stale')) for p in opened),
        'max_profit':max(pnls) if pnls else None,'max_loss':min(pnls) if pnls else None}


def replay_frames(frames,config=Settings(),*,variant='combined_vwap',retest=False,progress=lambda x:None):
    state={};curve=[];checks=Counter();audit=[];seen_audit=set();last_day=None
    for i,(now,snapshots) in enumerate(frames):
        state=advance(state,snapshots,now,replace(config,enabled=True,kill_switch=False),variant=variant,retest=retest)
        for row in state.get('decisions',[]):
            for key,check in row['checks'].items():
                if check['required'] and check['passed'] is not True:checks[key]+=1
            audit_key=(row['symbol'],row.get('signal_key'),row['status'],tuple(row['reasons']))
            if audit_key not in seen_audit:
                seen_audit.add(audit_key);audit.append({'at':now.isoformat(),'symbol':row['symbol'],'state':row['status'],'signal_key':row.get('signal_key'),'reasons':row['reasons'],'checks':row['checks'],'instrument_key':row.get('instrument_key'),'config_fingerprint':row.get('config_fingerprint')})
        curve.append({'time':now.isoformat(),'equity':state.get('equity',config.initial_capital),'open_positions':len(state.get('open_positions',[])),
            'premium_exposure':sum(p['entry_price']*p['remaining_lots']*p['lot_size'] for p in state.get('open_positions',[]))})
        for segment in ('CE','PE','stock','index'):
            subset=[p for p in state.get('closed_trades',[])+state.get('open_positions',[]) if p.get('side')==segment or p.get('kind')==segment]
            active=[p for p in subset if p['status']=='open']
            curve[-1][segment]={'equity':config.initial_capital+sum(p.get('realized_pnl',0)+p.get('unrealized_pnl',0) for p in subset),'open_positions':len(active),'premium_exposure':sum(p['entry_price']*p['remaining_lots']*p['lot_size'] for p in active)}
        if i%100==0:progress({'phase':'replay','variant':variant+('_retest' if retest else ''),'observations':i,'at':now.isoformat()})
    positions=state.get('closed_trades',[])+state.get('open_positions',[])
    months=sorted({f['time'][:7] for p in positions for f in p['fills']})
    monthly=[]
    for month in months:
        fills=[f for p in positions for f in p['fills'] if f['time'].startswith(month) and f['kind']=='exit']
        trades=[p for p in state.get('closed_trades',[]) if p['exit_at'].startswith(month)]
        month_curve=[r for r in curve if r['time'].startswith(month)];before=[r for r in curve if r['time'][:7]<month]
        start=before[-1]['equity'] if before else config.initial_capital
        stats=statistics({'closed_trades':trades,'open_positions':state.get('open_positions',[])},month_curve,start)
        monthly.append({'month':month,**stats,'net_pnl':sum(f['net_pnl'] for f in fills),'costs':sum(f['cost'] for f in fills)})
    segments=[]
    for field,values in [('side',('CE','PE')),('kind',('stock','index'))]:
        for value in values:
            subset={**state,'closed_trades':[p for p in state.get('closed_trades',[]) if p.get(field)==value],'open_positions':[p for p in state.get('open_positions',[]) if p.get(field)==value]}
            stats=statistics(subset,[{'time':r['time'],**r[value]} for r in curve],config.initial_capital);segments.append({'segment':value,**stats})
    summary=statistics(state,curve,config.initial_capital)
    missing={'previous_underlying','underlying_open','underlying_quote','contract','option_identity','previous_option','option_open','atr'}
    if not positions and any(checks.get(k) for k in missing):
        summary.update(status='unavailable_no_fills',return_pct=None,ending_equity=None,max_drawdown_rupees=None,max_drawdown_pct=None,message='No fills with missing required input evidence; this is not a measured zero return.')
    else:summary['status']='evaluated'
    return {'summary':summary,'closed_trades':state.get('closed_trades',[]),'open_positions':state.get('open_positions',[]),
        'monthly':monthly,'segments':segments,'equity_curve':curve,'gate_failure_evaluations':dict(checks),'execution_audit':audit}


def expired_catalog(client,key,month,symbol):
    expiries=request(client,'/expired-instruments/expiries',stage='expired expiries',symbol=symbol,params={'instrument_key':key}).get('data',[])
    dates=[str(d)[:10] for d in expiries if str(d).startswith(month)]
    if not dates:return []
    expiry=max(dates);rows=[]
    for typ,label in [('FUT','future'),(None,'option')]:
        raw=request(client,f'/expired-instruments/{label}/contract',stage='expired contract catalog',symbol=symbol,params={'instrument_key':key,'expiry_date':expiry})
        for r in raw.get('data',[]):
            side=typ or r.get('instrument_type') or r.get('option_type');token=r.get('expired_instrument_key') or r.get('instrument_key')
            if side in ('CE','PE','FUT') and token and str(r.get('expiry'))[:10]==expiry:rows.append({'instrument_key':token,'option_type':side,'expiry':expiry,'strike':float(r.get('strike_price') or 0),'lot_size':r.get('lot_size'),'tick_size':float(r.get('tick_size') or 0)/100,'contract':r.get('trading_symbol') or token,'expired':True,'weekly':bool(r.get('weekly'))})
    monthly={r['expiry'] for r in rows if r['option_type']=='FUT'}
    return [{**r,'monthly':True} for r in rows if r['option_type']=='FUT' or r['expiry'] in monthly and not r.get('weekly') and r['strike']>0]


def daily_from_minutes(rows,day):
    rows=[r for r in rows if r['time'][:10]==day]
    # A truncated history is not an exact prior-session close.
    if not rows or _stamp(rows[0]['time']).time()!=time(9,15) or _stamp(rows[-1]['time']).time()!=time(15,29):return {}
    return {'date':day,'open':rows[0]['open'],'high':max(r['high'] for r in rows),'low':min(r['low'] for r in rows),'close':rows[-1]['close'],'oi':rows[-1].get('oi')}


def verified_previous_session(client,session,observed_days,calendar_cache=None):
    """A missing weekday candle is not silently relabelled as a holiday."""
    cache=calendar_cache if calendar_cache is not None else {}
    cursor=date.fromisoformat(session)-timedelta(days=1)
    for _ in range(15):
        stamp=cursor.isoformat()
        if stamp in observed_days:return stamp
        if cursor.weekday()<5:
            if stamp not in cache:cache[stamp]=request(client,f'/market/holidays/{stamp}',stage='previous-session calendar').get('data')
            rows=cache[stamp];rows=[rows] if isinstance(rows,dict) else rows
            if not isinstance(rows,list):raise ResearchDataError('Historical exchange calendar unavailable; previous session cannot be verified.',stage='previous-session calendar',date=stamp)
            if not any(r.get('date')==stamp and 'NFO' in (r.get('closed_exchanges') or []) for r in rows):raise ResearchDataError('Expected previous trading-session index candles are missing; this day is not a verified NFO holiday.',stage='session coverage',date=stamp)
        cursor-=timedelta(days=1)
    raise ResearchDataError('No verified previous session within 15 days.',stage='previous-session calendar')


class CandleBundle:
    def __init__(self,month,symbols,progress):
        from app.services.upstox_client import UpstoxClient
        from app.services.instrument_master import get_equity_fo_underlyings
        from app.services.fetcher import get_instrument_key
        self.client=UpstoxClient()
        if not self.client.is_authenticated():raise ValueError('Connect Upstox on this installation to download exact underlying/option histories.')
        self.first=datetime.strptime(month,'%Y-%m').date();self.now=datetime.now(IST)
        self.end=min(self.now.date(),date(self.first.year,self.first.month,calendar.monthrange(self.first.year,self.first.month)[1]));self.symbols={};self.errors=[];self.sources={};self.option_cache={}
        universe=current_universe();requested=sorted(set(symbols or universe))
        if not set(requested)<=universe:raise ValueError('Use current F&O stock symbols, NIFTY or BANKNIFTY.')
        index=self.fetch('NSE_INDEX|Nifty 50',self.first-timedelta(days=50),self.end)
        self.days=sorted({r['time'][:10] for r in index if self.first.isoformat()<=r['time'][:10]<=self.end.isoformat()})
        all_days={r['time'][:10] for r in index};calendar_cache={}
        self.previous={d:verified_previous_session(self.client,d,all_days,calendar_cache) for d in self.days}
        self.sources['verified_previous_sessions']=ident(json.dumps({'previous':self.previous,'calendar':calendar_cache},sort_keys=True))
        if not self.days:raise ResearchDataError('No exchange sessions in the downloaded index history.',stage='session calendar')
        for i,symbol in enumerate(requested):
            progress({'phase':'underlying data','done':i,'total':len(requested),'symbol':symbol})
            try:
                key=get_instrument_key(symbol);catalog=contracts(symbol,self.first)
                if month<self.now.strftime('%Y-%m') or not catalog or max(r['expiry'] for r in catalog)<self.now.date().isoformat():catalog=expired_catalog(self.client,key,month,symbol)
                if not any(r.get('tick_size') and r.get('lot_size') for r in catalog if r['option_type'] in ('CE','PE')):raise ResearchDataError('Exact contract catalog, tick sizes and historical lot sizes unavailable.',stage='contract catalog',symbol=symbol)
                minutes=self.fetch(key,self.first-timedelta(days=50),self.end);bars=five_minutes(minutes,native=True)
                future=next((r for r in catalog if r['option_type']=='FUT'),None)
                futures=five_minutes(self.fetch(future['instrument_key'],self.first-timedelta(days=3),min(self.end,date.fromisoformat(future['expiry'])),expired=future.get('expired',False)),native=True) if symbol in INDICES and future else []
                self.symbols[symbol]={'kind':'index' if symbol in INDICES else 'stock','minutes':minutes,'bars':bars,'series':Series(minutes),'catalog':catalog,'futures':futures,'future_contract':future}
            except ResearchDataError as exc:
                self.errors.append(exc.detail)
                if exc.fatal:raise
            except Exception as exc:self.errors.append(provider_error(exc,stage='Gap + Fibo history',symbol=symbol).detail)
        if not self.symbols:raise ResearchDataError('No instruments have complete catalog/history. No return has been calculated.',stage='data coverage')
    def fetch(self,key,first,end,expired=False):
        signature=ident(DATA_VERSION,key,first,end,expired);path=ROOT/'research-market'/f'{signature}.json.gz'
        rows=load_json(path) if path.exists() and end<self.now.date() else history(self.client,key,'5minute',first,end,expired=expired)
        if rows and end<self.now.date():json_write(path,rows)
        self.sources[signature]=ident(json.dumps(rows,sort_keys=True));return rows
    def option(self,contract):
        key=contract['instrument_key']
        if key not in self.option_cache:
            try:
                rows=self.fetch(key,self.first-timedelta(days=50),min(self.end,date.fromisoformat(contract['expiry'])),expired=contract.get('expired',False))
                self.option_cache[key]={'minutes':rows,'series':Series(rows),'bars':five_minutes(rows,native=True)}
            except ResearchDataError as exc:
                self.errors.append(exc.detail)
                if exc.fatal:raise
                self.option_cache[key]={'minutes':[],'series':Series([]),'bars':[]}
        return self.option_cache[key]
    def frames(self,*,spread_pct,slippage_pct,depth_lots,config):
        previous_options={}
        for day in self.days:
            previous=self.previous.get(day)
            if not previous:continue
            now=datetime.combine(date.fromisoformat(day),time(9,20),IST)
            while now<datetime.combine(date.fromisoformat(day),time(15,30),IST) and now<=self.now:
                snaps={}
                for symbol,s in self.symbols.items():
                    m=s['series'].last(now)
                    if not m or _stamp(m['time'])!=now-timedelta(minutes=5):continue
                    stock=[b for b in s['bars'] if b['time'][:10]==day and _stamp(b['time'])+timedelta(minutes=5)<=now]
                    daily=daily_from_minutes(s['minutes'],previous)
                    if not daily or not stock:continue
                    # The next 5m bar open is used only as an explicit candle-fill assumption.
                    next_bar=s['series'].by_time.get(now.isoformat());spot=next_bar['open'] if next_bar else m['close']
                    base={'kind':s['kind'],'previous_session':previous,'underlying_daily':daily,'underlying_bars':stock,'underlying_quote':{'ltp':spot,'quoted_at':now.isoformat()},'contracts':s['catalog'],'futures_contract':s.get('future_contract'),'futures_bars':[b for b in s['futures'] if b['time'][:10]==day and _stamp(b['time'])+timedelta(minutes=5)<=now],'options':{}}
                    # Both directions and previously selected contracts remain available.
                    wanted={c['instrument_key']:c for side in ('CE','PE') if (c:=choose_contract(s['catalog'],side,spot,now))}
                    wanted.update(previous_options.get(symbol,{}));previous_options[symbol]=wanted
                    for token,c in wanted.items():
                        o=self.option(c);bar=o['series'].by_time.get(now.isoformat());done=o['series'].last(now)
                        q={}
                        if bar:
                            q={'ltp':bar['open'],'bid':bar['open']*(1-(spread_pct/2+slippage_pct)/100),'ask':bar['open']*(1+(spread_pct/2+slippage_pct)/100),'bid_qty':depth_lots*int(c.get('lot_size') or 0),'ask_qty':depth_lots*int(c.get('lot_size') or 0),'quoted_at':now.isoformat(),'assumed_depth':True}
                        base['options'][token]={'instrument_key':token,'daily':daily_from_minutes(o['minutes'],previous),'bars':[b for b in o['bars'] if _stamp(b['time'])+timedelta(minutes=5)<=now], 'quote':q,'replay_range':{**done,'bid_discount_pct':spread_pct/2+slippage_pct} if done and _stamp(done['time'])==now-timedelta(minutes=5) else {}}
                    snaps[symbol]=base
                yield now,snaps
                now+=timedelta(minutes=5)  # replay steps on 5m bar closes


_ARCHIVE={}

def record_observation(inputs,now):
    """Compressed append-only depth journal; candle updates only when changed."""
    if not inputs:return
    updates={};quotes={};day=now.date().isoformat()
    for symbol,value in inputs.items():
        base=copy.deepcopy(value);quotes[symbol]={'underlying_quote':base.pop('underlying_quote',{}),'options':{}}
        for token,o in base.get('options',{}).items():
            quotes[symbol]['options'][token]=o.pop('quote',{});o['bars']=o.get('bars',[])[-200:]
        digest=ident(json.dumps(base,sort_keys=True))
        if _ARCHIVE.get((day,symbol))!=digest:updates[symbol]=base;_ARCHIVE[(day,symbol)]=digest
    directory=ROOT/'observations';directory.mkdir(parents=True,exist_ok=True)
    record={'schema':2,'observed_at':now.isoformat(),'active_symbols':list(inputs),'updates':updates,'quotes':quotes}
    # File lock keeps independent worker processes' gzip members contiguous.
    with (directory/f'{day}.jsonl.gz').open('ab') as target:
        fcntl.flock(target,fcntl.LOCK_EX)
        try:
            with gzip.GzipFile(fileobj=target,mode='wb') as compressed:compressed.write((json.dumps(record,allow_nan=False,separators=(',',':'))+'\n').encode())
        finally:fcntl.flock(target,fcntl.LOCK_UN)


def recorded_frames(paths,symbols=None):
    cache={}
    for path in paths:
        opener=gzip.open if path.suffix=='.gz' else open
        with opener(path,'rt',encoding='utf-8') as stream:
            for line in stream:
                if not line.strip():continue
                record=json.loads(line);now=_stamp(record['observed_at'])
                if record.get('schema')==2:
                    cache.update(record.get('updates',{}));snaps={}
                    for symbol in record.get('active_symbols',[]):
                        if symbols and symbol not in symbols:continue
                        value=copy.deepcopy(cache.get(symbol,{}));q=record.get('quotes',{}).get(symbol,{})
                        value['underlying_quote']=q.get('underlying_quote',{})
                        for token,o in value.get('options',{}).items():o['quote']=q.get('options',{}).get(token,{})
                        snaps[symbol]=value
                else:snaps={s:v for s,v in record.get('snapshots',{}).items() if not symbols or s in symbols}
                yield now,snaps


def run_month(month,*,symbols=None,mode='recorded_depth',config=Settings(),spread_pct=.5,slippage_pct=.1,depth_lots=100,progress=lambda x:None):
    validated_month(month)
    if mode not in ('recorded_depth','candle_approximation'):raise ValueError('Choose recorded depth or explicit candle approximation.')
    if mode=='recorded_depth' and not research_availability(month)['recorded_depth']['archive_available']:
        raise ResearchDataError('No recorded historical BBO/depth observations for this month. Record live sessions or explicitly choose candle approximation; no zero-return result is implied.',stage='historical depth',reason_code='no_recorded_depth',alternative_mode='candle_approximation')
    run_id=datetime.now(IST).strftime('%Y%m%d-%H%M%S')+'-'+uuid.uuid4().hex[:10]
    directory=ROOT/'runs'/run_id;directory.mkdir(parents=True,exist_ok=False)
    data_errors=[];coverage={};source_hash=None
    if mode=='recorded_depth':
        paths=recorded_paths(month)
        sealed=[];input_dir=directory/'inputs';input_dir.mkdir()
        for source in paths:
            destination=input_dir/source.name
            with source.open('rb') as src,destination.open('wb') as dst:
                fcntl.flock(src,fcntl.LOCK_SH)
                try:shutil.copyfileobj(src,dst)
                finally:fcntl.flock(src,fcntl.LOCK_UN)
            sealed.append(destination)
        paths=sealed
        digest=hashlib.sha256()
        for path in paths:
            with path.open('rb') as f:
                for chunk in iter(lambda:f.read(1024*1024),b''):digest.update(chunk)
        source_hash=digest.hexdigest()
        from .engine import book
        factory=lambda:recorded_frames(paths,symbols)
        if not any(book(o.get('quote') or {},now,config) for now,snaps in factory() for s in snaps.values() for o in s.get('options',{}).values()):raise ResearchDataError('Recorded observations contain no fresh executable BBO. No return can be calculated.',stage='recorded coverage')
        coverage={'recorded_session_files':len(paths),'message':'Only recorded qualifying-gap candidates and sampled contracts are covered. Missing symbols, quotes or intervals remain unavailable; this is not an exhaustive option-only-universe comparison.'}
    else:
        bundle=CandleBundle(month,symbols,progress);data_errors=bundle.errors
        factory=lambda:bundle.frames(spread_pct=spread_pct,slippage_pct=slippage_pct,depth_lots=depth_lots,config=config)
        coverage={'instruments_loaded':len(bundle.symbols),'sessions':bundle.days,'message':'Current F&O universe survivorship applies. Actual contract candles/lot sizes; spread, depth and next-minute-open fills are assumptions, not verified historical liquidity.'}
    results={}
    for variant in VARIANTS:
        results[variant]=replay_frames(factory(),config,variant=variant,progress=progress)
    results['combined_vwap_retest']=replay_frames(factory(),config,variant='combined_vwap',retest=True,progress=progress)
    if mode=='candle_approximation':
        if not any(o['minutes'] for o in bundle.option_cache.values()):raise ResearchDataError('No exact option minute histories could be loaded. No return can be calculated.',stage='option coverage')
        source_hash=ident(json.dumps(bundle.sources,sort_keys=True));data_errors=bundle.errors
        coverage['option_contracts_loaded']=sum(bool(o['minutes']) for o in bundle.option_cache.values());coverage['option_contracts_requested']=len(bundle.option_cache)
    coverage['status']='partial' if data_errors or mode=='recorded_depth' else 'complete_with_execution_assumptions'
    result={'run_id':run_id,'month':month,'created_at':datetime.now(IST).isoformat(),'mode':mode,'settings':asdict(config),'version':VERSION,'data_version':DATA_VERSION,'data_fingerprint':source_hash,'coverage':coverage,'data_errors':data_errors,'assumptions':{'spread_pct':spread_pct,'slippage_pct':slippage_pct,'assumed_depth_lots':depth_lots} if mode=='candle_approximation' else {},'variants':results,
        'limitations':['No CAGR or win-rate improvement is claimed from this correctness/research module.','Missing executable quotes leave unresolved positions; returns include their last available marks and flag stale marks.','Candle collisions are handled stop-first. Minute bars cannot establish true tick ordering or depth.','Retest comparison is research-only; automatic paper entries retain the single-candle confirmation profile.']}
    json_write(directory/'result.json.gz',result)
    from .service import csv_text
    for variant,value in results.items():
        for name,rows in [('trades',value['closed_trades']+value['open_positions']),('fills',[{'symbol':p['symbol'],'instrument_key':p['instrument_key'],'contract':p['contract'],'expiry':p['expiry'],'strike':p['strike'],'side':p['side'],'config_fingerprint':p['config_fingerprint'],**f} for p in value['closed_trades']+value['open_positions'] for f in p['fills']]),('monthly',value['monthly']),('segments',value['segments']),('equity',value['equity_curve']),('diagnostics',value['execution_audit'])]:
            (directory/f'{variant}-{name}.csv').write_text('\ufeff'+csv_text(rows),encoding='utf-8')
    (directory/'settings.json').write_text(json.dumps({k:v for k,v in result.items() if k!='variants'},indent=2),encoding='utf-8')
    overview=copy.deepcopy(result)
    for value in overview['variants'].values():value.pop('equity_curve',None);value.pop('execution_audit',None)
    json_write(directory/'overview.json.gz',overview)
    return result
