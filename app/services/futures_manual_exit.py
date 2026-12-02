"""Admin-entered exit corrections, independent of historical broker evidence."""
from decimal import Decimal, InvalidOperation
import uuid

from sqlalchemy import inspect, select, text
from app.db import SessionLocal
from app import models as m
from . import futures_revaluation as review
from . import index_option_accounting as q
from .runtime_state import _json_safe
from .accounting_write import accounting_write

CURRENT='futures_manual_exit:'
AUDIT='futures_exit_audit:'
REVIEWED='futures_reviewed:'
REVIEW_AUDIT='futures_review_audit:'


class Conflict(ValueError):pass


def current_key(task):return CURRENT+task['scanner']+':'+review.digest(task['id'])[:32]
def reviewed_key(task):return REVIEWED+task['scanner']+':'+review.digest([task['adapter'],task['id']])[:32]


def review_signature(raw):
    item=review.flatten(raw)
    keys=('side','entry_type','entry_trigger','entry_price','futures_entry_price','exit_price','futures_exit_price',
          'quantity','lots','lots_per_trade','lot_size','futures_lot_size','t1_closed_lots','t1_exit_price','futures_t1_exit_price',
          'entry_at','joined_at','exit_at','exited_at','futures_contract','contract','parameters')
    numeric={'entry_price','futures_entry_price','exit_price','futures_exit_price','quantity','lots','lots_per_trade',
             'lot_size','futures_lot_size','t1_closed_lots','t1_exit_price','futures_t1_exit_price'}
    return review.digest({key:q.number(item.get(key)) if key in numeric else item.get(key) for key in keys})


def correction_valid(raw,manual):
    return not manual.get('review_calculation') or manual.get('review_signature')==review_signature(raw)


def review_outcome(raw, task, candidate, stamp=None):
    manual=raw.get('_manual_exit')
    if manual and correction_valid(raw,manual):
        return {**manual,'reliability':'reviewed' if manual.get('review_calculation') else 'manual_corrected','review_status':'reviewed'}
    if stamp and stamp.get('record_version')==revision(raw):
        return {**candidate,'reliability':'reviewed','review_status':'reviewed',
                'reviewed_at':stamp['reviewed_at'],'reviewed_by':stamp['actor'],
                'reason':'Reviewed by an administrator; recorded prices retained. This is not quote verification.'+(' '+' '.join(stamp.get('calculation_issues') or []) if stamp.get('pnl_recalculation_status')=='unavailable' else '')}
    return {**candidate,'review_status':'reviewed' if candidate.get('applied') and candidate.get('reliability')=='quote_validated' else 'pending'}


def inventory(scanner=None,offset=0,limit=50,review_status='all'):
    strategies=['index003','futuresIndexPnf','futuresMomentum','fnoLeadership','breakoutScanner','ibrScanner',*review.STATES]
    if scanner and scanner not in strategies:raise ValueError('Unsupported futures strategy')
    if review_status not in {'pending','reviewed','all'}:raise ValueError('Unsupported review status')
    with SessionLocal() as db:
        tasks=review.enumerate_tasks(db,scanner=scanner,closed_only=True)
        control=db.get(m.AppRuntimeState,review.CONTROL)
        run_id=(control.payload or {}).get('run_id') if control else None
        keys=[review.result_key(run_id,task) for task in tasks] if run_id else []
        keys += [key for task in tasks for key in (reviewed_key(task),current_key(task))]
        results={row.key:row.payload for row in db.query(m.AppRuntimeState).filter(m.AppRuntimeState.key.in_(keys))} if keys else {}
        eligible=[]
        for task in tasks:
            candidate=results.get(review.result_key(run_id,task),{}) if run_id else {}
            manual=results.get(current_key(task));stamp=results.get(reviewed_key(task));raw=None
            # Most pending rows have never been reviewed. Classify those from
            # the small review records and load trade details only for the page.
            if stamp and not manual or manual and manual.get('review_calculation'):
                _,raw,_=review.read_task(db,task)
                if raw is None:continue
            outcome=review_outcome(raw or ({'_manual_exit':manual} if manual else {}),task,candidate,stamp)
            if review_status!='all' and outcome['review_status']!=review_status:continue
            eligible.append((task,raw,outcome))
        rows=[]
        for task,raw,outcome in eligible[offset:offset+limit]:
            if raw is None:_,raw,_=review.read_task(db,task)
            if raw is None:continue
            data=material(raw,task);item=data['item'];manual=raw.get('_manual_exit')
            recorded_pnl=next((q.number(item[k]) for k in ('futures_pnl_inr','net_pnl','net_pnl_inr','pnl_inr') if q.number(item.get(k)) is not None),None)
            pnl=manual['new_pnl_inr'] if manual and manual.get('new_pnl_inr') is not None else recorded_pnl
            rows.append({**task,'trade_id':task['id'],'symbol':data['symbol'],'contract':data['contract'],
                'entry_at':data['entry_at'],'exit_at':data['exit_at'],'entry_price':data['entry_price'],
                'current_exit_price':data['exit_price'],'current_pnl_inr':pnl,
                'new_exit_price':outcome.get('new_exit_price',data['exit_price']),
                'new_pnl_inr':outcome.get('new_pnl_inr'),'reliability':outcome.get('reliability','not_reviewed'),
                'reason':outcome.get('reason','Review the recorded price or run a historical re-evaluation.'),
                'review_status':outcome['review_status'],'reviewed_at':outcome.get('reviewed_at',outcome.get('checked_at')),
                'manual_exit_correction':manual,'expected_version':revision(raw)})
    return {'rows':rows,'total':len(eligible),'offset':offset,'limit':limit,'scanner':scanner,'strategies':strategies,'review_status':review_status}



def mark_reviewed(items, request_id, actor):
    """Accept recorded exits and recalculate arithmetic, never fetch a replacement fill."""
    uuid.UUID(request_id)
    if not 1<=len(items)<=200:raise ValueError('Select between 1 and 200 trades')
    fingerprint=review.digest(items)
    with accounting_write(SessionLocal) as db:
        if db.bind.dialect.name=='postgresql':db.execute(text('SELECT pg_advisory_xact_lock(hashtext(:key))'),{'key':REVIEW_AUDIT+request_id})
        prior=db.get(m.AppRuntimeState,REVIEW_AUDIT+request_id)
        if prior:
            if prior.payload['actor']!=actor or prior.payload['selection']!=fingerprint:raise Conflict('Review identifier already used for another selection')
            return prior.payload['result']
        checked=review.clock().isoformat();seen=set();calculated=0;unavailable=0
        for item in sorted(items,key=lambda r:(r['scanner'],r.get('adapter') or '',r['trade_id'])):
            task=resolve(db,item['scanner'],item['trade_id'],item.get('adapter'))
            identity=reviewed_key(task)
            if identity in seen:continue
            seen.add(identity)
            record,raw,state=review.read_task(db,task,lock=True)
            if raw is None:raise LookupError('Trade no longer available')
            if revision(raw)!=item['expected_version']:raise Conflict('A selected trade changed. Refresh the list before marking it reviewed.')
            data=material(raw,task)
            price=data['exit_price']
            net,cost,issues=calculate(data,price,task['scanner']) if price is not None and price>0 else (None,data['cost'],['Recorded exit price is missing; no replacement price is assumed.'])
            if net is not None:
                item_data=data['item']
                correction_id=str(uuid.uuid5(uuid.UUID(request_id),identity))
                summary={**task,'manual':True,'review_calculation':True,'correction_id':correction_id,'actor':actor,
                    'note':'Administrator accepted the recorded exit for P&L calculation. No quote verification is implied.',
                    'checked_at':checked,'request_trade_id':str(item['trade_id']),
                    'symbol':data['symbol'],'contract':data['contract'],'entry_at':data['entry_at'],'exit_at':data['exit_at'],
                    'display_id':str(item_data.get('stint_id') if task['adapter']=='index' else task['id']),
                    'old_exit_price':price,'new_exit_price':price,
                    'old_pnl_inr':next((q.number(item_data[k]) for k in ('futures_pnl_inr','net_pnl','net_pnl_inr','pnl_inr') if q.number(item_data.get(k)) is not None),None),
                    'new_pnl_inr':net,'new_costs_inr':cost,'verified_entry_price':data['entry_price'],'verified_lot_size':data['lot_size'],
                    'reliability':'reviewed','pnl_recalculation_status':'recalculated','applied':True,'basis':'Admin-reviewed recorded exit',
                    'review_signature':review_signature(raw),
                    'reason':'P&L recalculated from the recorded exit, entry, quantities and costs. Quote verification is unchanged.'+(' '+' '.join(issues) if issues else '')}
                _persist_correction(db,record,raw,state,task,data,summary)
                db.flush()
                _,raw,_=review.read_task(db,task)
                calculated+=1
            else:unavailable+=1
            value={**task,'calculation_issues':issues,'pnl_recalculation_status':'recalculated' if net is not None else 'unavailable','record_version':revision(raw),'reviewed_at':checked,'actor':actor,
                   'symbol':data['symbol'],'display_id':str(review.flatten(raw).get('stint_id') if task['adapter']=='index' else task['id'])}
            existing=db.get(m.AppRuntimeState,identity)
            if existing:existing.payload=value
            else:db.add(m.AppRuntimeState(key=identity,payload=value))
        result={'status':'ok','reviewed':len(seen),'calculated':calculated,'unavailable':unavailable,'reviewed_at':checked}
        db.add(m.AppRuntimeState(key=REVIEW_AUDIT+request_id,payload={'actor':actor,'selection':fingerprint,'result':result,'items':items}))
        control=db.get(m.AppRuntimeState,review.CONTROL,with_for_update=True)
        if control:control.payload={**control.payload,'revision':checked}
        else:db.add(m.AppRuntimeState(key=review.CONTROL,payload={'revision':checked}))
    return result


def resolve(db, scanner, trade_id, adapter=None):
    if scanner in review.STATES:
        task={'adapter':'state','id':str(trade_id),'scanner':scanner}
    elif scanner in {'index003','futuresIndexPnf'}:
        query=select(m.IndexPnfTrade).where(m.IndexPnfTrade.id==int(trade_id)) if adapter=='index' else select(m.IndexPnfTrade).where(m.IndexPnfTrade.stint_id==int(trade_id))
        row=db.scalar(query)
        expected='pnf_structural_no_target' if scanner=='futuresIndexPnf' else 'pnf_trigger'
        if not row or (row.source!=expected if scanner=='futuresIndexPnf' else row.source=='pnf_structural_no_target'):raise LookupError('Closed futures ledger record not found')
        task={'adapter':'index','id':str(row.id),'scanner':scanner}
    elif scanner=='futuresMomentum':
        row=db.get(m.FnoMomentumPositionLeg,str(trade_id)) if adapter!='monthly_legacy' else None
        if row:task={'adapter':'monthly','id':str(row.position_key),'scanner':scanner}
        elif str(trade_id).isdigit():task={'adapter':'monthly_legacy','id':str(trade_id),'scanner':scanner}
        else:raise LookupError('Monthly futures ledger record not found')
    elif scanner in review.TABLES and scanner!='index' and not scanner.startswith('monthly'):
        task={'adapter':scanner,'id':str(trade_id),'scanner':scanner}
    else:raise ValueError('Unsupported futures strategy')
    return task


def revision(raw):
    return review.digest({k:v for k,v in raw.items() if k not in {'updated_at','synced_at','last_seen_at','last_price','futures_last_price'}})


def material(raw,task):
    item=review.flatten(raw); prior=raw.get('_manual_exit') or {}
    index=task['adapter']=='index';monthly=task['adapter'].startswith('monthly')
    source=raw.get('_source_stint') or {}
    book=(source.get('entry_snapshot') or {}).get('futures_execution') or {}
    entry=q.number(book.get('entry',{}).get('price')) if book.get('entry') else None
    entry=entry if entry is not None else q.number(item.get('futures_entry_price') if index or monthly else item.get('entry_price'))
    exit_=q.number(item.get('futures_exit_price') if index or monthly else item.get('exit_price'))
    if prior.get('manual'):exit_=prior['new_exit_price']
    lot=q.number(book.get('lot_size') or (item.get('futures_lot_size') if index else item.get('lot_size')))
    lots=q.number(item.get('lots') or item.get('lots_per_trade'))
    quantity=q.number(item.get('quantity')) if not index else None
    quantity=quantity if quantity is not None else (lot*lots if lot and lots else None)
    cost=next((q.number(v) for v in (book.get('round_trip_cost_inr'),item.get('cost'),item.get('costs'),item.get('costs_inr')) if q.number(v) is not None),None)
    status=str(item.get('status') or ('Open' if item.get('active') else 'Closed')).lower()
    if item.get('origin') in {'research','backtest'}:raise ValueError('Research/backtest rows cannot be manually changed here')
    if task['scanner']=='fnoLeadership' and item.get('source')!='leadership_trend':raise ValueError('Not a futures trade')
    if status!='closed':raise ValueError('Only closed trades can have their exit price edited')
    return {'item':item,'book':book,'entry_price':entry,'exit_price':exit_,'lot_size':lot,'lots':lots,
            'quantity':quantity,'cost':cost,'symbol':item.get('symbol') or item.get('symbol_name'),
            'contract':book.get('contract') or item.get('futures_contract') or item.get('contract'),
            'entry_at':item.get('entry_at') or item.get('joined_at'),'exit_at':item.get('exit_at') or item.get('exited_at')}


def calculate(data, price, scanner):
    item=data['item'];entry=data['entry_price'];quantity=data['quantity'];cost=data['cost'];issues=[]
    side=str(item.get('side') or item.get('entry_type') or ('SHORT' if item.get('entry_trigger')=='breakdown' else 'LONG')).upper()
    direction=-1 if side in {'SHORT','SELL'} else 1
    if side not in {'LONG','SHORT','BUY','SELL'}:issues.append('Recorded trade direction is invalid; P&L remains unavailable.')
    if not entry or entry<=0 or not quantity or quantity<=0 or int(quantity)!=quantity:issues.append('Recorded entry price or quantity is missing; P&L cannot be recalculated.')
    count=q.number(item.get('t1_closed_lots') or 0)
    partial=int(count) if count is not None and count>=0 and int(count)==count else 0
    if count is None or count<0 or partial!=count:issues.append('Recorded partial quantity is invalid; net P&L is unavailable.')
    lots=data['lots'];lot=data['lot_size']
    partial_price=q.number(item.get('futures_t1_exit_price') if scanner in {'index003','futuresIndexPnf'} else item.get('t1_exit_price'))
    if not partial_price and data['book'].get('t1'):partial_price=q.number(data['book']['t1'].get('price'))
    if partial and (not lots or not lot or partial>lots or partial<lots and partial_price is None):
        issues.append('Earlier partial-fill price or quantity is missing; net P&L is unavailable.')
    if item.get('rollover_count') or item.get('roll_count') or item.get('realized_gross'):
        issues.append('Earlier rollover legs need separate reconciliation; total P&L remains unreliable.')
    if scanner in {'tightBaseBreakout','leaderPullback21','dailyTrendFutures','weeklyMomentum12m','panchak'} and entry and quantity:
        try:
            if scanner in {'tightBaseBreakout','leaderPullback21'}:from .leader_daily.engine import costs as fee
            elif scanner=='dailyTrendFutures':from .daily_trend.engine import trade_cost as fee
            elif scanner=='weeklyMomentum12m':from .weekly_momentum.engine import trade_cost as fee
            else:from .panchak.engine import _fee as fee
            cost=fee(item,price)
        except (KeyError,TypeError,ValueError):pass  # Retain explicitly recorded costs when frozen fee parameters are absent.
    if cost is None or cost<0:issues.append('Recorded costs are unavailable; no zero-cost P&L is assumed.')
    net=None
    if not issues:
        points=(partial*lot*((price if partial==lots else partial_price)-entry)+(lots-partial)*lot*(price-entry)) if partial else quantity*(price-entry)
        net=round(points*direction-cost,2)
    start,end=q.stamp(data['entry_at']),q.stamp(data['exit_at'])
    first=start.astimezone(q.IST).date() if start else q.expiry_date(data['entry_at'])
    last=end.astimezone(q.IST).date() if end else q.expiry_date(data['exit_at'])
    if not first or not last or last<first or (start and end and end<start) or (start and not q.regular_session(start)) or (end and not q.regular_session(end)):
        issues.append('Recorded trade times remain unverified or invalid.')
    if not data['contract']:issues.append('Exact futures contract label is unavailable.')
    return net,cost,issues


def load(scanner, trade_id, adapter=None):
    with SessionLocal() as db:
        task=resolve(db,scanner,trade_id,adapter);_,raw,_=review.read_task(db,task)
        if raw is None:raise LookupError('Trade no longer available')
        manual=db.get(m.AppRuntimeState,current_key(task))
        if manual and correction_valid(raw,manual.payload):raw['_manual_exit']=manual.payload
        data=material(raw,task)
    return {**task,'trade_id':task['id'],'expected_version':revision(raw),
            **{k:v for k,v in data.items() if k not in {'item','book'}},
            'previous_correction':raw.get('_manual_exit')}


def save(scanner, trade_id, adapter, price, note, expected_version, request_id, actor):
    try:
        amount=Decimal(str(price))
        if not amount.is_finite() or not 0<amount<=Decimal('99999999.9999') or amount.as_tuple().exponent < -4:raise ValueError()
        uuid.UUID(request_id)
    except (InvalidOperation,ValueError,TypeError):raise ValueError('Enter a positive exit price with at most four decimal places')
    note=note.strip()
    if not 1<=len(note)<=1000:raise ValueError('Add a correction note (up to 1,000 characters)')
    price=float(amount)
    with accounting_write(SessionLocal) as db:
        if db.bind.dialect.name=='postgresql':db.execute(text('SELECT pg_advisory_xact_lock(hashtext(:key))'),{'key':AUDIT+request_id})
        previous=db.get(m.AppRuntimeState,AUDIT+request_id)
        if previous:
            saved=previous.payload
            if saved['actor']!=actor or saved['scanner']!=scanner or saved.get('request_trade_id',saved['id'])!=str(trade_id) or saved['new_exit_price']!=price or saved['note']!=note:
                raise Conflict('This save identifier was already used for another correction')
            return {k:v for k,v in saved.items() if k!='original'}
        task=resolve(db,scanner,trade_id,adapter)
        record,raw,state=review.read_task(db,task,lock=True)
        if raw is None:raise LookupError('Trade no longer available')
        current=db.get(m.AppRuntimeState,current_key(task))
        if current and correction_valid(raw,current.payload):raw['_manual_exit']=current.payload
        if revision(raw)!=expected_version:raise Conflict('This trade changed while you were editing. Reload it before saving.')
        data=material(raw,task);net,cost,issues=calculate(data,price,scanner)
        item=data['item'];index=task['adapter']=='index'
        prior=raw.get('_manual_exit') or {}
        old_pnl=prior.get('new_pnl_inr') if prior.get('new_pnl_inr') is not None else next((q.number(item[k]) for k in ('futures_pnl_inr','net_pnl','net_pnl_inr','pnl_inr') if q.number(item.get(k)) is not None),None)
        summary={**task,'manual':True,'correction_id':request_id,'actor':actor,'note':note,'checked_at':review.clock().isoformat(),
            'request_trade_id':str(trade_id),
            'symbol':data['symbol'],'contract':data['contract'],'entry_at':data['entry_at'],'exit_at':data['exit_at'],
            'display_id':str(item.get('stint_id') if index else item.get('trade_id') or item.get('position_id') or task['id']),
            'old_exit_price':data['exit_price'],'old_pnl_inr':old_pnl,'new_exit_price':price,'new_pnl_inr':net,'new_costs_inr':cost,
            'verified_entry_price':data['entry_price'],'verified_lot_size':data['lot_size'],
            'reliability':'manual_corrected','pnl_recalculation_status':'unavailable' if issues else 'recalculated','applied':True,'basis':'User-entered correction',
            'reason':' '.join(issues) if issues else 'Manually corrected; P&L recalculated from recorded entry, quantity, fills and costs. Quote verification is unchanged.'}
        _persist_correction(db,record,raw,state,task,data,summary)
        control=db.get(m.AppRuntimeState,review.CONTROL,with_for_update=True)
        if control:control.payload={**control.payload,'revision':summary['checked_at']}
        else:db.add(m.AppRuntimeState(key=review.CONTROL,payload={'revision':summary['checked_at']}))
    return summary


def _persist_correction(db,record,raw,state,task,data,summary):
    scanner=task['scanner'];item=data['item'];index=task['adapter']=='index'
    price=summary['new_exit_price'];net=summary['new_pnl_inr'];request_id=summary['correction_id']
    current=db.get(m.AppRuntimeState,current_key(task))
    # If inputs are incomplete, the durable manual override still saves the
    # requested price, but never feeds a guessed net P&L into strategy capital.
    if net is not None:
        review.update_record(db,record,raw,state,task,{**summary,'run_id':'manual:'+request_id})
    if index:
        record.futures_exit_price=price
        source_model=m.PnfIndexStructuralStint if item.get('source')=='pnf_structural_no_target' else m.PnfIndexStint
        source=db.get(source_model,int(item['stint_id']),with_for_update=True) if inspect(db.connection()).has_table(source_model.__tablename__) else None
        if source:
            if source.active:raise ValueError('The source trade is still open; reload the closed-trade list.')
            source.exit_snapshot={**(source.exit_snapshot or {}),'futures_manual_exit':summary}
        if int(item.get('t1_closed_lots') or 0)==int(item.get('lots') or -1):record.futures_t1_exit_price=price
    elif task['adapter']=='state':
        target=next(p for p in state['closed_trades'] if str(p['trade_id'])==task['id'])
        target.update(exit_price=price,manual_exit_correction=summary)
        record.payload=state
        mirror_model={'tightBaseBreakout':m.LeaderDailyTrade,'leaderPullback21':m.LeaderDailyTrade,'dailyTrendFutures':m.DailyTrendTrade,'weeklyMomentum12m':m.WeeklyMomentumTrade,'srRejection':m.SrRejectionTrade}.get(scanner)
        mirror=db.get(mirror_model,task['id']) if mirror_model else None
        if mirror:
            if scanner in {'tightBaseBreakout','leaderPullback21'}:
                target={**target,'signal_at_entry':{**(mirror.payload or {}).get('signal_at_entry',{}),**target.get('signal_at_entry',{})}}
            mirror.payload=target
    elif task['adapter'].startswith('monthly'):
        if hasattr(record,'futures_exit_price'):record.futures_exit_price=price
        else:record.exit_price=price
        record.details={**(record.details or {}),'futures_exit_price':price,'manual_exit_correction':summary}
    else:
        record.exit_price=price;record.exit_snapshot={**(record.exit_snapshot or {}),'exit_price':price,'manual_exit_correction':summary}
    audit={**summary,'original':raw}
    db.add(m.AppRuntimeState(key=AUDIT+request_id,payload=_json_safe(audit)))
    if current:current.payload=_json_safe(summary)
    else:db.add(m.AppRuntimeState(key=current_key(task),payload=_json_safe(summary)))
