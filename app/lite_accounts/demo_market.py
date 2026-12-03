"""Verified browser-visible EQUITY shares and exact NSE futures instruments.

The public Demo templates identify EQUITY as market 12 and NSE futures as 2.
Cash symbols never use the futures discovery/expiry picker.
"""

import re
import time
from datetime import date
from decimal import Decimal, InvalidOperation

from app.services import demo_browser as browser

from .domain import CASH, FUTURES
from .upstox import Rejected

MARKETS = {"EQUITY": "12", "NSE": "2"}


def instrument(payload):
    scanner = payload.get("scanner_id")
    symbol = str(payload.get("symbol") or "").strip().upper()
    if not re.fullmatch(r"[A-Z0-9][A-Z0-9&._-]*", symbol):
        raise Rejected("Exact Demo stock symbol is unavailable")
    if scanner in CASH and not payload.get("option") and not payload.get("future"):
        if not str(payload.get("instrument_key", "")).startswith("NSE_EQ|"):
            raise Rejected("Cash Demo requires the original NSE equity instrument")
        return "EQUITY", symbol
    if scanner in FUTURES and payload.get("future") and not payload.get("option"):
        if not str(payload.get("instrument_key", "")).startswith("NSE_FO|"):
            raise Rejected("Futures Demo requires the frozen NSE futures instrument")
        try:
            expiry = date.fromisoformat(payload["expiry"])
        except (ValueError, KeyError, TypeError):
            raise Rejected("Exact futures expiry is unavailable") from None
        return "NSE", f"{symbol} {expiry.strftime('%d%b%Y').upper()}"
    raise Rejected("Demo supports the selected Cash and Futures strategies only")


def assert_identity(page, expected):
    """Check the profile username, not a substring elsewhere on the page."""
    values = page.locator(".profile-media .media-body p").all_text_contents()
    match = re.compile(r"^\s*-\s*" + re.escape(expected) + r"\s*$", re.I)
    if not any(match.fullmatch(value) for value in values):
        raise ValueError("Expected Demo username is not the active profile, or this is an Only View login")
    if not any(value.strip() == "User" for value in values):
        raise ValueError("Use an individual Demo user account, not a master/admin login")


def instrument_row(page, market, contract):
    rows = (
        page.locator(f'tr[market="{MARKETS[market]}"]')
        .filter(has=page.get_by_text(contract, exact=True))
        .filter(visible=True)
    )
    if rows.count() != 1 or str(rows.first.get_attribute("product_name") or "").strip().upper() != contract:
        raise ValueError("Exact Demo instrument is missing or ambiguous in its original market")
    return rows.first


def discover(page, payload):
    market, contract = instrument(payload)
    browser._goto_market_watch(page)
    if market == "NSE":
        found = browser.discover_futures_contract(page, payload["symbol"], date.fromisoformat(payload["expiry"]))
        if found != contract:
            raise Rejected("Demo expiry differs from the frozen futures contract")
        instrument_row(page, market, contract)
        return market, contract
    try:
        instrument_row(page, market, contract)
        return market, contract
    except ValueError:
        pass
    # Public EQUITY form accepts the exact script with no expiry. A missing
    # permission/symbol is unavailable; never substitute an NSE future.
    select = page.locator("select#segment")
    browser._select_dropdown_option(page, select, "EQUITY")
    scripts = page.locator("select#script")
    deadline = time.monotonic() + 15
    while time.monotonic() < deadline:
        if contract in [v.strip().upper() for v in scripts.locator("option").all_text_contents()]:
            break
        page.wait_for_timeout(250)
    else:
        raise ValueError(f"EQUITY cash shares for {contract} are unavailable on this Demo account")
    browser._select_dropdown_option(page, scripts, contract)
    expiry = page.locator("select#expiry")
    if expiry.count():
        expiry.select_option("")
    browser._wait_for_loader(page)
    page.get_by_role("button", name="Add", exact=True).filter(visible=True).first.click()
    deadline = time.monotonic() + 15
    while time.monotonic() < deadline:
        try:
            instrument_row(page, market, contract)
            return market, contract
        except ValueError:
            page.wait_for_timeout(250)
    raise ValueError(f"Exact EQUITY cash symbol {contract} did not appear in Demo Market Watch")


def whole_quantity(value):
    try:
        value = Decimal(str(value).replace(",", "").strip())
    except InvalidOperation:
        raise ValueError("Demo position quantity is invalid") from None
    if not value.is_finite() or value != value.to_integral_value():
        raise ValueError("Demo position quantity must be a finite whole number")
    return int(value)


def read_positions(page):
    """Read a complete, stable, signed net-quantity report for one user."""
    if not page.url.endswith("#/positionReport"):
        links = page.get_by_text("Position", exact=True).filter(visible=True)
        if not links.count():
            page.get_by_text("Trading", exact=True).filter(visible=True).first.click()
            links = page.get_by_text("Position", exact=True).filter(visible=True)
        links.first.click()
        page.wait_for_url(lambda url: str(url).endswith("#/positionReport"), timeout=15000)
    # Hash navigation can finish before Angular replaces the prior view. Wait
    # for the report control before clearing its filters.
    page.get_by_role("button", name="Get Position", exact=True).filter(visible=True).first.wait_for(state="visible")
    # Clear market/script/expiry filters so a cash or dated sibling is not
    # mistaken for a missing position. These controls only change the report.
    for selector in ("select#segment", "select#script"):
        control = page.locator(selector)
        if control.count() and control.get_attribute("multiple") is not None:
            control.select_option([])
    expiry = page.locator("input#expiryDate")
    if expiry.count() and expiry.is_visible():
        expiry.fill("")
    for selector in ("#filterDataType2", "#filterDataType5"):
        radio = page.locator(selector)
        if radio.count() and radio.is_visible():
            radio.check()
    page.get_by_role("button", name="Get Position", exact=True).filter(visible=True).first.click()
    previous, stable_since = None, None
    deadline = time.monotonic() + 20
    while time.monotonic() < deadline:
        quantities, ready, loading = {}, False, False
        for table in page.locator("table").all():
            if not table.is_visible():
                continue
            headers = [v.strip() for v in table.locator("thead th").all_text_contents()]
            if not {"Symbol", "Net Q."}.issubset(headers) or not ({"Market", "Segment"} & set(headers)):
                continue
            browser._bounded_report_rows(page, table)
            for row in table.locator("tbody tr").all():
                if not row.is_visible():
                    continue
                cells = [v.strip() for v in row.locator("td").all_text_contents()]
                if len(cells) == 1:
                    loading |= "loading" in cells[0].lower()
                    ready |= "no data" in cells[0].lower()
                    continue
                if len(cells) != len(headers):
                    loading = True
                    continue
                ready = True
                fields = dict(zip(headers, cells))
                market = str(fields.get("Market") or fields.get("Segment")).upper()
                if market not in MARKETS:
                    continue
                key = (market, fields["Symbol"].strip().upper())
                qty = whole_quantity(fields["Net Q."])
                quantities[key] = quantities.get(key, 0) + qty
        if ready and not loading:
            for shown, total in re.findall(r"Showing \d+ to (\d+) of ([\d,]+)", page.locator("body").inner_text()):
                if int(shown) < int(total.replace(",", "")):
                    raise ValueError("Demo position report is paginated; complete quantities are required")
            snapshot = tuple(sorted(quantities.items()))
            if snapshot != previous:
                previous, stable_since = snapshot, time.monotonic()
            elif time.monotonic() - stable_since >= browser.STABLE_READ_SECONDS:
                return quantities
        else:
            previous, stable_since = None, None
        page.wait_for_timeout(250)
    raise ValueError("Demo position report did not finish loading")
