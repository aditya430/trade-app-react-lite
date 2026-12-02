from fastapi import HTTPException, Request
from fastapi.responses import Response, FileResponse
from .engine import BOOKS
from app.services.instrument_master import display_read


def register(app):
    for scanner,(_,slug) in BOOKS.items():register_book(app,scanner,slug)


def register_book(app,scanner,slug):
    def snapshot():
        from .service import read_payload
        from app.services.futures_revaluation import overlay
        return overlay(read_payload(scanner),scanner)
    def export(format:str='csv'):
        from .service import ledger
        from app.services.daily_trend.service import csv_text
        text=csv_text(ledger(scanner))
        return {'csv':text} if format=='json' else Response(text,media_type='text/csv',headers={'Content-Disposition':f'attachment; filename="{slug}_paper_ledger.csv"'})
    def detail(key:str):
        from .service import detail as load
        row=load(scanner,key)
        if not row:raise HTTPException(404,'Strategy setup / trade not found')
        return row
    @display_read
    def chart(symbol:str,tf:str='1D',instrument:str='cash',setup_id:str=''):
        from app import api_server as api
        from .service import detail as load
        if tf not in api.TIMEFRAMES or instrument not in {'cash','futures'}:raise HTTPException(400,'Unsupported chart selection')
        row=load(scanner,setup_id) if setup_id else None
        if setup_id and (not row or row['symbol']!=symbol.upper()):raise HTTPException(404,'Chart does not match the saved strategy record')
        if instrument=='cash':
            result=api.chart(symbol,tf,'cash')
            if result.get('candles') or tf!='1D':return result
            # The detailed setup/trade already stores real completed cash
            # candles. Use those while the shared archive/catalogue warms;
            # never splice cash bars into a futures chart or invent live bars.
            source=(row or {}).get('signal_at_entry') or row or {}
            saved=source.get('source_candles') or []
            if saved:
                candles=sorted((dict(b) for b in saved),key=lambda b:b['time'])
                return {**result,'status':'ok','candles':candles,
                        'history':{**(result.get('history') or {}),'pending':True,'source':'recorded_strategy_candles','available_through':candles[-1]['time']},
                        'warning':f"Showing recorded cash candles through {candles[-1]['time']}; latest shared history is being prepared.",
                        **api.chart_overlays(candles,tf)}
            return {**result,'reason':result.get('reason') or 'Cash chart history is being prepared; no substitute price data is drawn.'}
        contract=(row or {}).get('contract') or (row or {}).get('entry_contract') or {}
        if not contract.get('instrument_key'):return {'status':'unavailable','candles':[],'reason':'No frozen futures contract for this setup yet'}
        interval,days,bucket=api.TIMEFRAMES[tf];today=api.now_ist().date()
        raw=api.get_historical_candles_cached(api.chart_client(),contract['instrument_key'],interval,(today-api.timedelta(days=days)).isoformat(),today.isoformat())
        candles=api.candles_from_payload(((raw or {}).get('data') or {}).get('candles') or [])
        if bucket:candles=api.resample(candles,bucket)
        return {'status':'ok' if candles else 'unavailable','symbol':symbol,'tf':tf,'instrument':'futures','contract':contract['contract'],'candles':candles,'history':raw.get('_chart_history',{}),'pivots':{},'swings':[],'overlays':{}}
    if scanner=='leaderPullback21':
        def research():
            from .service import research_summary
            return research_summary() or {}
        def research_ledger(format:str='csv'):
            from .service import RESEARCH_ROOT
            if format=='json':return {'csv':(RESEARCH_ROOT/'trades.csv').read_text()}
            return FileResponse(RESEARCH_ROOT/'trades.csv',media_type='text/csv',filename='EMA21_EMA50_6pct_10year_backtest_ledger.csv')
        def manual_fill(payload:dict,request:Request):
            if not getattr(request.state,'user',{}).get('is_admin'):raise HTTPException(403,'Admin access is required to record a manual paper fill')
            if payload.get('confirm_current') is not True:raise HTTPException(400,'Confirm that this is a price you are observing now')
            from .service import save_manual_fill
            try:
                save_manual_fill(str(payload.get('action_id','')),payload.get('price'),str(payload.get('note','')),str(request.state.user.get('username') or request.state.user.get('id')),str(payload.get('request_id','')),index_price=payload.get('index_price'))
            except (ValueError,TypeError) as exc:raise HTTPException(400,str(exc))
            return snapshot()
        app.add_api_route(f'/api/scanners/{slug}/research',research,methods=['GET'],name=scanner+'_research')
        app.add_api_route(f'/api/scanners/{slug}/research/ledger',research_ledger,methods=['GET'],name=scanner+'_research_ledger')
        app.add_api_route(f'/api/scanners/{slug}/manual-fill',manual_fill,methods=['POST'],name=scanner+'_manual_fill')
    app.add_api_route(f'/api/scanners/{slug}',snapshot,methods=['GET'],name=scanner+'_snapshot')
    app.add_api_route(f'/api/scanners/{slug}/export',export,methods=['GET'],name=scanner+'_export')
    app.add_api_route(f'/api/scanners/{slug}/signals/{{key}}',detail,methods=['GET'],name=scanner+'_detail')
    app.add_api_route(f'/api/scanners/{slug}/charts/{{symbol}}',chart,methods=['GET'],name=scanner+'_chart')
