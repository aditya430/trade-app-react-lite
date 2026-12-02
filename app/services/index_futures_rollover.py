"""Index paper rollover: linked contract legs, each with its own live BBO.

Never rename an expired contract or reconstruct a missed rollover from candles.
The caller holds the Index lifecycle transaction lock across both leg writes.
"""
from copy import deepcopy
from datetime import timezone
from hashlib import sha256

from . import index_futures_accounting as futures
from . import index_option_accounting as quotes

VERSION = 'index-futures-roll-v1'


def contract_state(contract, now):
    from .ib_futures_rollover import state
    from .market_hours import saved_exchange_holidays
    return state({'futures_expiry': contract.get('expiry')}, now.astimezone(quotes.IST),
                 saved_exchange_holidays())


def review_issue(stint, now):
    book = futures.ledger({'entry_snapshot': stint.entry_snapshot})
    if not book:return None  # Legacy index-only stints retain their own rules.
    expiry = quotes.expiry_date(book.get('expiry'))
    if expiry and now.astimezone(quotes.IST).date() > expiry:
        return (f"{book.get('contract') or book.get('instrument_key')} expired on {expiry}. "
                'Rollover was missed; Admin accounting review is required. '
                'No later contract price or historical fill has been substituted.')
    joined = stint.joined_at
    if joined and joined.tzinfo is None:joined = joined.replace(tzinfo=timezone.utc)
    source = {'entry_snapshot': stint.entry_snapshot, 'joined_at': joined,
              'side': stint.side, 'lots': stint.lots, 'active': True}
    if not futures.audit(source, now=now)['entry_verified']:
        return 'Frozen futures entry evidence is incomplete; Admin accounting review is required.'
    return None


def register_contracts(stints, now):
    """Held contracts outrank broad analytical subscriptions, excluding expiry."""
    from .market_data_store import STORE
    from .fetcher import SYMBOL_TO_INSTRUMENT_KEY
    keys = set()
    today = now.astimezone(quotes.IST).date()
    for stint in stints:
        if not stint.active:continue
        book = futures.ledger({'entry_snapshot': stint.entry_snapshot})
        expiry = quotes.expiry_date(book.get('expiry'))
        if book.get('instrument_key') and expiry and expiry >= today:keys.add(book['instrument_key'])
        option_expiry = quotes.expiry_date(stint.option_expiry)
        if stint.option_instrument_key and option_expiry and option_expiry >= today:keys.add(stint.option_instrument_key)
        if expiry and expiry >= today and SYMBOL_TO_INSTRUMENT_KEY.get(stint.symbol_name):
            keys.add(SYMBOL_TO_INSTRUMENT_KEY[stint.symbol_name])
    if keys:STORE.demand(sorted(keys), consumer='index-held-contracts', priority=200)


def _option_shadow(child, expiry, spot, now):
    """Optional next-month comparison: only its exact observed ask can enter."""
    from .futures_dashboard import resolve_index_itm_option
    from .market_data_store import STORE
    try:
        contract = resolve_index_itm_option(child.symbol_name, child.side, spot,
            as_of=now.astimezone(quotes.IST).date(), expiry=expiry)
        key = (contract or {}).get('instrument_key')
        lot = futures._whole((contract or {}).get('lot_size'))
        if not key or not lot:return
        STORE.demand([key], consumer='index-option-rollover', priority=200)
        proof = quotes.cached_quote(key, 'buy', lot*int(child.lots), now=now)
        if not proof:return
        child.option_type = contract['option_side']
        child.option_strike = contract['strike']
        child.option_expiry = expiry.isoformat()
        child.option_instrument_key = key
        child.option_lot_size = lot
        child.option_entry_price = proof['price']
        child.option_entry_at = quotes.stamp(proof['observed_at'])
        child.option_status = 'open'
        child.entry_snapshot = {**child.entry_snapshot, 'option_quote_entry':proof}
    except Exception:
        # This comparison never makes the executable futures exit wait.
        return


def rollover_stint(db, stint, *, now, spot, index_quote, old_proof, snapshot):
    """Close/reopen remaining lots atomically; return the linked successor or issue."""
    from .futures_dashboard import resolve_stock_future
    from .pnf_index_stints import (_close_stint, INDEX_FUTURES_COST_PER_TRADE_INR,
                                  INDEX_OPTION_COST_PER_TRADE_INR)
    from .market_data_store import STORE
    from .market_hours import saved_exchange_holidays
    book = futures.ledger({'entry_snapshot': stint.entry_snapshot})
    expiry = quotes.expiry_date(book.get('expiry'))
    if contract_state(book, now) != 'due':return None, 'Rollover is outside its scheduled window.'
    if not quotes.regular_session(now) or now.astimezone(quotes.IST).date().isoformat() in saved_exchange_holidays():
        return None, 'Rollover waits for an exchange trading session.'
    lots = int(stint.remaining_lots or 0)
    if lots <= 0 or lots > int(stint.lots):return None, 'Remaining whole-lot quantity requires review.'
    contract = resolve_stock_future(stint.symbol_name, now.astimezone(quotes.IST).date(), after_expiry=expiry)
    new_expiry = quotes.expiry_date((contract or {}).get('expiry'))
    if (not contract or not new_expiry or new_expiry <= expiry or
            contract.get('instrument_key') == book.get('instrument_key') or
            not futures._whole(contract.get('lot_size'))):
        return None, 'Next listed futures contract or its lot size is unavailable; automatic retry pending.'
    STORE.demand([book['instrument_key'], contract['instrument_key']], consumer='index-rollover', priority=200)
    opening, closing = ('buy', 'sell') if stint.side == 'long' else ('sell', 'buy')
    incoming = quotes.live_quote(contract['instrument_key'], opening, contract['lot_size']*lots,
                                now=now, version=futures.VERSION)
    if not incoming:return None, 'Next futures contract needs a fresh executable bid/ask and depth; automatic retry pending.'
    checked = quotes.stamp(incoming.get('observed_at'))
    observed_spot = quotes.stamp(index_quote.get('execution_at')) or quotes.stamp(index_quote.get('quoted_at'))
    if (not checked or not observed_spot or not 0 <= (checked-observed_spot).total_seconds() <= quotes.MAX_AGE
            or checked.astimezone(quotes.IST).date() > expiry):
        return None, 'Rollover observations were not contemporaneous; automatic retry pending.'
    outgoing = {**(old_proof or {}), 'quantity': int(book['lot_size'])*lots, 'fill_at': checked.isoformat()}
    incoming = {**incoming, 'fill_at': checked.isoformat()}
    if (not futures._proof_ok(outgoing, book['instrument_key'], closing, int(book['lot_size'])*lots, checked, expiry)
            or not futures._proof_ok(incoming, contract['instrument_key'], opening, contract['lot_size']*lots, checked, new_expiry)):
        return None, 'Both exact rollover books must still have fresh executable depth; automatic retry pending.'

    # Keep the original strategy's spot levels and completed T1 state. Each
    # futures contract is a separate ledger leg with its own quantity and costs.
    snapshot_in = deepcopy(stint.entry_snapshot or {})
    lineage = snapshot_in.get('rollover') or {}
    roll = {'version': VERSION, 'previous_stint_id': stint.id,
            'root_stint_id': lineage.get('root_stint_id') or stint.id,
            'from_contract': book.get('contract'), 'to_contract': contract.get('contract'),
            'from_instrument_key': book['instrument_key'], 'to_instrument_key': contract['instrument_key'],
            'at': checked.isoformat()}
    fingerprint = sha256(f'{stint.id}|{contract["instrument_key"]}'.encode()).hexdigest()
    for key in ('pending_paper_exit', 'exit_monitor', 'option_quote_entry', 'rollover_issue'):
        snapshot_in.pop(key, None)
    snapshot_in.update(rollover=roll, paper_quote=index_quote, futures_execution={**contract,
        'version': futures.VERSION, 'entry': incoming, 'round_trip_cost_inr': INDEX_FUTURES_COST_PER_TRADE_INR},
        option_round_trip_cost_inr=INDEX_OPTION_COST_PER_TRADE_INR,
        strategy_entry_price=snapshot_in.get('strategy_entry_price') or float(stint.entry_price),
        lots=lots, lot_size=contract['lot_size'])
    child = type(stint)(symbol_name=stint.symbol_name, origin='live', source=stint.source, side=stint.side,
        signal_key=f'roll:{fingerprint}', entry_price=spot, lots=lots, lot_size=contract['lot_size'],
        remaining_lots=lots, t1_closed_lots=0, stop_price=stint.stop_price,
        target_1=stint.target_1, target_2=stint.target_2,
        t1_hit_at=checked if stint.t1_hit_at else None,
        joined_at=checked, last_seen_at=checked, entry_snapshot=snapshot_in,
        feature_snapshot=deepcopy(stint.feature_snapshot), ml_win_probability=stint.ml_win_probability,
        ml_probability_basis=stint.ml_probability_basis, active=True, option_status='unavailable')
    _option_shadow(child, new_expiry, spot, checked)
    # The comparison option is independent: never reuse its old premium/key.
    option = quotes.cached_quote(stint.option_instrument_key, 'sell',
        int(stint.option_lot_size or 0)*int(stint.lots), now=checked) if stint.option_instrument_key else None
    if not _close_stint(stint, price=spot, now=checked, reason='rollover', snapshot={**snapshot, 'rollover':roll},
                        cost_per_lot_inr=INDEX_FUTURES_COST_PER_TRADE_INR, futures_proof=outgoing, option_proof=option):
        return None, 'Rollover could not close its original leg.'
    db.add(child)
    db.flush()
    stint.exit_snapshot = {**stint.exit_snapshot, 'rollover':{**roll, 'next_stint_id':child.id}}
    return child, None
