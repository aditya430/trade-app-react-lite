"""Exact-contract paired chart reads, with bounded cache and no ledger mutation."""
import copy
import threading
import time
from app.services.instrument_master import display_read
from datetime import datetime,timedelta

from .engine import IST,BOOKS,stamp
from .service import detail,read_payload
from .data import key_for

_CACHE={}
_LOCK=threading.Lock()


@display_read
def chart(scanner,symbol,tf='5m',identity='',book=None,preview_side='',instrument='cash'):
    if tf not in ('5m','15m','1h','1D'):raise ValueError('Unsupported chart timeframe')
    if preview_side not in ('','CE','PE'):raise ValueError('Unsupported preview option side')
    if instrument not in ('cash','futures'):raise ValueError('Choose cash or futures for the underlying chart')
    payload=read_payload(scanner,book)
    row=detail(scanner,identity) if identity else None
    if row is None:
        row=next((r for r in payload.get('watchlist',[])+payload.get('rows',[]) if r.get('symbol')==symbol and (not identity or identity in (r.get('setup_id'),r.get('trade_id')))),None)
    if not row or row['symbol']!=symbol or book and row.get('book')!=book:raise LookupError('Saved signal or trade does not match this strategy, book and symbol')
    now=datetime.now(IST)
    from app.services.chart_history import DISPLAY_PAGE,page_info
    page=DISPLAY_PAGE.get() or {}
    key=(scanner,symbol,tf,identity,book,preview_side,instrument,row.get('evaluated_at'),row.get('side'),
        row.get('instrument_key'),(row.get('selected_contract') or {}).get('instrument_key'),str(now.date()),page.get('before'))
    with _LOCK:
        cached=_CACHE.get(key)
        if cached and time.monotonic()-cached[0]<(1 if cached[1].get('history',{}).get('pending') else 25):return copy.deepcopy(cached[1])
    from app.services.upstox_client import UpstoxClient
    from app.services.stock_option_intra.data import candles
    client=UpstoxClient();client.history_resolution_seconds=60
    client._market_data_include_forming=True;client._market_data_chart=True
    end=now.date()
    start=end-timedelta(days=600 if tf=='1D' else 7)
    interval={'1D':'day','5m':'5minute','15m':'15minute','1h':'1hourly'}[tf];errors=[];history_info={}
    def read(instrument,option=False,expiry=None,label=None):
        if not instrument:return []
        label=label or ('Option' if option else 'Underlying')
        from app.services.chart_history import chart_payload
        # Keep the archive/live-tail reader on this response's session clock.
        # A second independently sampled date can skip the shared current tail.
        archived = chart_payload(instrument, interval, start, end, client=client, now=now)
        rows = candles(archived['data']['candles']) if archived is not None else []
        if archived and archived.get('_chart_warning'):errors.append(label+' chart: '+archived['_chart_warning'])
        if archived is None:
            from app.services.candle_cache import get_cached_candle_payload
            saved = get_cached_candle_payload(instrument, interval) or {}
            rows = candles((saved.get('data') or {}).get('candles') or [])
        history_info[label.lower()] = (archived or {}).get('_chart_history', {})
        rows=sorted({r['time']:r for r in rows}.values(),key=lambda r:r['time'])
        if not rows:errors.append(f'{label} candles are not yet available for this exact instrument; stored data preparation is pending')
        if interval!='day' and rows and stamp(rows[-1]['time']).date()<end:
            from app.services.market_candles import is_exchange_session
            if is_exchange_session(end):errors.append(f'{label} chart reaches {stamp(rows[-1]["time"]).date()}; candles for {end} are still pending. No substitute instrument is drawn.')
        # The shared display reader returns this exact timeframe, composed only
        # from complete retained source bars. Do not require raw minutes again
        # after their retention period, or reinterpret 5m bars as 1m candles.
        return rows
    cash_key=row.get('cash_key') or key_for(symbol)
    future=None
    if instrument=='futures':
        from app.services.chart_instruments import current_future
        future=current_future(symbol,now.date())
    underlying_key=future['instrument_key'] if future else cash_key
    underlying=read(underlying_key);option_key=row.get('instrument_key') or row.get('selected_contract',{}).get('instrument_key')
    preview=False;reference=[];option_contract=row.get('contract') or row.get('selected_contract',{}).get('contract')
    option_expiry=row.get('expiry') or row.get('selected_contract',{}).get('expiry')
    option_side=row.get('side') or preview_side or None
    supertrend_book=row['book']=='nifty_supertrend'
    if not option_key and underlying and not supertrend_book:
        # A chart preview is independent of entry eligibility. It has its own
        # exact contract label and never writes a signal, fill or paper position.
        from .data import contracts
        from .engine import contract_for
        from .service import settings
        side=preview_side or row.get('side')
        if side in ('CE','PE'):
            try:
                reference=read(cash_key,label='Cash reference') if instrument=='futures' else underlying
                selected=contract_for(getattr(contracts,'__wrapped__',contracts)(symbol,str(now.date())),side,reference[-1]['close'],now,settings(row['book']),row['book']) if reference else None
                if selected:
                    option_key=selected['instrument_key'];option_contract=selected['contract'];option_expiry=selected['expiry'];option_side=side;preview=True
            except Exception:errors.append('Option preview catalogue unavailable')
    premium=read(option_key,True,option_expiry)
    if not option_key:errors.append('Waiting for a qualified weekly contract near the premium reference; no ATM/monthly substitute is drawn' if supertrend_book else 'Choose CE or PE to preview a current monthly option; no eligible saved option contract is available')
    studies=None
    if supertrend_book and instrument=='cash':
        from .nifty_supertrend import chart_studies
        from .engine import Settings
        from .service import settings
        from app.services.chart_history import chart_payload
        from app.services.chart_timeframes import candles_from_payload
        from app.services.market_hours import saved_exchange_holidays
        daily=chart_payload(cash_key,'day',end-timedelta(days=400),end,client=client,now=now)
        daily_rows=candles_from_payload((daily or {}).get('data',{}).get('candles',[]))
        history_info['pivot_context']={'pending':(daily or {}).get('_chart_history',{}).get('pending',False)}
        config=Settings(**row['parameters']) if row.get('parameters') else settings(row['book'])
        studies=chart_studies(underlying,daily_rows,config,saved_exchange_holidays())
    trades=[p for p in payload.get('open_positions',[])+payload.get('closed_trades',[]) if row.get('trade_id') and p.get('trade_id')==row['trade_id'] and p.get('instrument_key')==option_key]
    value={'symbol':symbol,'tf':tf,'book':row['book'],'underlying':underlying,'option':premium,'trades':trades,
           'instrument':instrument,'underlying_instrument_key':underlying_key,'underlying_contract':future['contract'] if future else symbol+' cash / spot',
           'chart_session':end.isoformat(),'option_side':option_side,'history':{**page_info(history_info.values()),**history_info},
           'signal':row,'option_contract':option_contract,'option_instrument_key':option_key,'preview_only':preview,'studies':studies,
           'preview_reference_at':reference[-1]['time'] if preview and reference else None,'preview_reference_price':reference[-1]['close'] if preview and reference else None,
           'preview_reference_instrument':'cash/spot' if preview else None,
           'underlying_last_at':underlying[-1]['time'] if underlying else None,'option_last_at':premium[-1]['time'] if premium else None,
           'message':'; '.join(errors),'status':'partial' if errors else 'ok'}
    with _LOCK:
        _CACHE[key]=(time.monotonic(),value)
        while len(_CACHE)>100:_CACHE.pop(next(iter(_CACHE)))
    return copy.deepcopy(value)
