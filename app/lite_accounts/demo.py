"""Cash/Futures demo execution, one lazy browser and isolated account contexts.

All Playwright objects live on one thread. Options are rejected before opening
a browser. Browser receipts, never toast messages, establish fills.
"""

import os
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from urllib.parse import urlparse

from app.db import SessionLocal

from .models import Account, Intent, Position
from .service import supported, unlock
from .upstox import DeferredSubmission, Rejected, UnknownSubmission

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
        raise DeferredSubmission("Demo browser busy; retry later")
    with _POOL_LOCK:
        if _CLOSING:
            _SLOTS.release()
            raise DeferredSubmission("Demo browser is shutting down")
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
        context = _BROWSER.new_context(viewport={"width": 1440, "height": 950})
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
            from .demo_market import assert_identity

            assert_identity(page, account.expected_identity)
        except BaseException:
            context.close()
            raise
        _CONTEXTS[key] = (account.credentials, context, page)
    page = _CONTEXTS[key][2]
    if urlparse(page.url).hostname != DEMO_HOST:
        raise ValueError("Unexpected demo destination")
    from .demo_market import assert_identity

    assert_identity(page, account.expected_identity)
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
        self._receipts = {}
        self._order_intents = {}

    def close(self):
        pass

    def submit(self, intent):
        from app.services import demo_browser as b

        from .demo_market import discover, instrument, read_positions

        with SessionLocal() as db:
            p = db.get(Position, intent.position_id)
            if not p or p.account_id != self.account.id or intent.account_id != self.account.id:
                raise Rejected("Demo position does not belong to this account")
            if p.scanner_id not in supported("demo"):
                raise Rejected("Demo supports selected Cash and Futures strategies only")
            instrument(p.payload)  # Reject unsupported segment/identity before browser startup.

        def send():
            started = False
            try:
                with session(self.account) as page:
                    before = b.read_trade_receipts(page)
                    before_ids = {r["order_id"] for r in before}
                    held = read_positions(page)
                    market, mapped = discover(page, p.payload)
                    price = b._prepare_ticket(
                        page, contract=mapped, market=market, transaction_type=intent.side, quantity=intent.quantity
                    )
                    self.preflight(intent, held, price)
                    # Preserve the pre-click receipt boundary for restart/timeout
                    # recovery. No empty report is ever used to justify retrying.
                    from .service import now

                    with SessionLocal.begin() as db:
                        saved = db.get(Intent, intent.id, with_for_update=True)
                        if saved.account_id != self.account.id or saved.status != "submitting":
                            raise Rejected("Demo order is no longer reserved for this account")
                        saved.payload = {
                            **saved.payload,
                            "demo_before_ids": sorted(before_ids),
                            "demo_contract": mapped,
                            "demo_market": market,
                            "demo_prepared_at": now().isoformat(),
                        }
                    started = True
                    receipt = b._submit_and_match(
                        page,
                        before_ids=before_ids,
                        contract=mapped,
                        market=market,
                        transaction_type=intent.side,
                        quantity=intent.quantity,
                    )
                    self._receipts[str(receipt["order_id"])] = receipt
                    self._order_intents[str(receipt["order_id"])] = intent
                    return [str(receipt["order_id"])]
            except (Rejected, DeferredSubmission):
                raise
            except Exception as exc:
                if started:
                    raise UnknownSubmission(
                        "Demo submission needs receipt reconciliation; do not repeat the click"
                    ) from exc
                raise DeferredSubmission(
                    str(exc) if isinstance(exc, ValueError) else "Demo form is not ready; no order submitted"
                ) from exc

        return execute(send)

    def preflight(self, intent, broker_positions, price):
        from sqlalchemy import select

        from . import service as s
        from .demo_market import instrument
        from .domain import executable, fresh_signal, positive
        from .worker import quotes, risk, verify_demo_source

        with SessionLocal() as db:
            account = db.get(Account, self.account.id)
            p = db.get(Position, intent.position_id)
            if not account or not p or p.account_id != account.id or intent.account_id != account.id:
                raise Rejected("Demo order belongs to a different account")
            if (
                account.verified_identity != account.expected_identity
                or account.credentials != self.account.credentials
            ):
                raise DeferredSubmission("Demo account identity changed; verify the connection")
            if p.payload.get("manual_confirmation", {}).get("state") == "pending":
                raise DeferredSubmission("Manual confirmation pending; retries are paused until a Demo receipt is verified")
            key = instrument(p.payload)
            remaining = p.payload.get("entry_quantity", 0) - p.payload.get("exit_quantity", 0)
            expected_side = "BUY" if p.payload["direction"] > 0 else "SELL"
            if intent.payload["exit"]:
                expected_side = "SELL" if expected_side == "BUY" else "BUY"
                if intent.quantity > remaining:
                    raise Rejected("Demo exit exceeds this strategy position's remaining quantity")
            else:
                setting = account.config.get("strategies", {}).get(p.scanner_id, {})
                if not account.armed or not setting.get("enabled") or account.updated_at != self.account.updated_at:
                    raise DeferredSubmission("New entries are paused or account settings changed")
                if not fresh_signal(
                    p.payload["source"], setting.get("enabled_at"), s.now(), account.config["signal_age_seconds"]
                ):
                    raise DeferredSubmission("Demo source entry expired while preparing its ticket")
                verify_demo_source(p, account, s.now())
                if (
                    not positive(price)
                    or abs(price / p.payload["reference_price"] - 1) * 100 > account.config["entry_drift_pct"]
                ):
                    raise DeferredSubmission("Demo ticket price exceeds the account entry-drift limit")
            if intent.side != expected_side or intent.quantity <= 0:
                raise Rejected("Demo direction or quantity differs from the reserved strategy position")
            if p.payload["future"] and not p.payload.get("fractional_demo_sizing") and intent.quantity % p.payload["lot_size"]:
                raise Rejected("Demo futures quantity must preserve whole frozen exchange lots")
            positions = list(
                db.scalars(
                    select(Position).where(Position.account_id == account.id, Position.status.not_in(s.TERMINAL))
                )
            )
            by_id = {row.id: row for row in positions}
            pending = list(
                db.scalars(
                    select(Intent).where(
                        Intent.account_id == account.id,
                        Intent.id != intent.id,
                        Intent.status.not_in(("complete", "cancelled", "rejected")),
                    )
                )
            )
            if any(
                row.position_id not in by_id or instrument(by_id[row.position_id].payload) == key for row in pending
            ):
                raise DeferredSubmission("An earlier order for this Demo instrument is still awaiting reconciliation")
            expected = sum(
                row.payload.get("direction", 1)
                * (row.payload.get("entry_quantity", 0) - row.payload.get("exit_quantity", 0))
                for row in positions
                if instrument(row.payload) == key
            )
            if broker_positions.get(key, 0) != expected:
                raise DeferredSubmission(
                    "Demo net quantity differs from this account's recorded strategy fills; reconcile manual activity"
                )
            current_quote = quotes({p.payload["instrument_key"]}).get(p.payload["instrument_key"], {})
            try:
                executable(p.payload, current_quote, s.now(), intent.side, intent.quantity, account.config)
                if not intent.payload["exit"]:
                    allowed = risk(account, p, positions, {"bid": price, "ask": price}, s.now(), pending_orders=pending)
                    if intent.quantity > allowed:
                        raise ValueError("Demo ticket exceeds this account's cash sizing limit")
            except ValueError as exc:
                raise DeferredSubmission(str(exc)) from exc

    def receipts(self):
        from app.services.demo_browser import read_trade_receipts

        def read():
            with session(self.account) as page:
                return read_trade_receipts(page)

        rows = execute(read)
        self._receipts = {str(row["order_id"]): row for row in rows}
        return rows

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
            and r.get("market") == intent.payload.get("demo_market", "NSE")
            and r["transaction_type"] == intent.side
            and r["quantity"] == intent.quantity
            and stamp(r["executed_at"])
            and prepared
            and stamp(r["executed_at"]) >= prepared.replace(microsecond=0)
        ]
        if len(matches) == 1:
            self._order_intents[str(matches[0]["order_id"])] = intent
            return [{"order_id": matches[0]["order_id"]}]
        return []

    def receipt(self, oid):
        from sqlalchemy import select

        from .demo_market import instrument

        oid = str(oid)
        intent = self._order_intents.get(oid)
        if intent is None:
            with SessionLocal() as db:
                candidates = list(
                    db.scalars(
                        select(Intent).where(
                            Intent.account_id == self.account.id,
                            Intent.status.not_in(("complete", "cancelled", "rejected")),
                        )
                    )
                )
            found = [i for i in candidates if oid in i.payload.get("order_ids", [])]
            if len(found) != 1:
                raise ValueError("Receipt is not reserved for this Demo account")
            intent = found[0]
            self._order_intents[oid] = intent
        if oid not in self._receipts:
            self.receipts()
        row = self._receipts.get(oid)
        if not row:
            raise ValueError("Demo receipt unavailable; awaiting reconciliation")
        with SessionLocal() as db:
            p = db.get(Position, intent.position_id)
            if not p or p.account_id != self.account.id or intent.account_id != self.account.id:
                raise ValueError("Receipt position belongs to a different Demo account")
            market, contract = instrument(p.payload)
        if (
            (row.get("market"), row.get("futures_contract")) != (market, contract)
            or row["transaction_type"] != intent.side
            or row["quantity"] != intent.quantity
        ):
            raise ValueError("Demo receipt differs from the exact reserved market, instrument, direction or quantity")
        return row, intent

    def order(self, oid):
        row, intent = self.receipt(oid)
        return dict(
            order_id=oid,
            status="complete",
            filled_quantity=row["quantity"],
            instrument_token=intent.payload["instrument_key"],
            tag=intent.tag,
        )

    def trades(self, oid):
        row, _ = self.receipt(oid)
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
