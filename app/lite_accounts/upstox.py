"""Account-bound Upstox V3 orders. Submission is never automatically retried."""

import os
import threading
import time
from collections import defaultdict, deque
from urllib.parse import urlencode

import requests

from .service import egress_routes, unlock


class DeferredSubmission(ValueError):
    """Proven not submitted; a current signal may be checked again later."""


class Rejected(ValueError):
    pass


class UnknownSubmission(RuntimeError):
    pass


_BUDGETS = defaultdict(deque)
_LOCK = threading.Lock()


def budget(identity, group):
    # Conservative limits shared across keys belonging to the same UCC.
    now = time.monotonic()
    with _LOCK:
        queue = _BUDGETS[identity, group]
        while queue and queue[0] <= now - 1800:
            queue.popleft()
        limits = [(1, 8), (60, 450), (1800, 1800)] if group == "orders" else [(1, 40), (60, 450), (1800, 1800)]
        if any(sum(t > now - window for t in queue) >= maximum for window, maximum in limits):
            raise ValueError("Account request budget reached; waiting for the next cycle")
        queue.append(now)


class Upstox:
    def __init__(self, account, transport=None):
        self.account = account
        self.credentials = unlock(account)
        self.session = transport or requests.Session()
        if transport is None:
            self.session.trust_env = False
            proxy = egress_routes().get(account.config.get("egress_route", "default"))
            if proxy:
                self.session.proxies.update({"https": proxy})

    def close(self):
        self.session.close()

    def request(self, method, path, *, order=False, **kwargs):
        if os.getenv("APP_TESTING") == "1" and isinstance(self.session, requests.Session):
            raise ValueError("Real broker HTTP is disabled in tests")
        budget(self.account.expected_identity, "orders" if order else "standard")
        base = "https://api-hft.upstox.com" if order else "https://api.upstox.com"
        try:
            response = self.session.request(
                method,
                base + path,
                headers={
                    "Accept": "application/json",
                    "Authorization": "Bearer " + self.credentials.get("access_token", ""),
                },
                timeout=(3, 8),
                allow_redirects=False,
                **kwargs,
            )
        except requests.RequestException:
            if order and method == "POST":
                raise UnknownSubmission("Submission outcome is unknown; reconciliation required") from None
            raise ValueError("Broker connection unavailable") from None
        if response.status_code in (401, 403):
            raise ValueError("Upstox login or registered egress authorization required")
        if response.status_code >= 500 and order and method == "POST":
            raise UnknownSubmission("Submission outcome is unknown; reconciliation required")
        if not 200 <= response.status_code < 300:
            raise Rejected("Broker rejected the request (HTTP " + str(response.status_code) + ")")
        try:
            value = response.json()
        except ValueError:
            raise UnknownSubmission("Broker returned an unreadable response; reconcile before retrying") from None
        if value.get("status") != "success":
            raise Rejected("Broker did not accept the request")
        return value.get("data")

    def identity(self):
        data = self.request("GET", "/v2/user/profile")
        identity = str(data.get("user_id", "")).upper()
        if identity != self.account.expected_identity:
            raise ValueError("Connected UCC does not match this account")
        return identity

    def submit(self, intent):
        p = intent.payload
        data = self.request(
            "POST",
            "/v3/order/place",
            order=True,
            json=dict(
                quantity=intent.quantity,
                product=p["product"],
                validity="DAY",
                price=p["price"],
                tag=intent.tag,
                instrument_token=p["instrument_key"],
                order_type="LIMIT",
                transaction_type=intent.side,
                disclosed_quantity=0,
                trigger_price=0,
                is_amo=False,
                slice=False,
            ),
        )
        ids = data.get("order_ids") or ([data["order_id"]] if data.get("order_id") else [])
        if not ids:
            raise UnknownSubmission("No broker order ID returned; reconciliation required")
        return list(map(str, ids))

    def find(self, tag):
        return [r for r in self.request("GET", "/v2/order/retrieve-all") or [] if r.get("tag") == tag]

    def order(self, oid):
        return self.request("GET", "/v2/order/details", params={"order_id": oid})

    def trades(self, oid):
        return self.request("GET", "/v2/order/trades", params={"order_id": oid}) or []

    def cancel(self, oid):
        return self.request("DELETE", "/v3/order/cancel", order=True, params={"order_id": oid})


def authorization_url(credentials, state):
    if not credentials.get("client_id") or not credentials.get("redirect_uri"):
        raise ValueError("Save the account application key and exact OAuth redirect URI")
    return "https://api.upstox.com/v2/login/authorization/dialog?" + urlencode(
        dict(
            client_id=credentials["client_id"],
            redirect_uri=credentials["redirect_uri"],
            response_type="code",
            state=state,
        )
    )


def exchange(credentials, code):
    if os.getenv("APP_TESTING") == "1":
        raise ValueError("Real OAuth is disabled in tests")
    r = requests.post(
        "https://api.upstox.com/v2/login/authorization/token",
        data=dict(
            code=code,
            client_id=credentials.get("client_id"),
            client_secret=credentials.get("client_secret"),
            redirect_uri=credentials.get("redirect_uri"),
            grant_type="authorization_code",
        ),
        timeout=(3, 10),
        allow_redirects=False,
    )
    if r.status_code != 200:
        raise ValueError("OAuth code exchange failed; reconnect this account")
    token = r.json().get("access_token")
    if not token:
        raise ValueError("OAuth response has no access token")
    return token
