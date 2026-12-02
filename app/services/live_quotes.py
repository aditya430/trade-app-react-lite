"""Small, fast live-quote feed layered over slower full scanner snapshots."""
from __future__ import annotations

import logging
import os
import sqlite3
import threading
import time
from copy import deepcopy
from datetime import datetime, timezone
from typing import Any

from app.db import SessionLocal
from app.models import Symbol
from app.services.market_hours import is_market_hours
from app.services.runtime_state import get_runtime_state, set_runtime_state
from app.services.upstox_client import UpstoxClient

logger = logging.getLogger(__name__)

LIVE_QUOTES_STATE_KEY = "live_quotes_cache_comp_v1"
LIVE_QUOTE_INTERVAL_SECONDS = max(5, int(os.getenv("LIVE_QUOTE_INTERVAL_SECONDS", "15")))
LIVE_QUOTE_CHUNK_SIZE = max(10, int(os.getenv("LIVE_QUOTE_CHUNK_SIZE", "50")))
LIVE_STREAM_PUBLISH_INTERVAL_SECONDS = max(
    1,
    int(os.getenv("LIVE_STREAM_PUBLISH_INTERVAL_SECONDS", "2")),
)
LIVE_STREAM_FRESH_SECONDS = max(10, int(os.getenv("LIVE_STREAM_FRESH_SECONDS", "90")))

_WORKER_LOCK = threading.Lock()
_WORKER_THREAD: threading.Thread | None = None
_STREAM_QUOTE_LOCK = threading.RLock()
_STREAM_QUOTE_TARGETS: dict[str, tuple[str, str]] = {}
_STREAM_QUOTES: dict[str, dict[str, Any]] = {}
_STREAM_LAST_FEED_AT: datetime | None = None


def _active_quote_targets() -> dict[str, tuple[str, str]]:
    """Map instrument keys to (symbol, price kind) for active dashboard rows."""
    from app.services.fetcher import (
        _resolve_commodity_futures_instrument_key,
        _resolve_stock_futures_instrument_key,
        _resolve_stock_instrument_key,
        get_instrument_key,
        is_fo_stock,
    )

    db = SessionLocal()
    try:
        symbols = db.query(Symbol).filter_by(is_active=True).all()
    finally:
        db.close()

    targets: dict[str, tuple[str, str]] = {}
    for row in symbols:
        symbol = str(row.symbol or "").strip().upper()
        if not symbol:
            continue
        if is_fo_stock(symbol):
            spot_key = _resolve_stock_instrument_key(symbol)
            futures_key = _resolve_stock_futures_instrument_key(symbol)
            if spot_key:
                targets[spot_key] = (symbol, "spot")
            if futures_key:
                targets[futures_key] = (symbol, "futures")
            continue

        if symbol in {"CRUDE", "NATURALGAS", "COPPER"}:
            futures_key = _resolve_commodity_futures_instrument_key(symbol)
            if futures_key:
                targets[futures_key] = (symbol, "commodity")
            continue

        try:
            targets[get_instrument_key(symbol)] = (symbol, "spot")
        except ValueError:
            continue
        futures_key = _resolve_stock_futures_instrument_key(symbol)
        if futures_key:
            targets[futures_key] = (symbol, "futures")
    return targets


def _quote_node_metrics(
    node: dict[str, Any],
) -> tuple[float | None, dict[str, Any], dict[str, Any], float | None]:
    from app.services.fetcher import (
        _extract_quote_ltp,
        _extract_quote_metrics,
        _extract_quote_ohlc,
        _extract_quote_prev_close,
    )

    payload = {"data": {str(node.get("instrument_token") or "quote"): node}}
    ltp = _extract_quote_ltp(payload)
    return (
        ltp,
        _extract_quote_metrics(payload),
        _extract_quote_ohlc(payload),
        _extract_quote_prev_close(payload, ltp),
    )


def collect_live_quote_snapshot(client: UpstoxClient | None = None) -> dict[str, Any]:
    """Fetch active spot/futures prices through the broker's batch quote endpoint."""
    client = client or UpstoxClient()
    targets = _active_quote_targets()
    quotes: dict[str, dict[str, Any]] = {}
    errors = 0
    sources = set()

    keys = list(targets)
    for index in range(0, len(keys), LIVE_QUOTE_CHUNK_SIZE):
        chunk = keys[index : index + LIVE_QUOTE_CHUNK_SIZE]
        try:
            payload = client.get_market_quotes(chunk)
        except Exception as exc:
            errors += 1
            logger.warning("Live quote batch failed (%s instruments): %s", len(chunk), exc)
            continue

        data = payload.get("data") if isinstance(payload, dict) else None
        if not isinstance(data, dict):
            continue
        for response_key, node in data.items():
            if not isinstance(node, dict):
                continue
            instrument_key = str(node.get("instrument_token") or "").strip()
            target = targets.get(instrument_key) or targets.get(str(response_key))
            if target is None:
                continue
            sources.add(node.get('source') or 'rest')
            symbol, kind = target
            ltp, metrics, ohlc, prev_close = _quote_node_metrics(node)
            row = quotes.setdefault(symbol, {})
            if kind == "spot":
                if ltp is not None:
                    row["spot_price"] = round(float(ltp), 4)
                if prev_close is not None:
                    row["spot_prev_close"] = prev_close
            else:
                if ltp is not None:
                    row["futures_price"] = round(float(ltp), 4)
                    if kind == "commodity":
                        row["spot_price"] = round(float(ltp), 4)
                for source, destination in (
                    ("oi", "futures_oi"),
                    ("oi_change", "futures_oi_change"),
                    ("volume", "futures_volume"),
                ):
                    if metrics.get(source) is not None:
                        row[destination] = metrics[source]
                if prev_close is not None:
                    row["futures_prev_close"] = prev_close

    updated_at = datetime.now(timezone.utc).isoformat()
    return {
        "updated_at": updated_at,
        "source": "websocket" if sources=={"upstox_websocket_v3"} else "mixed" if "upstox_websocket_v3" in sources else "rest",
        "quote_count": len(quotes),
        "target_count": len(targets),
        "batch_errors": errors,
        "quotes": quotes,
    }


def configure_stream_quote_targets(targets: dict[str, tuple[str, str]]) -> None:
    """Install the instrument-to-symbol map used by WebSocket quote ingestion."""
    with _STREAM_QUOTE_LOCK:
        _STREAM_QUOTE_TARGETS.clear()
        _STREAM_QUOTE_TARGETS.update(targets)


def ingest_stream_quote(instrument_key: str, feed: dict[str, Any]) -> None:
    """Merge one normalized V3 feed update into the in-memory live quote map."""
    global _STREAM_LAST_FEED_AT

    ltpc = feed.get("ltpc") if isinstance(feed, dict) else None
    if not isinstance(ltpc, dict) or ltpc.get("ltp") is None:
        return
    try:
        ltp = round(float(ltpc["ltp"]), 4)
    except (TypeError, ValueError):
        return

    with _STREAM_QUOTE_LOCK:
        target = _STREAM_QUOTE_TARGETS.get(str(instrument_key))
        if target is None:
            return
        symbol, kind = target
        row = _STREAM_QUOTES.setdefault(symbol, {})
        previous_close = ltpc.get("cp")
        if kind == "spot":
            row["spot_price"] = ltp
            if previous_close is not None:
                row["spot_prev_close"] = previous_close
        else:
            row["futures_price"] = ltp
            if kind == "commodity":
                row["spot_price"] = ltp
            if feed.get("oi") is not None:
                row["futures_oi"] = feed["oi"]
            if feed.get("volume") is not None:
                row["futures_volume"] = feed["volume"]
            if previous_close is not None:
                row["futures_prev_close"] = previous_close
        _STREAM_LAST_FEED_AT = datetime.now(timezone.utc)


def stream_live_quotes_are_fresh(*, now: datetime | None = None) -> bool:
    with _STREAM_QUOTE_LOCK:
        last_feed = _STREAM_LAST_FEED_AT
        has_quotes = bool(_STREAM_QUOTES)
    if not last_feed or not has_quotes:
        return False
    reference = now or datetime.now(timezone.utc)
    if reference.tzinfo is None:
        reference = reference.replace(tzinfo=timezone.utc)
    return (reference - last_feed).total_seconds() <= LIVE_STREAM_FRESH_SECONDS


def collect_stream_live_quote_snapshot() -> dict[str, Any]:
    """Return one batched quote snapshot from the in-memory WebSocket feed."""
    with _STREAM_QUOTE_LOCK:
        quotes = deepcopy(_STREAM_QUOTES)
        target_count = len(_STREAM_QUOTE_TARGETS)
        last_feed = _STREAM_LAST_FEED_AT
    return {
        "updated_at": datetime.now(timezone.utc).isoformat(),
        "source": "websocket",
        "stream_received_at": last_feed.isoformat() if last_feed else None,
        "quote_count": len(quotes),
        "target_count": target_count,
        "batch_errors": 0,
        "quotes": quotes,
    }


def collect_stream_market_quote_nodes(
    instrument_keys: list[str] | None = None,
) -> dict[str, dict[str, Any]]:
    """Build Upstox quote-shaped cache nodes from fresh WebSocket values."""
    from .market_data_store import STORE
    try:shared=STORE.quote_nodes(instrument_keys,max_age=3)
    except (sqlite3.Error,OSError):shared={}
    if shared:return shared
    if not stream_live_quotes_are_fresh():
        return {}
    requested = set(instrument_keys or [])
    with _STREAM_QUOTE_LOCK:
        targets = dict(_STREAM_QUOTE_TARGETS)
        quotes = deepcopy(_STREAM_QUOTES)

    nodes: dict[str, dict[str, Any]] = {}
    for instrument_key, (symbol, kind) in targets.items():
        if requested and instrument_key not in requested:
            continue
        quote = quotes.get(symbol) or {}
        is_spot = kind == "spot"
        price = quote.get("spot_price" if is_spot else "futures_price")
        if price is None:
            continue
        previous_close = quote.get("spot_prev_close" if is_spot else "futures_prev_close")
        node: dict[str, Any] = {
            "instrument_token": instrument_key,
            "last_price": price,
        }
        if previous_close is not None:
            node["ohlc"] = {"close": previous_close}
        if not is_spot:
            if quote.get("futures_oi") is not None:
                node["open_interest"] = quote["futures_oi"]
            if quote.get("futures_volume") is not None:
                node["volume"] = quote["futures_volume"]
        nodes[instrument_key] = node
    return nodes


def collect_preferred_live_quote_snapshot(client: UpstoxClient) -> dict[str, Any]:
    """Use WebSocket quotes while fresh and REST only as the recovery path."""
    if stream_live_quotes_are_fresh():
        snapshot = collect_stream_live_quote_snapshot()
        if snapshot.get("quotes"):
            return snapshot
    return collect_live_quote_snapshot(client)


def save_live_quote_snapshot(payload: dict[str, Any]) -> None:
    set_runtime_state(LIVE_QUOTES_STATE_KEY, payload)


def load_live_quote_snapshot() -> dict[str, Any]:
    payload = get_runtime_state(LIVE_QUOTES_STATE_KEY, default={})
    return payload if isinstance(payload, dict) else {}


def process_live_quote_alerts(payload):
    # Explicit Lite strategy jobs own execution; quote reads never run scanners.
    return None


def overlay_live_quotes(
    chain_results: list[dict[str, Any]],
    payload: dict[str, Any] | None = None,
) -> list[dict[str, Any]]:
    """Return shallow-copied analysis rows with the newest quote fields overlaid."""
    payload = payload if payload is not None else load_live_quote_snapshot()
    quotes = payload.get("quotes") if isinstance(payload, dict) else None
    if not isinstance(quotes, dict) or not quotes:
        return chain_results

    updated_at = payload.get("updated_at")
    overlaid: list[dict[str, Any]] = []
    for result in chain_results:
        symbol = str(result.get("symbol") or "").strip().upper()
        quote = quotes.get(symbol)
        if not isinstance(quote, dict):
            overlaid.append(result)
            continue

        row = dict(result)
        overview = dict(row.get("chain_overview") or {})
        spot_price = quote.get("spot_price")
        if spot_price is not None:
            overview["spot_price"] = spot_price

        futures_snapshot = dict(overview.get("futures_snapshot") or {})
        for key in (
            "futures_price",
            "futures_oi",
            "futures_oi_change",
            "futures_volume",
            "futures_prev_close",
        ):
            if quote.get(key) is not None:
                futures_snapshot[key] = quote[key]
        if futures_snapshot:
            overview["futures_snapshot"] = futures_snapshot

        if spot_price is not None:
            for snapshot_key in (
                "fo_scanner",
                "fo_scanner_1h",
                "fo_scanner_4h",
                "fo_scanner_parallel_1h",
                "fo_scanner_parallel_4h",
                "fo_scanner_channel_combo_1h",
                "fo_scanner_channel_combo_4h",
                "fo_scanner_divergence_1h",
                "fo_scanner_divergence_4h",
                "fo_scanner_divergence_daily",
                "fo_scanner_divergence_weekly",
                "pnf_scanner",
            ):
                snapshot = overview.get(snapshot_key)
                if isinstance(snapshot, dict):
                    live_snapshot = dict(snapshot)
                    live_snapshot["ltp"] = spot_price
                    overview[snapshot_key] = live_snapshot

        overview["live_quote_updated_at"] = updated_at
        row["chain_overview"] = overview
        overlaid.append(row)
    return overlaid


def _live_quote_worker(interval_seconds: int) -> None:
    client = UpstoxClient()
    last_publish_log_at = 0.0
    while True:
        cycle_started = time.monotonic()
        next_interval = max(5, int(interval_seconds))
        try:
            if not client.is_authenticated():
                client = UpstoxClient()
            if client.is_authenticated() and is_market_hours():
                snapshot = collect_preferred_live_quote_snapshot(client)
                if snapshot.get("source") == "websocket":
                    next_interval = LIVE_STREAM_PUBLISH_INTERVAL_SECONDS
                if snapshot.get("quotes"):
                    save_live_quote_snapshot(snapshot)
                    process_live_quote_alerts(snapshot)
                    log_now = time.monotonic()
                    if (
                        snapshot.get("source") != "websocket"
                        or log_now - last_publish_log_at >= 30
                    ):
                        logger.info(
                            "Live quotes published (%s): %s/%s symbols in %.2fs",
                            snapshot.get("source") or "unknown",
                            snapshot.get("quote_count"),
                            snapshot.get("target_count"),
                            log_now - cycle_started,
                        )
                        last_publish_log_at = log_now
        except Exception:
            logger.exception("Live quote refresh failed")
        elapsed = time.monotonic() - cycle_started
        time.sleep(max(0.25, float(next_interval) - elapsed))


def start_live_quote_worker(
    interval_seconds: int = LIVE_QUOTE_INTERVAL_SECONDS,
) -> threading.Thread:
    """Start one daemon quote worker in the current collector process."""
    global _WORKER_THREAD
    with _WORKER_LOCK:
        if _WORKER_THREAD is not None and _WORKER_THREAD.is_alive():
            return _WORKER_THREAD
        thread = threading.Thread(
            target=_live_quote_worker,
            args=(max(5, int(interval_seconds)),),
            daemon=True,
            name="live-quote-worker",
        )
        thread.start()
        _WORKER_THREAD = thread
        return thread
