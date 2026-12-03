"""Prepared stock-pattern pages. Merge in PostgreSQL before paging, never scan."""
from datetime import datetime,timezone
from zoneinfo import ZoneInfo
import hashlib
import json
from sqlalchemy import select,text
from app.models import StrategyReadModel,AppRuntimeState
from .strategy_catalog import BY_ID
from .terminal_catalog import allowed
from .terminal_universes import constituents,LABELS,MARKET_LABELS,market_members
from .terminal_rankings import SOURCE_LISTS,parameters as ranking_parameters,stamps as ranking_stamps,saved_rating
from .terminal_columns import SCHEMA_VERSION


def public_fields(*,vcp=False):
    from .screener_terminal import CARD_SOURCE_FIELDS
    return [key for key in CARD_SOURCE_FIELDS if (vcp and key=='VCP score') or 'rank' not in key.lower() and 'score' not in key.lower()]


def momentum_page(db,members,query,offset,limit,ratings,symbols,minimum_rs=0,rs_above=None):
    # One row per symbol per permitted source; only the selected stock page and
    # its compact provenance cross the database boundary, not seven ledgers.
    value=db.execute(text(f"""
        WITH {SOURCE_LISTS}, members AS (
            SELECT * FROM jsonb_to_recordset(CAST(:members AS jsonb)) AS m(strategy_id text,priority int)
        ), candidates AS (
            SELECT m.strategy_id,m.priority,e.n,s.source_at,s.updated_at,
                upper(btrim(COALESCE(e.value->>'symbol',e.value->>'Symbol'))) AS symbol,
                {saved_rating()} AS saved_rating,
                COALESCE((SELECT jsonb_object_agg(f.key,f.value) FROM jsonb_each(e.value) f
                    WHERE f.key=ANY(:fields)),'{{}}'::jsonb) AS value
            FROM source_lists s JOIN members m ON m.strategy_id=s.strategy_id
            CROSS JOIN LATERAL jsonb_array_elements(CASE WHEN jsonb_typeof(s.items)='array'
                THEN s.items ELSE '[]'::jsonb END) WITH ORDINALITY AS e(value,n)
            WHERE jsonb_typeof(e.value)='object'
              AND jsonb_typeof(COALESCE(NULLIF(e.value->'symbol','null'::jsonb),e.value->'Symbol'))='string'
              AND btrim(COALESCE(e.value->>'symbol',e.value->>'Symbol',''))<>''
              AND upper(btrim(COALESCE(e.value->>'symbol',e.value->>'Symbol'))) = ANY(:symbols)
              AND strpos(upper(COALESCE(e.value->>'symbol',e.value->>'Symbol')),upper(:query))>0
        ), deduplicated AS (
            SELECT DISTINCT ON (symbol,strategy_id) * FROM candidates ORDER BY symbol,strategy_id,n
        ), stocks AS (
            SELECT symbol,count(*) AS source_count,min(priority) AS priority,
                (array_agg(saved_rating ORDER BY source_at DESC NULLS LAST,priority,n)
                    FILTER (WHERE saved_rating BETWEEN 1 AND 99))[1] AS fallback_rating,
                jsonb_agg(jsonb_build_object('source_id',strategy_id,'source_at',source_at,
                    'value',value) ORDER BY priority,n) AS origins
            FROM deduplicated GROUP BY symbol
        ), rated AS (
            SELECT *,COALESCE(CASE WHEN jsonb_typeof(CAST(:ratings AS jsonb)->symbol)='number'
                THEN (CAST(:ratings AS jsonb)->>symbol)::double precision END,fallback_rating) AS rating FROM stocks
        ), ordered AS (
            SELECT *,row_number() OVER (ORDER BY rating DESC NULLS LAST,source_count DESC,priority,symbol) AS pos
            FROM rated WHERE (:minimum_rs=0 OR rating>=:minimum_rs) AND (:rs_above<0 OR rating>:rs_above)
        ) SELECT count(*) AS total,COALESCE(jsonb_agg(jsonb_build_object('symbol',symbol,'origins',origins)
            ORDER BY pos) FILTER(WHERE pos>:offset AND (:limit<0 OR pos<=:offset+:limit)),'[]'::jsonb) AS rows FROM ordered
    """),{'members':json.dumps([{'strategy_id':identity,'priority':i} for i,identity in enumerate(members)]),
        'fields':public_fields(),'query':query,'offset':offset,'limit':limit,'ratings':json.dumps(ratings),
        'minimum_rs':minimum_rs,'rs_above':-1 if rs_above is None else rs_above,'symbols':list(symbols),
        'ids':list(members),'cash_keys':ranking_parameters(members)}).one()
    return value.total,value.rows


def merged_stock(raw,ratings,as_of):
    from . import screener_terminal as terminal
    origins=[];cash_prices=[];saved_ratings=[]
    for i,origin in enumerate(raw['origins']):
        item=terminal.candidate(origin['value'],origin['source_id'],i)
        if item is None:continue
        identity=origin['source_id']
        if identity in {'cash','cashv2'} and item['weekly_close'] is None:item['weekly_close']=item['price']
        rating=terminal.number(item['rs_rating'])
        if rating is not None and 1<=rating<=99:saved_ratings.append((origin['source_at'] or '',rating))
        if BY_ID[identity]['workspace']=='cash' and (price:=terminal.number(item['price'])) is not None and price>0:
            cash_prices.append((origin['source_at'] or '',price,item['change_pct'],
                terminal.scalar(origin['value'].get('price_date'))))
        origins.append({'source_id':identity,'name':BY_ID[identity]['name'],'source_at':origin['source_at'],
            'weekly_close':item['weekly_close'],
            'daily_ema50':item['daily_ema50'],'signal_at':item['signal_at'],
            'signal_instrument':BY_ID[identity]['signal_instrument'],'chart_timeframe':BY_ID[identity]['chart_timeframe']})
    symbol=raw['symbol']
    known=max(cash_prices,key=lambda value:value[0]) if cash_prices else None
    fallback_rating=max(saved_ratings,key=lambda value:value[0])[1] if saved_ratings else None
    return terminal.enrich_rating({'id':hashlib.sha256(('momentumLeaders:'+symbol).encode()).hexdigest()[:24],
        'source_id':'momentumLeaders','symbol':symbol,'price':known[1] if known else None,
        'change_pct':known[2] if known else None,'price_as_of':known[3] if known else None,'rs_rating':fallback_rating,
        'origins':origins,'source_count':len(origins),'watchlists':' · '.join(o['name'] for o in origins)},ratings,as_of)


def board(user,group,*,version='',query='',offsets=None,limit=20,source=None,minimum_rs=0,compact=True,sizes=None,universe='nifty500',rs_above=None,market='all'):
    from . import screener_terminal as terminal
    from . import high_breakouts as highs
    from . import terminal_refresh
    definitions=[row for row in allowed(user) if source is None or row['id']==source]
    if group!='cash' or source and not definitions:raise PermissionError('Terminal analysis source is not enabled for this login')
    offsets={} if offsets is None else offsets;sizes={} if sizes is None else sizes
    keys={row['id'] for row in definitions}
    if (not isinstance(offsets,dict) or not isinstance(sizes,dict) or type(limit) is not int or not 1<=limit<=200
        or not 0<=minimum_rs<=99 or len(query)>80 or universe not in LABELS
        or rs_above is not None and (type(rs_above) is not int or not 0<=rs_above<=98)
        or any(key not in keys or type(value) is not int or not 0<=value<=100000 for key,value in offsets.items())
        or any(key not in keys or not (value=='all' or type(value) is int and value in (20,25,50,100)) for key,value in sizes.items())
        or any(key!='momentumLeaders' and value=='all' and offsets.get(key,0)!=0 for key,value in sizes.items())):
        raise ValueError('Invalid Terminal page size or filter')
    if 'momentumLeaders' in keys:
        offsets={**offsets,'momentumLeaders':0};sizes={**sizes,'momentumLeaders':25}
    ids=list(dict.fromkeys(member for definition in definitions for member in definition['members']))
    symbols,universe_version=constituents(universe)
    universe_count=len(symbols)
    all_symbols=symbols
    symbols,market_version=market_members(symbols,market)
    with terminal.SessionLocal() as db:
        refresh_stamp=select(AppRuntimeState.updated_at).where(AppRuntimeState.key==terminal_refresh.STATE).scalar_subquery()
        saved={row.strategy_id:row for row in db.execute(select(StrategyReadModel.strategy_id,StrategyReadModel.versions,
            StrategyReadModel.source_at,StrategyReadModel.updated_at,refresh_stamp.label('refresh_stamp')).where(StrategyReadModel.strategy_id.in_(ids)))}
        rs=terminal.rs_record(db) if ids else None
        full_stamps=ranking_stamps(db,ids)
        high_ids=[key for key in highs.IDS if key in keys]
        high_stamp=db.scalar(select(AppRuntimeState.updated_at).where(AppRuntimeState.key==highs.STATE)) if query.strip() and high_ids else None
        representation=['patterns-v8',SCHEMA_VERSION,ids,source,query,sorted(offsets.items()),sorted(sizes.items()),limit,minimum_rs,rs_above,universe,universe_version,market,market_version,
            int(datetime.now(timezone.utc).timestamp()//300),
            [(key,row.versions.get('watchlist_rows'),row.versions.get('metadata_json') if key in ('futuresMomentum','flagPole') or key in highs.IDS else None,str(row.source_at)) for key,row in sorted(saved.items())],
            sorted((key,str(stamp)) for key,stamp in full_stamps.items()),
            [rs.key,str(rs.updated_at)] if rs else None,str(high_stamp),max((str(row.refresh_stamp) for row in saved.values()),default='')]
        token=hashlib.sha256(json.dumps(representation).encode()).hexdigest()[:32]
        if token==version:return {'status':'unchanged','version':token}
        refresh=terminal_refresh.display(db.scalar(select(AppRuntimeState.payload).where(AppRuntimeState.key==terminal_refresh.STATE)))
        snapshot=db.scalar(select(AppRuntimeState.payload).where(AppRuntimeState.key==rs.key)) if rs else {}
        ratings={symbol:value for symbol,raw in ((snapshot or {}).get('ratings') or {}).items()
            if (value:=terminal.number(raw)) is not None and 1<=value<=99}
        as_of=(snapshot or {}).get('as_of')
        diagnostic_ids=high_ids+(['flagPole'] if 'flagPole' in keys else [])
        diagnostic_rows=list(db.execute(select(StrategyReadModel.strategy_id,
            StrategyReadModel.metadata_json['screener_diagnostics'].label('diagnostics'),
            StrategyReadModel.metadata_json['rules'].label('rules')).where(StrategyReadModel.strategy_id.in_(diagnostic_ids)))) if diagnostic_ids else []
        high_diagnostics={row.strategy_id:row.diagnostics for row in diagnostic_rows}
        flag_rules=next((row.rules for row in diagnostic_rows if row.strategy_id=='flagPole'),None)
        high_inspections=highs.inspect_saved(db,query,high_ids,all_symbols,LABELS[universe],ratings,minimum_rs,rs_above) if query.strip() and high_ids else {}
        if market=='fno' and query.strip().upper() in all_symbols and query.strip().upper() not in symbols:
            high_inspections={identity:f"{query.strip().upper()} is excluded by the F&O-only filter. Select All stocks to include cash-only candidates." for identity in high_ids}
        singles=[row['id'] for row in definitions if row['id']!='momentumLeaders']
        lists,totals,memberships=terminal.card_pages(db,singles,query,offsets,limit,sizes,symbols,public_fields(vcp='vcp' in singles),
            ratings=ratings,minimum_rs=minimum_rs,rs_above=rs_above,unique_symbols=True,qualified_base_only=True,include_members=True) if singles else ({},{},{})
        cards=[]
        for definition in definitions:
            key=definition['id'];offset=offsets.get(key,0);page_size=sizes.get(key,limit)
            present=[saved[member] for member in definition['members'] if member in saved]
            missing=[BY_ID[member]['name'] for member in definition['members'] if member not in saved]
            if key=='momentumLeaders':
                total,raw=momentum_page(db,definition['members'],query,offset,-1 if page_size=='all' else page_size,ratings,symbols,minimum_rs,rs_above)
                rows=[merged_stock(row,ratings,as_of) for row in raw]
            else:
                total=totals.get(key,0)
                rows=[terminal.enrich_rating({**item,'symbol':item['symbol'].strip().upper()},ratings,as_of) for i,row in enumerate(lists.get(key) or [])
                    if (item:=terminal.candidate(row,key,offset+i)) is not None]
                rows=[{field:value for field,value in row.items() if field in terminal.CARD_FIELDS} for row in rows]
                # A futures watchlist's quoted price is never relabelled cash.
                if BY_ID[key]['chart_instrument']!='cash':
                    for row in rows:row['price']=row['change_pct']=None
                for row in rows:
                    row.pop('rank',None);row.pop('score',None)
                    if 'watchlist' in row:
                        row['watchlist']={k:v for k,v in row['watchlist'].items()
                            if (key=='vcp' and k=='VCP score') or 'score' not in k.lower() and 'rank' not in k.lower()}
            stamps=[row.source_at or row.updated_at for row in present]
            matching_total=total
            if key=='momentumLeaders':total=min(total,25)
            cards.append({'source':definition,'status':'unavailable' if not present else 'partial' if missing else 'ok',
                'source_at':max(stamps).isoformat() if stamps else None,'rows':rows,'total':total,'offset':offset,
                'page_size':page_size,'has_more':page_size!='all' and offset+page_size<total,'rs_as_of':as_of,'missing_sources':missing,
                'available_sources':len(present),'source_count':len(definition['members']),
                'matching_total':matching_total,'members':[row['symbol'] for row in rows] if key=='momentumLeaders' else memberships.get(key,[]),
                'reason':'No prepared watchlist has been saved yet' if not present else
                    'No saved candidates pass every recorded Tight Base criterion and the selected filters.' if key=='tightBaseBreakout' and not total else
                    'No saved candidates pass every recorded Leader Pullback to 21 EMA check and the selected filters.' if key=='leaderPullback21' and not total else None})
            if key in high_ids:
                cards[-1]['coverage_message']=highs.coverage_message(key,high_diagnostics.get(key))
                cards[-1]['inspection_message']=high_inspections.get(key)
                if not total:cards[-1]['reason']=high_inspections.get(key) or highs.empty_reason(key,high_diagnostics.get(key))
            if key=='flagPole' and (diagnostics:=high_diagnostics.get(key)):
                pending=diagnostics.get('pending') or {}
                if not diagnostics.get('complete'):
                    cards[-1]['status']='partial'
                    sample=', '.join(sorted(pending)[:5])
                    cards[-1]['coverage_message']=(f"Incomplete refresh for {diagnostics['as_of']}: {diagnostics['evaluated']}/{diagnostics['eligible']} stocks evaluated. "
                        + (f"Awaiting saved data: {sample}{'…' if diagnostics.get('pending_count',len(pending))>len(pending) else ''}. " if pending else '')
                        + (f"RS as of {diagnostics.get('rs_as_of') or 'unavailable'}. " if diagnostics.get('rs_as_of')!=diagnostics['as_of'] else '')
                        + ('Showing the last complete saved list. ' if diagnostics.get('retained_previous') else 'Showing available candidates only. ')
                        + 'New/Dropped comparison paused until the refresh is complete.')
            if key=='flagPole' and flag_rules:
                from .flag_pole import RULES
                if flag_rules!=RULES:
                    cards[-1].update(status='partial',rows=[],total=0,matching_total=0,members=[],has_more=False,
                        reason='The 20-session Flag & Pole results are awaiting the day-end refresh after 6:00 PM IST.',
                        coverage_message='The saved list uses earlier rules and is not shown as a current match. New/Dropped comparison is paused.')
    if any(card['rows'] for card in cards):
        from .terminal_research import completed_session
        from .market_hours import saved_exchange_holidays
        from .terminal_stock_metrics import read
        cash,_,_=terminal.passive_instruments()
        instruments={row['symbol']:cash[row['symbol']]['instrument_key'] for card in cards for row in card['rows'] if row['symbol'] in cash}
        if instruments:
            with terminal.SessionLocal() as db:
                metrics=read(db,instruments,completed_session(datetime.now(ZoneInfo('Asia/Kolkata')),saved_exchange_holidays()))
        else:metrics={}
        for card in cards:
            for row in card['rows']:
                row['instrument_key']=instruments.get(row['symbol'])
                row['contract']=row['symbol'];row.update(metrics.get(row['symbol'],{}))
                if row.get('cash_close') is not None:
                    row['price']=row['cash_close'];row['change_pct']=row.get('cash_change_pct');row['price_as_of']=row.get('metrics_as_of')
    return {'status':'ok','group':'cash','cards':cards,'version':token,'rs_as_of':as_of,
        'universe':universe,'universe_label':LABELS[universe],'universe_count':universe_count,'rs_above':rs_above,
        'market':market,'market_label':MARKET_LABELS[market],'market_universe_count':len(symbols),'refresh':refresh}
