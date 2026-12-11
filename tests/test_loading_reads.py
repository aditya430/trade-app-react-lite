from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

from app import relative_strength_api as api
from app.services import analysis_cache, instrument_master


def test_rs_cache_misses_and_force_refresh_stay_in_display_mode(monkeypatch):
    monkeypatch.setattr(analysis_cache, 'RESPONSES', analysis_cache.ReadCache())
    monkeypatch.setattr(analysis_cache, 'rs_version', lambda: 'saved-version')
    monkeypatch.setattr(instrument_master, 'stored_master_rows', lambda: [
        {'segment': 'NSE_FO', 'underlying_type': 'EQUITY', 'underlying_key': 'NSE_EQ|A', 'underlying_symbol': 'A'}])
    def forbidden():
        raise AssertionError('A view must not wait for a broker catalogue refresh')
    monkeypatch.setattr(instrument_master, 'get_master_rows_strict', forbidden)
    @analysis_cache.cached_rs
    def view(refresh=False):
        assert instrument_master.display_mode()
        return {'symbols':instrument_master.get_equity_fo_underlyings()}
    assert view()['symbols'] == ['A']
    assert view(refresh=True)['symbols'] == ['A']
    assert not instrument_master.display_mode()


def test_display_benchmark_reads_do_not_create_a_broker_client(monkeypatch):
    from app.services import futures_dashboard, market_context_reads, upstox_client
    calls = []
    monkeypatch.setattr(market_context_reads, 'daily_candles', lambda *args: calls.append(args) or [{'time':'2026-12-10','close':100}])
    def forbidden():
        raise AssertionError('A screen must not download benchmark history')
    monkeypatch.setattr(upstox_client, 'UpstoxClient', forbidden)
    rows = instrument_master.display_read(futures_dashboard._daily_candles)(
        'NSE_INDEX|Nifty 50', date(2026, 1, 1), date(2026, 12, 10))
    assert rows[0]['close'] == 100 and len(calls) == 1


def test_rs_views_preserve_archived_rank_changes_and_collector_publication(monkeypatch, tmp_path):
    from app import lite_market
    from app.services import cash_daily_history, rs_strength
    days, day = [], date(2025, 1, 1)
    while len(days) < 330:
        if day.weekday() < 5:
            days.append(day.isoformat())
        day += timedelta(days=1)
    histories = {s:[[d, 100*(1+rate)**i] for i,d in enumerate(days)] for s,rate in [('A',.003),('B',.002),('C',-.001)]}
    indices = {k:[[d, 100*(1+rate)**i] for i,d in enumerate(days)] for k,rate in [('nifty50',.001),('nifty500',.0005)]}
    end = date.fromisoformat(days[-1])
    now = datetime.combine(end, datetime.min.time(), ZoneInfo('Asia/Kolkata')).replace(hour=16)
    source = tmp_path/'daily.gz'
    source.write_text('test-version')
    monkeypatch.setattr(cash_daily_history, 'LIVE_HISTORY', source)
    monkeypatch.setattr(api, 'load_rs_history', lambda: {'histories':histories})
    monkeypatch.setattr(api, '_completed_rotation_session', lambda now: end)
    monkeypatch.setattr(rs_strength, 'canonical_symbols', lambda: list(histories))
    monkeypatch.setattr(lite_market, 'saved_daily_candles', lambda key,*args: indices['nifty50' if key.endswith('50') else 'nifty500'])
    archive = {days[-6]: {'model_version':rs_strength.VERSION,'ratings':{'A':81}}}
    monkeypatch.setattr(rs_strength, 'load_snapshots', lambda days: archive)
    writes = []
    monkeypatch.setattr(rs_strength, 'save_snapshot', lambda value: writes.append(value))
    api._STRENGTH_CACHE.clear()
    result = instrument_master.display_read(api.strength_snapshot)(end=end, now=now, universe='nifty750')[0]
    assert result['rows'][0]['rating_change_1w'] == 18
    assert result['rows'][0]['change_1w_source'] == 'Recorded snapshot'
    assert writes == [] and 'collector' in result['archive_status']
    api.strength_snapshot(end=end, now=now, payload={'histories':histories}, universe='nifty750', archive_observed=True)
    assert len(writes) == 1
    api._STRENGTH_CACHE.clear()
