"""Exact-contract execution evidence for Index v1/v2 futures paper comparisons.

The source stint's JSON snapshots are authoritative. The reporting mirror and
historical candle estimates never supply missing execution fills.
"""
from datetime import timedelta, timezone
from collections.abc import Mapping

from . import index_option_accounting as quotes

VERSION = 'index-futures-bbo-v1'
_UNSET = object()


def ledger(source):
    snapshot = source.get('entry_snapshot') or {}
    value = snapshot.get('futures_execution') or {}
    return value if isinstance(value, Mapping) else {}


def _whole(value):
    n = quotes.number(value)
    return int(n) if n is not None and n >= 0 and int(n) == n else None


def _proof_ok(proof, key, side, quantity, trigger, expiry):
    if not isinstance(proof, Mapping) or not trigger or not expiry:
        return False
    at = quotes.stamp(proof.get('observed_at'))
    fill_at = quotes.stamp(proof.get('fill_at')) or at
    return bool(at and fill_at and 0 <= (fill_at-trigger).total_seconds() <= quotes.MAX_AGE
                and 0 <= (fill_at-at).total_seconds() <= quotes.MAX_AGE
                and at.astimezone(quotes.IST).date() <= expiry
                and quotes._check(proof, key, proof.get('price'), at, side,
                                  quantity, version=VERSION))


def audit(source, recorded=None, *, now=None):
    """Return verified values without changing source or raw mirror records."""
    source = source or {}
    recorded = recorded or {}
    book = ledger(source)
    final_book = (source.get('exit_snapshot') or {}).get('futures_execution') or {}
    key = book.get('instrument_key')
    expiry = quotes.expiry_date(book.get('expiry'))
    lots, lot_size = _whole(source.get('lots')), _whole(book.get('lot_size'))
    quantity = (lots or 0) * (lot_size or 0)
    start, end = quotes.stamp(source.get('joined_at')), quotes.stamp(source.get('exited_at'))
    closed = not source.get('active', recorded.get('status') == 'Open')
    side = str(source.get('side') or recorded.get('side') or '').lower()
    opening, closing = ('buy', 'sell') if side == 'long' else ('sell', 'buy')
    costs = quotes.number(book.get('round_trip_cost_inr'))
    entry = book.get('entry')
    issues = []
    if book.get('version') != VERSION or not key or not expiry or not lot_size or not lots:
        issues.append('Frozen futures contract, expiry, own lot size or execution evidence is unavailable.')
    if side not in {'long', 'short'} or not start or not quotes.regular_session(start):
        issues.append('Index entry direction or regular-session timestamp is invalid.')
    if costs is None or costs < 0:
        issues.append('Frozen futures round-trip costs are unavailable.')
    if not _proof_ok(entry, key, opening, quantity, start, expiry):
        issues.append('Futures entry lacks a contemporaneous executable quote for the frozen contract.')
    entry_ok = not issues
    if closed and (not end or not start or end < start):
        issues.append('Index exit is missing or precedes entry.')

    t1_time = quotes.stamp(source.get('t1_hit_at'))
    t1_lots = _whole(source.get('t1_closed_lots') or 0)
    if t1_lots is None or t1_lots > (lots or 0) or (t1_lots and not t1_time):
        issues.append('Partial-exit quantity or timestamp is invalid.')
        t1_lots = 0
    if t1_time and (not start or t1_time < start or (end and t1_time > end)):
        issues.append('Partial-exit timestamp is outside the trade lifetime.')
    t1 = book.get('t1')
    final = final_book.get('final')
    # A one-lot/full-T1 close is one execution, not a second phantom fill.
    all_at_t1 = bool(lots and t1_lots == lots)
    if all_at_t1 and closed:
        t1 = final
    t1_ok = not t1_lots or _proof_ok(t1, key, closing, t1_lots * (lot_size or 0), t1_time, expiry)
    if t1_lots and not t1_ok:
        issues.append('Partial futures exit is unpriced; later prices cannot replace its fill.')
    remaining = max(0, (lots or 0) - t1_lots)
    exit_ok = closed and (all_at_t1 or _proof_ok(final, key, closing, remaining * (lot_size or 0), end, expiry))
    if closed and not exit_ok:
        issues.append('Final futures exit lacks contemporaneous execution evidence; live prices are excluded.')

    realized_ok = bool(entry_ok and closed and exit_ok and not issues)
    net, mark, mark_at = None, None, None
    ep = quotes.number(entry.get('price')) if entry_ok else None
    t1_price = quotes.number(t1.get('price')) if t1_lots and t1_ok else None
    xp = quotes.number(final.get('price')) if realized_ok else None
    direction = 1 if side == 'long' else -1
    if realized_ok:
        points = t1_lots * ((t1_price or 0)-ep) + remaining * ((xp or 0)-ep)
        net = round(points * direction * lot_size - costs, 2)
    elif entry_ok and not closed and not issues:
        current = book.get('mark')
        observed = quotes.stamp(current.get('observed_at')) if isinstance(current, Mapping) else None
        clock = quotes.stamp(now) if now is not None else quotes.observed_now()
        fresh = bool(observed and clock and 0 <= (clock-observed).total_seconds() <= quotes.MAX_AGE)
        if fresh and _proof_ok(current, key, closing, remaining * lot_size, observed, expiry):
            mark, mark_at = current['price'], current['observed_at']
            net = round((t1_lots * ((t1_price or 0)-ep) + remaining * (mark-ep)) * direction * lot_size - costs, 2)
        else:
            issues.append('Fresh executable futures mark unavailable; stored last prices are excluded.')
    status = 'verified' if realized_ok else 'entry_verified' if entry_ok and t1_ok and not closed else 'needs_review'
    return {
        'status': status, 'issues': issues, 'entry_verified': entry_ok,
        'realized_verified': realized_ok, 'net_pnl_inr': net,
        'contract': book.get('contract'), 'instrument_key': key,
        'expiry': book.get('expiry'), 'lot_size': lot_size,
        'entry_price': ep, 'entry_at': (entry.get('fill_at') or entry.get('observed_at')) if entry_ok else None,
        'exit_price': xp, 'exit_at': (final.get('fill_at') or final.get('observed_at')) if realized_ok else None,
        't1_price': t1_price, 'mark': mark, 'mark_at': mark_at, 'costs_inr': costs,
        'recorded_entry_price': quotes.number(recorded.get('futures_entry_price')),
        'recorded_exit_price': quotes.number(recorded.get('futures_exit_price')),
        'recorded_pnl_inr': quotes.number(recorded.get('futures_pnl_inr')),
    }


def open_shadow(symbol, side, lots, now, costs):
    """Resolve once at live entry, then freeze identity and executable price."""
    from .futures_dashboard import resolve_stock_future
    try:
        local = now.astimezone(quotes.IST)
        contract = resolve_stock_future(symbol, local.date(), after_expiry=local.date()-timedelta(days=1))
        if not contract:
            return {}
        from .index_futures_rollover import contract_state
        state = contract_state(contract, now)
        if state in {'unknown', 'expired'}:return {}
        if state == 'due':
            previous = quotes.expiry_date(contract.get('expiry'))
            old_key = contract.get('instrument_key')
            contract = resolve_stock_future(symbol, local.date(), after_expiry=previous)
            selected_expiry = quotes.expiry_date((contract or {}).get('expiry'))
            if not contract or not selected_expiry or selected_expiry<=previous or contract.get('instrument_key')==old_key:
                return {}
        lot_size = _whole(contract.get('lot_size'))
        if not lot_size:
            return {}
        proof = quotes.live_quote(contract['instrument_key'], 'buy' if side == 'long' else 'sell',
                                  lot_size * lots, now=now, version=VERSION)
        if not proof:
            return {}
        return {**contract, 'version': VERSION, 'entry': proof,
                'round_trip_cost_inr': costs}
    except Exception:
        return {}


def _capture(stint, lots, now):
    joined = stint.joined_at
    if joined and joined.tzinfo is None:joined = joined.replace(tzinfo=timezone.utc)  # ORM timestamps are stored in UTC.
    source = {'entry_snapshot': stint.entry_snapshot, 'joined_at': joined,
              'side': stint.side, 'lots': stint.lots, 'active': True}
    if not audit(source, now=now)['entry_verified'] or lots <= 0:
        return None
    book = ledger(source)
    expiry = quotes.expiry_date(book.get('expiry'))
    if not expiry or now.astimezone(quotes.IST).date() > expiry:
        return None
    return quotes.live_quote(book['instrument_key'], 'sell' if stint.side == 'long' else 'buy',
                             book['lot_size'] * lots, now=now, version=VERSION)


def capture_progress(stint, now, *, partial=False, proof=_UNSET):
    book = dict(ledger({'entry_snapshot': stint.entry_snapshot}))
    if not book:
        return
    lots = int(stint.t1_closed_lots or 0) if partial else max(0, int(stint.lots)-int(stint.t1_closed_lots or 0))
    if proof is _UNSET:proof = _capture(stint, lots, now)
    elif proof:
        # A partial target and the remaining mark use the same observed book,
        # with their own actual quantities. Displayed depth must cover each.
        proof={**proof,'quantity':lots*int(book.get('lot_size') or 0)}
        if not _proof_ok(proof,book.get('instrument_key'),'sell' if stint.side=='long' else 'buy',proof['quantity'],now,quotes.expiry_date(book.get('expiry'))):proof=None
    book['t1' if partial else 'mark'] = proof
    stint.entry_snapshot = {**(stint.entry_snapshot or {}), 'futures_execution': book}


def capture_exit(stint, now, *, historical=False, proof=_UNSET):
    t1_lots = int(stint.t1_closed_lots or 0)
    remaining = int(stint.lots)-t1_lots
    if proof is _UNSET:
        proof = None if historical else _capture(stint, remaining or int(stint.lots), now)
    # An orchestration preflight can supply the exact observation used to
    # close. Never download a second, potentially later execution price.
    if historical:proof=None
    book=ledger({'entry_snapshot':stint.entry_snapshot})
    quantity=(remaining or int(stint.lots))*int(book.get('lot_size') or 0)
    if proof and not _proof_ok(proof,book.get('instrument_key'),'sell' if stint.side=='long' else 'buy',quantity,now,quotes.expiry_date(book.get('expiry'))):
        proof=None
    stint.exit_snapshot = {**(stint.exit_snapshot or {}), 'futures_execution': {
        'version': VERSION, 'final': proof,
        'issue': None if proof else 'Exit unpriced; no historical or current substitute fill is permitted.'}}
