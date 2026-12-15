"""Passive candidate/chart readers. No provider clients, jobs, fills or workers."""
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo
import hashlib
import json
import math
import threading

from sqlalchemy import select, text
from app.db import SessionLocal
from app.models import AppRuntimeState, StrategyReadModel
from .strategy_catalog import STRATEGIES, BY_ID
from .app_auth import can_access_scanner
from .terminal_columns import NATIVE_FIELDS,ALL_NATIVE_FIELDS,pnf_display_fields

RS_PREFIX = 'rs-strength-v1:'
_INDEX_LOCK = threading.Lock()
_INDEX_SOURCE = None
_INDEX = None


def passive_instruments():
    """One small equity/futures index per saved master version; never warm it."""
    from .instrument_master import _stored_snapshot
    global _INDEX_SOURCE, _INDEX
    rows = _stored_snapshot(warm=False).get('rows') or ()
    with _INDEX_LOCK:
        if _INDEX is not None and _INDEX_SOURCE is rows:
            return _INDEX
        cash, futures, keys = {}, {}, {}
        for row in rows:
            if row.get('segment') == 'NSE_EQ':
                cash[row.get('trading_symbol')] = row
                keys[row.get('instrument_key')] = row
            elif row.get('segment') == 'NSE_FO' and row.get('instrument_type') in ('FUT','FUTSTK'):
                futures.setdefault(row.get('underlying_symbol') or row.get('asset_symbol'), []).append(row)
                keys[row.get('instrument_key')] = row
        _INDEX_SOURCE, _INDEX = rows, (cash, futures, keys)
        return _INDEX
FIELDS = {
    'symbol': ('symbol', 'Symbol'), 'side': ('side', 'direction', 'signal'),
    'setup': ('setup', 'setup_name', 'pattern', 'profile', 'entry_trigger'),
    'eligibility': ('eligibility', 'eligibility_status', 'status', 'Status', 'state'),
    'reason': ('eligibility_reason', 'decision_reason', 'excluded_reason', 'reason', 'decision'),
    'signal_at': ('signal_at', 'signal_time', 'signal_date', 'detected_at', 'setup_date', 'date'),
    'entry': ('futures_trigger', 'cash_trigger', 'trigger', 'entry_trigger', 'entry_trigger_price', 'breakout_level', 'planned_entry', 'entry_level', 'Pivot'),
    'stop': ('futures_stop', 'futures_stop_price', 'cash_stop', 'cash_stop_price', 'planned_stop', 'stop_price', 'stop'),
    'target': ('futures_target', 'futures_target_1', 'futures_target_2r', 'cash_target', 'cash_target_price', 'planned_target', 'target_1', 'target_2r', 'target_price', 'target'),
    'rs_rating': ('rs_rating',),
    'price': ('price', 'Price', 'close', 'weekly_close', 'last_price', 'ltp'),
    'change_pct': ('change_pct', 'daily_change_pct'), 'rank': ('rank', 'Rank'),
    'score': ('score','Score'), 'weekly_close': ('weekly_close',), 'daily_ema50': ('daily_ema50','ema50'),
    'company': ('company', 'company_name', 'name'),
    'sector': ('sector',), 'industry': ('industry',),
    'contract': ('futures_contract', 'contract_name', 'contract'),
    'instrument_key': ('futures_instrument_key', 'instrument_key'),
}


def legacy_sources(user):
    rows = [dict(id=r['id'], name=r['name'], group=r['workspace'],
                 chart_instrument=r['chart_instrument'], chart_timeframe=r['chart_timeframe'])
            for r in STRATEGIES if r['workspace'] in ('cash', 'futures') and can_access_scanner(user, r['id'])]
    return rows


def allowed_sources(user):
    from .terminal_catalog import allowed
    return allowed(user)


def source_for(user, source):
    # Keep old analytical chart/results links valid without exposing duplicate
    # cards. Research still reads its original catalogue and book endpoints.
    return next((r for r in allowed_sources(user) if r['id']==source),None) or next(
        (r for r in legacy_sources(user) if r['id']==source),None)


def scalar(value):
    if isinstance(value, (str, bool)) or value is None:
        return value[:600] if isinstance(value, str) else value
    if isinstance(value, (int, float)) and math.isfinite(value):
        return value
    return None


def candidate(row, source, index):
    # Explicit allowlist: no fills, portfolio P&L, trade IDs or hidden execution data.
    result = {key: next((scalar(row.get(name)) for name in names if scalar(row.get(name)) is not None), None)
              for key, names in FIELDS.items()}
    if not isinstance(result['symbol'], str) or not result['symbol'].strip():
        return None
    if result['eligibility'] is None and isinstance(row.get('eligible'), bool):
        result['eligibility'] = 'Eligible' if row['eligible'] else 'Not eligible'
    if result['reason'] is None and isinstance(row.get('eligibility_reasons'), list):
        result['reason'] = '; '.join(str(v) for v in row['eligibility_reasons'] if isinstance(v, str))[:600] or None
    basis = row.get('signal_instrument') or BY_ID.get(source, {}).get('signal_instrument') or 'cash'
    result['level_basis'] = {}
    for key in ('entry','stop','target'):
        field = next((name for name in FIELDS[key] if scalar(row.get(name)) is not None), '')
        result['level_basis'][key] = 'futures' if field.startswith('futures_') else 'cash' if field.startswith('cash_') else basis
    for name in ('contract', 'entry_contract', 'selected_contract'):
        contract = row.get(name)
        if isinstance(contract, dict):
            result['contract'] = result['contract'] or scalar(contract.get('contract') or contract.get('trading_symbol'))
            result['instrument_key'] = result['instrument_key'] or scalar(contract.get('instrument_key'))
    identity = str(row.get('setup_id') or row.get('signal_key') or result['signal_at'] or index)
    result['id'] = hashlib.sha256(f"{source}:{result['symbol']}:{identity}:{result['side']}:{result['setup']}:{result['instrument_key']}".encode()).hexdigest()[:24]
    result['source_id'] = source
    if source == 'vcp':
        result['watchlist'] = {key:scalar(row.get(key)) for key in VCP_FIELDS if key in row}
    if source in {'tightBaseBreakout','leaderPullback21','breakoutScanner','flagPole','high52Breakout','athBreakout','emaScanner'}:
        result['watchlist']={key:scalar(row.get(key)) for key in NATIVE_FIELDS[source] if key in row}
        if source=='breakoutScanner':result['watchlist'].update(pnf_display_fields(row))
        if source=='leaderPullback21' and isinstance(row.get('touch_dates'),list):
            result['watchlist']['touch_dates']=', '.join(value[:10] for value in row['touch_dates'] if isinstance(value,str))[:600] or None
    if source == 'ibrScanner':
        result['watchlist']={key:scalar(row.get(key)) for key in IB_FIELDS if key in row}
        aliases={'child_date':('child_date','inside_date','setup_date'),'child_open':('child_open','inside_open'),
                 'child_high':('child_high','inside_high','stop_short'),'child_low':('child_low','inside_low','stop_long'),
                 'child_close':('child_close','inside_close')}
        for key,names in aliases.items():
            result['watchlist'][key]=next((scalar(row.get(name)) for name in names if scalar(row.get(name)) is not None),None)
        if isinstance(row.get('inside_dates'),list):
            result['watchlist']['inside_dates']=', '.join(str(value)[:10] for value in row['inside_dates'] if isinstance(value,str))[:600]
    return result


def rs_record(db):
    # Ratings are a saved cross-universe analytical field, not a new ranking run.
    today = datetime.now(timezone.utc).astimezone(ZoneInfo('Asia/Kolkata')).date().isoformat()
    return db.execute(select(AppRuntimeState.key, AppRuntimeState.updated_at)
        .where(AppRuntimeState.key.startswith(RS_PREFIX), AppRuntimeState.key <= RS_PREFIX+today)
        .order_by(AppRuntimeState.key.desc()).limit(1)).first()


def number(value):
    try:
        value = float(value) if value is not None and not isinstance(value, bool) else None
        return value if value is not None and math.isfinite(value) else None
    except (ValueError, TypeError):
        return None


def enrich_rating(row, ratings, as_of):
    symbol = str(row['symbol']).upper()
    rating = number(ratings.get(symbol)) if symbol in ratings else number(row.get('rs_rating'))
    return {**row, 'rs_rating': rating if rating is not None and 1 <= rating <= 99 else None,
            'rs_as_of': as_of if symbol in ratings else None}


VCP_FIELDS = ('VCP score','Status','Pivot','Distance to pivot %','RVOL','ATR %','5d range %','10d range %','20d range %',
    'EMA trend','Weekly trend','Weekly SMA-40 rising','50-week range position %','Entry reference','Set','DMA value','DMA exit rule','Volume','Data through')
IB_FIELDS=('mother_date','mother_open','mother_high','mother_low','mother_close','setup_date','child_date',
    'child_open','child_high','child_low','child_close','inside_date','inside_open','inside_high','inside_low','inside_close',
    'inside_dates','nested_count','data_through','setup_basis','side','futures_contract',
    'entry_trigger_long','entry_trigger_short','entry_trigger','stop_price','stop_long','stop_short','risk_pct',
    'rsi_at_entry','rvol_at_entry','rvol_tod_at_entry','lots_per_trade','lot_size')
CARD_FIELDS = {'id','source_id','symbol','rs_rating','rs_as_of','price','change_pct','rank','score','weekly_close','daily_ema50','watchlist','sector','industry','company','contract','instrument_key','signal_at','stock_type'}
CARD_SOURCE_FIELDS = sorted({name for field in CARD_FIELDS for name in FIELDS.get(field, ())} |
                           {'setup_id','signal_key','entry_contract','selected_contract','price_date'} | set(VCP_FIELDS) | set(IB_FIELDS) | ALL_NATIVE_FIELDS)


TIGHT_BASE_CHECKS=('history','rs','market','trend','near_high','base','breakout','volume','extension')
PULLBACK_CHECKS=('history','rs','market','trend','near_high','rising_averages','touch','reclaim')


def card_pages(db, ids, query, offsets, limit, sizes=None, symbols=None, fields=None,*,ratings=None,minimum_rs=0,rs_above=None,unique_symbols=False,qualified_base_only=False,include_members=False,ema_period=0,ema_state='all',row_symbols=None):
    """Filter saved pattern checks before counts/paging; never evaluate or read books."""
    from .ema_screener import RULE_VERSION as EMA_RULES
    from .terminal_rankings import saved_rating
    membership=",jsonb_agg(DISTINCT upper(btrim(COALESCE(c.value->>'symbol',c.value->>'Symbol')))) AS members" if include_members else ''
    rows = db.execute(text(f"""
        WITH raw AS (
            SELECT s.strategy_id, e.value, e.n,
                   CASE WHEN s.strategy_id='emaScanner' AND jsonb_typeof(e.value->'signal_order')='number'
                       THEN (e.value->>'signal_order')::numeric END AS recent_order,
                   row_number() OVER (PARTITION BY s.strategy_id,upper(btrim(COALESCE(e.value->>'symbol',e.value->>'Symbol'))) ORDER BY e.n) AS occurrence,
                   COALESCE((CAST(:ratings AS jsonb)->>upper(btrim(COALESCE(e.value->>'symbol',e.value->>'Symbol'))))::double precision,
                       {saved_rating()}) AS rating
            FROM strategy_read_models s
            CROSS JOIN LATERAL jsonb_array_elements(CASE WHEN jsonb_typeof(s.watchlist_rows::jsonb)='array' THEN s.watchlist_rows::jsonb ELSE '[]'::jsonb END) WITH ORDINALITY AS e(value,n)
            WHERE s.strategy_id = ANY(:ids) AND jsonb_typeof(e.value) = 'object'
              AND jsonb_typeof(COALESCE(NULLIF(e.value->'symbol','null'::jsonb),e.value->'Symbol')) = 'string'
              AND btrim(COALESCE(e.value->>'symbol',e.value->>'Symbol','')) <> ''
              AND (:all_symbols OR upper(btrim(COALESCE(e.value->>'symbol',e.value->>'Symbol'))) = ANY(:symbols))
              AND strpos(upper(COALESCE(e.value->>'symbol',e.value->>'Symbol','')),upper(:query)) > 0
              AND (s.strategy_id!='emaScanner' OR (e.value->>'ema_rules_version'=:ema_rules AND EXISTS (
                  SELECT 1 FROM jsonb_each(CASE WHEN jsonb_typeof(e.value->'ema_matches')='object'
                    THEN e.value->'ema_matches' ELSE '{{}}'::jsonb END) m
                  WHERE (:ema_period=0 OR m.key=:ema_key)
                    AND (:ema_state='all' OR m.value->:ema_state='true'::jsonb))))
              AND (NOT :qualified_base_only OR NOT (CAST(:pattern_checks AS jsonb) ? s.strategy_id) OR (
                  jsonb_typeof(e.value->'checks')='object'
                  AND e.value->'checks' @> (CAST(:pattern_checks AS jsonb)->s.strategy_id)
                  AND NOT EXISTS (SELECT 1 FROM jsonb_each(CASE WHEN jsonb_typeof(e.value->'checks')='object'
                      THEN e.value->'checks' ELSE '{{}}'::jsonb END) ck
                      WHERE ck.value->'passed' IS DISTINCT FROM 'true'::jsonb)))
        ), candidates AS (
            SELECT *,row_number() OVER (PARTITION BY strategy_id ORDER BY recent_order DESC NULLS LAST,n) AS pos
            FROM raw WHERE (NOT :unique_symbols OR strategy_id='ibrScanner' OR occurrence=1)
                AND (strategy_id!='flagPole' OR rating BETWEEN 60 AND 99)
                AND (:minimum_rs=0 OR rating BETWEEN :minimum_rs AND 99)
                AND (:rs_above<0 OR rating>:rs_above AND rating<=99)
        )
        SELECT c.strategy_id, count(*) AS total,
            COALESCE(jsonb_agg((SELECT jsonb_object_agg(f.key,f.value)
                FROM jsonb_each(CASE WHEN c.strategy_id='breakoutScanner' AND jsonb_typeof(c.value->'criteria')='object'
                    THEN (c.value->'criteria')||c.value ELSE c.value END) AS f WHERE f.key=ANY(:fields)) ORDER BY c.pos)
                FILTER (WHERE (:selected_page OR c.pos > COALESCE((CAST(:pages AS jsonb)->>c.strategy_id)::int,0)
                    AND ((CAST(:sizes AS jsonb)->>c.strategy_id)='all' OR c.pos <= COALESCE((CAST(:pages AS jsonb)->>c.strategy_id)::int,0)+COALESCE(NULLIF(CAST(:sizes AS jsonb)->>c.strategy_id,'all')::int,:limit)))
                    AND (:all_row_symbols OR upper(btrim(COALESCE(c.value->>'symbol',c.value->>'Symbol'))) = ANY(:row_symbols))), '[]'::jsonb) AS rows {membership}
        FROM candidates c GROUP BY c.strategy_id
    """), {'ids':ids,'query':query,'fields':CARD_SOURCE_FIELDS if fields is None else fields,'pages':json.dumps(offsets),'limit':limit,'sizes':json.dumps(sizes or {}),
           'all_symbols':symbols is None,'symbols':list(symbols or ()),'ratings':json.dumps(ratings or {}),
           'selected_page':row_symbols is not None,'all_row_symbols':row_symbols is None,'row_symbols':list(row_symbols or ()),
           'minimum_rs':minimum_rs,'rs_above':-1 if rs_above is None else rs_above,'unique_symbols':unique_symbols,
           'ema_period':ema_period,'ema_key':str(ema_period),'ema_state':ema_state,'ema_rules':EMA_RULES,
           'qualified_base_only':qualified_base_only,'pattern_checks':json.dumps({identity:{key:{'passed':True} for key in checks} for identity,checks in [('tightBaseBreakout',TIGHT_BASE_CHECKS),('leaderPullback21',PULLBACK_CHECKS)]})}).all()
    result=({row.strategy_id:row.rows for row in rows}, {row.strategy_id:row.total for row in rows})
    return (*result,{row.strategy_id:row.members for row in rows}) if include_members else result


def _strategy_board(user, group, *, version='', query='', offsets=None, limit=20, source=None, minimum_rs=0, compact=True):
    definitions = [row for row in legacy_sources(user) if row['group'] == group and (source is None or row['id'] == source)]
    if group not in ('cash', 'futures') or source and not definitions:
        raise PermissionError('Analysis source is not enabled for this login')
    offsets = {} if offsets is None else offsets
    if (not isinstance(offsets, dict) or not 1 <= limit <= 200 or not 0 <= minimum_rs <= 99 or len(query) > 80
            or any(key not in {row['id'] for row in definitions} or isinstance(value, bool) or not isinstance(value, int)
                   or not 0 <= value <= 100000 for key, value in offsets.items())):
        raise ValueError('Invalid result page or filter')
    ids = [row['id'] for row in definitions]
    with SessionLocal() as db:
        saved = {row.strategy_id: row for row in db.execute(select(StrategyReadModel.strategy_id,
            StrategyReadModel.versions, StrategyReadModel.source_at, StrategyReadModel.updated_at)
            .where(StrategyReadModel.strategy_id.in_(ids)))}
        rs = rs_record(db) if ids else None
        representation = [group, ids, query, sorted(offsets.items()), limit, minimum_rs, compact,
            int(datetime.now(timezone.utc).timestamp()//300) if compact else None,
            [(key, row.versions.get('watchlist_rows'), str(row.source_at)) for key, row in sorted(saved.items())],
            [rs.key, str(rs.updated_at)] if rs else None]
        token = hashlib.sha256(json.dumps(representation).encode()).hexdigest()[:32]
        if token == version:
            return {'status': 'unchanged', 'version': token}
        paged = compact and not minimum_rs and db.bind.dialect.name == 'postgresql'
        totals = {}
        if saved and paged:
            lists, totals = card_pages(db, ids, query, offsets, limit)
        else:
            lists = dict(db.execute(select(StrategyReadModel.strategy_id, StrategyReadModel.watchlist_rows)
                .where(StrategyReadModel.strategy_id.in_(ids))).all()) if saved else {}
        snapshot = db.scalar(select(AppRuntimeState.payload).where(AppRuntimeState.key == rs.key)) if rs else {}
    ratings, as_of = (snapshot or {}).get('ratings') or {}, (snapshot or {}).get('as_of')
    cards = []
    for definition in definitions:
        key = definition['id']; offset = offsets.get(key, 0); record = saved.get(key)
        rows = [enrich_rating(item, ratings, as_of) for i, row in enumerate(lists.get(key) or [])
                if isinstance(row, dict) and (item := candidate(row, key, i))]
        rows = [row for row in rows if (not query or query.upper() in str(row['symbol']).upper()) and
                (not minimum_rs or row['rs_rating'] is not None and row['rs_rating'] >= minimum_rs)]
        total = totals.get(key, 0) if paged else len(rows)
        selected = rows if paged else rows[offset:offset+limit]
        cards.append({'source': definition, 'status': 'ok' if record else 'unavailable',
            'source_at': (record.source_at or record.updated_at).isoformat() if record else None,
            'rows': [{field:value for field,value in row.items() if field in CARD_FIELDS} for row in selected] if compact else selected,
            'total': total, 'offset': offset, 'has_more': offset+limit < total,
            'reason': None if record else 'No prepared watchlist has been saved yet', 'rs_as_of': as_of})
    if compact and any(card['rows'] for card in cards):
        from .terminal_research import completed_session
        from .market_hours import saved_exchange_holidays
        from .terminal_stock_metrics import read as stock_metrics
        cash,_,_=passive_instruments()
        instruments={row['symbol']:cash[row['symbol']]['instrument_key'] for card in cards for row in card['rows'] if row['symbol'] in cash}
        if instruments:
            with SessionLocal() as db:
                metrics=stock_metrics(db,instruments,completed_session(datetime.now(ZoneInfo('Asia/Kolkata')),saved_exchange_holidays()))
            for card in cards:
                for row in card['rows']:row.update(metrics.get(row['symbol'],{}))
    return {'status': 'ok', 'group': group, 'cards': cards, 'version': token, 'rs_as_of': as_of}


def results(user, source, *, version='', offset=0, limit=100, query='', minimum_rs=0):
    definition = next((row for row in legacy_sources(user) if row['id']==source),None)
    if source=='momentumLeaders':
        value=board(user,'cash',version=version,query=query,offsets={source:offset},limit=limit,source=source,minimum_rs=minimum_rs)
        return value if value['status']=='unchanged' else {**value['cards'][0],'version':value['version']}
    if definition is None:
        raise PermissionError('Analysis source is not enabled for this login')
    result = _strategy_board(user, definition['group'], version=version, query=query, offsets={source:offset}, limit=limit,
                   source=source, minimum_rs=minimum_rs, compact=False)
    return result if result['status'] == 'unchanged' else {**result['cards'][0], 'version': result['version']}


def board(*args,**kwargs):
    from .terminal_boards import board as read_patterns
    return read_patterns(*args,**kwargs)


def chart(user, source, symbol, tf, instrument, before=None, instrument_key=None, years=1):
    from .chart_timeframes import TIMEFRAMES, candles_from_payload, resample, merge_session_bar
    from .chart_history import paged_payload
    from .market_data_store import STORE, IST

    definition = source_for(user, source)
    if definition is None:
        raise PermissionError('Analysis source is not enabled for this login')
    symbol = symbol.strip().upper()
    if not symbol or len(symbol) > 40 or tf not in TIMEFRAMES or instrument not in ('cash', 'futures'):
        raise ValueError('Invalid chart instrument or timeframe')
    now = datetime.now(IST)
    cash, futures, keys = passive_instruments()
    if instrument_key:
        contract = keys.get(instrument_key)
        if contract and not (contract.get('segment') == 'NSE_EQ' and contract.get('trading_symbol') == symbol if instrument == 'cash' else
                contract.get('segment') == 'NSE_FO' and (contract.get('underlying_symbol') or contract.get('asset_symbol')) == symbol):
            contract = None
    elif instrument == 'cash':
        contract = cash.get(symbol)
    else:
        options = [r for r in futures.get(symbol, ()) if r.get('expiry')
                   and datetime.fromtimestamp(float(r['expiry']) / 1000, IST).date() >= now.date()]
        contract = min(options, key=lambda r: float(r['expiry'])) if options else None
    if not contract:
        return dict(status='unavailable', candles=[], reason='Saved instrument mapping is unavailable; no substitute contract is drawn')
    key = contract['instrument_key']
    interval, days, bucket = TIMEFRAMES[tf]
    if instrument=='cash' and tf in ('1D','1W','1M'):
        from .cash_chart_history import read
        warmup={'warmup_sessions':251} if source=='emaScanner' and tf=='1D' and not before else {}
        saved,info=read(key,years,now,tf,before,factory=SessionLocal,**warmup)
        raw={'data':{'candles':saved},'_chart_history':info}
    else:
        page = dict(tf=tf, coarse=True, limit=1200, before=before)
        raw = paged_payload(key, interval, (now.date()-timedelta(days=days)).isoformat(), now.date().isoformat(),
                            client=None, factory=SessionLocal, now=now, page=page)
    candles = candles_from_payload(raw.get('data', {}).get('candles', []))
    ema_daily=source=='emaScanner' and instrument=='cash' and tf=='1D'
    if ema_daily:
        candles=[{**bar,'completed':True} for bar in candles]
    # paged_payload already returns native/derived coarse candles.
    if not before:
        try:
            from .market_data_store import epoch
            minutes = [row for row in candles_from_payload(STORE.candles(key, now.date(), complete=False))
                       if epoch(row['time']) is not None and epoch(row['time']) <= now.timestamp()]
        except Exception as exc:
            from .operations_monitor import error
            error('terminal:live-tail', type(exc).__name__, 'Shared live tail unavailable; saved chart retained')
            minutes = []
        if tf in ('1D', '1W', '1M'):
            merged = merge_session_bar(candles, minutes, tf) if minutes else candles
            if ema_daily and minutes and len(merged)>len(candles):
                merged[-1]={**merged[-1],'time':datetime.fromisoformat(minutes[0]['time']).replace(hour=9,minute=15,second=0,microsecond=0).isoformat(),
                            'provisional':True,'observed_at':minutes[-1]['time']}
            candles=merged
        elif minutes:
            size = {'5m':5,'15m':15,'30m':30,'1h':60,'4h':240}[tf]
            by_time = {r['time']:r for r in candles}
            by_time.update({r['time']:r for r in resample(minutes, size)})
            candles = sorted(by_time.values(), key=lambda r:r['time'])[-1200:]
    return dict(status='ok' if candles else 'unavailable', symbol=symbol, instrument=instrument, tf=tf,
                instrument_key=key, contract=contract.get('trading_symbol'), candles=candles,
                history=raw.get('_chart_history', {}), source_at=candles[-1].get('observed_at',candles[-1]['time']) if candles else None,
                reason=None if candles else (raw.get('_chart_history',{}).get('message') or 'No saved candles for this exact instrument and timeframe'))


def cash_history_target(user,source,symbol,instrument_key=None):
    if source_for(user,source) is None:raise PermissionError('Analysis source is not enabled for this login')
    cash,_,_=passive_instruments()
    row=cash.get(symbol.strip().upper())
    if not row or not str(row.get('instrument_key','')).startswith('NSE_EQ|') or instrument_key and row['instrument_key']!=instrument_key:
        return None
    return row
