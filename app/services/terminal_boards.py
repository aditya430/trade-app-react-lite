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
from .weekly_tiers import weekly_tier,RULE_VERSION as WEEKLY_TIER_VERSION


def public_fields(*,vcp=False):
    from .screener_terminal import CARD_SOURCE_FIELDS
    return [key for key in CARD_SOURCE_FIELDS if (vcp and key=='VCP score') or 'rank' not in key.lower() and 'score' not in key.lower()]


TIERS=('leadership','trend','choppy','noise','unranked')


def normalize_tiers(value):
    if not isinstance(value,str) or len(value)>80:raise ValueError('Invalid Momentum Leaders tiers')
    value=value.strip().lower()
    if value in ('','all'):return 'all'
    selected=set(part.strip() for part in value.split(','))
    if not selected or not selected<=set(TIERS):raise ValueError('Choose Leadership, Trend, Choppy, Noise or Unranked tiers')
    return 'all' if len(selected)==len(TIERS) else ','.join(tier for tier in TIERS if tier in selected)


def momentum_page(db,members,query,offset,limit,ratings,symbols,minimum_rs=0,rs_above=None,*,tier='all',members_only=False,row_symbols=None,include_members=False):
    tier=normalize_tiers(tier)
    # Qualify the whole saved universe in SQL, then return only a compact page.
    # RS-only stocks need no strategy row, candle scan or provider request.
    from .pnf_breakout_leadership_shortlist import LEADERSHIP_RANK_CUTOFF,NOISE_SCORE_CUTOFF
    numeric=lambda key:f"CASE WHEN e.value->>'{key}' ~ '^[+-]?([0-9]{{1,32}}(\\.[0-9]{{0,32}})?|\\.[0-9]{{1,32}})([eE][+-]?[0-9]{{1,2}})?$' THEN (e.value->>'{key}')::double precision END"
    value=db.execute(text(f"""
        WITH {SOURCE_LISTS}, members AS (
            SELECT * FROM jsonb_to_recordset(CAST(:members AS jsonb)) AS m(strategy_id text,priority int)
        ), candidates AS (
            SELECT m.strategy_id,m.priority,e.n,s.source_at,s.updated_at,
                upper(btrim(COALESCE(e.value->>'symbol',e.value->>'Symbol'))) AS symbol,
                {saved_rating()} AS saved_rating,{numeric('score')} AS weekly_score,{numeric('rank')} AS weekly_rank,
                COALESCE((SELECT jsonb_object_agg(f.key,f.value) FROM jsonb_each(e.value) f
                    WHERE f.key=ANY(:fields) OR (m.strategy_id IN ('cash','fnoLeadership')
                        AND f.key=ANY(:weekly_fields))),'{{}}'::jsonb) AS value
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
        ), weekly AS (
            SELECT DISTINCT ON (symbol) symbol,CASE WHEN weekly_score>=:score_cutoff
                THEN CASE WHEN weekly_rank>0 AND weekly_rank<=:rank_cutoff THEN 'Leadership' ELSE 'Trend' END
                WHEN weekly_score>0 THEN 'Choppy' ELSE 'Noise' END AS tier
            FROM deduplicated WHERE strategy_id IN ('cash','fnoLeadership') AND weekly_score IS NOT NULL
            ORDER BY symbol,source_at DESC NULLS LAST,(strategy_id='cash') DESC
        ), stocks AS (
            SELECT symbol,count(*) AS source_count,min(priority) AS priority,
                (array_agg(saved_rating ORDER BY source_at DESC NULLS LAST,priority,n)
                    FILTER (WHERE saved_rating BETWEEN 1 AND 99))[1] AS fallback_rating,
                jsonb_agg(jsonb_build_object('source_id',strategy_id,'source_at',source_at,
                    'value',value) ORDER BY priority,n) FILTER (WHERE NOT :members_only) AS origins
            FROM deduplicated GROUP BY symbol
        ), scope AS (
            SELECT unnest(CAST(:symbols AS text[])) AS symbol
        ), rated AS (
            SELECT u.symbol,w.tier,s.source_count,s.priority,COALESCE(s.origins,'[]'::jsonb) AS origins,
                COALESCE(CASE WHEN jsonb_typeof(CAST(:ratings AS jsonb)->u.symbol)='number'
                    THEN (CAST(:ratings AS jsonb)->>u.symbol)::double precision END,s.fallback_rating) AS rating
            FROM scope u LEFT JOIN stocks s ON s.symbol=u.symbol LEFT JOIN weekly w ON w.symbol=u.symbol
            WHERE strpos(u.symbol,upper(:query))>0
        ), ordered AS (
            SELECT *,row_number() OVER (ORDER BY rating DESC NULLS LAST,source_count DESC NULLS LAST,priority,symbol) AS pos
            FROM rated WHERE (tier IN ('Leadership','Trend') OR rating>85)
                AND (:all_tiers OR lower(COALESCE(tier,'unranked'))=ANY(:tiers))
                AND (:minimum_rs=0 OR rating>=:minimum_rs) AND (:rs_above<0 OR rating>:rs_above)
        ) SELECT count(*) AS total,COALESCE(array_agg(symbol ORDER BY pos),ARRAY[]::text[]) AS members,
            COALESCE(jsonb_agg(jsonb_build_object('symbol',symbol,'origins',CASE WHEN :members_only THEN '[]'::jsonb ELSE origins END)
                ORDER BY pos) FILTER(WHERE pos>:offset AND (:limit<0 OR pos<=:offset+:limit)
                    AND (:all_rows OR symbol=ANY(:row_symbols))),'[]'::jsonb) AS rows FROM ordered
    """),{'members':json.dumps([{'strategy_id':identity,'priority':i} for i,identity in enumerate(members)]),
        'fields':public_fields(),'weekly_fields':['rank','score'],'query':query,'offset':offset,'limit':limit,'ratings':json.dumps(ratings),
        'minimum_rs':minimum_rs,'rs_above':-1 if rs_above is None else rs_above,'symbols':list(symbols),
        'ids':list(members),'cash_keys':ranking_parameters(members),'all_tiers':tier=='all','tiers':list(TIERS) if tier=='all' else tier.split(','),'members_only':members_only,
        'all_rows':row_symbols is None,'row_symbols':row_symbols or [],'rank_cutoff':LEADERSHIP_RANK_CUTOFF,'score_cutoff':NOISE_SCORE_CUTOFF}).one()
    return (value.total,value.rows,value.members) if include_members else (value.total,value.rows)


def weekly_ranking(origins):
    """One comparable saved weekly score; never mix other strategies' scales."""
    from .screener_terminal import number
    ranked=[]
    for origin in origins:
        identity=origin['source_id']
        if identity not in ('cash','fnoLeadership'):continue
        value=origin['value'];score=number(value.get('score'))
        if score is None:continue
        rank=number(value.get('rank'))
        tier=weekly_tier(score,rank)
        ranked.append((origin.get('source_at') or '',identity=='cash',score,tier,identity))
    selected=max(ranked,key=lambda row:row[:2]) if ranked else None
    return {'tier':selected[3] if selected else None,'score':selected[2] if selected else None,
        'score_as_of':selected[0] if selected else None,'score_source':selected[4] if selected else None}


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
        **weekly_ranking(raw['origins']),
        'origins':origins,'source_count':len(origins),'watchlists':' · '.join(o['name'] for o in origins)},ratings,as_of)


def board(user,group,*,version='',query='',offsets=None,limit=20,source=None,minimum_rs=0,compact=True,sizes=None,universe='nifty500',rs_above=None,market='all',combined=False,match_offset=0,match_limit=20,detail_symbols=None,momentum_tier='all',ema_period=0,ema_state='all'):
    from . import screener_terminal as terminal
    from . import high_breakouts as highs
    from . import ema_screener as emas
    from . import terminal_refresh
    all_definitions=allowed(user)
    definitions=[row for row in all_definitions if source is None or row['id']==source]
    if group!='cash' or (source or detail_symbols is not None) and not definitions:raise PermissionError('Terminal analysis source is not enabled for this login')
    momentum_tier=normalize_tiers(momentum_tier)
    offsets={} if offsets is None else offsets;sizes={} if sizes is None else sizes
    keys={row['id'] for row in definitions}
    if (not isinstance(offsets,dict) or not isinstance(sizes,dict) or type(limit) is not int or not 1<=limit<=200
        or not 0<=minimum_rs<=99 or len(query)>80 or universe not in LABELS
        or rs_above is not None and (type(rs_above) is not int or not 0<=rs_above<=98)
        or any(key not in keys or type(value) is not int or not 0<=value<=100000 for key,value in offsets.items())
        or any(key not in keys or not (value=='all' or type(value) is int and value in (20,25,50,100)) for key,value in sizes.items())
        or any(key!='momentumLeaders' and value=='all' and offsets.get(key,0)!=0 for key,value in sizes.items())
        or type(ema_period) is not int or ema_period not in (0,10,20,50) or ema_state not in ('all','near','bounce')
        or type(combined) is not bool or type(match_offset) is not int or not 0<=match_offset<=100000
        or type(match_limit) is not int or match_limit not in (20,50,100)
        or detail_symbols is not None and (not isinstance(detail_symbols,list) or len(detail_symbols)>100
            or any(not isinstance(s,str) or not s.strip() or len(s)>40 for s in detail_symbols))):
        raise ValueError('Invalid Terminal page size or filter')
    ids=list(dict.fromkeys(member for definition in all_definitions for member in definition['members']))
    symbols,universe_version=constituents(universe)
    universe_count=len(symbols)
    all_symbols=symbols
    symbols,market_version=market_members(symbols,market)
    fno_symbols,fno_version=None,None
    if keys:
        try:
            members,fno_version=market_members(all_symbols,'fno');fno_symbols=set(members)
        except RuntimeError:
            pass  # Unknown membership must not be labelled Cash.
    with terminal.SessionLocal() as db:
        refresh_stamp=select(AppRuntimeState.updated_at).where(AppRuntimeState.key==terminal_refresh.STATE).scalar_subquery()
        live_stamp=select(AppRuntimeState.updated_at).where(AppRuntimeState.key=='ema:intraday-check:v1').scalar_subquery()
        saved={row.strategy_id:row for row in db.execute(select(StrategyReadModel.strategy_id,StrategyReadModel.versions,
            StrategyReadModel.source_at,StrategyReadModel.updated_at,refresh_stamp.label('refresh_stamp'),live_stamp.label('live_stamp')).where(StrategyReadModel.strategy_id.in_(ids)))}
        rs=terminal.rs_record(db) if ids else None
        full_stamps=ranking_stamps(db,ids)
        high_ids=[key for key in highs.IDS if key in keys]
        high_stamp=db.scalar(select(AppRuntimeState.updated_at).where(AppRuntimeState.key==highs.STATE)) if query.strip() and high_ids else None
        representation=['lite-patterns-v13-ema',emas.RULE_VERSION,ema_period,ema_state,SCHEMA_VERSION,ids,source,query,sorted(offsets.items()),sorted(sizes.items()),limit,minimum_rs,rs_above,universe,universe_version,market,market_version,fno_version,combined,match_offset,match_limit,detail_symbols,momentum_tier,
            int(datetime.now(timezone.utc).timestamp()//300),
            [(key,row.versions.get('watchlist_rows'),row.versions.get('metadata_json') if key in ('futuresMomentum','flagPole',emas.IDENTITY) or key in highs.IDS else None,str(row.source_at)) for key,row in sorted(saved.items())],
            sorted((key,str(stamp)) for key,stamp in full_stamps.items()),
            [rs.key,str(rs.updated_at)] if rs else None,str(high_stamp),max((str(row.refresh_stamp) for row in saved.values()),default=''),max((str(row.live_stamp) for row in saved.values()),default='') if emas.IDENTITY in keys else None]
        token=hashlib.sha256(json.dumps(representation).encode()).hexdigest()[:32]
        if token==version:return {'status':'unchanged','version':token}
        refresh=terminal_refresh.display(db.scalar(select(AppRuntimeState.payload).where(AppRuntimeState.key==terminal_refresh.STATE)))
        if emas.IDENTITY in keys:
            from .ema_screener_live import STATE as LIVE_EMA_STATE,session_slot
            live_now=datetime.now(ZoneInfo('Asia/Kolkata'))
            slot=session_slot(live_now)
            if slot:
                live_state=db.scalar(select(AppRuntimeState.payload).where(AppRuntimeState.key==LIVE_EMA_STATE)) or {}
                due=live_state.get('next_update_at') if live_state.get('session')==str(live_now.date()) else slot[1].isoformat()
                if live_state.get('phase')=='running' and live_state.get('started_at') and (live_now-datetime.fromisoformat(live_state['started_at'])).total_seconds()>120:
                    due=live_state.get('slot_end',slot[1].isoformat())
                refresh={**refresh,'next_update_at':due,'minimum_seconds':60,'message':'Daily EMA proximity / bounce checks run every 30 minutes during market hours. Intraday matches are provisional; other pattern scans retain their day-end schedule.'}
            elif live_now.hour>=18:
                from datetime import timedelta
                refresh={**refresh,'next_update_at':(live_now+timedelta(minutes=15)).isoformat(),'minimum_seconds':900,
                    'message':'EMA daily results reuse saved candles after 6:00 PM IST; repaired inputs are checked at most every 15 minutes.'}
        snapshot=db.scalar(select(AppRuntimeState.payload).where(AppRuntimeState.key==rs.key)) if rs else {}
        ratings={symbol:value for symbol,raw in ((snapshot or {}).get('ratings') or {}).items()
            if (value:=terminal.number(raw)) is not None and 1<=value<=99}
        as_of=(snapshot or {}).get('as_of')
        diagnostic_ids=high_ids+[key for key in ('flagPole',emas.IDENTITY) if key in keys]
        diagnostic_rows=list(db.execute(select(StrategyReadModel.strategy_id,
            StrategyReadModel.metadata_json['screener_diagnostics'].label('diagnostics'),
            StrategyReadModel.metadata_json['rules'].label('rules'),StrategyReadModel.metadata_json['rules_version'].label('rules_version')).where(StrategyReadModel.strategy_id.in_(diagnostic_ids)))) if diagnostic_ids else []
        high_diagnostics={row.strategy_id:row.diagnostics for row in diagnostic_rows}
        flag_rules=next((row.rules for row in diagnostic_rows if row.strategy_id=='flagPole'),None)
        ema_rules=next((row.rules_version for row in diagnostic_rows if row.strategy_id==emas.IDENTITY),None)
        from .terminal_snapshots import PREFIX
        ema_baseline=db.get(AppRuntimeState,PREFIX+emas.IDENTITY) if emas.IDENTITY in keys else None
        ema_baselines=dict(ema_baseline.payload or {}) if ema_baseline else {}
        high_inspections=highs.inspect_saved(db,query,high_ids,all_symbols,LABELS[universe],ratings,minimum_rs,rs_above) if query.strip() and high_ids else {}
        if market!='all' and query.strip().upper() in all_symbols and query.strip().upper() not in symbols:
            high_inspections={identity:f"{query.strip().upper()} is excluded by the {'F&O-only' if market=='fno' else 'Cash-only'} filter. Select All stocks to include it." for identity in high_ids}
        singles=[row['id'] for row in definitions if row['id']!='momentumLeaders']
        lists,totals,memberships=terminal.card_pages(db,singles,query,offsets,limit,sizes,symbols,[] if combined or detail_symbols is not None else public_fields(vcp='vcp' in singles),
            ratings=ratings,minimum_rs=minimum_rs,rs_above=rs_above,unique_symbols=True,qualified_base_only=True,include_members=True,
            ema_period=ema_period,ema_state=ema_state,**({'row_symbols':[]} if combined or detail_symbols is not None else {})) if singles else ({},{},{})
        # Chips need all permitted counts even when only one result page is open.
        # Count-only SQL projects no watchlist rows, candles, books or diagnostics.
        counts={definition['id']:0 for definition in all_definitions}
        other_singles=[d['id'] for d in all_definitions if d['id'] not in keys and d['id']!='momentumLeaders']
        if other_singles:
            _,other_totals=terminal.card_pages(db,other_singles,query,{},limit,{},symbols,[],
                ratings=ratings,minimum_rs=minimum_rs,rs_above=rs_above,unique_symbols=True,
                qualified_base_only=True,row_symbols=[],ema_period=ema_period,ema_state=ema_state)
            counts.update(other_totals)
            if 'flagPole' in other_singles and saved.get('flagPole'):
                from .flag_pole import RULES as CURRENT_FLAG_RULES
                other_flag_rules=db.scalar(select(StrategyReadModel.metadata_json['rules']).where(StrategyReadModel.strategy_id=='flagPole'))
                if other_flag_rules and other_flag_rules!=CURRENT_FLAG_RULES:counts['flagPole']=0
        other_momentum=next((d for d in all_definitions if d['id']=='momentumLeaders' and d['id'] not in keys),None)
        if other_momentum:
            counts['momentumLeaders']=momentum_page(db,other_momentum['members'],query,0,0,ratings,symbols,
                minimum_rs,rs_above,tier=momentum_tier,members_only=True)[0]
        momentum_data=None;match_page=None
        if combined or detail_symbols is not None:
            from .terminal_match_page import select_page
            momentum=next((row for row in definitions if row['id']=='momentumLeaders'),None)
            if momentum:
                momentum_data=momentum_page(db,momentum['members'],query,0,-1,ratings,symbols,minimum_rs,rs_above,tier=momentum_tier,members_only=True)
            from .flag_pole import RULES as FLAG_RULES
            excluded={'flagPole'} if flag_rules and flag_rules!=FLAG_RULES else set()
            match_page=select_page(definitions,memberships,(momentum_data or (0,[]))[1],saved,ratings,
                                   match_offset,match_limit,excluded,momentum_at=rs.updated_at if rs else None)
            if detail_symbols is not None:
                requested=list(dict.fromkeys(s.strip().upper() for s in detail_symbols))
                permitted=set(symbols)
                qualified={s for items in memberships.values() for s in items}|{r['symbol'] for r in (momentum_data or (0,[]))[1]}
                requested=[s for s in requested if s in permitted and query.upper() in s and
                    (s in qualified or (not minimum_rs or ratings.get(s,0)>=minimum_rs) and (rs_above is None or ratings.get(s,0)>rs_above))]
                match_page={**match_page,'symbols':requested}
            if singles and match_page['symbols']:
                lists,_=terminal.card_pages(db,singles,query,{},limit,{},match_page['symbols'],public_fields(vcp='vcp' in singles),
                    ratings=ratings,minimum_rs=minimum_rs,rs_above=rs_above,unique_symbols=True,qualified_base_only=True,
                    row_symbols=match_page['symbols'],ema_period=ema_period,ema_state=ema_state)
        cards=[]
        for definition in definitions:
            key=definition['id'];offset=offsets.get(key,0);page_size=sizes.get(key,limit)
            present=[saved[member] for member in definition['members'] if member in saved]
            missing=[BY_ID[member]['name'] for member in definition['members'] if member not in saved]
            if key=='momentumLeaders':
                total,raw,momentum_members=momentum_page(db,definition['members'],query,0 if match_page is not None else offset,
                    -1 if match_page is not None or page_size=='all' else page_size,ratings,symbols,minimum_rs,rs_above,
                    tier=momentum_tier,row_symbols=match_page['symbols'] if match_page is not None else None,include_members=True)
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
            if keys:
                for row in rows:
                    row['stock_type']='Unavailable' if fno_symbols is None else 'F&O' if row['symbol'] in fno_symbols else 'Cash'
            stamps=[row.source_at or row.updated_at for row in present]
            matching_total=total
            if key=='momentumLeaders' and rs:stamps.append(rs.updated_at)
            cards.append({'source':definition,'status':'partial' if missing and (present or key=='momentumLeaders' and rs) else 'unavailable' if not present else 'ok',
                'source_at':max(stamps).isoformat() if stamps else None,'rows':rows,'total':total,'offset':offset,
                'page_size':page_size,'has_more':page_size!='all' and offset+page_size<total,'rs_as_of':as_of,'missing_sources':missing,
                'available_sources':len(present),'source_count':len(definition['members']),
                'matching_total':matching_total,'members':momentum_members if key=='momentumLeaders' else memberships.get(key,[]),
                'reason':'No prepared watchlist has been saved yet' if not present and not (key=='momentumLeaders' and rs) else
                    'No saved candidates pass every recorded Tight Base criterion and the selected filters.' if key=='tightBaseBreakout' and not total else
                    'No saved candidates pass every recorded Leader Pullback to 21 EMA check and the selected filters.' if key=='leaderPullback21' and not total else None})
            if key=='momentumLeaders':cards[-1]['filters']={'tier':momentum_tier,'rules_version':WEEKLY_TIER_VERSION+'-or-rs85'}
            if key in high_ids:
                if (high_diagnostics.get(key) or {}).get('complete') is False:cards[-1]['status']='partial'
                cards[-1]['coverage_message']=highs.coverage_message(key,high_diagnostics.get(key))
                cards[-1]['inspection_message']=high_inspections.get(key)
                if not total:cards[-1]['reason']=high_inspections.get(key) or highs.empty_reason(key,high_diagnostics.get(key))
            if key==emas.IDENTITY:
                cards[-1]['filters']={'period':ema_period,'state':ema_state,'rules_version':emas.RULE_VERSION}
                if present and ema_rules!=emas.RULE_VERSION:
                    cards[-1].update(status='partial',reason='EMA results are awaiting the next scheduled check with the updated below-EMA bounce rule.',coverage_message='Older bounce labels are hidden until the saved results have been refreshed. New/Dropped comparison is paused.')
                diagnostics=high_diagnostics.get(key) or {}
                if diagnostics and not diagnostics.get('complete') and ema_rules==emas.RULE_VERSION:
                    cards[-1]['status']='partial'
                    cards[-1]['coverage_message']=('Intraday quote snapshot, not a daily-close confirmation. Fresh observations are shown; Dropped comparison waits for the completed daily scan.' if diagnostics.get('intraday') else 'Current verified EMA matches are shown. Missing candles or warm-up remain unavailable; Dropped comparison is paused until coverage is complete.')
                for row in rows:
                    row['stock_type']='Unavailable' if fno_symbols is None else 'F&O' if row['symbol'] in fno_symbols else 'Cash'
            if key=='flagPole' and (diagnostics:=high_diagnostics.get(key)):
                pending=diagnostics.get('pending') or {}
                if not diagnostics.get('complete'):
                    cards[-1]['status']='partial'
                    sample=', '.join(sorted(pending)[:5])
                    cards[-1]['coverage_message']=(f"Incomplete refresh for {diagnostics['as_of']}: {diagnostics['evaluated']}/{diagnostics.get('universe_total',diagnostics['eligible'])} stocks evaluated. "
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
    for card in cards:
        diagnostics=high_diagnostics.get(card['source']['id']) or {}
        if diagnostics:
            card['coverage']={name:diagnostics.get(name) for name in ('as_of','universe_total','eligible','evaluated','pending_count','excluded_rs','complete')}
            card['coverage']['exclusions']=diagnostics.get('counts',{})
    for card in cards:
        identity=card['source']['id']
        if identity!=emas.IDENTITY:continue
        stored=ema_baselines;diagnostics=high_diagnostics.get(identity) or {}
        if query.strip() and ema_rules==emas.RULE_VERSION:
            exact=query.strip().upper()
            with terminal.SessionLocal() as db:
                reason=db.scalar(select(StrategyReadModel.metadata_json['stock_explanations'][exact]).where(StrategyReadModel.strategy_id==identity))
            if market!='all' and exact in all_symbols and exact not in symbols:
                reason=f"Excluded by the {'F&O-only' if market=='fno' else 'Cash-only'} filter"
            if reason:
                card['inspection_message']=f"{exact} · {diagnostics.get('as_of')}: {reason}."
                if not card['rows']:card['reason']=card['inspection_message']
        latest=stored.get('current')
        if latest and latest.get('rules_version')!=emas.RULE_VERSION:latest=None
        def projected(snapshot):
            result=[]
            for n,raw in enumerate((snapshot or {}).get('items') or []):
                if not emas.matches_filter(raw,ema_period,ema_state):continue
                item=terminal.candidate(raw,identity,n)
                if not item:continue
                item['symbol']=item['symbol'].strip().upper();item=terminal.enrich_rating(item,ratings,as_of)
                rating=item.get('rs_rating')
                if item['symbol'] not in symbols or query.upper() not in item['symbol']:continue
                if minimum_rs and (rating is None or rating<minimum_rs):continue
                if rs_above is not None and (rating is None or rating<=rs_above):continue
                item['stock_type']='Unavailable' if fno_symbols is None else 'F&O' if item['symbol'] in fno_symbols else 'Cash'
                result.append({key:value for key,value in item.items() if key in terminal.CARD_FIELDS})
            return result
        if latest:
            old_rows=projected(latest)
            card['coverage']={**card.get('coverage',{}),'last_complete_session':latest.get('as_of')}
            card['last_complete']={'as_of':latest.get('as_of'),'source_at':latest.get('source_at'),'rows':[r for r in old_rows if not combined or r['symbol'] in match_page['symbols']],'members':[r['symbol'] for r in old_rows]}
            baseline=stored.get('previous') if card.get('status')!='partial' and latest.get('as_of')==diagnostics.get('as_of') else latest
            if baseline and baseline.get('rules_version')==emas.RULE_VERSION:
                card['comparison_baseline']={'at':baseline.get('source_at'),'symbols':[r['symbol'] for r in projected(baseline)]}
                if detail_symbols is not None:card['comparison_rows']=[r for r in projected(baseline) if r['symbol'] in match_page['symbols']]
    stock_details={}
    if any(card['rows'] for card in cards) or detail_symbols is not None:
        from .terminal_research import completed_session
        from .market_hours import saved_exchange_holidays
        from .terminal_stock_metrics import read
        cash,_,_=terminal.passive_instruments()
        instruments={row['symbol']:cash[row['symbol']]['instrument_key'] for card in cards for row in card['rows'] if row['symbol'] in cash}
        if detail_symbols is not None:instruments.update({s:cash[s]['instrument_key'] for s in match_page['symbols'] if s in cash})
        if instruments:
            with terminal.SessionLocal() as db:
                metrics=read(db,instruments,completed_session(datetime.now(ZoneInfo('Asia/Kolkata')),saved_exchange_holidays()),**({'studies':True} if combined else {}))
        else:metrics={}
        if detail_symbols is not None:
            stock_details={s:{**metrics.get(s,{}),'rs_rating':ratings.get(s),'rs_as_of':as_of,'instrument_key':instruments.get(s),
                'stock_type':'Unavailable' if fno_symbols is None else 'F&O' if s in fno_symbols else 'Cash'} for s in match_page['symbols']}
        for card in cards:
            for row in card['rows']:
                row['instrument_key']=instruments.get(row['symbol'])
                row['contract']=row['symbol'];row.update(metrics.get(row['symbol'],{}))
                if row.get('cash_close') is not None and not (card['source']['id']==emas.IDENTITY and row.get('watchlist',{}).get('Signal basis')=='Intraday snapshot'):
                    row['price']=row['cash_close'];row['change_pct']=row.get('cash_change_pct');row['price_as_of']=row.get('metrics_as_of')
    counts.update({card['source']['id']:card['total'] for card in cards})
    return {'status':'ok','group':'cash','cards':cards,'counts':counts,'version':token,'rs_as_of':as_of,
        'universe':universe,'universe_label':LABELS[universe],'universe_count':universe_count,'rs_above':rs_above,
        'momentum_tier':momentum_tier,'market':market,'market_label':MARKET_LABELS[market],'market_universe_count':len(symbols),'refresh':refresh,
        **({'matches':match_page} if combined else {}),**({'stock_details':stock_details} if detail_symbols is not None else {})}
