"""One DefineEdge data socket using the existing lease and demand registry."""

import json
import threading
import time
import websocket
from . import market_data_provider as provider
from .definedge_data import number, resolve


class DefineEdgeSocket:
    capacity = 500

    def __init__(self, access_token):
        self.access_token = access_token
        self.subscribed_keys = set()
        self.on_feed = None
        self._connected = False
        self._socket = None
        self._reverse = {}
        self._last = {}
        self._heartbeat = 0

    def send(self, payload):
        if self._socket:
            self._socket.send(json.dumps(payload))

    def connect(self):
        secret = provider.credentials()
        if not all(secret.get(k) for k in ("uid", "susertoken")):
            raise ValueError("DefineEdge streaming session unavailable; finish data login in Admin")

        def opened(socket):
            self.send(
                {
                    "t": "c",
                    "uid": secret["uid"],
                    "actid": secret.get("actid") or secret["uid"],
                    "source": "TRTP",
                    "susertoken": secret["susertoken"],
                }
            )

        def message(socket, text):
            raw = json.loads(text)
            if raw.get("t") == "ck":
                self._connected = raw.get("s") == "Ok"
                if not self._connected:
                    socket.close()
                elif self.subscribed_keys:
                    self._subscribe(self.subscribed_keys)
                return
            key = self._reverse.get(str(raw.get("e")) + "|" + str(raw.get("tk")))
            at = number(raw.get("ft"))
            if not key or not at or not -2 <= time.time() - at <= 15:
                return
            price = number(raw.get("lp")) or self._last.get(key)
            if not price:
                return
            self._last[key] = price
            feed = {
                "feed_time": at,
                "ltpc": {"ltp": price, "cp": number(raw.get("c")), "ltt": raw.get("ltt")},
                "volume": number(raw.get("v")),
                "oi": number(raw.get("oi")),
                "source": "definedge_websocket",
            }
            # Never promote old depth fields when an incremental price update arrives.
            for dest, source in [("bid", "bp1"), ("ask", "sp1"), ("bid_size", "bq1"), ("ask_size", "sq1")]:
                feed[dest] = number(raw.get(source))
            if self.on_feed:
                self.on_feed(key, feed)

        self._socket = websocket.WebSocketApp(
            "wss://trade.definedgesecurities.com/NorenWSTRTP/",
            on_open=opened,
            on_message=message,
            on_close=lambda *args: setattr(self, "_connected", False),
        )

    def _subscribe(self, keys):
        mapped = []
        for key in keys:
            try:
                segment, token = resolve(key)
            except ValueError:
                continue
            value = segment + "|" + token
            self._reverse[value] = key
            mapped.append(value)
        if mapped:
            self.send({"t": "d", "k": "#".join(mapped)})

    def subscribe(self, keys):
        accepted = sorted(set(keys) - self.subscribed_keys)[: max(0, 500 - len(self.subscribed_keys))]
        self.subscribed_keys.update(accepted)
        if self._connected:
            self._subscribe(accepted)

    def unsubscribe(self, keys):
        mapped = [value for value, key in self._reverse.items() if key in keys]
        if mapped and self._connected:
            self.send({"t": "ud", "k": "#".join(mapped)})
        self.subscribed_keys.difference_update(keys)
        for value in mapped:
            self._last.pop(self._reverse.pop(value), None)

    def heartbeat(self):
        if self._connected and time.monotonic() - self._heartbeat >= 40:
            self.send({"t": "h"})
            self._heartbeat = time.monotonic()

    def start_async(self):
        thread = threading.Thread(target=self._socket.run_forever, name="definedge-shared-stream", daemon=True)
        thread.start()
        return thread

    def is_connected(self):
        return self._connected

    def stop(self):
        self._connected = False
        if self._socket:
            self._socket.close()
