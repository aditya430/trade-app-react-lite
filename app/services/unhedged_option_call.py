"""Shared rules for the two independent ATM call premium-cycle books."""
from copy import deepcopy
from .paper_execution import fresh, positive, in_session, timestamp

LEGACY_VERSION='atm-ce-premium-50-stop-100-target-v1'
VERSION='atm-ce-two-entry-profit-lock-v2'
PREMIUM_VERSIONS=(LEGACY_VERSION,VERSION)
WEEKLY_BOOK='weeklyOptionBuyingUnhedged'
MONTHLY_BOOK='monthlyOptionBuyingUnhedged'
POSITION_LIMITS={MONTHLY_BOOK:10,WEEKLY_BOOK:5}


def atm_call(contracts,spot,expiry):
    if positive(spot) is None:return None
    calls=[c for c in contracts if c.get('expiry')==expiry and c.get('option_type')=='CE' and positive(c.get('strike'))]
    chosen=min(calls,key=lambda c:(abs(c['strike']-spot),c['strike'])) if calls else None
    size=positive((chosen or {}).get('lot_size'))
    return chosen if size and int(size)==size else None


def levels(entry,entry_number=1):
    if entry_number not in (1,2):raise ValueError('Only two entries per stock and expiry are allowed')
    stop,target,lock_trigger,lock_stop=(50.,100.,80.,30.) if entry_number==1 else (30.,50.,40.,10.)
    initial=round(entry*(1-stop/100),6)
    return dict(premium_stop=initial,initial_premium_stop=initial,premium_target=round(entry*(1+target/100),6),
                entry_number=entry_number,profit_lock_trigger=round(entry*(1+lock_trigger/100),6),
                profit_lock_stop=round(entry*(1+lock_stop/100),6),profit_lock_active=False,
                rule_version=VERSION,book_variant='unhedged',
                parameters={'stop_pct':stop,'target_pct':target,'profit_lock_trigger_pct':lock_trigger,
                            'profit_lock_stop_pct':lock_stop,'lots':1,'max_entries_per_stock_expiry':2,
                            'reentry':'target_only_same_expiry'})


def entry_plan(history,symbol,expiry,reset_id=None):
    """Count actual ledger entries across parent changes; never reset on restart."""
    matched={}
    for i,p in enumerate(history):
        if str(p.get('symbol','')).upper()==str(symbol).upper() and str(p.get('expiry'))[:10]==str(expiry)[:10]:
            matched[p.get('position_id') or p.get('trade_id') or f'legacy:{i}']=p
    if len(matched)>=2:return None,'Two entries already used for this stock and expiry; no third entry'
    if not matched:
        return (None,'Target re-entry has no matching completed first entry') if reset_id else (1,None)
    first_id,first=next(iter(matched.items()))
    if first_id!=reset_id or str(first.get('status','')).lower()!='closed' or first.get('exit_reason')!='PREMIUM_TARGET':
        return None,'Only the first target exit permits a second entry in the same expiry'
    return 2,None


def rules(book):
    return ['Unhedged: one ATM long CE per position, using the actual fresh ask. Existing positions keep their recorded rules.',
            'First entry: premium stop −50%, target +100%. Once the fresh option bid exceeds +80%, raise the stop to 30% above entry.',
            'Second entry: premium stop −30%, target +50%. Once the fresh option bid exceeds +40%, raise the stop to 10% above entry. Stops only tighten.',
            f'Maximum {POSITION_LIMITS[book]} open unhedged positions. At most two entries per stock and option expiry, even after restarts or parent changes; a new expiry starts a fresh sequence.',
            'Only a filled first target exit permits a second then-current ATM CE in the same expiry. Stops/manual exits do not permit re-entry. Fresh quotes and full-lot depth remain required; missing executable exit prices stay pending. Existing cost accounting is unchanged.']


def trigger(position,quote,now):
    """Premium thresholds use a fresh exact-contract bid, never a stock/old LTP."""
    if position.get('rule_version') not in PREMIUM_VERSIONS:return None
    key=position['legs'][0]['instrument_key']
    if not in_session(now) or not fresh(quote,now,key=key):return None
    entered=timestamp(position.get('entry_quote',position['legs'][0].get('entry_quote',{})).get('quoted_at'))
    if entered and timestamp(quote.get('quoted_at'))<entered:return None
    bid,ask=positive(quote.get('bid')),positive(quote.get('ask'))
    if bid is None or ask is None or bid>ask:return None
    if position.get('rule_version')==VERSION and bid>position['profit_lock_trigger']:
        position['premium_stop']=max(position['premium_stop'],position['profit_lock_stop'])
        if not position.get('profit_lock_active'):
            position.update(profit_lock_active=True,profit_lock_activated_at=quote['quoted_at'],profit_lock_bid=bid)
    if bid<=position['premium_stop']:return 'PREMIUM_STOP'
    if bid>=position['premium_target']:return 'PREMIUM_TARGET'
    return None


def alternatives(original, unhedged):
    book=deepcopy(unhedged)
    for field in ('watchlist','rows','holdings','open_positions','closed_trades','events'):
        if field in book:book[field]=[{**r,'book_variant':'unhedged'} for r in book[field]]
    legacy=deepcopy(original)
    for field in ('watchlist','rows','holdings','open_positions','closed_trades','events'):
        if field in legacy:legacy[field]=[{**r,'book_variant':'original'} for r in legacy[field]]
    # Historical books stay addressable; active lists never include retired entries.
    return {**book,'books':{'unhedged':deepcopy(book),'original':legacy},'default_variant':'unhedged'}
