"""Shared Indian market session helpers (IST)."""
from __future__ import annotations

import logging
import threading
import time
from datetime import date, datetime, timezone
from datetime import time as dt_time
from zoneinfo import ZoneInfo

IST = ZoneInfo("Asia/Kolkata")
MARKET_OPEN_TIME = dt_time(hour=9, minute=15)
MARKET_CLOSE_TIME = dt_time(hour=15, minute=30)
FO_SCANNER_ENTRY_CUTOFF_TIME = dt_time(hour=15, minute=15)


def now_ist(now: datetime | None = None) -> datetime:
    ts = now or datetime.now(timezone.utc)
    if ts.tzinfo is None:
        ts = ts.replace(tzinfo=timezone.utc)
    return ts.astimezone(IST)


def _now_ist(now: datetime | None = None) -> datetime:
    return now_ist(now)


HOLIDAY_STATE_KEY = "exchange_trading_holidays_v1"
_HOLIDAY_RETRY_SECONDS = 600
_HOLIDAYS: dict = {"day": None, "dates": None, "retry_at": 0.0}
_HOLIDAY_LOCK = threading.Lock()


def _load_holidays() -> set[str]:
    """NSE/NFO trading holidays from the broker calendar; the last saved list if it is unreachable."""
    from app.services.runtime_state import get_runtime_state, set_runtime_state
    try:
        from app.services.upstox_client import UpstoxClient
        client = UpstoxClient()
        if client.is_authenticated():
            response = client._request("GET", "/market/holidays")
            rows = response.get("data") if response.get("status") == "success" else None
            if isinstance(rows, list):
                saved = get_runtime_state(HOLIDAY_STATE_KEY, default={}) or {}
                # The broker lists only the current year; keep earlier years.
                dates = sorted(set(saved.get("dates") or []) | {str(row.get("date"))[:10] for row in rows
                                if {"NSE", "NFO"} & set(row.get("closed_exchanges") or [])})
                set_runtime_state(HOLIDAY_STATE_KEY, {"dates": dates, "fetched_at": datetime.now(timezone.utc).isoformat()})
                return set(dates)
    except Exception:
        logging.getLogger(__name__).warning("Exchange holiday calendar unavailable", exc_info=True)
    saved = get_runtime_state(HOLIDAY_STATE_KEY, default={}) or {}
    raise LookupError(set(saved.get("dates") or []))


def exchange_holidays() -> set[str]:
    """ISO dates on which NSE/NFO trading is closed; refreshed once a day, never raises."""
    today = now_ist().date()
    with _HOLIDAY_LOCK:
        if _HOLIDAYS["day"] == today or (_HOLIDAYS["dates"] is not None and time.monotonic() < _HOLIDAYS["retry_at"]):
            return _HOLIDAYS["dates"] or set()
    try:
        dates, day, retry = _load_holidays(), today, 0.0
    except LookupError as fallback:
        dates, day, retry = fallback.args[0], None, time.monotonic() + _HOLIDAY_RETRY_SECONDS
    except Exception:
        dates, day, retry = set(), None, time.monotonic() + _HOLIDAY_RETRY_SECONDS
    with _HOLIDAY_LOCK:
        _HOLIDAYS.update(day=day, dates=dates, retry_at=retry)
    return dates


def is_trading_day(day: date | datetime | None = None) -> bool:
    """Weekday that is not an exchange holiday (holidays come from the broker calendar)."""
    day = now_ist(day).date() if isinstance(day, datetime) or day is None else day
    return day.weekday() < 5 and day.isoformat() not in exchange_holidays()


def is_market_hours(now: datetime | None = None) -> bool:
    """Return True on trading days between 09:15 and 15:30 IST."""
    current = now_ist(now)
    if not is_trading_day(current):
        return False
    current_time = current.time()
    return MARKET_OPEN_TIME <= current_time <= MARKET_CLOSE_TIME


def is_telegram_alert_hours(now: datetime | None = None) -> bool:
    """Telegram trade/market alerts fire only during NSE cash session hours."""
    return is_market_hours(now)


def is_fo_scanner_entry_allowed(now: datetime | None = None) -> bool:
    """F&O scanner may open new trades between 09:15 and 15:15 IST on trading days."""
    current = now_ist(now)
    if not is_trading_day(current):
        return False
    current_time = current.time()
    return MARKET_OPEN_TIME <= current_time < FO_SCANNER_ENTRY_CUTOFF_TIME


def is_fo_scanner_eod_close_time(now: datetime | None = None) -> bool:
    """Square off F&O scanner trades at/after 15:15 IST on trading days."""
    current = now_ist(now)
    if not is_trading_day(current):
        return False
    return current.time() >= FO_SCANNER_ENTRY_CUTOFF_TIME


_SAVED_HOLIDAYS = {"at":0.0,"dates":set()}


def saved_exchange_holidays() -> set[str]:
    """Read-only screens never wait for a broker holiday HTTP request.

    Trading/collector gates keep using exchange_holidays(), which refreshes the
    calendar. Here a saved calendar or its in-process copy is sufficient.
    """
    with _HOLIDAY_LOCK:
        if _HOLIDAYS.get("dates") is not None:return set(_HOLIDAYS["dates"])
        if time.monotonic()-_SAVED_HOLIDAYS["at"]<30:return set(_SAVED_HOLIDAYS["dates"])
    from app.services.runtime_state import get_runtime_state
    dates=set((get_runtime_state(HOLIDAY_STATE_KEY,{}) or {}).get("dates") or [])
    with _HOLIDAY_LOCK:_SAVED_HOLIDAYS.update(at=time.monotonic(),dates=dates)
    return dates
