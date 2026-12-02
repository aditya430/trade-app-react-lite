"""Upstox Market Data Feed V3 WebSocket client."""

from __future__ import annotations

import json
import logging
import os
import threading
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Callable, Optional
from uuid import uuid4

import requests
import websocket

from app.services.market_data_v3_proto import decode_feed_response

logger = logging.getLogger(__name__)

UPSTOX_MARKET_DATA_AUTHORIZE_URL = os.getenv(
    "UPSTOX_MARKET_DATA_AUTHORIZE_V3_URL",
    "https://api.upstox.com/v3/feed/market-data-feed/authorize",
)

MODE_LTP = "ltpc"
MODE_QUOTE = "full"
MODE_FULL = "full"


@dataclass
class TickUpdate:
    instrument_key: str
    ltp: float
    bid: float
    ask: float
    bid_size: int
    ask_size: int
    volume: int
    oi: int
    timestamp: datetime


def _ltpc_dict(ltpc: Any) -> dict[str, Any]:
    return {
        "ltp": float(ltpc.ltp),
        "ltt": int(ltpc.ltt),
        "ltq": int(ltpc.ltq),
        "cp": float(ltpc.cp),
    }


def _ohlc_rows(market_ohlc: Any) -> list[dict[str, Any]]:
    if market_ohlc is None:
        return []
    return [
        {
            "interval": str(row.interval),
            "open": float(row.open),
            "high": float(row.high),
            "low": float(row.low),
            "close": float(row.close),
            "volume": int(row.vol),
            "ts": int(row.ts),
        }
        for row in market_ohlc.ohlc
    ]


def _normalize_feed(feed: Any) -> dict[str, Any]:
    kind = feed.WhichOneof("FeedUnion")
    if kind == "ltpc":
        return {"ltpc": _ltpc_dict(feed.ltpc), "ohlc": []}
    if kind == "firstLevelWithGreeks":
        node = feed.firstLevelWithGreeks
        return {
            "ltpc": _ltpc_dict(node.ltpc),
            "ohlc": [],
            "bid": float(node.firstDepth.bidP),
            "ask": float(node.firstDepth.askP),
            "bid_size": int(node.firstDepth.bidQ),
            "ask_size": int(node.firstDepth.askQ),
            "volume": int(node.vtt),
            "oi": float(node.oi),
        }
    if kind != "fullFeed":
        return {"ltpc": {}, "ohlc": []}
    full = feed.fullFeed
    full_kind = full.WhichOneof("FullFeedUnion")
    if full_kind == "indexFF":
        node = full.indexFF
        return {"ltpc": _ltpc_dict(node.ltpc), "ohlc": _ohlc_rows(node.marketOHLC)}
    if full_kind == "marketFF":
        node = full.marketFF
        depth = node.marketLevel.bidAskQuote[0] if node.marketLevel.bidAskQuote else None
        return {
            "ltpc": _ltpc_dict(node.ltpc),
            "ohlc": _ohlc_rows(node.marketOHLC),
            "bid": float(depth.bidP) if depth is not None else 0.0,
            "ask": float(depth.askP) if depth is not None else 0.0,
            "depth": {"buy":[{"price":float(q.bidP),"quantity":int(q.bidQ)} for q in node.marketLevel.bidAskQuote],
                      "sell":[{"price":float(q.askP),"quantity":int(q.askQ)} for q in node.marketLevel.bidAskQuote]},
            "bid_size": int(depth.bidQ) if depth is not None else 0,
            "ask_size": int(depth.askQ) if depth is not None else 0,
            "volume": int(node.vtt),
            "oi": float(node.oi),
        }
    return {"ltpc": {}, "ohlc": []}


class UpstoxWebSocketClient:
    """Authorize, subscribe, decode, and emit Upstox V3 feed messages."""

    def __init__(self, access_token: str):
        self.access_token = access_token
        self.ws: Optional[websocket.WebSocketApp] = None
        self.authorized_ws_url: Optional[str] = None
        self.is_running = False
        self.subscribed_keys: list[str] = []
        self.on_tick: Optional[Callable[[TickUpdate], None]] = None
        self.on_feed: Optional[Callable[[str, dict[str, Any]], None]] = None
        self.lock = threading.RLock()
        self._pending: dict[str, str] = {}

    def _get_authorized_websocket_url(self) -> str:
        if self.authorized_ws_url:
            return self.authorized_ws_url
        response = requests.get(
            UPSTOX_MARKET_DATA_AUTHORIZE_URL,
            headers={
                "Authorization": f"Bearer {self.access_token}",
                "Accept": "application/json",
            },
            timeout=30,
        )
        response.raise_for_status()
        authorized_url = (response.json().get("data") or {}).get("authorized_redirect_uri")
        if not authorized_url:
            raise ValueError("Upstox V3 authorize response omitted authorized_redirect_uri")
        self.authorized_ws_url = str(authorized_url)
        return self.authorized_ws_url

    def _send_request(self, method: str, instrument_keys: list[str], mode: str = MODE_FULL) -> None:
        if not self.ws or not self.is_running or not instrument_keys:
            return
        payload = {
            "guid": str(uuid4()),
            "method": method,
            "data": {"mode": mode, "instrumentKeys": list(dict.fromkeys(instrument_keys))},
        }
        self.ws.send(json.dumps(payload).encode("utf-8"), opcode=websocket.ABNF.OPCODE_BINARY)

    def _on_open(self, ws: websocket.WebSocketApp) -> None:
        self.is_running = True
        logger.info("Upstox V3 market feed connected")
        with self.lock:
            by_mode: dict[str, list[str]] = {}
            for key, mode in self._pending.items():
                by_mode.setdefault(mode, []).append(key)
            for mode, keys in by_mode.items():
                self._send_request("sub", keys, mode)
            self.subscribed_keys = list(self._pending)

    def _on_message(self, ws: websocket.WebSocketApp, message: bytes | str) -> None:
        if not isinstance(message, bytes):
            logger.debug("Upstox feed text message: %s", message)
            return
        from app.services.market_archive import capture_frame
        capture_frame(message)
        try:
            response = decode_feed_response(message)
            for instrument_key, feed in response.feeds.items():
                normalized = _normalize_feed(feed)
                normalized["feed_time"] = int(response.currentTs or 0)
                normalized["feed_type"] = str(response.type)
                if self.on_feed:
                    self.on_feed(str(instrument_key), normalized)
                if self.on_tick and normalized.get("ltpc", {}).get("ltp") is not None:
                    ltpc = normalized["ltpc"]
                    raw_ts = int(ltpc.get("ltt") or response.currentTs or 0)
                    timestamp = datetime.fromtimestamp(raw_ts / 1000, tz=timezone.utc) if raw_ts else datetime.now(timezone.utc)
                    self.on_tick(
                        TickUpdate(
                            instrument_key=str(instrument_key),
                            ltp=float(ltpc.get("ltp") or 0),
                            bid=float(normalized.get("bid") or 0),
                            ask=float(normalized.get("ask") or 0),
                            bid_size=int(normalized.get("bid_size") or 0),
                            ask_size=int(normalized.get("ask_size") or 0),
                            volume=int(normalized.get("volume") or 0),
                            oi=int(normalized.get("oi") or 0),
                            timestamp=timestamp,
                        )
                    )
        except Exception:
            logger.exception("Unable to decode Upstox V3 feed message")

    def _on_error(self, ws: websocket.WebSocketApp, error: Exception) -> None:
        logger.warning("Upstox V3 WebSocket error: %s", error)

    def _on_close(self, ws: websocket.WebSocketApp, close_status_code: Any, close_msg: Any) -> None:
        self.is_running = False
        logger.info("Upstox V3 market feed closed (%s: %s)", close_status_code, close_msg)

    def connect(self, url: Optional[str] = None) -> None:
        target = url or self._get_authorized_websocket_url()
        self.ws = websocket.WebSocketApp(
            target,
            on_open=self._on_open,
            on_message=self._on_message,
            on_error=self._on_error,
            on_close=self._on_close,
        )

    def subscribe(self, instrument_keys: list[str], mode: str = MODE_FULL) -> None:
        keys = list(dict.fromkeys(str(key) for key in instrument_keys if key))
        with self.lock:
            for key in keys:
                self._pending[key] = mode
            if self.is_running:
                self._send_request("sub", keys, mode)
                self.subscribed_keys = list(self._pending)

    def unsubscribe(self, instrument_keys: list[str]) -> None:
        keys = list(dict.fromkeys(str(key) for key in instrument_keys if key))
        with self.lock:
            if self.is_running:
                self._send_request("unsub", keys, MODE_FULL)
            for key in keys:
                self._pending.pop(key, None)
            self.subscribed_keys = list(self._pending)

    def start(self) -> None:
        if not self.ws:
            self.connect()
        assert self.ws is not None
        self.ws.run_forever(ping_interval=20, ping_timeout=10)

    def start_async(self) -> threading.Thread:
        if not self.ws:
            self.connect()
        thread = threading.Thread(target=self.start, daemon=True, name="upstox-v3-websocket")
        thread.start()
        return thread

    def reconnect(self) -> None:
        self.stop()
        self.authorized_ws_url = None
        self.connect()

    def stop(self) -> None:
        if self.ws:
            self.ws.close()
        self.is_running = False

    def is_connected(self) -> bool:
        return self.is_running and self.ws is not None
