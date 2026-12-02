"""One-year downloader: isolated PostgreSQL/SQLite, deterministic fake market data."""
from datetime import date, datetime, timedelta, timezone
from concurrent.futures import ThreadPoolExecutor
import gzip
import hashlib
import importlib.util
import json
from pathlib import Path
from types import SimpleNamespace

import pytest
import requests
from sqlalchemy import select, func, event
from alembic.migration import MigrationContext
from alembic.operations import Operations

from tests.test_market_archive import archive, NOW
from app.models import MarketHistoryJob as Job, MarketHistoryTask as Task, MarketArchiveEvent as Event
from app.services.market_archive import history_download as worker, history_store as store, reader
from app.services.broker_request_control import RequestControl, HISTORY_BACKFILL, MarketDataDeferred

KEY='NSE_EQ|ABC';FIRST=date(2026,11,15);LAST=date(2026,11,17)
MASTER=[{'segment':'NSE_EQ','instrument_type':'EQ','instrument_key':KEY,'trading_symbol':'ABC'},
        {'segment':'NSE_FO','instrument_type':'FUT','underlying_type':'EQUITY','underlying_key':KEY,'underlying_symbol':'ABC'}]


@pytest.fixture
def history(archive,monkeypatch):
    a=archive
    monkeypatch.setattr(store,'session_factory',lambda:a.factory)
    return a


def make(a,off_hours_only=False):
    job_id,_=store.create('admin',NOW,FIRST,LAST,off_hours_only=off_hours_only,factory=a.factory)
    return job_id


def payload(key,interval,first,last):
    rows=[];d=date.fromisoformat(first)
    while d<=date.fromisoformat(last):
        if d.weekday()<5:
            at=f'{d}T09:15:00+05:30' if interval=='5minute' else f'{d}T00:00:00+05:30'
            rows.append([at,100,102,99,101,1000,None])
        d+=timedelta(days=1)
    return {'status':'success','data':{'candles':rows}}


class Client:
    access_token='test token never sent to a broker'
    def __init__(self,answer=payload):self.calls=[];self.answer=answer
    def is_authenticated(self):return bool(self.access_token)
    def get_archive_history(self,*args):self.calls.append(args);return self.answer(*args)


def tick(a,client,owner='owner',now=NOW):
    return worker.step(owner,now,factory=a.factory,client_factory=lambda:client,master_loader=lambda:MASTER,clock=lambda:now+timedelta(seconds=1))
