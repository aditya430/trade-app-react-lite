"""Monthly Momentum demo only, one lazy browser and isolated account contexts.

All Playwright objects live on one thread. Other strategies are rejected before
opening a browser. Browser receipts, never toast messages, establish fills.
"""

import os
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from urllib.parse import urlparse

from app.db import SessionLocal

from .models import Intent, Position
from .service import unlock
from .upstox import Rejected, UnknownSubmission

_POOL = None
_REAPER = None
_CLOSING = False
_BROWSER = None
_RUNTIME = None
_CONTEXTS = {}
_LAST = 0
_POOL_LOCK = threading.Lock()
_SLOTS = threading.BoundedSemaphore(3)


def execute(fn, *args):
    global _POOL
    if os.getenv("APP_TESTING") == "1":
        raise ValueError("Real demo browser disabled in tests")
    if not _SLOTS.acquire(False):
        raise ValueError("Demo browser busy; retry later")
    with _POOL_LOCK:
        if _CLOSING:
            _SLOTS.release()
            raise ValueError("Demo browser is shutting down")
        if _POOL is None:
            _POOL = ThreadPoolExecutor(max_workers=1, thread_name_prefix="lite-demo-browser")
    future = _POOL.submit(fn, *args)
    future.add_done_callback(lambda _: _SLOTS.release())
    return future.result(timeout=120)


def close_idle(force=False):
    global _BROWSER, _RUNTIME
    if _BROWSER and (force or time.monotonic() - _LAST > 30):
        _BROWSER.close()
        _BROWSER = None
        _CONTEXTS.clear()
        _RUNTIME.stop()
        _RUNTIME = None


def reap():
    global _REAPER
    with _POOL_LOCK:
        if _POOL and (_REAPER is None or _REAPER.done()):
            _REAPER = _POOL.submit(close_idle)


def shutdown():
    global _POOL, _REAPER, _CLOSING
    with _POOL_LOCK:
        _CLOSING = True
        pool, _POOL = _POOL, None
        _REAPER = None
    if pool is None:
        return
    # Playwright cleanup must execute on its owning thread. An in-flight
    # durable order may finish first; cleanup stays queued once, not per tick.
    cleanup = pool.submit(close_idle, True)
    try:
        cleanup.result(timeout=20)
    except TimeoutError:
        pass
    finally:
        pool.shutdown(wait=False)


@contextmanager
def session(account):
    global _BROWSER, _RUNTIME, _LAST
    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        raise ValueError("Demo browser support is not installed. Install requirements-demo.txt and Chromium.") from None

    from app.services.demo_browser import DEMO_HOST, _wait_for_loader, demo_configuration_status

    settings = unlock(account)
    checked = demo_configuration_status(settings)
    if not checked["valid"]:
        raise ValueError(checked["message"])
    close_idle()
    if _BROWSER is None:
        _RUNTIME = sync_playwright().start()
        from pathlib import Path

        local_chrome = "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"
        binary = os.getenv("LITE_DEMO_BROWSER_PATH") or (local_chrome if Path(local_chrome).is_file() else None)
        _BROWSER = _RUNTIME.chromium.launch(headless=True, **({"executable_path": binary} if binary else {}))
    key = account.id
    old = _CONTEXTS.get(key)
    if old and old[0] != account.credentials:
        old[1].close()
        del _CONTEXTS[key]
        old = None
    if not old:
        if len(_CONTEXTS) >= 3:
            first = next(iter(_CONTEXTS))
            _CONTEXTS.pop(first)[1].close()
        context = _BROWSER.new_context()
        page = context.new_page()
        try:
            page.goto("https://" + DEMO_HOST + "/#/signin", wait_until="networkidle", timeout=45000)
            if "No real money involved" not in page.locator("body").inner_text():
                raise ValueError("Virtual account banner missing")
            page.get_by_placeholder("Enter Username", exact=True).filter(visible=True).fill(settings["username"])
            page.locator('input[name="login[password]"]').fill(settings["password"])
            _wait_for_loader(page)
            page.get_by_text("Sign in", exact=True).click()
            page.wait_for_url(lambda value: "signin" not in value, timeout=45000)
            page.wait_for_load_state("networkidle", timeout=25000)
            if urlparse(page.url).hostname != DEMO_HOST:
                raise ValueError("Unexpected demo destination")
            if account.expected_identity.casefold() not in page.locator("body").inner_text().casefold():
                raise ValueError("Expected demo username was not visible after login; account could not be verified")
        except BaseException:
            context.close()
            raise
        _CONTEXTS[key] = (account.credentials, context, page)
    page = _CONTEXTS[key][2]
    _LAST = time.monotonic()
    try:
        yield page
    finally:
        _LAST = time.monotonic()


def verify_account(account):
    def read():
        with session(account):
            return account.expected_identity

    return execute(read)


class Demo:
    def __init__(self, account):
        self.account = account

    def close(self):
        pass

    def submit(self, intent):
        from app.services import demo_browser as b

        with SessionLocal() as db:
            p = db.get(Position, intent.position_id)
            if p.scanner_id != "futuresMomentum":
                raise Rejected("This strategy has no demo adapter")
            contract = p.payload.get("broker_symbol")
            symbol = p.payload["symbol"]

        def send():
            with session(self.account) as page:
                before = b.read_trade_receipts(page)
                before_ids = {r["order_id"] for r in before}
                held = b.read_open_contracts(page)
                mapped = b.discover_futures_contract(page, symbol, b._min_expiry(p.payload.get("expiry")))
                # Never roll to another expiry merely because the demo site
                # lists a different contract. Use exact frozen identity only.
                from app.services.demo_browser import validate_contract

                expiry = validate_contract(symbol, mapped)
                if expiry.isoformat() != p.payload.get("expiry"):
                    raise Rejected("Demo contract differs from the frozen source contract")
                if not intent.payload["exit"] and mapped in held:
                    raise Rejected("Demo account already holds this contract")
                if intent.payload["exit"] and mapped not in held:
                    raise UnknownSubmission("Demo position missing; reconcile manual account activity")
                b._goto_market_watch(page)
                b._prepare_ticket(page, contract=mapped, transaction_type=intent.side, quantity=intent.quantity)
                # Persist the actual pre-click receipt boundary. This makes a
                # timeout/crash recoverable without repeating the browser click.
                from .service import now

                with SessionLocal.begin() as db:
                    saved = db.get(Intent, intent.id, with_for_update=True)
                    saved.payload = {
                        **saved.payload,
                        "demo_before_ids": sorted(before_ids),
                        "demo_contract": mapped,
                        "demo_prepared_at": now().isoformat(),
                    }
                receipt = b._submit_and_match(
                    page, before_ids=before_ids, contract=mapped, transaction_type=intent.side, quantity=intent.quantity
                )
                return [str(receipt["order_id"])]

        return execute(send)

    def receipts(self):
        from app.services.demo_browser import read_trade_receipts

        def read():
            with session(self.account) as page:
                return read_trade_receipts(page)

        return execute(read)

    def find(self, tag):
        from sqlalchemy import select

        from .domain import stamp

        with SessionLocal() as db:
            intent = db.scalar(select(Intent).where(Intent.account_id == self.account.id, Intent.tag == tag))
            if not intent or "demo_before_ids" not in intent.payload:
                return []
        before = set(intent.payload["demo_before_ids"])
        prepared = stamp(intent.payload.get("demo_prepared_at"))
        matches = [
            r
            for r in self.receipts()
            if r["order_id"] not in before
            and r["futures_contract"] == intent.payload["demo_contract"]
            and r["transaction_type"] == intent.side
            and r["quantity"] == intent.quantity
            and stamp(r["executed_at"])
            and prepared
            and stamp(r["executed_at"]) >= prepared.replace(microsecond=0)
        ]
        return [{"order_id": matches[0]["order_id"]}] if len(matches) == 1 else []

    def order(self, oid):
        row = next((r for r in self.receipts() if r["order_id"] == oid), None)
        if not row:
            raise ValueError("Demo receipt unavailable; awaiting reconciliation")
        return dict(order_id=oid, status="complete", filled_quantity=row["quantity"])

    def trades(self, oid):
        row = next((r for r in self.receipts() if r["order_id"] == oid), None)
        if not row:
            return []
        return [
            dict(
                order_id=oid,
                trade_id=oid,
                transaction_type=row["transaction_type"],
                quantity=row["quantity"],
                average_price=row["fill_price"],
            )
        ]

    def cancel(self, oid):
        raise ValueError("Demo receipt is unresolved; do not send a replacement order")
