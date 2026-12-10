"""Read-only data routing, exact identities, credential isolation and candle semantics."""

import json
from types import SimpleNamespace
from datetime import datetime
import pytest
from app.db import engine, SessionLocal
from app.models import AppRuntimeState
from app.services import market_data_provider as provider, definedge_data as data


@pytest.fixture(autouse=True)
def isolated_provider():
    AppRuntimeState.__table__.create(engine, checkfirst=True)
    with SessionLocal.begin() as db:
        row = db.get(AppRuntimeState, provider.KEY)
        if row:
            db.delete(row)
    provider._CACHE[:] = [0, {"provider": "upstox"}]
    yield
    with SessionLocal.begin() as db:
        row = db.get(AppRuntimeState, provider.KEY)
        if row:
            db.delete(row)
    provider._CACHE[:] = [0, {"provider": "upstox"}]


def test_default_and_encryption_no_secret_response(monkeypatch):
    assert provider.selected() == "upstox"
    status = provider.save(
        {"provider": "definedge", "api_session_key": "private-session", "uid": "100", "susertoken": "private-stream"}
    )
    assert "private-session" not in json.dumps(status)
    with SessionLocal() as db:
        assert "private-session" not in json.dumps(db.get(AppRuntimeState, provider.KEY).payload)
    assert provider.credentials()["api_session_key"] == "private-session"
    provider.save({"provider": "upstox"})
    assert provider.selected() == "upstox"
    assert provider.credentials()["api_session_key"] == "private-session"


def test_new_api_identity_clears_old_session():
    provider.save({"api_token": "old", "api_secret": "secret", "api_session_key": "session", "susertoken": "stream"})
    provider.save({"api_token": "new"})
    assert "api_session_key" not in provider.credentials()


def test_explicit_upstox_execution_client_keeps_own_token(monkeypatch):
    from app.services.upstox_client import UpstoxClient

    provider.save({"provider": "definedge", "api_session_key": "data-only"})
    default = UpstoxClient()
    explicit = UpstoxClient("execution-account")
    assert default.access_token == "DE:data-only" and default.data_provider == "definedge"
    assert explicit.access_token == "execution-account" and explicit.data_provider == "upstox"


def test_data_adapter_never_has_order_methods():
    assert not any(hasattr(data, name) for name in ("place_order", "modify_order", "cancel_order"))


@pytest.mark.parametrize(
    "interval,count,expected_close",
    [("day", 2, 104), ("5minute", 1, 104), ("1hour", 1, 104), ("week", 1, 104), ("month", 1, 104)],
)
def test_csv_aggregation_sorted_and_session_anchored(interval, count, expected_close):
    # Reverse chronological source; same session has two minute bars.
    text = "101220260916,102,105,101,104,12,21\n101220260915,100,103,99,102,10,20\n"
    rows = data.parse_candles(text, interval)
    # Daily input normally has one bar/session; duplicate daily rows aggregate.
    assert len(rows) == (1 if interval == "day" else count)
    assert rows[0][1] == 100 and rows[0][4] == expected_close and rows[0][5] == 22
    assert rows[0][6] == 21
    if interval == "5minute":
        assert "09:15:00" in rows[0][0]


def test_cash_and_expiry_mapping_does_not_guess():
    assert data.canonical_identity({"segment": "NSE_EQ", "instrument_key": "NSE_EQ|INE123"}) == ("NSE", "EQ", "INE123")
    base = {"SEGMENT": "NFO", "SYMBOL": "TEST", "EXPIRY": "31122026", "INSTRUMENT TYPE": "FUTSTK"}
    assert data.identity(base) == ("NFO", "FUT", "TEST", "2026-12-31", 0)
    assert data.identity({**base, "EXPIRY": "28122026"}) != data.identity(base)


def test_quotes_no_fabricated_bbo_timestamp(monkeypatch):
    monkeypatch.setattr(data, "resolve", lambda key: ("NSE", "22"))
    response = SimpleNamespace(
        raise_for_status=lambda: None,
        json=lambda: {
            "status": "SUCCESS",
            "ltp": "100",
            "last_trade_time": "15:29:59",
            "best_bid_price1": "99",
            "best_ask_price1": "101",
        },
    )
    client = SimpleNamespace(
        access_token="DE:test", _http_session=lambda: SimpleNamespace(get=lambda *a, **k: response)
    )
    from app.services import broker_request_control

    monkeypatch.setattr(broker_request_control.CONTROL, "get", lambda token, method, path, kw, send, **extra: send())
    node = data.quotes(client, ["NSE_EQ|X"])["data"]["NSE_EQ|X"]
    assert node["last_price"] == 100 and node["source"] == "definedge_rest"
    assert "timestamp" not in node and "depth" not in node


def test_stream_only_emits_timestamped_updates_and_does_not_carry_depth(monkeypatch):
    from app.services import definedge_stream as stream

    monkeypatch.setattr(provider, "credentials", lambda: {"uid": "user", "susertoken": "session"})
    monkeypatch.setattr(stream, "resolve", lambda key: ("NFO", "22"))
    socket = stream.DefineEdgeSocket("DE:key")
    emitted = []
    socket.on_feed = lambda key, feed: emitted.append(feed)
    socket.subscribe(["NSE_FO|22"])
    socket.connect()
    socket.send = lambda payload: None
    callback = socket._socket.on_message
    callback(socket._socket, json.dumps({"t": "ck", "s": "Ok"}))
    at = stream.time.time()
    callback(
        socket._socket,
        json.dumps(
            {
                "t": "df",
                "e": "NFO",
                "tk": "22",
                "ft": at,
                "lp": "100",
                "bp1": "99",
                "sp1": "101",
                "bq1": "5",
                "sq1": "5",
            }
        ),
    )
    callback(socket._socket, json.dumps({"t": "df", "e": "NFO", "tk": "22", "ft": at + 0.1, "lp": "101"}))
    assert len(emitted) == 2 and emitted[0]["bid"] == 99 and emitted[1]["bid"] is None
    callback(socket._socket, json.dumps({"t": "df", "e": "NFO", "tk": "22", "ft": at - 100, "lp": "98"}))
    assert len(emitted) == 2
    assert len(socket.subscribed_keys) == 1


def test_admin_http_routes_are_registered_before_spa_and_do_not_return_secrets(monkeypatch):
    import asyncio
    import httpx
    from app.api_server import app
    from app.services import app_auth

    user = {"id": 991, "username": "provider-test", "is_admin": False, "role": "user", "scanner_permissions": []}
    monkeypatch.setattr(app_auth, "verify_token", lambda token: user)

    async def check():
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://test",
            headers={"Authorization": "Bearer synthetic"},
        ) as client:
            assert (await client.get("/api/admin/market-data")).status_code == 403
            assert (await client.patch("/api/admin/market-data", json={})).status_code == 403
            assert (await client.post("/api/admin/market-data/login", json={"action": "start"})).status_code == 403
            assert (await client.post("/api/admin/market-data/master", json={})).status_code == 403
            user.update(is_admin=True, role="admin")
            response = await client.patch("/api/admin/market-data", json={"api_secret": "private-api-secret"})
            assert response.status_code == 200 and "private-api-secret" not in response.text
            assert (await client.get("/api/admin/market-data")).status_code == 200

    asyncio.run(check())


def test_streamed_master_exact_mapping_ambiguity_and_expiry(tmp_path, monkeypatch):
    import io, zipfile, csv
    from app.services import instrument_master

    target = tmp_path / "mapping.sqlite3"
    monkeypatch.setattr(data, "MASTER", target)
    data._resolve_version.cache_clear()

    def row(segment, token, symbol, kind, expiry="", isin="", option=""):
        return [segment, token, symbol, symbol, kind, expiry, "5", "75", option, "0", "2", "1", isin, "1", symbol]

    rows = {
        "nsecash": [
            row("NSE", "22", "TEST", "EQ", isin="INE1"),
            row("NSE", "33", "BAD", "EQ", isin="INE2"),
            row("NSE", "44", "BAD", "EQ", isin="INE2"),
            row("NSE", "Nifty 50", "NIFTY", "INDEX"),
        ],
        "nsefno": [row("NFO", "55", "TEST", "FUTSTK", "31122026", option="XX")],
        "bsecash": [],
        "bsefno": [],
    }

    def get(url, **kwargs):
        name = url.rsplit("/", 1)[-1].split(".")[0]
        buf = io.StringIO()
        csv.writer(buf).writerows(rows[name])
        raw = io.BytesIO()
        with zipfile.ZipFile(raw, "w") as archive:
            archive.writestr(name + ".csv", buf.getvalue())

        class Response:
            def __enter__(self):
                return self

            def __exit__(self, *a):
                pass

            def raise_for_status(self):
                pass

            def iter_content(self, size):
                yield raw.getvalue()

        return Response()

    monkeypatch.setattr(data.requests, "get", get)
    canonical = [
        {"instrument_key": "NSE_EQ|INE1", "segment": "NSE_EQ"},
        {"instrument_key": "NSE_EQ|INE2", "segment": "NSE_EQ"},
        {
            "instrument_key": "NSE_FO|future",
            "segment": "NSE_FO",
            "underlying_symbol": "TEST",
            "instrument_type": "FUT",
            "expiry": "2026-12-31",
        },
        {
            "instrument_key": "NSE_FO|old",
            "segment": "NSE_FO",
            "underlying_symbol": "TEST",
            "instrument_type": "FUT",
            "expiry": "2026-11-26",
        },
        {"instrument_key": "NSE_INDEX|Nifty 50", "segment": "NSE_INDEX"},
    ]
    monkeypatch.setattr(instrument_master, "stored_master_rows", lambda: canonical)
    result = data.refresh_master()
    assert result["mapped"] == 3
    assert data.resolve("NSE_EQ|INE1") == ("NSE", "22")
    assert data.resolve("NSE_FO|future") == ("NFO", "55")
    assert data.resolve("NSE_INDEX|Nifty 50") == ("NSE", "Nifty 50")
    for key in ("NSE_EQ|INE2", "NSE_FO|old"):
        with pytest.raises(ValueError, match="unambiguous"):
            data.resolve(key)
    assert data._resolve_version.cache_info().maxsize == 2048


@pytest.mark.parametrize("jwt_first",[False,True])
def test_login_accepts_direct_data_session_or_documented_jwt_exchange(monkeypatch,jwt_first):
    provider.save({'otp_token':'pending-otp'})
    calls=[]
    final={'api_session_key':'private-data-key','susertoken':'private-stream-key','uid':'user'}
    def post(url,**kwargs):
        calls.append(url)
        body={'access_token':'intermediate-jwt','token_type':'Bearer'} if jwt_first and len(calls)==1 else final
        return SimpleNamespace(raise_for_status=lambda:None,json=lambda:body)
    import requests
    monkeypatch.setattr(requests,'post',post)
    result=provider.login({'action':'finish','otp':'123456'})
    assert provider.credentials()['api_session_key']=='private-data-key'
    assert 'private-data-key' not in json.dumps(result) and 'intermediate-jwt' not in str(provider.credentials())
    assert len(calls)==(2 if jwt_first else 1)
    assert all('/placeorder' not in url for url in calls)
