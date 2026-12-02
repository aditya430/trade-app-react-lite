"""Strict, read-only downloads for research; never fall back to live quotes.

The shared live cache can trim minute history or contain stream bars without OI.
Research uses bounded broker requests instead and reports failures explicitly.
"""
from datetime import date, datetime, timedelta
from urllib.parse import quote
import math
import re
import requests
from .data import candles
from .engine import IST

DATA_VERSION = 'option-replay-history-v2'


class ResearchDataError(ValueError):
    def __init__(self, reason, *, stage, symbol=None, status=None, code=None, fatal=False, **context):
        self.detail = {k: v for k, v in dict(symbol=symbol, stage=stage, http_status=status,
                                            provider_code=code, reason=reason, **context).items() if v is not None}
        self.fatal = fatal
        self.retry_after = context.get('retry_after_seconds')
        self.family = context.get('request_pool')
        self.provider_cooldown = context.get('limit_source') == 'provider_cooldown'
        label = f'{symbol} · ' if symbol else ''
        reference = ' / '.join(str(v) for v in (status, code) if v)
        super().__init__(f'{label}{stage}: {reason}' + (f' ({reference})' if reference else ''))


def provider_error(exc, *, stage, symbol=None, **context):
    """Only expose known fields, never exception URLs, headers or raw response text."""
    response = getattr(exc, 'response', None)
    status = getattr(response, 'status_code', None)
    code = None
    if response is not None:
        try:
            payload = response.json()
            errors = payload.get('errors') or [payload]
            for row in errors:
                candidate = row.get('errorCode') or row.get('error_code') or row.get('code')
                if isinstance(candidate, str) and re.fullmatch(r'UDAPI\d+', candidate):
                    code = candidate
                    break
        except (ValueError, TypeError, AttributeError):
            pass
    if type(exc).__name__=='CandleInputPending':
        reason=str(exc)
    elif code == 'UDAPI1149':
        reason = 'Upstox denied expired-contract data: this endpoint requires an Upstox Plus subscription. Check historical-data access on the connected account.'
    elif status == 401 or code == 'UDAPI100050':
        reason = 'Upstox login/token is invalid or expired. Reconnect Upstox on this installation, then start a new run.'
    elif status == 403:
        reason = 'Upstox denied access. Check account permissions for the requested historical-data endpoint.'
    elif status == 429:
        wait=getattr(exc,'retry_after',None);pool=getattr(exc,'family',None)
        source='provider cooldown' if getattr(exc,'provider_cooldown',True) else 'local budget'
        reason = (f'Market-data request limit reached ({source})'+(f' for {pool}' if pool else '')+
                  (f'; automatic retry in {wait} seconds.' if wait else '; automatic collection retries after the cooldown.')+
                  ' Stored positions remain available; fresh executable quotes are still required.')
        context.update(retry_after_seconds=wait or 60,request_pool=pool or 'history',
                       limit_source='provider_cooldown' if getattr(exc,'provider_cooldown',True) else 'local_budget')
    elif status is not None and status >= 500:
        reason = 'Upstox historical-data service is unavailable. Retry when the provider recovers.'
    elif code in ('UDAPI100011', 'UDAPI1021'):
        reason = 'Upstox rejected the instrument key. Refresh the instrument catalog and retry this month.'
    elif isinstance(exc, requests.exceptions.Timeout):
        reason = 'Upstox historical-data request timed out. Check connectivity and retry.'
    elif isinstance(exc, requests.exceptions.ConnectionError):
        reason = 'Cannot connect to Upstox. Check network access on the data machine.'
    elif status is not None:
        reason = 'Upstox rejected the historical-data request. The HTTP status, provider code and failing stage identify the request to investigate.'
    else:
        reason = 'Market-data download failed. Check provider connectivity and the local service log.'
    fatal = status in (401, 403, 429) or (status is not None and status >= 500) or code in ('UDAPI1149', 'UDAPI100050') or isinstance(exc, (requests.exceptions.ConnectionError, requests.exceptions.Timeout))
    return ResearchDataError(reason, stage=stage, symbol=symbol, status=status, code=code, fatal=fatal, **context)


def rate_limit_state(error,now):
    """Preserve a real retry deadline through wrapped errors and restarts."""
    detail=error if isinstance(error,dict) else getattr(error,'detail',{})
    response=getattr(error,'response',None)
    status=detail.get('http_status') or getattr(response,'status_code',None)
    if status!=429:return None
    seconds=detail.get('retry_after_seconds') or getattr(error,'retry_after',None)
    if seconds is None and response is not None:seconds=response.headers.get('Retry-After')
    try:seconds=float(seconds)
    except (TypeError,ValueError):seconds=60
    if not math.isfinite(seconds):seconds=60
    seconds=max(1,math.ceil(seconds))
    return {'source':detail.get('limit_source') or ('provider_cooldown' if getattr(error,'provider_cooldown',True) else 'local_budget'),
        'family':detail.get('request_pool') or getattr(error,'family',None) or 'history',
        'observed_at':now.isoformat(),'retry_at':(now+timedelta(seconds=seconds)).isoformat(),'retry_after_seconds':seconds}


def retry_pending(recovery,now):
    try:return bool(recovery and datetime.fromisoformat(recovery['retry_at'])>now)
    except (KeyError,TypeError,ValueError):return False


def live_failure(exc, *, stage):
    """Readable live diagnostics with no provider URLs or response secrets."""
    if isinstance(exc,ResearchDataError) or type(exc).__name__ in {'CandleInputPending','CandleResponseError'}:return str(exc)
    cause=exc
    while cause.__cause__ is not None:cause=cause.__cause__
    if isinstance(cause,requests.exceptions.RequestException):return str(provider_error(cause,stage=stage))
    if isinstance(exc,ValueError) and str(exc).startswith(('Connect Upstox','Market data login required','No usable NSE stock futures','Completed cash OHLC pending')):
        return str(exc)
    if isinstance(exc,ValueError) and 'calendar unavailable' in str(exc):return stage+': exchange calendar unavailable; retrying safely'
    if not isinstance(exc,requests.exceptions.RequestException):
        field=f"; missing field {exc.args[0]}" if isinstance(exc,KeyError) and exc.args and re.fullmatch(r'[a-z_]{1,40}',str(exc.args[0])) else ''
        return f'{stage}: data preparation failed ({type(exc).__name__}{field}). See the service log for the failed operation.'
    return str(provider_error(exc,stage=stage))


def request(client, path, *, stage, symbol=None, params=None, **context):
    try:
        payload = client._request('GET', path, **({'params': params} if params else {}))
    except requests.exceptions.RequestException as exc:
        raise provider_error(exc, stage=stage, symbol=symbol, **context) from exc
    # Some gateways return an error envelope with HTTP 200.
    if isinstance(payload, dict) and (payload.get('status') == 'error' or payload.get('errors')):
        response = requests.Response()
        response.status_code = 400
        response.json = lambda: payload
        raise provider_error(requests.HTTPError(response=response), stage=stage, symbol=symbol, **context)
    if not isinstance(payload, dict):
        raise ResearchDataError('Provider returned an invalid response.', stage=stage, symbol=symbol, **context)
    return payload


def history(client, key, interval, start, end, *, expired=False, stage='minute history', symbol=None, broker_only=False):
    """Preserve raw OI, split all minute ranges, and keep only requested dates.

    Do not use get_historical_candles: its live fallback can turn an HTTP failure
    into an empty response or return today's intraday candles for an older range.
    """
    first, last = date.fromisoformat(str(start)), date.fromisoformat(str(end))
    if not key:
        raise ResearchDataError('Underlying instrument key unavailable.', stage=stage, symbol=symbol)
    if interval not in {'1minute','5minute','day'}:
        raise ValueError('Option research downloads require minute (1m/5m) or completed daily candles')
    live_resolution=getattr(client,'history_resolution_seconds',None)
    if interval in ('1minute','5minute') and not expired and not broker_only and isinstance(live_resolution,(int,float)):
        from app.services.market_candles import history as shared_history
        payload=shared_history(client,key,interval,first,last,
            lambda a,b:{'data':{'candles':[[r['time'],r['open'],r['high'],r['low'],r['close'],r.get('volume',0),r.get('oi')] for r in history(client,key,interval,a,b,stage=stage,symbol=symbol,broker_only=True)]}})
        return candles((payload.get('data') or {}).get('candles') or [])
    today = datetime.now(IST).date()
    # Daily data is only a prior-session baseline, never today's forming bar.
    if interval=='day':last=min(last,today-timedelta(days=1))
    rows = []
    cursor = first
    token = quote(str(key), safe='')
    while cursor <= last:
        # 5m allows longer broker ranges; keep chunks bounded.
        until = min(cursor + timedelta(days=6 if interval=='1minute' else 27), last) if interval!='day' else last
        if not expired and cursor == today:
            path = f'/historical-candle/intraday/{token}/{interval}'
        else:
            # Today's active session is provided by the intraday endpoint only.
            if not expired and until >= today:
                until = today - timedelta(days=1)
            prefix = '/expired-instruments' if expired else ''
            path = f'{prefix}/historical-candle/{token}/{interval}/{until}/{cursor}'
        payload = request(client, path, stage=stage, symbol=symbol,
                          from_date=cursor.isoformat(), to_date=until.isoformat())
        rows.extend((payload.get('data') or {}).get('candles') or [])
        cursor = until + timedelta(days=1)
    return [r for r in candles(rows) if first.isoformat() <= r['time'][:10] <= last.isoformat()]
