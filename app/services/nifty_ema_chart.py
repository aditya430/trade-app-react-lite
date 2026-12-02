"""Read-only chart history for the NIFTY EMA paper ledger; never advances trades."""
from app.services.instrument_master import display_read
from datetime import datetime, timedelta

from app.services.nifty_ema_option_model import IST, _finite, _stamp, ema

TIMEFRAMES = {"5m": 5, "15m": 15, "30m": 30, "1h": 60, "1D": 375}


def chart_candles(rows, now, tf="5m", source_minutes=1):
    """Keep genuine complete buckets and the observed, explicitly forming bar."""
    minutes = TIMEFRAMES[tf]
    buckets = {}
    for row in rows:
        try:
            stamp = _stamp(row.get("time"))
            values = {key: _finite(row.get(key)) for key in ("open", "high", "low", "close")}
            minute = stamp.hour*60+stamp.minute
            if (stamp > now or stamp.second or stamp.microsecond or stamp.weekday() >= 5
                    or not 555 <= minute < 930 or any(v is None or v <= 0 for v in values.values())
                    or values["high"] < max(values["open"], values["close"])
                    or values["low"] > min(values["open"], values["close"])):
                continue
            start_minute = 555 + (minute-555)//minutes*minutes
            start = stamp.replace(hour=start_minute//60, minute=start_minute % 60)
            buckets.setdefault(start, {})[stamp] = values
        except (ValueError, TypeError, KeyError):
            continue
    bars, gaps = [], 0
    for start, group in sorted(buckets.items()):
        end = min(start+timedelta(minutes=minutes), start.replace(hour=15, minute=30))
        complete = end <= now
        expected = [start+timedelta(minutes=i) for i in range(0,int((end-start).total_seconds()/60),source_minutes)]
        if complete and any(slot not in group for slot in expected):
            gaps += 1
            continue
        parts = [group[stamp] for stamp in sorted(group)]
        bars.append({"time": start.isoformat(), "end_time": end.isoformat(), "open": parts[0]["open"],
                     "high": max(p["high"] for p in parts), "low": min(p["low"] for p in parts),
                     "close": parts[-1]["close"], "complete": complete})
    fast, slow = ema([b["close"] for b in bars], 9), ema([b["close"] for b in bars], 21)
    return [{**bar, "ema9": fast[i], "ema21": slow[i]} for i, bar in enumerate(bars)], gaps


def _display_interval():
    from app.services.chart_history import DISPLAY_PAGE
    return {'5m':'5minute','15m':'15minute','30m':'30minute','1h':'1hourly'}.get((DISPLAY_PAGE.get() or {}).get('tf'),'5minute')


def _minute_history(start, end, now):
    from app.services.candle_cache import get_historical_candles_cached
    from app.services.chart_timeframes import candles_from_payload

    from app.services.chart_history import chart_client
    client = chart_client()
    payload = get_historical_candles_cached(client, "NSE_INDEX|Nifty 50", _display_interval(),
        start.isoformat(), end.isoformat())
    return {'rows':candles_from_payload((payload.get("data") or {}).get("candles") or []),'history':payload.get('_chart_history',{})}


def _option_history(trade, start, end, now):
    """Fetch this exact recorded contract; never choose today's strike/expiry."""
    key = trade.get('instrument_key')
    if not key: raise ValueError('Exact option instrument was not recorded for this trade')
    from app.services.chart_history import chart_client, chart_payload
    from app.services.chart_timeframes import candles_from_payload
    client = chart_client()
    interval=_display_interval()
    stored = chart_payload(key, interval, start, end, client=client)
    if stored is not None:
        return {'rows':candles_from_payload(stored['data']['candles']),'history':stored.get('_chart_history',{})}
    from app.services.candle_cache import get_cached_candle_payload
    saved = get_cached_candle_payload(key, interval) or {}
    return {'rows':candles_from_payload((saved.get('data') or {}).get('candles') or []),'history':{}}


def _daily_history(key, start, end, now):
    """Use native archived daily OHLC without requiring 375 minute observations."""
    from app.services.chart_history import chart_client, chart_payload
    from app.services.chart_timeframes import candles_from_payload
    from app.services.candle_cache import get_cached_candle_payload

    payload = chart_payload(key, 'day', start, end, client=chart_client())
    if payload is None:
        payload = get_cached_candle_payload(key, 'day') or {}
    return {'rows': candles_from_payload((payload.get('data') or {}).get('candles') or []),
            'history': payload.get('_chart_history', {})}


def daily_chart_candles(rows, now):
    """Anchor recorded daily bars at session open so execution arrows align."""
    by_day = {}
    for row in rows:
        try:
            stamp = _stamp(row['time']).replace(hour=9, minute=15, second=0, microsecond=0)
            values = {key: _finite(row.get(key)) for key in ('open', 'high', 'low', 'close')}
            if (stamp > now or stamp.weekday() >= 5 or any(v is None or v <= 0 for v in values.values())
                    or values['high'] < max(values['open'], values['close'])
                    or values['low'] > min(values['open'], values['close'])):
                continue
            end = stamp.replace(hour=15, minute=30)
            by_day[stamp.date()] = {**values, 'time': stamp.isoformat(), 'end_time': end.isoformat(),
                                    'complete': end <= now}
        except (ValueError, TypeError, KeyError):
            continue
    bars = [by_day[day] for day in sorted(by_day)]
    fast, slow = ema([bar['close'] for bar in bars], 9), ema([bar['close'] for bar in bars], 21)
    return [{**bar, 'ema9': fast[i], 'ema21': slow[i]} for i, bar in enumerate(bars)], 0


@display_read
def read_chart(*, trade_id=None, tf="5m", now=None, snapshot=None,instrument='cash'):
    from app.services.nifty_ema_option_service import read_payload
    from app.services.chart_history import page_info

    if tf not in TIMEFRAMES:
        raise ValueError("Choose 5m, 15m, 30m, 1h or 1D for the display timeframe")
    if instrument not in ('cash','futures'):raise ValueError('Choose cash or futures for the underlying chart')
    now = _stamp(now or datetime.now(IST))
    snapshot = snapshot if snapshot is not None else read_payload()
    trades = snapshot.get("open_positions", []) + snapshot.get("closed_trades", [])
    selected = next((trade for trade in trades if str(trade.get("id")) == trade_id), None) if trade_id else None
    if trade_id and selected is None:
        raise ValueError("This trade is not in the NIFTY EMA ledger")
    end = now.date()
    start = end-timedelta(days=365)
    warning = None; history_info={}; option_history_info={};future=None
    if instrument=='futures':
        from .chart_instruments import current_future
        future=current_future('NIFTY',end)
    try:
        if future:
            source=_daily_history(future['instrument_key'],start,end,now) if tf=='1D' else _option_history(future,start,end,now)
        else:
            source = _daily_history('NSE_INDEX|Nifty 50', start, end, now) if tf == '1D' else _minute_history(start, end, now)
        if isinstance(source,dict):history_info=source.get('history',{});source=source['rows']
        rows = [row for row in source if start <= _stamp(row["time"]).date() <= end]
        bars, gaps = daily_chart_candles(rows, now) if tf == '1D' else chart_candles(rows, now, tf,history_info.get('bar_minutes',1))
        if gaps:
            warning = f"{gaps} incomplete historical buckets omitted; missing minutes are not fabricated."
        if not bars:
            raise ValueError("No market candles available")
    except Exception:
        bars = []
        # The old snapshot contains correctly seeded 5m EMA values. It is a
        # useful fallback, but never remap those candles to another timeframe.
        if tf == "5m" and instrument=='cash':
            for bar in snapshot.get("chart") or []:
                try:
                    stamp = _stamp(bar["time"])
                    if start <= stamp.date() <= end and stamp+timedelta(minutes=5) <= now:
                        bars.append({**bar, "end_time": (stamp+timedelta(minutes=5)).isoformat(), "complete": True})
                except (ValueError, TypeError, KeyError):
                    continue
        warning = "Extended market history unavailable; showing stored strategy candles." if bars else "Market candles unavailable for this trade/timeframe. Connect Upstox and refresh the chart."
    # Preserve exact engine-seeded EMA readings where a saved 5m snapshot exists.
    if tf == "5m" and instrument=='cash':
        saved = {bar["time"]: bar for bar in snapshot.get("chart") or []}
        bars = [{**bar, **{key: saved[bar["time"]][key] for key in ("ema9", "ema21") if key in saved[bar["time"]]}}
                if bar.get("complete") and bar["time"] in saved else bar for bar in bars]
    option_trade = selected or next((p for p in trades if p.get('status') == 'open'), None)
    if option_trade is None:
        option_trade = next((p for p in sorted(trades,key=lambda p:p.get('entry_time') or '',reverse=True)
                             if p.get('entry_time') and start <= _stamp(p['entry_time']).date() <= end),None)
    option_bars, option_warning = [], None
    if option_trade and option_trade.get('instrument_key'):
        try:
            source = (_daily_history(option_trade['instrument_key'], start, end, now) if tf == '1D'
                      else _option_history(option_trade,start,end,now))
            if isinstance(source,dict):option_history_info=source.get('history',{});source=source['rows']
            source = [row for row in source if start <= _stamp(row['time']).date() <= end]
            option_bars, option_gaps = daily_chart_candles(source,now) if tf == '1D' else chart_candles(source,now,tf,option_history_info.get('bar_minutes',1))
            if option_gaps: option_warning = f'{option_gaps} incomplete option buckets omitted; no candles fabricated.'
            if not option_bars: option_warning = 'No recorded candles available for this exact option contract.'
            elif _stamp(option_bars[-1]['time']).date() < end:
                option_warning = f"Exact option history reaches {_stamp(option_bars[-1]['time']).date()}. Use Focus trade to inspect its recorded executions; no substitute contract is drawn."
        except Exception as exc:
            from app.services.broker_request_control import MarketDataDeferred
            option_warning = str(exc) if isinstance(exc,MarketDataDeferred) else 'Exact-contract option candles unavailable. Check historical option access; stored entries and exits remain visible.'
    else: option_warning = 'Select a trade with its recorded option contract to view the premium chart.'
    return {"status": "ok" if bars else "unavailable", "symbol": "NIFTY", "tf": tf, "signal_timeframe": "5m",
            "instrument":instrument,"underlying_contract":future['contract'] if future else 'NIFTY spot',"underlying_instrument_key":future['instrument_key'] if future else 'NSE_INDEX|Nifty 50',
            "ema": {"fast": 9, "slow": 21, "source": "close", "initialization": "SMA seed then alpha=2/(period+1)", "crossovers": "completed candles only", "cloud": "green above, red below, neutral equal"},
            "candles": bars, "warning": warning, "data_through": bars[-1]["time"] if bars else None,
            "trade_id": trade_id, "history":{**page_info([history_info,option_history_info]),"index":history_info,"option":option_history_info},
            "option": {"candles": option_bars, "warning": option_warning, "instrument_key": (option_trade or {}).get('instrument_key'),
                       "expiry": (option_trade or {}).get('expiry'), "strike": (option_trade or {}).get('strike'),
                       "side": (option_trade or {}).get('side'), "trade": option_trade},
            "note": "Synchronized underlying and exact-contract option charts. Signals retain recorded NIFTY spot rules; changing the displayed instrument does not change signals or execution prices."}
