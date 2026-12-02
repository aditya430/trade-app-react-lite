"""Timestamped exact-contract accounting for the Index PnF option comparison."""
from datetime import date,datetime,timezone
from math import isfinite
from zoneinfo import ZoneInfo
from .market_data_store import epoch

VERSION='index-option-bbo-v2'
IST=ZoneInfo('Asia/Kolkata')
MAX_AGE=15


def observed_now():return datetime.now(timezone.utc)


def number(value):
 try:
  n=float(value);return n if isfinite(n) else None
 except (TypeError,ValueError):return None


def stamp(value):
 if isinstance(value,datetime):return value.astimezone(timezone.utc) if value.tzinfo else None
 try:
  d=datetime.fromisoformat(str(value).replace('Z','+00:00'))
  return d.astimezone(timezone.utc) if d.tzinfo else None
 except (TypeError,ValueError):return None


def regular_session(value):
 local=value.astimezone(IST)
 return local.weekday()<5 and '09:15'<=local.strftime('%H:%M')<='15:30'


def expiry_date(value):
 try:return date.fromisoformat(str(value))
 except (TypeError,ValueError):return None


def evidence(key,node,side,quantity,now,*,version=VERSION):
 """BBO evidence only. No LTP, opposite-side or different-contract fallback."""
 observed=stamp(now);at=epoch(node.get('timestamp'))
 if side not in {'buy','sell'} or not quantity or quantity<=0 or int(quantity)!=quantity:return None
 token=node.get('instrument_token')
 if token and token!=key:return None
 if not observed or at is None or not 0<=observed.timestamp()-at<=MAX_AGE:return None
 local=datetime.fromtimestamp(at,IST)
 if local.date()!=observed.astimezone(IST).date() or not regular_session(local) or not regular_session(observed):return None
 book=node.get('depth') or {};buy=(book.get('buy') or [{}])[0];sell=(book.get('sell') or [{}])[0]
 bid,ask=number(buy.get('price')),number(sell.get('price'))
 if bid is None or ask is None or not 0<bid<=ask:return None
 levels=sell if side=='buy' else buy;depth=number(levels.get('quantity'))
 if not quantity or depth is None or depth<quantity:return None
 return {'version':version,'instrument_key':key,'side':side,'price':ask if side=='buy' else bid,
         'quote_at':datetime.fromtimestamp(at,timezone.utc).isoformat(),'observed_at':observed.isoformat(),
         'bid':bid,'ask':ask,'displayed_quantity':depth,'quantity':quantity}


def live_quote(key,side,quantity,*,now=None,version=VERSION):
 from .upstox_client import UpstoxClient
 try:
  requested=stamp(now) if now is not None else observed_now()
  if not requested or not regular_session(requested) or abs((observed_now()-requested).total_seconds())>MAX_AGE:return None
  client=UpstoxClient()
  client.execution_quote_requirements={key:{'side':side,'quantity':quantity}}
  from .monthly_options_data import _quotes
  q=_quotes(client,[key]).get(key,{'instrument_key':key})
  observed=observed_now()
  if not 0<=(observed-requested).total_seconds()<=MAX_AGE:return None
  from .paper_execution import price
  current=price(q,observed,key=key,side='ask' if side=='buy' else 'bid',quantity=quantity)
  node={'instrument_token':q.get('instrument_key'),'timestamp':q.get('quoted_at'),
        'depth':{'buy':[{'price':q.get('bid'),'quantity':q.get('bid_qty')}],
                 'sell':[{'price':q.get('ask'),'quantity':q.get('ask_qty')}]}}
  proof=evidence(key,node,side,quantity,observed,version=version) if current is not None else None
  if proof and q.get('source')=='manual_current_price':proof['manual_observation']=dict(q)
  if proof:proof['requested_at']=requested.isoformat()
  return proof
 except Exception:return None


def cached_quote(key,side,quantity,*,now=None,version=VERSION):
 """Optional comparison fills never wait for a broker request on a futures exit."""
 from .market_data_store import STORE
 from .monthly_options_data import quote_node
 from .paper_execution import observation,price
 try:
  requested=stamp(now) if now is not None else observed_now()
  observed=observed_now()
  if not requested or not 0<=(observed-requested).total_seconds()<=MAX_AGE:return None
  node=STORE.quote_nodes([key],max_age=MAX_AGE).get(key,{})
  q=observation({**quote_node(node),'instrument_key':key},observed,key=key)
  current=price(q,observed,key=key,side='ask' if side=='buy' else 'bid',quantity=quantity)
  if current is None:return None
  node={'instrument_token':key,'timestamp':q.get('quoted_at'),'depth':{
      'buy':[{'price':q.get('bid'),'quantity':q.get('bid_qty')}],
      'sell':[{'price':q.get('ask'),'quantity':q.get('ask_qty')}]}}
  proof=evidence(key,node,side,quantity,observed,version=version)
  if proof and q.get('source')=='manual_current_price':proof['manual_observation']=dict(q)
  return proof
 except Exception:return None


def _check(proof,key,price,at,side,quantity,*,version=VERSION):
 if not isinstance(proof,dict) or proof.get('version')!=version:return False
 observed=stamp(proof.get('observed_at'));quote=stamp(proof.get('quote_at'));event=stamp(at)
 if not all((observed,quote,event)):return False
 if not quantity or quantity<=0 or not regular_session(quote) or not regular_session(observed):return False
 if quote.astimezone(IST).date()!=observed.astimezone(IST).date():return False
 p=number(proof.get('price'));bid=number(proof.get('bid'));ask=number(proof.get('ask'))
 if p is None or bid is None or ask is None or not 0<bid<=ask or p!=(ask if side=='buy' else bid):return False
 return (proof.get('instrument_key')==key and proof.get('side')==side and
         number(price) is not None and abs(p-float(price))<.0001 and
         0<= (event-observed).total_seconds()<=2 and 0<=(observed-quote).total_seconds()<=MAX_AGE and
         number(proof.get('quantity'))==quantity and (number(proof.get('displayed_quantity')) or 0)>=quantity)


def audit(row):
 """Keep raw ledger values intact; only verified fills may enter reported P&L."""
 entry=row.get('entry_snapshot') or {};exit_=row.get('exit_snapshot') or {}
 key=row.get('option_instrument_key');ep=number(row.get('option_entry_price'));xp=number(row.get('option_exit_price'))
 start=stamp(row.get('joined_at'));end=stamp(row.get('exited_at'));oe=stamp(row.get('option_entry_at'));ox=stamp(row.get('option_exit_at'))
 quantity=(number(row.get('option_lot_size')) or 0)*(number(row.get('lots')) or 0)
 issues=[]
 closed=not row.get('active')
 expiry=expiry_date(row.get('option_expiry'))
 if not start or (closed and not end):issues.append('Recorded index entry or exit timestamp is unavailable.')
 if not expiry or row.get('option_type') not in {'CE','PE'} or not (number(row.get('option_strike')) or 0)>0:issues.append('Frozen strike, option type or exact expiry is unavailable.')
 if expiry and ((oe and oe.astimezone(IST).date()>expiry) or (ox and ox.astimezone(IST).date()>expiry)):issues.append('Recorded option fill is after contract expiry.')
 if start and end and end<start:issues.append('Index exit precedes entry; timestamps need review.')
 if start and not regular_session(start):issues.append('Recorded index entry is outside the regular session.')
 if oe and ox and ox<oe:issues.append('Option exit precedes option entry.')
 if start and oe and oe<start:issues.append('Option entry precedes the recorded index entry.')
 if start and oe and (oe-start).total_seconds()>MAX_AGE:issues.append('Option entry quote is not contemporaneous with the index entry.')
 if end and ox and ox<end:issues.append('Option exit precedes its recorded index exit trigger.')
 if end and ox and (ox-end).total_seconds()>MAX_AGE:issues.append('Option exit quote is not contemporaneous with the index exit trigger.')
 if oe and not regular_session(oe):issues.append('Recorded option entry is outside the regular session.')
 if not key or ep is None or ep<=0 or not quantity:issues.append('Exact option contract, entry or quantity was not recorded.')
 proof=entry.get('option_quote_entry')
 entry_ok=_check(proof,key,ep,row.get('option_entry_at'),'buy',quantity)
 if key and ep is not None and not entry_ok:issues.append('Entry has no verified contemporaneous ask/depth evidence.')
 entry_ok=entry_ok and not issues
 exit_ok=_check(exit_.get('option_quote_exit'),key,xp,row.get('option_exit_at'),'sell',quantity)
 if closed and not exit_ok:issues.append('Historical option exit is unpriced or lacks contemporaneous bid/depth evidence; live prices are excluded.')
 costs=number(entry.get('option_round_trip_cost_inr'))
 if (costs is None or costs<0) and entry_ok:issues.append('Frozen option costs are unavailable or invalid.')
 verified=entry_ok and (not closed or exit_ok) and not issues and costs is not None
 pnl=(xp-ep)*quantity-costs if verified and closed else None
 return {'status':'verified' if verified and closed else 'entry_verified' if verified else 'needs_review' if key or ep is not None else 'unavailable',
         'issues':issues,'entry_verified':entry_ok,'realized_verified':bool(verified and closed),'net_pnl_inr':round(pnl,2) if pnl is not None else None,
         'entry_price':ep,'exit_price':xp if verified and closed else None,'costs_inr':costs,
         'recorded_exit_price':xp,'recorded_pnl_inr':number(row.get('option_pnl_inr'))}


def contract_label(row):
 strike=number(row.get('option_strike'));expiry=row.get('option_expiry');side=row.get('option_type');symbol=row.get('symbol') or row.get('symbol_name')
 return f'{symbol} {expiry if expiry_date(expiry) else "expiry unrecorded"} {strike:g} {side}' if symbol and strike and side else None
