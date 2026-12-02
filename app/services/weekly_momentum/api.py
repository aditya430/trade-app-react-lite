from app.services.instrument_master import display_read
"""Endpoints share the global scanner permission middleware."""
import base64

from fastapi import HTTPException
from fastapi.responses import FileResponse, Response


def register(app):
    @app.get('/api/scanners/weekly-momentum-12m')
    def snapshot():
        from .service import read_payload
        from app.services.futures_revaluation import overlay
        try:return overlay(read_payload(),'weeklyMomentum12m')
        except Exception:raise HTTPException(503,'Weekly Momentum database unavailable; check PostgreSQL and strategy tables')

    @app.get('/api/scanners/weekly-momentum-12m/export')
    def export(format:str='csv'):
        from .service import csv_text, ledger_rows
        content=csv_text(ledger_rows())
        if format=='json':return {'csv':content}
        return Response(content,media_type='text/csv',headers={'Content-Disposition':'attachment; filename="Weekly_Momentum_12M_paper_ledger.csv"'})

    @app.get('/api/scanners/weekly-momentum-12m/research')
    def research():
        from .research import metadata
        return metadata()

    @app.get('/api/scanners/weekly-momentum-12m/research/{key}')
    def download(key:str,format:str='file'):
        from .research import attachment
        try:path=attachment(key)
        except (ValueError,FileNotFoundError) as exc:raise HTTPException(404,str(exc))
        if format=='json':return {'filename':path.name,'base64':base64.b64encode(path.read_bytes()).decode()}
        return FileResponse(path,media_type='application/zip',filename=path.name)

    @app.get('/api/scanners/weekly-momentum-12m/signals/{key}')
    def detail(key:str):
        from .service import detail as read_detail
        value=read_detail(key)
        if not value:raise HTTPException(404,'Weekly Momentum setup or trade not found')
        return value

    @app.get('/api/scanners/weekly-momentum-12m/charts/{symbol}')
    @display_read
    def chart(symbol:str,tf:str='1D',instrument:str='cash',setup_id:str=''):
        from app import api_server as api
        from .service import detail as read_detail
        if tf not in api.TIMEFRAMES or instrument not in ('cash','futures'):raise HTTPException(400,'Unsupported chart selection')
        row=read_detail(setup_id) if setup_id else None
        if setup_id and (not row or row['symbol']!=symbol.upper()):raise HTTPException(404,'Setup does not match symbol')
        if instrument=='cash' or not row or not row.get('futures_instrument_key'):return api.chart(symbol,tf,instrument)
        key=row['futures_instrument_key'];interval,days,bucket=api.TIMEFRAMES[tf];today=api.now_ist().date()
        raw=api.get_historical_candles_cached(api.chart_client(),key,interval,(today-api.timedelta(days=days)).isoformat(),today.isoformat())
        candles=api.candles_from_payload(((raw or {}).get('data') or {}).get('candles') or [])
        if bucket:candles=api.resample(candles,bucket)
        return {'status':'ok' if candles else 'unavailable','symbol':symbol,'tf':tf,'instrument':instrument,'candles':candles,'contract':key,'history':raw.get('_chart_history',{}),'pivots':{},'swings':[],'overlays':{}}
