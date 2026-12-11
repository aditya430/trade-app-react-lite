from copy import deepcopy
from datetime import datetime, timedelta
from types import SimpleNamespace

import pytest

from app.services import market_data_store as market
from app.services import position_daily_change as daily

NOW = datetime(2026, 12, 11, 12, tzinfo=market.IST)
KEY = 'NSE_FO|DEC2026'


def quote(key=KEY, price=110, previous=100, at=NOW):
    return {'instrument_token': key, 'last_price': price, 'ohlc': {'close': previous},
            'timestamp': int(at.timestamp() * 1000)}


def test_daily_is_price_change_not_since_entry_or_short_trade_profit():
    for side in ('LONG', 'SHORT'):
        row = {'symbol': 'TEST', 'side': side, 'futures_instrument_key': KEY, 'entry_price': 50,
               'net_pnl': -123, 'change_pct': 120, 'futures_expiry': '2026-12-29'}
        payload = {'holdings': [row], 'open_positions': [row], 'watchlist': [{'symbol': 'WATCH'}],
                   'closed_trades': [{**row, 'daily_change_pct': -3, 'exit_at': NOW.isoformat()}]}
        before = deepcopy(payload)
        result = daily.overlay(payload, 'futuresMomentum', now=NOW)
        assert result['holdings'][0]['daily_change_pct'] == 10
        assert result['holdings'][0]['change_pct'] == 120
        assert result['holdings'][0]['net_pnl'] == -123
        assert result['closed_trades'] == before['closed_trades']
        assert payload == before and result['watchlist'] is payload['watchlist']


@pytest.fixture(autouse=True)
def shared_store(monkeypatch):
    calls = []
    def nodes(keys, **kwargs):
        calls.append(set(keys))
        return {KEY: quote()}
    monkeypatch.setattr(market, 'STORE', SimpleNamespace(quote_nodes=nodes))
    return calls


def test_shared_quotes_are_batched_and_reused_across_alias_lists(shared_store):
    row = {'futures_instrument_key': KEY}
    result = daily.overlay({'holdings': [row], 'open_positions': [row]}, 'leaderPullback21', now=NOW)
    assert shared_store == [{KEY}]
    assert result['holdings'][0] is result['open_positions'][0]


@pytest.mark.parametrize('node', [quote(previous=0), quote(previous=None), quote(price=float('nan')),
    quote(key='NSE_FO|JAN2027'), quote(at=NOW-timedelta(days=1)), quote(at=NOW+timedelta(seconds=30))])
def test_missing_stale_wrong_contract_and_invalid_numbers_remain_unavailable(node):
    value, at, reason = daily.quote_change(node, KEY, NOW)
    assert value is None and at is None and reason


@pytest.mark.parametrize('price,expected', [(100, 0), (95, -5), (105, 5)])
def test_zero_and_signed_changes_and_explicit_observation_time(price, expected):
    value, at, reason = daily.quote_change(quote(price=price), KEY, NOW)
    assert value == expected and at == NOW.isoformat() and reason is None


def test_day_reset_expired_contract_and_no_guessed_rollover(monkeypatch):
    row = {'futures_instrument_key': KEY, 'futures_expiry': '2026-12-10', 'daily_change_pct': 99}
    result = daily.overlay({'holdings': [row]}, 'futuresMomentum', now=NOW)
    assert result['holdings'][0]['daily_change_pct'] is None
    assert 'expired' in result['holdings'][0]['daily_change_reason']
    result = daily.overlay({'holdings': [{'symbol': 'TEST'}]}, 'leaderPullback21', now=NOW)
    assert result['holdings'][0]['daily_change_pct'] is None


def test_daily_breakout_preserves_cash_basis_and_uses_only_saved_isin_mapping(monkeypatch):
    cash_instruments = pytest.importorskip('app.services.cash_instruments')
    cash = 'NSE_EQ|ISINTEST'
    monkeypatch.setattr(cash_instruments, 'references', lambda: {'TEST': {cash}})
    seen = []
    monkeypatch.setattr(market, 'STORE', SimpleNamespace(quote_nodes=lambda keys, **kw:
        seen.append(set(keys)) or {cash: quote(key=cash, price=90)}))
    row = {'symbol': 'TEST', 'futures_instrument_key': KEY, 'last_price': 90}
    result = daily.overlay({'holdings': [row]}, 'breakoutScanner', now=NOW)
    assert seen == [{cash}] and result['holdings'][0]['daily_change_pct'] == -10
    assert result['holdings'][0]['daily_change_basis'] == 'cash'
    assert result['holdings'][0]['last_price'] == 90


def test_unsupported_and_empty_views_do_not_read_quotes(shared_store):
    payload = {'holdings': [{'futures_instrument_key': KEY}]}
    assert daily.overlay(payload, 'monthlyOptionBuying', now=NOW) is payload
    assert daily.overlay({'holdings': None}, 'futuresMomentum', now=NOW)['holdings'] is None
    assert not shared_store
