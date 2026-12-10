"""One leased Upstox stream, dynamic subscriptions and bounded repair workers.

Both API and collector may launch a candidate. Only the lease owner connects;
followers read the same persisted candle/BBO store and can take over after death.
"""
from datetime import datetime
import logging
import os
import threading
import time
from uuid import uuid4

from .market_data_store import STORE,FeedBuffer,IST

LOG=logging.getLogger(__name__)
def capture_hours():
    from .market_hours import is_trading_day
    now=datetime.now(IST)
    # Connect before the open and retain the closing minute after 15:30.
    return is_trading_day(now) and 540<=now.hour*60+now.minute<935


LIMIT=min(1500,max(100,int(os.getenv('MARKET_STREAM_MAX_INSTRUMENTS','1500'))))
_LOCK=threading.Lock();_THREAD=None;_STOP=None


def seed_targets(store=STORE):
    from .instrument_master import get_equity_fo_underlyings
    from .fetcher import get_instrument_key,_resolve_stock_futures_instrument_key
    keys=set()
    for symbol in list(get_equity_fo_underlyings())+['NIFTY','BANKNIFTY','NIFTY500','SENSEX']:
        try:
            key=get_instrument_key(symbol)
            if key:keys.add(key)
        except ValueError:continue
        try:
            key=_resolve_stock_futures_instrument_key(symbol)
            if key:keys.add(key)
        except (ValueError,LookupError):pass
    # Cash and nearest futures feed every paper book. Bulk analytical option
    # quotes must not evict this foundation when the socket reaches capacity.
    store.demand(keys,'fno_core',priority=80,ttl=180)
    return keys


def reconcile_subscriptions(socket,keys):
    current=set(socket.subscribed_keys);wanted=set(keys)
    # Remove first so changing contracts cannot briefly exceed the feed limit.
    for name,values in [('unsubscribe',current-wanted),('subscribe',wanted-current)]:
        values=sorted(values)
        for start in range(0,len(values),100):getattr(socket,name)(values[start:start+100])


def stream_stalled(connected_at,last_feed_at,now,wall_now):
    # A connected socket is not proof of incoming market data. Allow the
    # initial snapshot time to arrive, then reconnect a silent feed. Old bars
    # remain old; the watchdog never promotes them to fresh observations.
    if connected_at is None or now-connected_at<45:return False
    return last_feed_at is None or not -2<=wall_now-last_feed_at<=30


def run(stop,*,store=STORE,client_factory=None,socket_factory=None,market_open=None,seeder=None):
    from .upstox_client import UpstoxClient
    from .upstox_websocket import UpstoxWebSocketClient
    from .market_candles import repair_once
    client_factory=client_factory or UpstoxClient;socket_factory=socket_factory or UpstoxWebSocketClient
    market_open=market_open or capture_hours;seeder=seeder or seed_targets
    owner=uuid4().hex;socket=None;socket_thread=None;repairs_stop=None;repair_threads=[]
    last_error=None;auth_generation=None;connected_at=None
    lease_deadline=[0.0]
    buffer=FeedBuffer(store);last_seed=last_renew=last_clean=0;next_connect=0;backoff=5
    def close_socket():
        nonlocal socket,socket_thread,connected_at
        if socket:
            socket.stop()
            if socket_thread:socket_thread.join(timeout=2)
        socket=socket_thread=None;connected_at=None
    try:
        while not stop.is_set():
            now=time.monotonic()
            try:
                if now-last_renew>=5:
                    if not store.lease('stream',owner,ttl=45):
                        close_socket()
                        if repairs_stop:repairs_stop.set()
                        stop.wait(2);continue
                    last_renew=now;lease_deadline[0]=time.monotonic()+40
                client=client_factory()
                if not client.is_authenticated():
                    close_socket();store.health(state='waiting',reason='Connect the selected market data provider in Admin')
                    stop.wait(5);continue
                token=str(client.access_token)
                provider = getattr(client, 'data_provider', 'upstox')
                capacity = min(LIMIT, 500) if provider == 'definedge' else LIMIT
                if now-last_seed>=60:
                    try:seeder(store)
                    except Exception:LOG.warning('Core subscription catalogue unavailable; keeping dynamic strategy demands',exc_info=True)
                    last_seed=now
                if repairs_stop is None or repairs_stop.is_set() or getattr(repairs_stop,'token',None)!=token:
                    if repairs_stop:repairs_stop.set()
                    # Capture each stop event; a token rotation cannot revive old workers.
                    repairs_stop=threading.Event();repairs_stop.token=token
                    def start_repair(event=repairs_stop,access=token):
                        from .broker_request_control import LIVE_REPAIR
                        repair_client=client_factory();repair_client.access_token=access
                        repair_client.budget_family=LIVE_REPAIR
                        while not event.is_set() and not stop.is_set() and store.owns('stream',owner):
                            try:repair_once(repair_client,owner,store=store)
                            except Exception:LOG.exception('Shared recovery failed')
                            event.wait(1)
                    repair_threads=[threading.Thread(target=start_repair,name=f'market-gap-repair-{i}',daemon=True) for i in range(2)]
                    for thread in repair_threads:thread.start()
                keys=store.targets(capacity)
                if market_open():
                    if socket and (getattr(socket,'access_token',None)!=token or socket_thread and not socket_thread.is_alive()):
                        close_socket();next_connect=now+backoff;backoff=min(60,backoff*2)
                    if socket is None and keys and now>=next_connect:
                        if not store.lease('stream',owner,ttl=45):continue
                        lease_deadline[0]=time.monotonic()+40
                        if provider == 'definedge':
                            from .definedge_stream import DefineEdgeSocket
                            socket=DefineEdgeSocket(token)
                        else:
                            socket=socket_factory(token)
                        connected_at=now
                        def on_feed(key,feed,bound_socket=socket):
                            # If the owning loop stalls, stop this connection
                            # before its persisted lease can be taken over.
                            if time.monotonic()>=lease_deadline[0]:bound_socket.stop();return
                            buffer.ingest(key,feed)
                        socket.on_feed=on_feed
                        socket.subscribe(keys);socket.connect();socket_thread=socket.start_async()
                    if socket and hasattr(socket, 'heartbeat'):socket.heartbeat()
                    if socket and socket.is_connected():
                        last_feed=store.feed_status().get('last_feed_at')
                        if stream_stalled(connected_at,last_feed,now,store.clock()):
                            close_socket();next_connect=now+backoff;backoff=min(60,backoff*2)
                            last_error='Connected feed stopped delivering fresh observations; reconnecting and retaining queued candle repairs'
                        else:reconcile_subscriptions(socket,keys);backoff=5;last_error=None
                    state='live' if socket and socket.is_connected() else 'connecting'
                else:close_socket();state='market_closed'
                # Check ownership again before publishing. A paused process that
                # lost its lease must not write buffered ticks after takeover.
                if store.owns('stream',owner):
                    buffer.flush(owner=owner)
                    status=store.feed_status();last=status.get('last_feed_at')
                    if state=='live' and last and 0<=store.clock()-last<3 and auth_generation!=token:
                        try:
                            from .market_data_health import record_auth_health
                            record_auth_health(False);auth_generation=token
                        except Exception:LOG.debug('Authentication health persistence unavailable',exc_info=True)
                    store.health(state=state,subscribed=len(socket.subscribed_keys) if socket else 0,capacity=capacity,reason=last_error,
                        deferred=max(0,status['requested_instruments']-capacity))
                if now-last_clean>=3600:store.cleanup();last_clean=now
            except Exception as exc:
                LOG.warning('Shared market data cycle failed (%s)',type(exc).__name__)
                close_socket()
                response=getattr(exc,'response',None);code=getattr(response,'status_code',None)
                try:retry=float(response.headers.get('Retry-After',0)) if response is not None else 0
                except (ValueError,TypeError):retry=0
                next_connect=time.monotonic()+max(backoff,min(900,retry));backoff=min(60,backoff*2)
                last_error='Market data login expired or access denied; reconnect the selected provider' if code in (401,403) else f'Market stream unavailable ({type(exc).__name__}); queued repairs continue'
                if store.owns('stream',owner):store.health(state='reconnecting',reason=last_error)
            stop.wait(1)
    finally:
        if repairs_stop:repairs_stop.set()
        close_socket()
        if store.owns('stream',owner):buffer.flush(owner=owner)
        store.release('stream',owner)
        for thread in repair_threads:thread.join(timeout=2)


def start_market_data_worker():
    from app.services.market_archive.runtime import start_archive_worker
    start_archive_worker()
    global _THREAD,_STOP
    with _LOCK:
        if _THREAD and _THREAD.is_alive():return _THREAD
        _STOP=threading.Event();_THREAD=threading.Thread(target=run,args=(_STOP,),name='shared-market-data',daemon=True);_THREAD.start();return _THREAD


def stop_market_data_worker():
    from app.services.market_archive.runtime import stop_archive_worker
    stop_archive_worker()
    with _LOCK:
        if _STOP:_STOP.set()
    if _THREAD:_THREAD.join(timeout=3)
