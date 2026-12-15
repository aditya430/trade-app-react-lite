"""Monthly Momentum option paper books. Pure, replayable lifecycle; no broker orders."""
from __future__ import annotations

import copy
import math
from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo

IST = ZoneInfo('Asia/Kolkata')
SCANNERS = {}  # Lite only executes the unhedged buying book below.
STATE_KEY = 'monthly_momentum_options_v1'
from .unhedged_option_call import MONTHLY_BOOK,POSITION_LIMITS
# Internal book keys share the existing public scanner/permission and inputs.
ENTRY_BOOK_KEYS=(MONTHLY_BOOK,)
RETIRED_BOOK_KEYS=('monthlyOptionBuying',)
BOOK_KEYS=(*RETIRED_BOOK_KEYS,*ENTRY_BOOK_KEYS)


def number(value):
    try:
        n = float(value)
        return n if math.isfinite(n) else None
    except (ValueError, TypeError):
        return None


def trading_day(day, holidays):
    return day.weekday() < 5 and day.isoformat() not in holidays


def session_on_or_after(day, holidays):
    while not trading_day(day, holidays):
        day += timedelta(days=1)
    return day


def previous_session(day, holidays):
    day -= timedelta(days=1)
    while not trading_day(day, holidays):
        day -= timedelta(days=1)
    return day


# Monthly option buying exits on the close day at 11:00 IST, well before the
# closing rush; no new same-expiry entry from that time.
BUYING_CLOSE_TIME = time(11, 0)


def expiry_schedule(expiry, holidays):
    """Last Friday strictly before expiry; holidays close earlier, reopen Monday/later."""
    expiry = date.fromisoformat(str(expiry)[:10])
    friday = expiry - timedelta(days=(expiry.weekday() - 4) % 7 or 7)
    close = friday
    while not trading_day(close, holidays):
        close -= timedelta(days=1)
    reopen = session_on_or_after(friday + timedelta(days=3), holidays)
    return close, reopen


def fresh(quote, now):
    from app.services.paper_execution import fresh as checked
    return checked(quote, now, report=True)


def fill(quote, action, now, quantity=0, key=None,after=None):
    from app.services.paper_execution import price
    return price(quote, now, key=key, side='ask' if action == 'BUY' else 'bid', quantity=quantity,after=after)


def choose_support(zones, spot):
    choices = [z for z in zones if z.get('type') == 'support'
               and number(z.get('bottom')) and number(z.get('top'))
               and z['top'] < spot and z.get('strength', 0) >= 40]
    return max(choices, key=lambda z: z['top'], default=None)


def underlying_quote_reason(snapshot,now):
    from .paper_execution import timestamp
    at=timestamp(snapshot.get('quoted_at'));checked=timestamp(now)
    if number(snapshot.get('spot')) is None:return 'Stock price unavailable from the shared quote feed; retrying next scan'
    if at is None:return 'Stock quote has no provider timestamp; waiting for a verified current observation'
    if checked and at>checked:return 'Stock quote is future-dated relative to evaluation; no fill recorded'
    if checked and (at.date()!=checked.date() or (checked-at).total_seconds()>15):
        return f'Stock quote is {max(0,int((checked-at).total_seconds()))} seconds old (maximum 15); retrying next scan'
    return 'Waiting for a fresh stock quote'


def structure(symbol, mode, snapshot, expiry, now):
    """Use actual listed strikes; three strikes means three listed increments."""
    spot = number(snapshot.get('spot'))
    base = {'symbol': symbol, 'expiry': expiry, 'spot': spot, 'status': 'Pending',
            'lots': 1, 'side': 'SHORT PUT' if mode == 'monthlyOptionSelling' else 'BULL CALL SPREAD',
            'legs': [], 'eligibility_reason': snapshot.get('error') or 'Waiting for fresh stock/option quotes'}
    if snapshot.get('underlying_quote_valid') is False:return base
    if spot is None or not fresh(snapshot, now):return {**base,'eligibility_reason':underlying_quote_reason(snapshot,now)}
    if snapshot.get('entry_data_valid') is False:return base
    if not expiry:return {**base,'eligibility_reason':'Eligible monthly contract catalogue unavailable; waiting for listed expiry data'}
    contracts = [c for c in snapshot.get('contracts', []) if c['expiry'] == expiry]
    if mode == 'monthlyOptionSelling':
        zone = choose_support(snapshot.get('zones', []), spot)
        if zone is None:
            return {**base, 'eligibility_reason': 'No confirmed daily support zone below spot (minimum strength 40)'}
        base.update(support_bottom=zone['bottom'], support_top=zone['top'], support_strength=zone['strength'])
        puts = [c for c in contracts if c['option_type'] == 'PE' and c['strike'] < zone['bottom']]
        if not puts:
            return {**base, 'eligibility_reason': 'No listed PE strike strictly below the support zone'}
        plan = [(max(puts, key=lambda c: c['strike']), 'SELL')]
    else:
        calls = sorted([c for c in contracts if c['option_type'] == 'CE'], key=lambda c: c['strike'])
        if not calls:
            return base
        index = min(range(len(calls)), key=lambda i: (abs(calls[i]['strike'] - spot), calls[i]['strike']))
        if index + 3 >= len(calls):
            return {**base, 'eligibility_reason': 'Three listed call strikes above ATM are unavailable'}
        plan = [(calls[index], 'BUY'), (calls[index + 3], 'SELL')]
    legs = []
    for contract, action in plan:
        quote = snapshot.get('quotes', {}).get(contract['instrument_key'], {})
        premium = fill(quote, action, now, int(contract.get('lot_size') or 0), contract['instrument_key'])
        if premium is None or not contract.get('lot_size'):
            return {**base, 'eligibility_reason': 'Missing/stale bid-ask quote or contract lot size; no paper fill'}
        legs.append({**contract, 'side': action, 'entry_price': premium, 'ltp': quote.get('ltp'),
                     'entry_quote': copy.deepcopy(quote), 'quoted_at': quote['quoted_at'], 'quantity': int(contract['lot_size'])})
    if len({leg['quantity'] for leg in legs}) != 1:
        return {**base, 'eligibility_reason': 'Leg lot sizes differ; cannot create a matched spread'}
    debit = sum(leg['entry_price'] * (1 if leg['side'] == 'BUY' else -1) for leg in legs)
    if mode == 'monthlyOptionSelling' and not 0 < -debit < legs[0]['strike']:
        return {**base, 'eligibility_reason': 'Invalid put premium relative to strike'}
    if mode == 'monthlyOptionSelling' and -debit < legs[0]['strike'] * MIN_SELL_PREMIUM_PCT / 100:
        return {**base, 'eligibility_reason': f"Premium {-debit:g} below {MIN_SELL_PREMIUM_PCT:g}% of strike {legs[0]['strike']:g}; too little to decay"}
    if mode == 'monthlyOptionBuying' and not 0 < debit < legs[1]['strike'] - legs[0]['strike']:
        return {**base, 'eligibility_reason': 'Invalid spread debit relative to strike width'}
    base.update(status='Candidate', legs=legs, lot_size=legs[0]['quantity'], entry_price=round(abs(debit), 4),
                credit_points=round(-debit, 4) if debit < 0 else None,
                debit_points=round(debit, 4) if debit > 0 else None,
                short_strike=next(l['strike'] for l in legs if l['side'] == 'SELL'),
                long_strike=next((l['strike'] for l in legs if l['side'] == 'BUY'), None),
                strike_prices=' / '.join(f"{l['side']} {l['strike']:g} {l['option_type']} @ {l['entry_price']:g}" for l in legs),
                max_loss_inr=round((debit if debit > 0 else legs[0]['strike'] + debit) * legs[0]['quantity'], 2),
                eligibility_reason='Ready · quoted legs and contract lot size verified')
    return base


# Option selling books profit once more than this share of the premium is captured.
PROFIT_TARGET_PCT = 80.0
# A short put must collect at least this share of its strike, or it is not worth selling.
MIN_SELL_PREMIUM_PCT = 0.3


def _mark(position, snap, now):
    expiry=date.fromisoformat(position['expiry'])
    if now.date()>expiry:
        position.update(quote_status='Expired contract · accounting review required',quote_stale=True,
                        execution_issues=[{'reason':'Contract expired without a recorded executable exit; settlement or an audited correction is required'}])
        return None
    if not trading_day(now.date(),snap.get('holidays',set())) or not time(9,15)<=now.time().replace(tzinfo=None)<time(15,30):
        # Overnight marks remain useful for viewing, never for a new execution.
        return None
    pnl, exit_legs = 0.0, []
    issues=[]
    if not position.get('legs'):
        position.update(quote_status='Position details require accounting review',quote_stale=True,
                        execution_issues=[{'reason':'The saved position has no exact contract legs'}])
        return None
    for leg in position['legs']:
        q = snap.get('quotes', {}).get(leg['instrument_key'], {})
        action = 'SELL' if leg['side'] == 'BUY' else 'BUY'
        premium = fill(q, action, now, leg['quantity'],leg['instrument_key'],after=position.get('entry_at') or leg.get('entry_quote',{}).get('quoted_at'))
        if premium is None:
            issues.append({'instrument_key':leg['instrument_key'],'contract':leg.get('contract'),'side':action,
                           'quantity':leg['quantity'],'reason':q.get('_paper_price_issue') or 'Fresh executable bid/ask and full-lot depth unavailable'})
            continue
        change=round((premium-leg['entry_price'])*(1 if leg['side']=='BUY' else -1)*leg['quantity'],2)
        pnl+=change
        exit_legs.append({**leg,'ltp':q.get('ltp'),'pnl_inr':change,'exit_price':premium,
                          'exit_quote':copy.deepcopy(q),'exit_quoted_at':q['quoted_at']})
    if issues:
        # One missing leg cannot mix new leg valuations with an old total or
        # partially close a spread. Preserve the last complete observed mark.
        position.update(quote_status='Last observed mark · executable quote recovery pending',
                        quote_stale=True,execution_issues=issues)
        return None
    for leg,marked in zip(position['legs'],exit_legs):
        leg.update(ltp=marked['ltp'],pnl_inr=marked['pnl_inr'],mark_quoted_at=marked['exit_quoted_at'])
    position.pop('execution_issues',None)
    position.update(pnl_inr=round(pnl, 2), quote_status='Fresh', quote_stale=False, ltp_updated_at=now.isoformat())
    position['last_price'] = round(abs(sum(l['exit_price'] * (1 if l['side'] == 'BUY' else -1) for l in exit_legs)), 4)
    position['return_pct'] = round(pnl / (position['entry_price'] * position['lot_size']) * 100, 2)
    return exit_legs


def two_closes_below(position, daily, now, holidays):
    """Only completed consecutive exchange sessions since entry; no intraday close."""
    entry_day = date.fromisoformat(position['entry_at'][:10])
    completed = {str(b['date'])[:10]: float(b['close']) for b in daily
                 if entry_day <= date.fromisoformat(str(b['date'])[:10]) < now.date()}
    # Recover a missed confirmation after downtime, but execute only at a new live quote.
    return any(previous_session(date.fromisoformat(day), holidays).isoformat() in completed
               and completed[day] < position['short_strike']
               and completed[previous_session(date.fromisoformat(day), holidays).isoformat()] < position['short_strike']
               for day in completed)


def advance(state, snapshots, watchlist, now, holidays, *, monitor_only=False):
    """One atomic paper-ledger transition, fed validated market data by the adapter."""
    state = copy.deepcopy(state or {})
    stamp_field='monitored_at' if monitor_only else 'processed_at'
    if state.get(stamp_field, '') >= now.isoformat():
        return state
    state[stamp_field] = now.isoformat()
    if not monitor_only:state['source_watchlist'] = list(watchlist)
    from .option_buying_eligibility import load_ranking, annotation
    buying_ranking = load_ranking(now) if not monitor_only else {}
    day = now.date()
    active_session = trading_day(day, holidays) and time(9, 15) <= now.time().replace(tzinfo=None) < time(15, 30)
    entry_session = active_session and now.time().replace(tzinfo=None) < time(15, 15)
    for mode in (*SCANNERS,*RETIRED_BOOK_KEYS):
        if mode in RETIRED_BOOK_KEYS and mode not in state:continue
        from app.services.paper_execution import set_book
        set_book(mode)
        book = state.setdefault(mode, {'open_positions': [], 'closed_trades': [], 'used': [], 'rollovers': {}, 'events': []})
        candidates = []
        reset_symbols = set()
        for position in list(book['open_positions']):
            snap = snapshots.get(position['symbol'], {})
            exit_legs = _mark(position, snap, now)
            expiry = date.fromisoformat(position['expiry'])
            close_day, reopen_day = expiry_schedule(expiry, holidays)
            reason = position.get('pending_exit')
            if mode == 'monthlyOptionSelling':
                if day >= previous_session(expiry, holidays): reason = 'expiry_close'
                elif two_closes_below(position, snap.get('daily', []), now, holidays): reason = 'two_daily_closes_below_put_strike'
                elif exit_legs is not None and (position.get('return_pct') or 0) > PROFIT_TARGET_PCT:
                    reason = reason or 'premium_80pct_captured'
            else:
                if day > close_day or (day == close_day and now.time().replace(tzinfo=None) >= BUYING_CLOSE_TIME):
                    reason = 'expiry_friday_rollover'
                elif fresh(snap, now) and number(snap.get('spot')) is not None and snap['spot'] >= position['short_strike']:
                    reason = reason or 'sold_call_strike_breached'
            if reason:
                position['pending_exit'] = reason
                position.setdefault('exit_requested_at',now.isoformat())
            if not reason or not active_session or exit_legs is None:
                continue
            position.update(status='Closed', exit_at=now.isoformat(), exit_reason=reason, legs=exit_legs,
                            exit_price=position['last_price'])
            position.pop('pending_exit',None)
            book['closed_trades'].append(position)
            book['open_positions'].remove(position)
            book['events'].append({'event': 'exit', 'position_id': position['position_id'], 'at': now.isoformat(), 'reason': reason})
            if reason == 'premium_80pct_captured':
                # Profit booked: a fresh short put may be written on the same expiry.
                identity = f"{position['symbol']}:{position['expiry']}"
                book['used'] = [u for u in book['used'] if u != identity]
                reset_symbols.add(position['symbol'])
            if mode == 'monthlyOptionBuying':
                if reason == 'expiry_friday_rollover':
                    book['rollovers'][position['symbol']] = {'after_expiry': position['expiry'], 'reopen_on': reopen_day.isoformat()}
                    book['next_cycle'] = {'after_expiry': position['expiry'], 'reopen_on': reopen_day.isoformat()}
                else:
                    reset_symbols.add(position['symbol'])
                    book['rollovers'][position['symbol']] = {'same_expiry': position['expiry'], 'reopen_on': day.isoformat()}
        # Saved hedged books retain their frozen exits, but cannot reset or roll.
        if mode in RETIRED_BOOK_KEYS:
            book['watchlist']=[]
            continue
        if monitor_only:continue
        cycle = book.get('next_cycle') or {}
        if mode == 'monthlyOptionBuying' and cycle.get('reopen_on') == day.isoformat():
            for symbol in watchlist:
                if not any(p['symbol'] == symbol for p in book['open_positions']):
                    book['rollovers'].setdefault(symbol, dict(cycle))
        symbols = list(dict.fromkeys([*watchlist, *book['rollovers']]))
        for symbol in symbols:
            snap = snapshots.get(symbol, {})
            available = sorted({c['expiry'] for c in snap.get('contracts', []) if c['expiry'] > day.isoformat()})
            rollover = book['rollovers'].get(symbol)
            expiry = None
            schedule_ok = True
            if mode == 'monthlyOptionBuying' and rollover:
                if rollover.get('same_expiry'):
                    expiry = rollover['same_expiry']
                else:
                    expiry = next((e for e in available if e > rollover['after_expiry']), None)
                schedule_ok = day.isoformat() >= rollover['reopen_on']
            else:
                expiry = next((e for e in available if e[:7] == day.isoformat()[:7]), None)
                if mode == 'monthlyOptionBuying':
                    schedule_ok = day == session_on_or_after(day.replace(day=1), holidays)
            candidate = structure(symbol, mode, snap, expiry, now)
            if mode == 'monthlyOptionBuying':candidate.update(annotation(buying_ranking,symbol))
            if mode == 'monthlyOptionBuying' and expiry:
                close_day, reopen = expiry_schedule(expiry, holidays)
                candidate.update(scheduled_close=close_day.isoformat(), next_entry_on=reopen.isoformat())
                schedule_ok = schedule_ok and (day < close_day or (day == close_day and now.time().replace(tzinfo=None) < BUYING_CLOSE_TIME))
            identity = f'{symbol}:{expiry}'
            existing = next((p for p in book['open_positions'] if p['symbol'] == symbol), None)
            if existing:
                candidate.update(status='Open', eligibility_reason='Existing position is being monitored')
            elif symbol not in watchlist:
                candidate.update(status='Pending', eligibility_reason='Not in the current Monthly Momentum watchlist')
            elif not schedule_ok:
                candidate.update(status='Pending', eligibility_reason=f"Waiting for scheduled entry: {rollover['reopen_on']}" if rollover else 'Waiting for the first trading session of the month')
            elif mode == 'monthlyOptionSelling' and identity in book['used']:
                candidate.update(status='Closed for expiry', eligibility_reason='One selling position per stock per expiry; no re-entry')
            elif mode == 'monthlyOptionSelling' and expiry and day >= previous_session(date.fromisoformat(expiry), holidays):
                candidate.update(status='Pending', eligibility_reason='Expiry exit window; no new short put')
            elif not entry_session:
                candidate.update(status='Pending', eligibility_reason='Outside entry hours (09:15–15:15 IST)')
            elif candidate['status'] == 'Candidate':
                seq = len(book['closed_trades']) + len(book['open_positions']) + 1
                position = {**copy.deepcopy(candidate), 'position_id': f'{mode}:{symbol}:{expiry}:{seq}',
                            'status': 'Open', 'entry_at': now.isoformat(), 'pnl_inr': 0.0, 'fees_included': False,
                            'entry_reason': 'profit_target_reentry' if mode == 'monthlyOptionSelling' and symbol in reset_symbols else 'intraday_reset' if symbol in reset_symbols or (rollover or {}).get('same_expiry') else 'expiry_rollover' if rollover else 'monthly_entry'}
                book['open_positions'].append(position)
                book['used'].append(identity)
                book['rollovers'].pop(symbol, None)
                book['events'].append({'event': 'entry', 'position_id': position['position_id'], 'at': now.isoformat(), 'reason': position['entry_reason']})
                candidate.update(status='Open', eligibility_reason='Automatically logged in the paper ledger')
            candidates.append(candidate)
        book['watchlist'] = candidates
    from .monthly_unhedged_options import advance as unhedged_advance
    from app.services.paper_execution import set_book
    set_book('monthlyOptionBuying')
    state[MONTHLY_BOOK]=unhedged_advance(state.get(MONTHLY_BOOK),snapshots,watchlist,now,holidays,state.get('monthlyOptionBuying',{}),monitor_only=monitor_only,buying_ranking=buying_ranking)
    return state


def display_row(row):
    result = copy.deepcopy(row)
    result['premium_return_pct'] = row.get('return_pct')
    for leg in row.get('legs', []):
        prefix = 'buy' if leg['side'] == 'BUY' else 'sell'
        result.update({f'{prefix}_contract': leg.get('contract'), f'{prefix}_entry': leg['entry_price'],
                       f'{prefix}_ltp': leg.get('ltp'), f'{prefix}_exit': leg.get('exit_price'),
                       f'{prefix}_return_pct': round((leg['ltp'] / leg['entry_price'] - 1) * 100 * (1 if leg['side']=='BUY' else -1), 2) if leg.get('ltp') is not None and leg.get('entry_price') else None})
    return result


def _scan_window_open(now):
    current = (now or datetime.now(IST)).astimezone(IST)
    return current.weekday() < 5 and time(9, 15) <= current.time().replace(tzinfo=None) <= time(15, 45)


def payload(state, mode, now=None):
    now=(now or datetime.now(IST)).astimezone(IST)
    book = (state or {}).get(mode, {})
    opened, closed = [display_row(r) for r in book.get('open_positions', [])], [display_row(r) for r in book.get('closed_trades', [])]
    error = (state or {}).get('error')
    if error and not _scan_window_open(now):
        # A failure from the last session is history once scanning has stopped;
        # the next market-hours cycle clears it or reports a fresh error.
        checked = str((state or {}).get('checked_at') or '')[:16].replace('T', ' ')
        state = {**state, 'error': None}
        closed_message = f"Last scan{f' at {checked} IST' if checked else ''} failed ({error[:120]}); scanning resumes at the next market open"
    else:
        closed_message = None
    watchlist=[display_row(r) for r in book.get('watchlist', [])]
    from .paper_execution import in_session
    from .market_hours import saved_exchange_holidays
    active=in_session(now) and now.date().isoformat() not in saved_exchange_holidays()
    for row in opened:
        row['valuation_at']=row.get('ltp_updated_at') or row.get('entry_at')
        expired=str(row.get('expiry') or '')[:10]<now.date().isoformat()
        if expired:
            row.update(execution_status='reconciliation_required',exit_status='Expired · accounting review',
                       quote_status='Expired contract · saved valuation')
        elif not active:
            row.update(execution_status='queued' if row.get('pending_exit') else 'market_closed',
                       exit_status='Queued for next session' if row.get('pending_exit') else 'Market closed',
                       quote_status='Last observed price · market closed')
        else:
            from .paper_execution import timestamp
            at=timestamp(row.get('ltp_updated_at'))
            current=bool(at and 0<=(now-at).total_seconds()<=15 and not row.get('quote_stale'))
            row.update(execution_status='exit_pending' if row.get('pending_exit') else 'monitoring' if current else 'quote_recovery',
                       exit_status='Exit pending · retrying quotes' if row.get('pending_exit') else 'Monitoring',
                       quote_status='Current executable mark' if current else 'Last observed price · updating')
    if not active:
        for row in watchlist:
            if not row.get('legs') and any(term in str(row.get('eligibility_reason') or '').lower() for term in ('quote','stock price unavailable')):
                row['last_eligibility_reason']=row.get('eligibility_reason')
                row['eligibility_reason']='Market closed · fresh stock/option quotes will be checked next session'
    return {'status': 'blocked' if (state or {}).get('error') else 'ok' if state else 'not_started', 'scanner': mode, 'paper_only': True,
            'snapshot_updated_at': max(filter(None,[(state or {}).get('processed_at'),(state or {}).get('monitored_at')]),default=None), 'watchlist': watchlist,
            'rows': watchlist, 'holdings': opened, 'open_positions': opened,
            'closed_trades': closed, 'events': book.get('events', []),
            'open_pnl_inr': round(sum(p['pnl_inr'] for p in opened), 2) if all(p.get('pnl_inr') is not None for p in opened) else None,
            'closed_pnl_inr': round(sum(p.get('pnl_inr', 0) for p in closed), 2),
            **({'max_open_positions':POSITION_LIMITS[MONTHLY_BOOK]} if mode==MONTHLY_BOOK else {}),
            'market_session':'open' if active else 'closed',
            'execution_health':{'pending_exits':sum(bool(p.get('pending_exit')) for p in opened),
                'expired_positions':sum(p['execution_status']=='reconciliation_required' for p in opened),
                'quote_recovery':sum(p['execution_status'] in ('exit_pending','quote_recovery') for p in opened)},
            'message': (state or {}).get('error') or closed_message or 'Paper ledger · 1 lot per leg · executable bid/ask prices · P&L before fees · protective checks every 10 seconds during market hours'}
