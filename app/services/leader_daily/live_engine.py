"""Leader paper books: completed signals, current executable quotes, no candle fills."""
from copy import deepcopy
from dataclasses import asdict
from datetime import datetime,timedelta
import math
from .engine import (IST,LIVE_VERSION,RECLAIM_VERSION,Settings,bars,close_at,entry_due,costs,emas,evaluate,ident,
                     mark,market_gate,next_session,previous_session,valid_contract,validate,atr)

from .candle_stop import VERSION as CANDLE_VERSION, active as cash_stop, completed_closes, fields as cash_stop_fields, valid as valid_cash_stop

from . import trailing_stop

SCANNER='leaderPullback21';BASE_VERSION='tight-base-live-v1';INDEX='NSE_INDEX|Nifty 500'

def initialized(state,c):
 state=deepcopy(state or {})
 for k,v in [('setups',{}),('evaluations',{}),('open_positions',[]),('closed_trades',[]),('events',[]),('equity',c.initial_capital),('manual_actions',{}),('manual_fills',{})]:state.setdefault(k,v)
 return state

def stamp(value):
 try:
  t=datetime.fromisoformat(str(value).replace('Z','+00:00'))
  return t.astimezone(IST) if t.tzinfo else None
 except (ValueError,TypeError):return None

def session_open(now,holidays=()):return now.weekday()<5 and str(now.date()) not in holidays and now.replace(hour=9,minute=15,second=0,microsecond=0)<=now<close_at(str(now.date()))

def issue(state,kind,row,reason,now):
 key=ident(LIVE_VERSION,kind,row.get('trade_id') or row['setup_id'],str(now.date()))
 action=state['manual_actions'].setdefault(key,{'id':key,'kind':kind,'record_id':row.get('trade_id') or row['setup_id'],'symbol':row['symbol'],
  'contract':row.get('contract') or row.get('entry_contract'),'created_at':now.isoformat()})
 action.update(status='pending',reason=reason,updated_at=now.isoformat())
 return action

def resolved(state,row,kind=None):
 key=row.get('trade_id') or row['setup_id']
 for a in state['manual_actions'].values():
  if a['record_id']==key and (kind is None or a['kind']==kind):a['status']='resolved'

def quote_price(q,key,now,c,*,buy=False,quantity=0,index=False):
 from app.services.paper_execution import price
 q=q if q is not None else {'instrument_key':key}
 value=price(q,now,key=key,side='ltp' if index else 'ask' if buy else 'bid',quantity=quantity,max_age=c.quote_max_age_seconds)
 return (value,None) if value is not None else (None,'Fresh exact-instrument executable quote / depth unavailable; no fill')


def daily(state,inputs,now,c,*,holidays=(),calendar_ok=True,scanner=SCANNER):
 version=trailing_stop.VERSION if scanner==SCANNER and c.same_day_reclaim else LIVE_VERSION if scanner==SCANNER else BASE_VERSION
 validate(c);state=initialized(state,c);state.update(checked_at=now.isoformat(),version=version,scanner_id=scanner)
 if not calendar_ok:state['last_error']='Verified exchange calendar unavailable; no automatic fills';return state
 day=inputs.get('session')
 if not day or close_at(day)>now:return state
 index=bars(inputs.get('index',[]),day);calendar=[r['time'] for r in index]
 gate=market_gate(index,day,c,holidays,session_dates=calendar);state['market_gate']=gate
 snapshots=inputs.get('stocks',{})
 for p in state['open_positions']:
  frozen=Settings(**p['parameters']);cash=bars(snapshots.get(p['symbol'],{}).get('daily',[]),day);byday={r['time']:i for i,r in enumerate(cash)}
  if p.get('version') not in {LIVE_VERSION,RECLAIM_VERSION,CANDLE_VERSION,trailing_stop.VERSION,BASE_VERSION}:p.setdefault('accounting_note','Legacy modeled entry; verify it in Admin Accounting Review. All subsequent fills require live quotes.')
  if cash_stop(p):
   problem=completed_closes(p,cash,day,now,holidays)
   if problem:
    p['signal_data_pending']=problem;issue(state,'data',p,problem,now);continue
   p['signal_data_pending']=None;resolved(state,p,'data')
  for session in [d for d in calendar if p.get('last_processed_session',str(p['entry_at'])[:10])<d<=day]:
   if session not in byday:
    p['signal_data_pending']=session;issue(state,'data',p,f'Missing completed stock candle {session}; repair it in Admin Data Archive. No later candle substitutes for it.',now);break
   if scanner=='tightBaseBreakout':
    future=bars(inputs.get('futures',{}).get(p['futures_instrument_key'],[]),session)
    if not future or future[-1]['time']!=session:
     p['signal_data_pending']=session;issue(state,'data',p,'Completed held futures candle unavailable for chandelier update; no candle fill',now);break
    height=atr(future,frozen.atr_sessions)
    if not height:issue(state,'data',p,'Futures ATR history unavailable; no stop level reconstructed',now);break
    age=sum(str(p.get('root_entry_date') or str(p['entry_at'])[:10])<d<=session for d in calendar)
    p.update(last_processed_session=session,holding_sessions=age,highest_close=max(p.get('highest_close',p['entry_price']),future[-1]['close']),atr=height,signal_data_pending=None)
    p['stop_price']=max(p['stop_price'],p['highest_close']-frozen.chandelier_atr*height)
    if age>=frozen.max_holding_sessions:p.setdefault('pending_exit',{'reason':'max_holding_sessions','signal_session':session,'created_at':now.isoformat()})
    resolved(state,p,'data');continue
   i=byday[session];values=[r['close'] for r in cash[:i+1]];line=emas(values,frozen.pullback_ema)[-1]
   if line is None:issue(state,'data',p,'Completed stock EMA history unavailable; repair the archive before evaluating exits.',now);break
   age=sum(str(p.get('root_entry_date') or str(p['entry_at'])[:10])<d<=session for d in calendar)
   # Count only completed post-entry candles. Existing trades retain stored rule parameters.
   p['ema_below_closes']=p.get('ema_below_closes',0)+1 if values[-1]<line else 0
   p.update(last_processed_session=session,holding_sessions=age,signal_data_pending=None,exit_ema=line)
   if age>=frozen.ema_exit_after_sessions and p['ema_below_closes']>=frozen.ema_exit_closes:
    intent={'reason':f'ema{frozen.pullback_ema}_{frozen.ema_exit_closes}_close_exit','signal_session':session,'created_at':now.isoformat()}
    if trailing_stop.active(p):trailing_stop.pending(p,intent)
    else:
     p.setdefault('pending_exit',intent)
     p['pending_exit_reason']='Confirmed stock exit; waiting for a fresh tradable bid'
   resolved(state,p,'data')
  successors=[r for r in snapshots.get(p['symbol'],{}).get('contracts',[]) if r['expiry']>p['futures_expiry'] and valid_contract(r)]
  if day>=previous_session(p['futures_expiry'],holidays) and not p.get('pending_exit'):
   p['rollover_due']=True;p['rollover_contract']=deepcopy(successors[0]) if successors else None
 for setup in state['setups'].values():
  if setup['status'] in {'Armed','Waiting data','Watching reclaim'} and setup.get('version')!=version:setup.update(status='Superseded',reason='Unentered setup superseded by live-price execution; no historical fill')
 if scanner==SCANNER and c.same_day_reclaim:
  from .reclaim import prepare
  prepare(state,inputs,now,c,gate,holidays=holidays)
  state.update(updated_at=now.isoformat(),data_through=day,last_error=None)
  return state
 for symbol,snapshot in sorted(snapshots.items()):
  row=evaluate(scanner,symbol,snapshot,day,inputs.get('ratings',{}).get(symbol),gate,c,holidays,session_dates=calendar)
  row.update(version=version,signal_market_gate=deepcopy(gate),market_sma_tail=[r['close'] for r in index[-max(0,c.market_sma-1):]])
  if scanner=='tightBaseBreakout':row['setup_id']=ident(row['setup_id'],version)
  state['evaluations'][symbol]={k:v for k,v in row.items() if k!='source_candles'}
  old=state['setups'].get(row['setup_id'])
  if row['status']!='Qualified' or old and old['status']!='Waiting data':continue
  if now>=entry_due(row['scheduled_entry_date']):row.update(status='Expired',reason='Entry session already ended; no historical or late fill')
  elif not c.enabled or c.kill_switch:row.update(status='Rejected',reason='New paper entries disabled')
  elif any(p['symbol']==symbol for p in state['open_positions']):row.update(status='Rejected',reason='A position is already open for this symbol')
  else:
   contract=next((r for r in snapshot.get('contracts',[]) if r['expiry']>row['scheduled_entry_date'] and valid_contract(r)),None)
   row.update(entry_atr=atr(bars(inputs.get('futures',{}).get((contract or {}).get('instrument_key'),[]),day),c.atr_sessions) if scanner=='tightBaseBreakout' else None)
   if scanner=='tightBaseBreakout' and not row['entry_atr']:contract=None
   row.update(status='Armed' if contract else 'Waiting data',reason='Fresh ask entry in the next session’s 15:14–15:15 entry minute' if contract else 'Exact monthly contract / lot / tick missing',entry_contract=deepcopy(contract),armed_at=now.isoformat())
  state['setups'][row['setup_id']]=row
 state.update(updated_at=now.isoformat(),data_through=day,last_error=None)
 return state

def open_live(state,setup,contract,price,now,c,evidence,*,root=None,rolled_from=None):
 frozen=Settings(**setup['parameters']);tick=contract['tick_size'];scanner=setup.get('scanner_id',SCANNER)
 closing=cash_stop(setup)
 if setup.get('version') in (CANDLE_VERSION,trailing_stop.VERSION) and not valid_cash_stop(setup):raise ValueError('Verified qualifying cash candle low required')
 if closing:stop=None
 else:
  raw=price-frozen.chandelier_atr*setup['entry_atr'] if scanner=='tightBaseBreakout' else price*(1-frozen.hard_stop_pct/100)
  stop=round(math.floor(raw/tick+1e-9)*tick,8)
 p={'trade_id':ident(setup['setup_id'],contract['instrument_key']),'setup_id':setup['setup_id'],'scanner_id':scanner,'symbol':setup['symbol'],'sector':setup.get('sector'),
  'side':'LONG','direction':1,'status':'open','entry_at':now.isoformat(),'entry_observed_at':now.isoformat(),'entry_price':price,'root_entry_date':root or str(now.date()),
  'futures_contract':contract['contract'],'contract':deepcopy(contract),'futures_instrument_key':contract['instrument_key'],'futures_expiry':contract['expiry'],
  'lot_size':contract['lot_size'],'quantity':contract['lot_size'],'lots':1,'stop_price':stop,'initial_stop':stop,'highest_close':price,'atr':None,
  'last_processed_session':str(now.date()),'holding_sessions':0,'ema_below_closes':0,'parameters':setup['parameters'],'settings_version':setup['settings_version'],
  'entry_mode':setup.get('entry_mode'),'signal_at_entry':deepcopy(setup),'entry_quote':deepcopy(evidence),'entry_price_basis':evidence.get('basis','live_ask'),'execution_basis':'live_quote_paper',
  'version':setup.get('version') or (BASE_VERSION if scanner=='tightBaseBreakout' else LIVE_VERSION),'mode':'paper_only','rolled_from':rolled_from,'price_stale':False,'price_at':now.isoformat()}
 if closing:p.update(cash_stop_fields(setup,now))
 if setup.get('version')==trailing_stop.VERSION:p.update(trailing_stop.fields(setup,now))
 mark(p,price);state['open_positions'].append(p);state['events'].append({'id':ident(p['trade_id'],'opened'),'type':'opened','trade_id':p['trade_id'],'time':p['entry_at']})
 return p

def close_live(state,p,price,now,reason,evidence):
 mark(p,price);p.update(status='closed',exit_price=price,exit_at=now.isoformat(),exit_observed_at=now.isoformat(),exit_reason=reason,
  exit_quote=deepcopy(evidence),exit_price_basis=evidence.get('basis','live_bid'),exit_time_precision='quote',pending_exit_reason=None,price_stale=False,price_at=now.isoformat())
 state['equity']=round(state['equity']+p['net_pnl'],2);state['open_positions'].remove(p);state['closed_trades'].append(p)
 state['events'].append({'id':ident(p['trade_id'],'closed'),'type':'closed','trade_id':p['trade_id'],'time':p['exit_at']});resolved(state,p)

def live(state,quotes,now,c,*,holidays=(),calendar_ok=True):
 state=initialized(state,c);state.update(checked_at=now.isoformat(),live_checked_at=now.isoformat())
 from .reclaim import window, refresh
 for setup in state['setups'].values():
  if c.same_day_reclaim and setup.get('scanner_id')==SCANNER and setup.get('entry_mode')=='same_day_ema_reclaim' and setup.get('version')!=trailing_stop.VERSION and setup['status'] in {'Armed','Waiting data','Watching reclaim'}:
   setup.update(status='Superseded',reason='Unentered setup superseded by the versioned +2R cash ATR closing trail');resolved(state,setup)
 if c.same_day_reclaim and state.get('scanner_id',SCANNER)==SCANNER and calendar_ok and session_open(now,holidays):
  refresh(state,quotes,now,c,holidays=holidays)
 for setup in state['setups'].values():
  if setup['status'] in {'Armed','Watching reclaim'} and now>=window(setup)[1]:
   setup.update(status='Expired',reason='Entry window missed; no later or historical fill');resolved(state,setup)
   if setup.get('entry_mode')!='same_day_ema_reclaim' or setup.get('armed_at'):issue(state,'missed_entry',setup,setup['reason'],now)
 if not calendar_ok:
  state['last_error']='Verified exchange calendar unavailable; no automatic fills'
  for row in state['open_positions']:
   row['price_stale']=True;issue(state,'calendar',row,state['last_error'],now)
  for row in state['setups'].values():
   if row['status']=='Armed' and row['scheduled_entry_date']==str(now.date()):issue(state,'calendar',row,state['last_error'],now)
  return state
 for row in state['open_positions']+list(state['setups'].values()):resolved(state,row,'calendar')
 if state.get('last_error')=='Verified exchange calendar unavailable; no automatic fills':state['last_error']=None
 if not session_open(now,holidays):return state
 for p in list(state['open_positions']):
  frozen=Settings(**p['parameters'])
  if c.kill_switch:p.setdefault('pending_exit',{'reason':'admin_kill_switch','created_at':now.isoformat()})
  q=quotes.get(p['futures_instrument_key'],{});bid,error=quote_price(q,p['futures_instrument_key'],now,c)
  if p['futures_expiry']<str(now.date()):
   p['price_stale']=True;issue(state,'data',p,'Frozen contract has expired without an executable fill. Verify settlement in Admin Accounting Review; no current contract is substituted.',now);continue
  if error:
   p['price_stale']=True;issue(state,'exit' if p.get('pending_exit') else 'quote',p,error,now);continue
  mark(p,bid);p.update(price_stale=False,price_at=q['quoted_at'],last_quote=deepcopy(q));resolved(state,p,'quote')
  if not cash_stop(p) and p.get('stop_price') is not None and bid<=p['stop_price']:p.setdefault('pending_exit',{'reason':'protective_stop','created_at':now.isoformat()})
  if c.kill_switch:p.setdefault('pending_exit',{'reason':'admin_kill_switch','created_at':now.isoformat()})
  if p.get('pending_exit'):
   price,error=quote_price(q,p['futures_instrument_key'],now,c,quantity=p['quantity'])
   if error:p['pending_exit_reason']=error;issue(state,'exit',p,error,now);continue
   close_live(state,p,price,now,p['pending_exit']['reason'],{'basis':'live_bid',**deepcopy(q)});continue
  if p.get('rollover_due'):
   target=p.get('rollover_contract');newq=quotes.get((target or {}).get('instrument_key'),{})
   ask,error=quote_price(newq,(target or {}).get('instrument_key'),now,c,buy=True,quantity=(target or {}).get('lot_size',0))
   sale,old_error=quote_price(q,p['futures_instrument_key'],now,c,quantity=p['quantity'])
   if not target or error or old_error:issue(state,'rollover',p,'Rollover requires simultaneous fresh old-contract bid and exact successor ask with whole-lot depth; no candle fill',now);continue
   setup=deepcopy(p['signal_at_entry']);setup.update(setup_id=ident(p['setup_id'],'roll',target['instrument_key']),entry_contract=target)
   # Verify capacity for replacement before touching the old position.
   projected=state['equity']+sum(x.get('net_pnl',0) for x in state['open_positions']);used=sum(x['entry_price']*x['quantity']*x['parameters']['estimated_margin_pct']/100 for x in state['open_positions'] if x is not p)
   if used+ask*target['lot_size']*frozen.estimated_margin_pct/100>max(0,projected)*frozen.margin_budget_pct/100:
    issue(state,'rollover',p,'Successor lot exceeds available estimated margin; no rollover fill',now);continue
   state['setups'][setup['setup_id']]=setup
   close_live(state,p,sale,now,'rollover',{'basis':'live_bid',**deepcopy(q)})
   new=open_live(state,setup,target,ask,now,c,{'basis':'live_ask',**deepcopy(newq)},root=p['root_entry_date'],rolled_from=p['trade_id'])
   new.update(holding_sessions=p.get('holding_sessions',0),ema_below_closes=p.get('ema_below_closes',0))
   if cash_stop(p):
    new.update(cash_stop_fields(p,now),last_candle_stop_session=p['last_candle_stop_session'])
    if trailing_stop.active(p):
     new.update(trailing_stop.carry(p));setup.update(status='Entered',reason='Verified rollover fill; original cash ATR trail preserved')
   else:new['stop_price']=round(max(target['tick_size'],math.floor((p['stop_price']+ask-sale)/target['tick_size'])*target['tick_size']),8)
 pending=sorted((s for s in state['setups'].values() if s['status']=='Armed'),key=lambda s:(s['scheduled_entry_date'],-s['rs_rating'],s['symbol']))
 for setup in pending:
  start,due=window(setup);frozen=Settings(**setup['parameters'])
  if not start<=now<due:continue
  if not c.enabled or c.kill_switch:setup.update(status='Rejected',reason='New entries disabled');resolved(state,setup);continue
  if any(p['symbol']==setup['symbol'] for p in state['open_positions']):setup.update(status='Rejected',reason='A position is already open');continue
  if len(state['open_positions'])>=c.max_positions:setup.update(status='Rejected',reason='Maximum positions open; entry consumed');resolved(state,setup);continue
  iq=quotes.get(INDEX,{});iv,error=quote_price(iq,INDEX,now,c,index=True);prior=setup.get('signal_market_gate',{}).get('average')
  if error or not prior:issue(state,'entry',setup,'Current Nifty 500 quote / frozen prior EMA unavailable; no entry fill',now);continue
  length=frozen.market_ema or frozen.market_sma
  if frozen.market_ema:provisional=prior+2/(length+1)*(iv-prior)
  else:
   tail=setup.get('market_sma_tail',[])
   if len(tail)!=length-1:issue(state,'entry',setup,'Frozen SMA history unavailable; no fill',now);continue
   provisional=(sum(tail)+iv)/length
  setup['entry_market_gate']={'label':f"{'EMA' if frozen.market_ema else 'SMA'}{length}",'provisional':True,'index_price':iv,'average':provisional,'quote':deepcopy(iq),'passed':iv>provisional,'checked_at':now.isoformat()}
  if iv<=provisional:setup.update(status='Rejected',reason='Final-minute live Nifty 500 market gate failed; entry consumed');resolved(state,setup);continue
  if setup.get('version') in (CANDLE_VERSION,trailing_stop.VERSION) and not valid_cash_stop(setup):issue(state,'entry',setup,'Qualifying cash candle low unavailable; no entry or percentage-stop fallback',now);continue
  contract=setup['entry_contract'];q=quotes.get(contract['instrument_key'],{});ask,error=quote_price(q,contract['instrument_key'],now,c,buy=True,quantity=contract['lot_size'])
  if error:issue(state,'entry',setup,error,now);continue
  value=state['equity']+sum(p.get('net_pnl',0) for p in state['open_positions']);used=sum(p['entry_price']*p['quantity']*p['parameters']['estimated_margin_pct']/100 for p in state['open_positions'])
  if used+ask*contract['lot_size']*frozen.estimated_margin_pct/100>max(0,value)*frozen.margin_budget_pct/100:setup.update(status='Rejected',reason='One lot exceeds estimated margin');resolved(state,setup);continue
  open_live(state,setup,contract,ask,now,c,{'basis':'live_ask',**deepcopy(q)});setup.update(status='Entered',reason='One lot filled at observed same-day reclaim ask' if setup.get('entry_mode')=='same_day_ema_reclaim' else 'One lot filled at observed final-minute ask');resolved(state,setup)
 state['updated_at']=now.isoformat();return state


def manual_fill(state,action_id,price,note,now,c,actor,request_id,*,index_price=None,holidays=(),calendar_ok=True):
 """Explicit current-price attestation; never accepts a supplied/backdated fill time."""
 state=initialized(state,c)
 if request_id in state['manual_fills']:
  old=state['manual_fills'][request_id]
  if old['action_id']!=action_id or old['price']!=price or old['actor']!=actor or old['note']!=note or old.get('index_price')!=index_price:raise ValueError('Save identifier already used for a different update')
  return state
 action=state['manual_actions'].get(action_id)
 if not action or action['status']!='pending':raise ValueError('This action is no longer pending. Refresh the strategy.')
 if not calendar_ok or not session_open(now,holidays):raise ValueError('Manual current-price updates require an open verified exchange session')
 if type(price) not in (int,float) or not math.isfinite(price) or not 0<price<=1e8:raise ValueError('Enter a positive current futures price')
 if not 3<=len(note.strip())<=1000:raise ValueError('Add a verification note (3–1,000 characters)')
 if action['kind'] not in {'entry','exit','quote'}:raise ValueError('This issue needs data repair or Admin Accounting Review; no late entry or historical fill is allowed')
 record=state['setups'].get(action['record_id']) if action['kind']=='entry' else next((p for p in state['open_positions'] if p['trade_id']==action['record_id']),None)
 if not record:raise ValueError('The setup / position is no longer available')
 contract=record.get('contract') or record.get('entry_contract')
 if contract['expiry']<str(now.date()):raise ValueError('Expired contracts require a verified settlement review, not a live-price replacement')
 evidence={'instrument_key':contract['instrument_key'],'bid':price,'ask':price,'ltp':price,'bid_qty':contract['lot_size'],'ask_qty':contract['lot_size'],
  'quoted_at':now.isoformat(),'basis':'manual_current_price','manual':True,'actor':actor,'note':note.strip(),'attested_at':now.isoformat(),'depth_basis':'user-attested one lot'}
 if action['kind']=='entry':
  if type(index_price) not in (int,float) or not math.isfinite(index_price) or index_price<=0:raise ValueError('Also enter the current Nifty 500 price for the provisional entry gate')
  from .reclaim import window
  start,due=window(record)
  if not start<=now<due:raise ValueError('The original entry window is closed; no late entry is permitted')
  if record.get('entry_mode')=='same_day_ema_reclaim':raise ValueError('Same-day reclaim entries require a fresh cash quote and automatic validation; manual price alone cannot confirm the reclaim')
  quotes={contract['instrument_key']:evidence,INDEX:{'instrument_key':INDEX,'quoted_at':now.isoformat(),'ltp':index_price,'basis':'manual_current_price','actor':actor}}
  result=live(state,quotes,now,c,holidays=holidays,calendar_ok=calendar_ok)
  filled=next((p for p in result['open_positions'] if p['setup_id']==record['setup_id']),None)
  if not filled:raise ValueError('Entry checks failed; no manual trade was created. Refresh the current gate and capacity.')
  state=result
 else:
  mark(record,price);record.update(price_at=now.isoformat(),price_stale=False,last_quote=evidence)
  reason=(record.get('pending_exit') or {}).get('reason')
  if action['kind']=='exit' and not reason:raise ValueError('There is no confirmed pending exit to fill')
  if not cash_stop(record) and record.get('stop_price') is not None and price<=record['stop_price']:reason=reason or 'protective_stop'
  if reason:close_live(state,record,price,now,reason,evidence)
  resolved(state,record,'quote')
 state['manual_actions'][action_id]['status']='resolved'
 state['manual_fills'][request_id]={'action_id':action_id,'actor':actor,'price':price,'index_price':index_price,'note':note.strip(),'at':now.isoformat(),'basis':'manual_current_price'}
 state.update(checked_at=now.isoformat(),updated_at=now.isoformat());return state
