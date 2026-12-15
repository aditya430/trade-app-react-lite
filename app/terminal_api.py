"""Read-only screening and personal chart settings, separate from paper books."""
import json
from datetime import datetime, timezone
from fastapi import APIRouter, Request, HTTPException
from starlette.concurrency import run_in_threadpool
from sqlalchemy import select
from app.db import SessionLocal
from app.models import AppRuntimeState
from app.services import screener_terminal as service
from app.services.analysis_cache import ReadCache

router = APIRouter(tags=['Terminal analysis'])
BOARD_CACHE = ReadCache(8,name='terminal-boards')


@router.get('/api/ui-typography')
def typography():
    with SessionLocal() as db:
        value=db.scalar(select(AppRuntimeState.payload).where(AppRuntimeState.key=='ui_typography:v1')) or {}
    return {'font_size':value.get('font_size',11)}


@router.patch('/api/admin/ui-typography')
async def save_typography(request: Request):
    if not request.state.user.get('is_admin'):raise HTTPException(403,'Admin access required')
    raw=await request.body()
    if len(raw)>128:raise HTTPException(413,'Display settings are too large')
    try:
        body=json.loads(raw)
        if not isinstance(body,dict) or set(body)!={'font_size'} or type(body['font_size']) is not int or body['font_size'] not in (10,11,12,13,14):raise ValueError()
    except (ValueError,TypeError):raise HTTPException(400,'Choose an app font size from 10 to 14')
    def save():
        from sqlalchemy.dialects.postgresql import insert
        with SessionLocal() as db,db.begin():
            statement=insert(AppRuntimeState).values(key='ui_typography:v1',payload=body)
            db.execute(statement.on_conflict_do_update(index_elements=['key'],set_={'payload':body,'updated_at':datetime.now(timezone.utc)}))
        return body
    return await run_in_threadpool(save)


def translate(fn, *args, **kwargs):
    try:
        return fn(*args, **kwargs)
    except PermissionError as exc:
        raise HTTPException(403, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    except RuntimeError as exc:
        raise HTTPException(503, str(exc)) from exc


@router.get('/api/screeners/terminal/sources')
def sources(request: Request):
    return {'sources': service.allowed_sources(request.state.user)}


@router.get('/api/screeners/terminal/results')
def results(request: Request, source: str, version: str = '', offset: int = 0, limit: int = 100,
            query: str = '', minimum_rs: int = 0):
    return translate(service.results, request.state.user, source, version=version, offset=offset, limit=limit,
                     query=query, minimum_rs=minimum_rs)


@router.get('/api/screeners/terminal/board')
def board(request: Request, group: str, version: str = '', query: str = '', offsets: str = '{}', limit: int = 20, source: str | None = None, sizes: str = '{}', universe: str = 'nifty500',rs_above: int | None = None,refresh: bool = False,market: str = 'all',combined: bool=False,match_offset: int=0,match_limit: int=20,detail_symbols: str | None=None,momentum_tier: str='all',ema_period: int=0,ema_state: str='all'):
    try:
        from app.services.terminal_boards import normalize_tiers
        momentum_tier=normalize_tiers(momentum_tier)
        pages = json.loads(offsets)
        page_sizes = json.loads(sizes)
        if detail_symbols is not None and len(detail_symbols)>5000:raise ValueError("Too many detail symbols")
        selected = json.loads(detail_symbols) if detail_symbols is not None else None
    except (ValueError, TypeError) as exc:
        raise HTTPException(400, 'Invalid watchlist pages') from exc
    # Permissions are resolved on every request, before consulting the shared
    # read cache. Only identical permitted analytical projections can share it.
    user=request.state.user
    allowed=service.allowed_sources(user)
    options=dict(query=query,offsets=pages,limit=limit,source=source,sizes=page_sizes,universe=universe,rs_above=rs_above,market=market,combined=combined,match_offset=match_offset,match_limit=match_limit,detail_symbols=selected,momentum_tier=momentum_tier,ema_period=ema_period,ema_state=ema_state)
    if version and not refresh:
        # The stored-source token check can return before reading or enriching
        # any watchlist rows. Keep that cheap path for minute-by-minute checks.
        return translate(service.board,user,group,version=version,**options)
    key=json.dumps([id(service.board),allowed,group,query,pages,limit,source,page_sizes,universe,rs_above,market,combined,match_offset,match_limit,selected,momentum_tier,ema_period,ema_state],sort_keys=True)
    value=BOARD_CACHE.get(key,'board-v1',lambda:translate(service.board,user,group,**options),ttl=5,force=refresh)
    return {'status':'unchanged','version':value['version']} if version and version==value.get('version') else value


@router.get('/api/screeners/terminal/profile/{symbol}')
def profile(symbol: str, request: Request, source: str):
    from app.services.terminal_research import profile as read_profile
    return translate(read_profile, request.state.user, source, symbol)


@router.get('/api/screeners/terminal/chart/{symbol}')
def chart(symbol: str, request: Request, source: str, tf: str = '1D', instrument: str = 'cash', before: str | None = None, instrument_key: str | None = None, years: int = 1):
    return translate(service.chart, request.state.user, source, symbol, tf, instrument, before, instrument_key, years)


@router.get('/api/screeners/terminal/history/{symbol}')
def cash_history_status(symbol: str,request: Request,source: str,instrument_key: str | None=None):
    target=translate(service.cash_history_target,request.state.user,source,symbol,instrument_key)
    if not target:return {'state':'mapping_missing','pending':False,'message':'Cash instrument mapping is missing. Ask Admin to refresh the instrument catalogue.'}
    from app.services.cash_chart_history import status,ready
    if not ready(SessionLocal):return {'state':'migration_required','pending':False,'message':'Cash history recovery requires the database history migration.'}
    return status(target['instrument_key'])


@router.post('/api/screeners/terminal/history/{symbol}')
async def recover_cash_history(symbol: str,request: Request):
    raw=await request.body()
    if len(raw)>1024:raise HTTPException(413,'History request is too large')
    try:
        body=json.loads(raw)
        if not isinstance(body,dict) or set(body)-{'source','years','retry','instrument_key'} or not isinstance(body.get('source'),str) or not isinstance(body.get('retry',False),bool):
            raise ValueError('Invalid cash history request')
        target=translate(service.cash_history_target,request.state.user,body['source'],symbol,body.get('instrument_key'))
        if not target:return {'state':'mapping_missing','pending':False,'message':'Cash instrument mapping is missing. Ask Admin to refresh the instrument catalogue.'}
        from app.services.cash_chart_history import request as recover
        value=await run_in_threadpool(recover,target['instrument_key'],symbol.upper(),body.get('years',1),datetime.now(timezone.utc),retry=body.get('retry',False))
        if value.get('pending'):
            from app.services.market_archive.history_download import start_worker
            start_worker()
        return value
    except (ValueError,TypeError) as exc:raise HTTPException(400,str(exc)) from exc


def preference_key(user):
    return f"chart_preferences:v1:{int(user['id'])}"


@router.get('/api/me/chart-preferences')
def preferences(request: Request):
    with SessionLocal() as db:
        data = db.scalar(select(AppRuntimeState.payload).where(AppRuntimeState.key == preference_key(request.state.user)))
    return {'version': 1, 'profiles': data or {}}


@router.patch('/api/me/chart-preferences')
async def save_preferences(request: Request):
    body = await request.body()
    if len(body) > 32768:
        raise HTTPException(413, 'Chart settings are too large')
    try:
        data = json.loads(body)
        if set(data) != {'profile', 'settings'} or data['profile'] not in {'terminal','stock','options','nifty','gap','index'}:
            raise ValueError('Invalid chart profile')
        settings = data['settings']
        if not isinstance(settings, dict) or set(settings) != {'studies', 'presets'}:
            raise ValueError('Invalid chart settings')
        validate_studies(settings['studies'])
        if not isinstance(settings['presets'], dict) or len(settings['presets']) > 8:
            raise ValueError('Use at most eight chart presets')
        for name, studies in settings['presets'].items():
            if not isinstance(name, str) or not 1 <= len(name.strip()) <= 40:
                raise ValueError('Invalid preset name')
            validate_studies(studies)
    except (ValueError, TypeError, KeyError) as exc:
        raise HTTPException(400, str(exc)) from exc
    return await run_in_threadpool(store_preferences, request.state.user, data)


def store_preferences(user, data):
    from sqlalchemy import text
    with SessionLocal() as db, db.begin():
        key = preference_key(user)
        db.execute(text('SELECT pg_advisory_xact_lock(hashtext(:key))'), {'key':key})
        row = db.get(AppRuntimeState, key)
        payload = dict(row.payload) if row else {}
        payload[data['profile']] = data['settings']
        if row:
            row.payload = payload
        else:
            db.add(AppRuntimeState(key=key, payload=payload))
    return {'status':'ok'}


def validate_studies(studies):
    allowed = {'ema','sma','wma','bb','keltner','donchian','psar','supertrend','vwap','volume',
               'rsi','macd','atr','atrpct','adx','stochastic','stochrsi','cci','williams','roc','rvol'}
    if not isinstance(studies, list) or len(studies) > 12:
        raise ValueError('Use at most twelve display studies')
    ids = set()
    parameters = {
        **{kind: {'period'} for kind in ('ema','sma','wma','donchian','volume','rsi','atr','atrpct','adx','cci','williams','roc','rvol')},
        'bb': {'period','multiplier'}, 'keltner': {'period','atrPeriod','multiplier'},
        'psar': {'step','maximum'}, 'supertrend': {'period','multiplier'}, 'vwap': set(),
        'macd': {'fast','slow','signal'}, 'stochastic': {'period','k','d'}, 'stochrsi': {'period','smooth','k','d'},
    }
    for study in studies:
        if not isinstance(study, dict) or set(study) - {'id','type','enabled','params'}:
            raise ValueError('Invalid study')
        if study.get('type') not in allowed or not isinstance(study.get('id'), str) or not 1 <= len(study['id']) <= 64 or study['id'] in ids:
            raise ValueError('Invalid or duplicate study identity')
        ids.add(study['id'])
        if not isinstance(study.get('enabled'), bool) or not isinstance(study.get('params'), dict) or len(study['params']) > 8:
            raise ValueError('Invalid study parameters')
        for key, value in study['params'].items():
            if key not in parameters[study['type']] or isinstance(value, bool) or not isinstance(value, (int, float)) or not 0 < value <= 500:
                raise ValueError('Invalid study parameter value')
            if key not in {'multiplier','step','maximum'} and value != int(value):
                raise ValueError('Study periods must be whole numbers')
        if study['type'] == 'macd' and study['params'].get('fast',12) >= study['params'].get('slow',26):
            raise ValueError('MACD fast period must be below its slow period')
        if study['type'] == 'psar' and study['params'].get('step',.02) > study['params'].get('maximum',.2):
            raise ValueError('SAR step must not exceed its maximum')
