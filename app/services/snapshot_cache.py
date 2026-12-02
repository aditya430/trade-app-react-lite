"""Single-flight saved read views; cold screen reads never need to do slow work."""
import logging
import threading
import time
from datetime import datetime, timezone
from concurrent.futures import ThreadPoolExecutor
from app.services import operations_monitor as operations

DEFAULT_EXECUTOR=ThreadPoolExecutor(max_workers=2,thread_name_prefix='view-build')


class Snapshot:
    """Serve an expensive payload instantly from its last build; rebuild in the background when stale.

    Live views opt into nonblocking cold reads; older internal callers can still
    request a synchronous first build. Failures retain the last good payload.
    """

    def __init__(self, name: str, build, max_age: float, *, nonblocking=False, restore=None, executor=None, empty=None):
        self.name, self.build, self.max_age = name, build, max_age
        self.value, self.built_at, self.built_at_wall, self._refreshing = None, 0.0, 0.0, False
        self._lock = threading.Lock()
        self._cold_lock = threading.Lock()
        self.nonblocking,self.restore,self.executor=nonblocking,restore,executor or DEFAULT_EXECUTOR
        self.empty=empty
        self._retry_at,self._generation=0.0,0

    def publish(self,value):
        if not isinstance(value,dict):return
        with self._lock:
            self.value,self.built_at,self.built_at_wall=value,time.monotonic(),time.time()
            self._generation+=1

    def _response(self, value: dict | None) -> dict | None:
        if not isinstance(value, dict):
            return value
        result = dict(value)
        result['snapshot_refreshing'] = self._refreshing
        result['snapshot_refresh_failed'] = time.monotonic() < self._retry_at
        if self.built_at_wall:
            result.setdefault("snapshot_updated_at",datetime.fromtimestamp(self.built_at_wall, tz=timezone.utc).isoformat(timespec="seconds"))
            result["snapshot_age_seconds"] = max(0, int(time.time() - self.built_at_wall))
        return result

    def _refresh(self) -> None:
        started = time.monotonic()
        failed = False
        with self._lock:generation=self._generation
        try:
            from app.db import database_workload
            with database_workload('snapshots'):
                if self.value is None and self.restore:
                    restored=self.restore()
                    if restored:
                        with self._lock:
                            if self._generation==generation:self.value=restored
                value = self.build()
            if value is None:raise LookupError('Saved strategy view has not been published yet')
            with self._lock:
                if self._generation==generation:
                    self.value, self.built_at, self.built_at_wall = value, time.monotonic(), time.time()
                self._retry_at=0.0
        except Exception:
            failed = True
            logging.getLogger(__name__).exception("Snapshot refresh failed", extra={"operation": self.name})
        finally:
            operations.timing(f'snapshot:{self.name}:build', time.monotonic()-started, failed)
            with self._lock:
                self._refreshing = False
                if failed:self._retry_at=time.monotonic()+30

    def get(self) -> dict:
        with self._lock:
            value = self.value
            stale = time.monotonic()-self.built_at>self.max_age or isinstance(value,dict) and value.get('status')=='preparing'
            start = (value is not None and stale or value is None and self.nonblocking) and not self._refreshing and time.monotonic()>=self._retry_at
            if start:
                self._refreshing = True
        operations.count(f'cache:snapshot:{self.name}:'+('cold' if value is None else 'stale' if stale else 'hit'))
        if self.nonblocking:
            if start:self.executor.submit(self._refresh)
            if value is not None:return self._response(value)
            pending={'status':'unavailable' if time.monotonic()<self._retry_at else 'preparing','reason':'Saved data preparation will retry; details are in Admin' if time.monotonic()<self._retry_at else 'Preparing saved strategy data','retry_after_seconds':2}
            return {**(self.empty or {}),**pending}
        if value is None:
            # Startup warming and first-login requests can arrive together.
            # Share their first build instead of repeating broker/DB work.
            with self._cold_lock:
                with self._lock:
                    cold = self.value is None
                    if cold:
                        self._refreshing = True
                if cold:
                    self._refresh()
            return self._response(self.value) if self.value is not None else {"status": "unavailable"}
        if start:
            self.executor.submit(self._refresh)
        return self._response(value)
