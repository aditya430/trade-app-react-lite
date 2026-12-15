from datetime import datetime,timezone
from types import SimpleNamespace
from app.services import screener_terminal as terminal
USER={"id":431,"is_admin":True}

def test_ema_chart_labels_partial_observation_and_preserves_completed_cash_candle(monkeypatch):
    from app.services import cash_chart_history,market_data_store
    from zoneinfo import ZoneInfo
    now=datetime(2026,12,15,15,20,tzinfo=ZoneInfo('Asia/Kolkata'));calls=[]
    class Clock(datetime):
        @classmethod
        def now(cls,tz=None):return now.astimezone(tz or timezone.utc)
    monkeypatch.setattr(terminal,'datetime',Clock)
    monkeypatch.setattr(terminal,'passive_instruments',lambda:({'TRENT':{'instrument_key':'NSE_EQ|TRENT','trading_symbol':'TRENT'}},{},{}))
    monkeypatch.setattr(terminal,'source_for',lambda *a:{'id':'emaScanner'})
    rows=[['2026-12-14T09:15:00+05:30',100,102,99,101,1000]]
    def read(*args,**kwargs):calls.append(kwargs);return rows,{'state':'ready'}
    monkeypatch.setattr(cash_chart_history,'read',read)
    minute=['2026-12-15T09:30:00+05:30',101,102,98,99,10]
    monkeypatch.setattr(market_data_store,'STORE',SimpleNamespace(candles=lambda *a,**kw:[minute]))
    result=terminal.chart(USER,'emaScanner','TRENT','1D','cash')
    assert calls[-1]['warmup_sessions']==251
    assert result['candles'][0]['completed']
    assert result['candles'][-1]['provisional'] and result['candles'][-1]['observed_at']==minute[0]
    assert result['candles'][-1]['time']=='2026-12-15T09:15:00+05:30'
    # An actual final daily candle beats sparse current-session minute history.
    rows.append(['2026-12-15T09:15:00+05:30',101,105,98,104,2000])
    result=terminal.chart(USER,'emaScanner','TRENT','1D','cash')
    assert len(result['candles'])==2 and result['candles'][-1]['close']==104
    assert result['candles'][-1]['completed'] and not result['candles'][-1].get('provisional')
