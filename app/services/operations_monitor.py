from __future__ import annotations

import hashlib


import logging


import os


import re


import threading


import time


from collections import OrderedDict, deque


from datetime import datetime, timezone


from pathlib import Path


_LOCK = threading.RLock()


_STARTED = time.time()


_ERRORS = OrderedDict()


_TIMINGS = OrderedDict()


_COUNTS = {}


_WORKERS = {}


_LIMIT = 200


def clean(value, limit=1000):
    value = str(value or "")
    value = re.sub(r"https?://[^\s)\]]+", "[address hidden]", value)
    value = re.sub(r"(?i)(bearer\s+)[^\s]+", r"\1[hidden]", value)
    value = re.sub(
        r"(?i)(token|password|secret|authorization|api[_-]?key|cookie)([\s:=\"\']+)[^\s,;]+", r"\1=[hidden]", value
    )
    value = re.sub(r"\b[A-Za-z0-9_\-]{40,}\b", "[identifier hidden]", value)
    # Database exceptions may include SQL and bound parameters; those are not diagnostics.
    value = re.split(r"\[SQL:|\[parameters:", value)[0]
    return value[:limit]


def error(source, kind, detail=""):
    source, kind, detail = clean(source, 180), clean(kind, 100), clean(detail)
    key = hashlib.sha256(f"{source}|{kind}|{detail}".encode()).hexdigest()[:16]
    now = datetime.now(timezone.utc).isoformat()
    with _LOCK:
        item = _ERRORS.pop(key, None) or {
            "id": key,
            "source": source,
            "kind": kind,
            "detail": detail,
            "first_at": now,
            "count": 0,
        }
        item.update(last_at=now, count=item["count"] + 1)
        _ERRORS[key] = item
        while len(_ERRORS) > _LIMIT:
            _ERRORS.popitem(last=False)
    return key


def timing(name, seconds, failed=False):
    if not isinstance(seconds, (float, int)) or seconds < 0:
        return
    with _LOCK:
        item = _TIMINGS.get(name)
        if item is None:
            if len(_TIMINGS) >= _LIMIT:
                _TIMINGS.popitem(last=False)
            item = _TIMINGS[name] = {"count": 0, "errors": 0, "total_ms": 0, "max_ms": 0, "samples": deque(maxlen=128)}
        ms = seconds * 1000
        item["count"] += 1
        item["errors"] += int(failed)
        item["total_ms"] += ms
        item["max_ms"] = max(item["max_ms"], ms)
        item["samples"].append(ms)


def count(name):
    with _LOCK:
        _COUNTS[name] = _COUNTS.get(name, 0) + 1


def track_worker(thread):
    with _LOCK:
        _WORKERS[thread.name] = thread
    return thread


def measurements():
    with _LOCK:
        timings = []
        for name, item in _TIMINGS.items():
            samples = sorted(item["samples"])
            timings.append(
                {
                    "name": name,
                    "count": item["count"],
                    "errors": item["errors"],
                    "average_ms": round(item["total_ms"] / item["count"], 1),
                    "p95_ms": round(samples[min(len(samples) - 1, int(len(samples) * 0.95))], 1),
                    "max_ms": round(item["max_ms"], 1),
                }
            )
        return {
            "started_at": datetime.fromtimestamp(_STARTED, timezone.utc).isoformat(),
            "process_id": os.getpid(),
            "uptime_seconds": int(time.time() - _STARTED),
            "timings": sorted(timings, key=lambda item: item["p95_ms"], reverse=True),
            "counters": dict(_COUNTS),
            "errors": list(reversed(list(_ERRORS.values()))),
            "workers": [
                {"name": name, "state": "running" if thread.is_alive() else "stopped"}
                for name, thread in _WORKERS.items()
            ],
        }


class ErrorCapture(logging.Handler):
    def emit(self, record):
        try:
            kind = record.exc_info[0].__name__ if record.exc_info and record.exc_info[0] else record.levelname
            # Keep arbitrary log arguments private. Call sites can explicitly
            # attach an internal operation name, without publishing account IDs.
            detail = str(record.msg)
            operation = getattr(record, 'operation', None)
            if operation:
                detail += ' · Operation: ' + clean(operation, 100)
            if record.exc_info and record.exc_info[1]:
                exc, trace = record.exc_info[1], record.exc_info[2]
                while trace and trace.tb_next:
                    trace = trace.tb_next
                if trace:
                    code = trace.tb_frame.f_code
                    detail += f' · {Path(code.co_filename).name}:{trace.tb_lineno} ({code.co_name})'
                from sqlalchemy.exc import DBAPIError
                if isinstance(exc, DBAPIError) or type(exc).__module__.startswith(('psycopg', 'sqlite3')):
                    # Native database errors can include SQL in LINE / QUERY
                    # fields as well as SQLAlchemy's usual [SQL:] suffix.
                    detail += ' · Database operation failed; SQL and parameters are not captured'
                else:
                    detail += ' · ' + clean(str(exc), 600)
            error(record.name, kind, detail)
        except Exception:
            pass


def install_logging():
    root = logging.getLogger()
    if not any(isinstance(handler, ErrorCapture) for handler in root.handlers):
        root.addHandler(ErrorCapture(level=logging.ERROR))


def freshness(record, scanner_id, now=None):
    from app.services.admin_system_health import SCANNER_EXPECTATIONS, _parse_source_time
    from app.services.market_hours import is_market_hours

    now = now or datetime.now(timezone.utc)
    if str(record.get("status")) == "paused":
        return {"state": "paused"}
    if str(record.get("status")) in {"error", "unavailable", "not_started"}:
        return {"state": "unavailable"}
    cadence, max_age = SCANNER_EXPECTATIONS.get(scanner_id, ("daily", 36 * 3600))
    source = _parse_source_time(record.get("source_data_at"), cadence)
    # A successful HTTP response or cache build does not establish source freshness.
    age = (now - source).total_seconds() if source else None
    current = bool(is_market_hours(now) and age is not None and 0 <= age <= max_age)
    return {"state": "current" if current else "saved"}
