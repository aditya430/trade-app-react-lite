"""Fail-closed browser execution for the Builcon virtual trading account."""

import re
import time
from contextlib import contextmanager
from datetime import date, datetime
from decimal import Decimal
from urllib.parse import urlparse
from zoneinfo import ZoneInfo

DEMO_HOST = "www.builcon.pro"
IST = ZoneInfo("Asia/Kolkata")
_TRADE_HEADERS = {"O-Time", "Symbol", "Type", "Qty", "Order Price", "Net Price", "Status"}


def validated_demo_url(value):
    """Validate the saved destination without opening a browser or exposing credentials."""
    try:
        parsed = urlparse(str(value or "").strip())
        if (
            parsed.scheme.lower() == "https"
            and parsed.hostname == DEMO_HOST
            and parsed.port in (None, 443)
            and parsed.username is None
            and parsed.password is None
        ):
            return f"https://{DEMO_HOST}"
    except ValueError:
        pass
    raise ValueError(
        f"Demo website URL is missing or unsupported. In Admin → Connection & Access, "
        f"save https://{DEMO_HOST} as the Demo app URL. No order was submitted."
    )


def demo_configuration_status(settings):
    """Local configuration check only; this does not claim the login was tested."""
    try:
        url = validated_demo_url(settings.get("app_url"))
    except ValueError as exc:
        return {"valid": False, "code": "invalid_demo_url", "message": str(exc)}
    if settings.get("live_execution_enabled"):
        return {
            "valid": False,
            "code": "live_execution_enabled",
            "message": "Turn off legacy live/API placement before using demo browser execution",
        }
    if not settings.get("username") or not settings.get("password"):
        return {
            "valid": False,
            "code": "missing_demo_login",
            "message": "Save the demo username and password in Admin → Connection & Access",
        }
    return {
        "valid": True,
        "code": "configured",
        "url": url,
        "message": "Saved demo configuration is valid; browser login has not been tested",
    }


def _matching_trade_grid(page):
    """Select the trade report by its headers; the page contains two data grids."""
    deadline = time.monotonic() + 20
    while time.monotonic() < deadline:
        tables = page.locator("table")
        for index in range(tables.count()):
            table = tables.nth(index)
            if not table.is_visible():
                continue
            headers = [value.split(": activate")[0].strip() for value in table.locator("thead th").all_text_contents()]
            if _TRADE_HEADERS.issubset(headers):
                rows = table.locator("tbody tr")
                if not rows.count():
                    continue
                first_cells = rows.first.locator("td").all_text_contents()
                if len(first_cells) == len(headers) or (
                    len(first_cells) == 1 and "no data available" in first_cells[0].lower()
                ):
                    return table, headers
        page.wait_for_timeout(250)
    raise ValueError("Trade report did not load or its columns changed")


def _wait_for_loader(page, timeout=30000):
    """The site's full-page loader intercepts clicks until it hides."""
    try:
        page.locator("#loaderActive .loader-wrapper1, .loader-wrapper1").first.wait_for(state="hidden", timeout=timeout)
    except Exception:
        pass


def _goto_trades(page):
    if not page.url.endswith("#/trades"):
        _wait_for_loader(page)
        links = page.get_by_text("Trade", exact=True).filter(visible=True)
        if not links.count():
            page.get_by_text("Trading", exact=True).filter(visible=True).first.click()
            _wait_for_loader(page)
            links = page.get_by_text("Trade", exact=True).filter(visible=True)
        if not links.count():
            raise ValueError("Demo Trade report navigation is unavailable")
        links.first.click()
        page.wait_for_url(lambda value: str(value).endswith("#/trades"), timeout=15000)
    return _matching_trade_grid(page)


def read_trade_receipts(page):
    """Read executed fills from the uniquely identified browser-visible Trades grid."""
    from app.services.demo_receipts import parse_receipt

    if urlparse(page.url).netloc != DEMO_HOST:
        raise ValueError("Not the verified virtual site")
    grid, headers = _goto_trades(page)
    _bounded_report_rows(page, grid)
    receipts = []
    for row in grid.locator("tbody tr").all():
        cells = [value.strip() for value in row.locator("td").all_text_contents()]
        if not cells:
            continue
        if len(cells) == 1 and "no data available" in cells[0].lower():
            continue
        if len(cells) != len(headers):
            raise ValueError("Incomplete trade report")
        receipt = parse_receipt(row.get_attribute("id"), dict(zip(headers, cells)))
        if receipt:
            receipts.append(receipt)
    return receipts


def _bounded_report_rows(page, table):
    """Show at most 100 report rows, without an unbounded All page."""
    name = table.get_attribute("id") or ""
    if not re.fullmatch(r"[A-Za-z0-9_-]+", name):
        return
    control = page.locator(f'select[name="{name}_length"]')
    if control.count() and "100" in control.locator("option").evaluate_all("items=>items.map(x=>x.value)"):
        if control.input_value() != "100":
            control.select_option("100")


STABLE_READ_SECONDS = 1.5


def read_open_contracts(page):
    """Read non-zero virtual positions so manual holdings are never duplicated."""
    if not page.url.endswith("#/positionReport"):
        links = page.get_by_text("Position", exact=True).filter(visible=True)
        if not links.count():
            page.get_by_text("Trading", exact=True).filter(visible=True).first.click()
            links = page.get_by_text("Position", exact=True).filter(visible=True)
        if not links.count():
            raise ValueError("Demo Position report navigation is unavailable")
        links.first.click()
        page.wait_for_url(lambda value: str(value).endswith("#/positionReport"), timeout=15000)
    # The report stays empty until "Get Position" is pressed (a read-only fetch;
    # "Exit Position" is a separate button and is never touched here).
    fetch = page.get_by_role("button", name="Get Position", exact=True).filter(visible=True)
    if not fetch.count():
        raise ValueError("Demo Position report has no Get Position button")
    fetch.first.click()
    deadline = time.monotonic() + 20
    # Rows can render progressively after "Get Position": a read taken mid-render
    # misses held contracts and makes open trades look closed by hand. Accept the
    # report only when two consecutive reads, at least STABLE_READ_SECONDS apart,
    # show the same rows.
    stable, stable_since = None, None
    while time.monotonic() < deadline:
        contracts = set()
        rows_seen = 0
        report_found = False
        loading = False
        no_data = False
        full_rows = False
        for index in range(page.locator("table").count()):
            table = page.locator("table").nth(index)
            # The page keeps hidden template tables with permanent "Loading" rows.
            if not table.is_visible():
                continue
            headers = [value.strip() for value in table.locator("thead th").all_text_contents()]
            if "Symbol" not in headers or "Net Q." not in headers:
                continue
            report_found = True
            for row in table.locator("tbody tr").all():
                if not row.is_visible():
                    continue
                cells = [value.strip() for value in row.locator("td").all_text_contents()]
                if len(cells) == 1 and "loading" in cells[0].lower():
                    loading = True
                    continue
                if len(cells) == 1 and "no data" in cells[0].lower():
                    no_data = True
                    continue
                if len(cells) != len(headers):
                    continue
                full_rows = True
                rows_seen += 1
                fields = dict(zip(headers, cells))
                try:
                    net_quantity = Decimal(str(fields.get("Net Q.", "0")).replace(",", ""))
                except Exception:
                    raise ValueError("Position report quantity is invalid") from None
                contract = str(fields.get("Symbol") or "").strip().upper()
                if net_quantity and re.fullmatch(r".+ \d{2}[A-Z]{3}\d{4}", contract):
                    contracts.add(contract)
        # Only an explicit empty message or rendered rows prove the report finished
        # loading; an empty table body may simply not have rendered yet.
        if report_found and (no_data or full_rows) and not loading:
            shown = re.search(r"Showing \d+ to (\d+) of (\d+)", page.locator("body").inner_text())
            if shown and int(shown.group(1)) < int(shown.group(2)):
                raise ValueError("Position report is paginated; not every position is visible")
            snapshot = (frozenset(contracts), rows_seen, no_data)
            if snapshot != stable:
                stable, stable_since = snapshot, time.monotonic()
            elif time.monotonic() - stable_since >= STABLE_READ_SECONDS:
                return contracts
        else:
            stable, stable_since = None, None
        page.wait_for_timeout(250)
    raise ValueError("Position report did not finish loading")


def validate_contract(symbol, contract):
    """Require an explicit dated futures contract, never a cash ticker."""
    match = re.fullmatch(r"(.+) (\d{2}[A-Z]{3}\d{4})", str(contract).upper().strip())
    if not match or match[1] != str(symbol).upper().strip():
        raise ValueError("Use the exact matching dated futures contract from Market Watch")
    return datetime.strptime(match[2], "%d%b%Y").date()


def _goto_market_watch(page):
    links = page.get_by_text("Market Watch", exact=True).filter(visible=True)
    if not links.count():
        page.goto(f"https://{DEMO_HOST}/#/marketWatch", wait_until="domcontentloaded", timeout=30000)
        links = page.get_by_text("Market Watch", exact=True).filter(visible=True)
    _wait_for_loader(page)
    if links.count():
        links.first.click()
    page.locator("table").first.wait_for(timeout=20000)
    # Rows render after the table shell; scanning too early reports a held
    # contract as missing and sends us down the add path.
    try:
        page.wait_for_load_state("networkidle", timeout=10000)
    except Exception:
        pass


def _min_expiry(value):
    if not value:
        return None
    try:
        return date.fromisoformat(str(value)[:10])
    except ValueError:
        return None


def _scan_market_watch_contracts(page, symbol, min_expiry=None):
    """Return sorted (expiry, name) candidates already visible in Market Watch."""
    pattern = re.compile(rf"^{re.escape(str(symbol).upper().strip())} \d{{2}}[A-Z]{{3}}\d{{4}}$")
    names = page.get_by_text(pattern).filter(visible=True).all_text_contents()
    today = datetime.now(IST).date()
    candidates = []
    for name in set(value.strip().upper() for value in names):
        try:
            expiry = validate_contract(symbol, name)
        except ValueError:
            continue
        if expiry >= max(today, min_expiry or today):
            candidates.append((expiry, name))
    return sorted(candidates)


def _select_dropdown_option(page, select_locator, value_text, *, timeout_ms=5000):
    """Select an <option> whose text matches value_text (case-insensitive prefix).

    Tries select_option(label=...) first; falls back to clicking the matching
    <option> element directly for AngularJS-rendered selects that do not respond
    to the standard Playwright select_option call.
    """

    # Normalise: strip and upper for comparison.
    target = str(value_text).strip().upper()
    try:
        # Exact label: a prefix match could pick a longer script name (SBIN vs SBINXYZ).
        select_locator.select_option(
            label=re.compile(rf"^\s*{re.escape(target)}\s*$", re.IGNORECASE), timeout=timeout_ms
        )
        return
    except Exception:
        pass
    # Fallback: find the matching <option> child and click it.
    options = select_locator.locator("option").all()
    for opt in options:
        if opt.text_content().strip().upper() == target:
            select_locator.select_option(value=opt.get_attribute("value"))
            return
    raise ValueError(f"Option matching {value_text!r} not found in dropdown")


def add_contract_to_market_watch(page, symbol, min_expiry=None):
    """Add the nearest futures contract for symbol to the demo Market Watch.

    Builcon's Market Watch add form has four controls:
      Market dropdown  →  Script Name dropdown  →  Expiry Date dropdown  →  Add button
    We select NSE, pick the symbol, choose the nearest non-expired expiry,
    and click Add.  Returns the contract name that was added
    (e.g. "HAL 27NOV2025").  Raises ValueError if the script or a valid
    expiry cannot be found.
    """

    sym = str(symbol).upper().strip()
    _goto_market_watch(page)
    today = datetime.now(IST).date()

    # ------------------------------------------------------------------ #
    # 1-3. Market = NSE, Script Name = symbol, then wait for its expiries   #
    # ------------------------------------------------------------------ #
    # The script and expiry lists load from the server and sometimes never
    # arrive when the site is busy; re-selecting the market reloads them.
    market_sel = page.locator("select#segment")
    if not market_sel.count():
        market_sel = (
            page.locator("select")
            .filter(has_text=re.compile(r"NSE|INDEX|EQUITY|GLOBAL", re.I))
            .filter(visible=True)
            .first
        )
    if not market_sel.count():
        # Try by position: the Market dropdown is typically the first select on the page.
        market_sel = page.locator("select").filter(visible=True).first
    script_sel = page.locator("select#script")
    if not script_sel.count():
        script_sel = page.locator("select").filter(visible=True).nth(1)
    expiry_sel = page.locator("select#expiry")
    if not expiry_sel.count():
        expiry_sel = page.locator("select").filter(visible=True).nth(2)
    script_found = False
    for attempt in range(3):
        if attempt:
            # Bounce the market so the site fetches the lists again.
            _select_dropdown_option(page, market_sel, "INDEX")
            page.wait_for_timeout(1000)
        _wait_for_loader(page)
        _select_dropdown_option(page, market_sel, "NSE")
        page.wait_for_timeout(500)
        # The script list still holds the previous market's scripts for a while.
        deadline = time.monotonic() + 15
        while time.monotonic() < deadline:
            if any(t.strip().upper() == sym for t in script_sel.locator("option").all_text_contents()):
                break
            page.wait_for_timeout(300)
        else:
            continue
        script_found = True
        _wait_for_loader(page)
        _select_dropdown_option(page, script_sel, sym)
        page.wait_for_timeout(500)
        deadline = time.monotonic() + 20
        while time.monotonic() < deadline:
            if len(expiry_sel.locator("option").all()) > 1:
                break
            page.wait_for_timeout(300)
        else:
            continue
        break

    # Collect all valid future expiries from the dropdown options.
    expiry_candidates: list[tuple] = []
    for opt in expiry_sel.locator("option").all():
        text = opt.text_content().strip().upper()
        if not text or text in ("SELECT", "EXPIRY", "--"):
            continue
        # Options appear as "23-11-2026", "27NOV2025" or "27-NOV-2025" etc.
        normalised = re.sub(r"[-/\s]", "", text)
        expiry_date = None
        for fmt in ("%d%m%Y", "%d%b%Y"):
            try:
                expiry_date = datetime.strptime(normalised, fmt).date()
                break
            except ValueError:
                pass
        if expiry_date is None:
            continue
        if expiry_date >= max(today, min_expiry or today):
            expiry_candidates.append((expiry_date, opt.get_attribute("value"), text))

    if not script_found:
        raise ValueError(
            f"{sym} did not load in the demo Market Watch script list after 3 tries; the demo site may be slow"
        )
    if not expiry_candidates:
        raise ValueError(
            f"No future expiry dates found for {sym} in the demo Market Watch add form. "
            f"The symbol may not be available under NSE on the demo site."
        )

    expiry_candidates.sort()
    nearest_expiry_value = expiry_candidates[0][1]
    nearest_expiry_text = expiry_candidates[0][2]
    expiry_sel.select_option(value=nearest_expiry_value)
    page.wait_for_timeout(300)

    # ------------------------------------------------------------------ #
    # 4. Click the Add button                                              #
    # ------------------------------------------------------------------ #
    add_btn = (
        page.locator("button, input[type='submit'], input[type='button']")
        .filter(has_text=re.compile(r"^add$", re.I))
        .filter(visible=True)
        .first
    )
    if not add_btn.count():
        add_btn = page.get_by_role("button", name=re.compile(r"add", re.I)).filter(visible=True).first
    _wait_for_loader(page)
    add_btn.click()
    page.wait_for_timeout(1500)

    # ------------------------------------------------------------------ #
    # 5. Confirm the contract now appears in the Market Watch table        #
    # ------------------------------------------------------------------ #
    # Builcon renders contracts as "SYMBOL DDMMMYYYY".
    expiry_date_obj = expiry_candidates[0][0]
    contract_name = f"{sym} {expiry_date_obj.strftime('%d%b%Y').upper()}"
    # The new row can take several seconds to render on the demo site.
    deadline = time.monotonic() + 15
    while time.monotonic() < deadline:
        if page.get_by_text(contract_name, exact=True).filter(visible=True).count():
            return contract_name
        page.wait_for_timeout(500)

    raise ValueError(
        f"Clicked Add for {sym} expiry {nearest_expiry_text} but {contract_name!r} "
        f"did not appear in Market Watch. Try adding it manually on the demo site."
    )


def discover_futures_contract(page, symbol, min_expiry=None):
    """Return the nearest non-expired futures contract for symbol in Market Watch.

    If the contract is not yet present, it is searched for and added automatically
    before returning.  This removes the manual step of adding every new contract
    to the demo Market Watch before a trade can be placed.
    """
    _goto_market_watch(page)
    candidates = _scan_market_watch_contracts(page, symbol, min_expiry)
    if candidates:
        return candidates[0][1]

    # Contract not in Market Watch — add it first, then re-scan to confirm.
    try:
        added = add_contract_to_market_watch(page, symbol, min_expiry)
    except ValueError:
        # The form omits expiries already in Market Watch, and the Add click
        # can render its row late; a contract that is now listed is usable.
        _goto_market_watch(page)
        page.wait_for_timeout(2000)
        candidates = _scan_market_watch_contracts(page, symbol, min_expiry)
        if candidates:
            return candidates[0][1]
        raise
    _goto_market_watch(page)
    candidates = _scan_market_watch_contracts(page, symbol, min_expiry)
    if candidates:
        return candidates[0][1]
    # add_contract_to_market_watch already navigated back; try the returned name directly.
    return added


def _prepare_ticket(page, *, contract, transaction_type, quantity=None, market=None):
    """Open and verify one market ticket, leaving it ready but unsubmitted."""
    from playwright.sync_api import expect

    transaction_type = str(transaction_type).upper()
    if transaction_type not in {"BUY", "SELL"}:
        raise ValueError("Transaction type must be BUY or SELL")
    if market is not None:
        from app.lite_accounts.demo_market import instrument_row

        row = instrument_row(page, market, contract)
    else:
        names = page.get_by_text(contract, exact=True).filter(visible=True)
        if names.count() != 1:
            raise ValueError("Futures contract is missing or ambiguous in Market Watch")
        row = names.first.locator("xpath=ancestor::tr")
    # Observed virtual-site columns: contract name, bid, ask, LTP.
    row.locator("td").nth(2 if transaction_type == "BUY" else 1).click()
    qty = page.locator("#qty").filter(visible=True)
    qty.wait_for(timeout=15000)
    contract_field = page.locator('#bet input[ng-model="scriptNameTradeD"]').filter(visible=True)
    radio = page.locator("#gross_partnership" if transaction_type == "BUY" else "#net_partnership")
    label = re.compile(r"^\s*" + re.escape(contract) + r"\s*$", re.I) if market else contract
    expect(contract_field).to_have_value(label, timeout=15000)
    if market:
        from app.lite_accounts.demo_market import MARKETS

        expect(page.locator("#hiddenMarketId")).to_have_value(MARKETS[market])
    expect(radio).to_be_checked()
    page.locator("#type1").filter(visible=True).select_option("0")
    page.wait_for_function(
        'Number(document.querySelector("#user_loss_percentage_alert")?.value) > 0',
        timeout=15000,
    )
    price = Decimal(page.locator("#user_loss_percentage_alert").filter(visible=True).input_value())
    if not price.is_finite() or price <= 0:
        raise ValueError("A positive execution-side futures quote is required")
    if quantity is not None:
        _prepare_ticket_quantity(page, quantity)
    expect(radio).to_be_checked()
    expect(contract_field).to_have_value(label)
    return float(price)


def _prepare_ticket_quantity(page, quantity):
    qty = page.locator("#qty").filter(visible=True)
    qty.fill(str(int(quantity)))
    qty.press("Tab")
    if Decimal(qty.input_value()) != Decimal(int(quantity)):
        raise ValueError("Website changed quantity; submission blocked")


def _submit_and_match(page, *, before_ids, contract, transaction_type, quantity, market=None):
    from app.services.demo_receipts import match_receipt

    # The report timestamps are second-precision; compare at the same precision.
    submitted_at = datetime.now(IST).replace(microsecond=0)
    page.locator("#submitForm").filter(visible=True).click()
    try:
        page.locator("#qty").filter(visible=True).wait_for(state="hidden", timeout=15000)
    except Exception:
        pass
    deadline = time.monotonic() + 20
    last_error = None
    while time.monotonic() < deadline:
        try:
            return match_receipt(
                read_trade_receipts(page),
                before_ids=before_ids,
                contract=contract,
                side=transaction_type,
                quantity=int(quantity),
                submitted_at=submitted_at,
                market=market,
            )
        except ValueError as exc:
            last_error = exc
            page.wait_for_timeout(750)
    raise ValueError(str(last_error or "No verified full-fill receipt; do not retry"))


def submit_demo_entry(settings, item, claim_callback):
    """Prepare, durably claim, submit, and exactly reconcile one demo entry."""
    from app.services.demo_breakout_plan import build_demo_breakout_plan

    with demo_browser_session(settings) as page:
        before = read_trade_receipts(page)
        before_ids = {row["order_id"] for row in before}
        existing_contracts = read_open_contracts(page)
        contract = discover_futures_contract(page, item["symbol"], _min_expiry(item.get("futures_expiry")))
        transaction_type = "BUY" if item["side"] == "long" else "SELL"
        price = _prepare_ticket(page, contract=contract, transaction_type=transaction_type)
        plan = build_demo_breakout_plan(
            symbol=item["symbol"],
            side=item["side"],
            market_regime=item["market_regime"],
            sector_strength=item.get("sector_strength"),
            futures_contract=contract,
            futures_price=price,
            cash_entry=item["cash_entry"],
            cash_stop=item["cash_stop"],
            cash_t1=item["cash_t1"],
            sizing_mode=item.get("sizing_mode"),
            amount=item.get("amount"),
            lots=item.get("lots"),
            lot_size=item.get("lot_size"),
            scanner_id=item.get("scanner_id"),
        )
        _prepare_ticket_quantity(page, plan["quantity"])
        claim_callback(plan, existing_contracts)
        return plan, _submit_and_match(
            page,
            before_ids=before_ids,
            contract=contract,
            transaction_type=transaction_type,
            quantity=plan["quantity"],
        )


class PositionAlreadyClosed(Exception):
    """The contract is no longer held on the demo account, so no exit order may be sent."""

    def __init__(self, receipts):
        super().__init__("Position already closed on the demo account")
        self.receipts = receipts


def read_demo_account(settings):
    """Executed fills and held contracts, read from the site's Trades and Positions pages."""
    with demo_browser_session(settings) as page:
        receipts = read_trade_receipts(page)
        try:
            return receipts, read_open_contracts(page)
        except ValueError:
            # Unreadable Positions page: the caller relies on Trades-page fills only.
            return receipts, None


def submit_demo_exit(settings, item, claim_callback):
    """Submit the opposite side for the verified filled quantity and reconcile it."""
    contract = item["plan"]["futures_contract"]
    transaction_type = "BUY" if item["side"] == "short" else "SELL"
    quantity = int(item["filled_quantity"])
    with demo_browser_session(settings) as page:
        before = read_trade_receipts(page)
        before_ids = {row["order_id"] for row in before}
        # A position closed by hand must not get an exit order: it would open the opposite side.
        # The Trades page is the proof; the Positions page is used only when it can be read.
        since = datetime.fromisoformat(str(item.get("claimed_at") or item["joined_at"]).replace("Z", "+00:00")).replace(
            microsecond=0
        )
        if any(
            r["futures_contract"] == contract
            and r["transaction_type"] == transaction_type
            and r["quantity"] == quantity
            and datetime.fromisoformat(r["executed_at"]) >= since
            for r in before
        ):
            raise PositionAlreadyClosed(before)
        try:
            held = read_open_contracts(page)
        except ValueError:
            held = None
        if held is not None and contract not in held:
            raise PositionAlreadyClosed(before)
        _goto_market_watch(page)
        _prepare_ticket(
            page,
            contract=contract,
            transaction_type=transaction_type,
            quantity=quantity,
        )
        claim_callback()
        return _submit_and_match(
            page,
            before_ids=before_ids,
            contract=contract,
            transaction_type=transaction_type,
            quantity=quantity,
        )


def preview_demo_ticket(
    settings, *, symbol, contract, side, market_regime, sector_strength, cash_entry, cash_stop, cash_t1
):
    """Prepare, verify, and cancel a ticket without submitting it."""
    from app.services.demo_breakout_plan import build_demo_breakout_plan

    validate_contract(symbol, contract)
    transaction_type = "BUY" if side == "long" else "SELL" if side == "short" else None
    if transaction_type is None:
        raise ValueError("Side must be long or short")
    with demo_browser_session(settings) as page:
        _goto_market_watch(page)
        try:
            price = _prepare_ticket(page, contract=contract, transaction_type=transaction_type)
            plan = build_demo_breakout_plan(
                symbol=symbol,
                side=side,
                market_regime=market_regime,
                sector_strength=sector_strength,
                futures_contract=contract,
                futures_price=price,
                cash_entry=cash_entry,
                cash_stop=cash_stop,
                cash_t1=cash_t1,
            )
            _prepare_ticket_quantity(page, plan["quantity"])
            plan["status"] = "Browser fields verified; ticket cancelled, no order sent"
            return plan
        finally:
            cancel = page.locator("#btncancelForm").filter(visible=True)
            if cancel.count():
                cancel.click()


@contextmanager
def demo_browser_session(settings, *, headless=True):
    configuration = demo_configuration_status(settings)
    if not configuration["valid"]:
        raise ValueError(configuration["message"])
    from playwright.sync_api import sync_playwright

    with sync_playwright() as runtime:
        browser = runtime.chromium.launch(channel="chrome", headless=headless)
        try:
            page = browser.new_page()
            page.goto(f"https://{DEMO_HOST}/#/signin", wait_until="networkidle", timeout=45000)
            if "No real money involved" not in page.locator("body").inner_text():
                raise ValueError("Virtual trading banner not found; login blocked")
            page.get_by_placeholder("Enter Username", exact=True).filter(visible=True).fill(settings["username"])
            page.locator('input[name="login[password]"]').fill(settings["password"])
            # A full-page loader can sit over the form after load and swallow the click.
            _wait_for_loader(page)
            page.get_by_text("Sign in", exact=True).click()
            page.wait_for_url(lambda value: "signin" not in value, timeout=45000)
            page.wait_for_load_state("networkidle", timeout=25000)
            if urlparse(page.url).netloc != DEMO_HOST:
                raise ValueError("Unexpected browser destination")
            yield page
        finally:
            browser.close()
