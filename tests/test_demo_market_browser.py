"""Local DOM fixtures using the Demo site's public field/market identifiers.

Every URL is intercepted. No external login, account or order is used.
"""
import os
from pathlib import Path

import pytest

from app.lite_accounts import demo_market as market
from app.services import demo_browser as b
from app.services.demo_receipts import match_receipt, parse_receipt

HTML = r'''<!doctype html><html><body>
<div class="profile-media"><div class="media-body"><p>User</p><p>- ACCTA</p></div></div>
<nav><a href="#/marketWatch">Market Watch</a><a href="#/trades">Trade</a><a href="#/positionReport">Position</a></nav>
<main id="view"></main><script>
let added=false, trades=[],quantity=0,side='BUY',chosenMarket='12';window.clicks=0;
function market(){return `<select id="segment"><option value=""></option><option value="12">EQUITY</option><option value="2">NSE</option></select>
<select id="script"><option value=""></option><option value="s">RELIANCE</option></select><select id="expiry"><option value=""></option></select>
<button onclick="window.addMarket=document.getElementById('segment').value;added=true;render()">Add</button><table><tbody>
${added?`<tr market="12" product_name="RELIANCE"><td><span>RELIANCE</span></td><td onclick="ticket('SELL','12')">100</td><td onclick="ticket('BUY','12')">101</td></tr>`:''}
<tr market="2" product_name="RELIANCE 31DEC2026"><td>RELIANCE 31DEC2026</td><td onclick="ticket('SELL','2')">100</td><td onclick="ticket('BUY','2')">101</td></tr></tbody></table>
<div id="bet" hidden><input type="hidden" id="hiddenMarketId"><input ng-model="scriptNameTradeD" disabled>
<input type="radio" name="side" id="gross_partnership"><input type="radio" name="side" id="net_partnership">
<select id="type1"><option value="0">Market</option><option value="1">Limit</option></select>
<input id="user_loss_percentage_alert" value="101"><input id="qty" type="number"><button id="submitForm" onclick="submit()">Submit</button></div>`;}
function ticket(s,m){side=s;chosenMarket=m;document.getElementById('bet').hidden=false;document.getElementById('hiddenMarketId').value=m;
 document.querySelector('[ng-model="scriptNameTradeD"]').value=m==='12'?'RELIANCE ':'RELIANCE 31DEC2026';
 document.getElementById(s==='BUY'?'gross_partnership':'net_partnership').checked=true;}
function submit(){window.clicks++;quantity+=Number(document.getElementById('qty').value)*(side==='BUY'?1:-1);document.getElementById('bet').hidden=true;
 trades.push(`<tr id="${100+window.clicks}"><td>2026-12-03 10:00:00</td><td>RELIANCE</td><td>${side==='BUY'?'B':'S'}</td><td>${Math.abs(quantity)}</td><td>101</td><td>101</td><td>Executed</td><td>EQUITY</td></tr>`);}
function render(){let hash=location.hash;
 if(hash==='#/trades')document.getElementById('view').innerHTML=`<select name="trades_length"><option value="10">10</option><option value="100">100</option></select><table id="trades"><thead><tr>${['O-Time','Symbol','Type','Qty','Order Price','Net Price','Status','Market'].map(x=>'<th>'+x+'</th>').join('')}</tr></thead><tbody>${trades.join('')||'<tr><td colspan="8">No data available</td></tr>'}</tbody></table>`;
 else if(hash==='#/positionReport')document.getElementById('view').innerHTML=`<select id="segment" multiple><option value="12" selected>EQUITY</option><option value="2">NSE</option></select><select id="script" multiple><option value="s" selected>RELIANCE</option></select><input id="expiryDate" type="date"><input id="filterDataType2" type="radio"><input id="filterDataType5" type="radio"><button>Get Position</button><table id="positions"><thead><tr><th>Segment</th><th>Symbol</th><th>Net Q.</th></tr></thead><tbody><tr><td>EQUITY</td><td>RELIANCE</td><td>${quantity}</td></tr><tr><td>NSE</td><td>RELIANCE 31DEC2026</td><td>-20</td></tr></tbody></table>`;
 else document.getElementById('view').innerHTML=market();}
window.addEventListener('hashchange',render);render();
</script></body></html>'''


@pytest.fixture(scope='module')
def chromium():
    pw=pytest.importorskip('playwright.sync_api')
    executable=os.getenv('LITE_TEST_BROWSER') or '/Applications/Google Chrome.app/Contents/MacOS/Google Chrome'
    with pw.sync_playwright() as p:
        browser=p.chromium.launch(headless=True,**({'executable_path':executable} if Path(executable).exists() else {}))
        yield browser
        browser.close()


@pytest.fixture
def page(chromium,monkeypatch):
    context=chromium.new_context(viewport={'width':1440,'height':950})
    context.route('**/*',lambda route:route.fulfill(status=200,content_type='text/html',body=HTML))
    page=context.new_page();page.goto('https://www.builcon.pro/#/marketWatch')
    monkeypatch.setattr(b,'STABLE_READ_SECONDS',0)
    yield page
    context.close()


def test_cash_discovery_selects_equity_and_whole_shares_without_expiry(page):
    payload={'scanner_id':'cash','symbol':'RELIANCE','instrument_key':'NSE_EQ|TEST','option':False,'future':False}
    assert market.discover(page,payload)==('EQUITY','RELIANCE')
    assert page.evaluate('window.addMarket')=='12'
    assert page.locator('#expiry').input_value()==''
    assert b._prepare_ticket(page,contract='RELIANCE',market='EQUITY',transaction_type='BUY',quantity=7)==101
    assert page.locator('#qty').input_value()=='7'
    assert page.locator('#hiddenMarketId').input_value()=='12'
    assert page.evaluate('window.clicks')==0


def test_exact_futures_ticket_remains_nse_and_keeps_exchange_quantity(page):
    assert b._prepare_ticket(page,contract='RELIANCE 31DEC2026',market='NSE',transaction_type='BUY',quantity=40)==101
    assert page.locator('#hiddenMarketId').input_value()=='2'
    assert page.locator('#qty').input_value()=='40'
    assert page.evaluate('window.clicks')==0


def test_signed_positions_read_clears_filters_and_preserves_separate_markets(page):
    page.evaluate('quantity=7')
    values=market.read_positions(page)
    assert values=={('EQUITY','RELIANCE'):7,('NSE','RELIANCE 31DEC2026'):-20}
    assert page.locator('#segment').evaluate('(e)=>e.selectedOptions.length')==0
    assert page.locator('#script').evaluate('(e)=>e.selectedOptions.length')==0
    assert page.evaluate('window.clicks')==0


def test_profile_verification_is_exact_not_a_substring_elsewhere(page):
    market.assert_identity(page,'ACCTA')
    page.locator('body').evaluate("e=>e.appendChild(Object.assign(document.createElement('p'),{textContent:'ACCTB'}))")
    with pytest.raises(ValueError,match='active profile'):market.assert_identity(page,'ACCTB')
    page.locator('.profile-media p').first.evaluate("e=>e.textContent='Master'")
    with pytest.raises(ValueError,match='individual'):market.assert_identity(page,'ACCTA')


def test_receipts_include_market_and_do_not_match_cash_to_a_future_report(page):
    fields={'Status':'Executed','Type':'B','Qty':'7','Symbol':'RELIANCE','Market':'EQUITY',
            'Order Price':'101','Net Price':'101','O-Time':'2026-12-03 10:00:00'}
    row=parse_receipt('101',fields)
    from datetime import datetime
    from zoneinfo import ZoneInfo
    at=datetime(2026,12,3,10,tzinfo=ZoneInfo('Asia/Kolkata'))
    assert match_receipt([row],before_ids=set(),contract='RELIANCE',market='EQUITY',side='BUY',quantity=7,submitted_at=at)==row
    with pytest.raises(ValueError):match_receipt([row],before_ids=set(),contract='RELIANCE',market='NSE',side='BUY',quantity=7,submitted_at=at)
