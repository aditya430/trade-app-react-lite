"""Permanent archive correctness; isolated files/DB, no broker or installation writes."""
from datetime import datetime, timedelta, timezone
import gzip
import hashlib
import json
import sqlite3
import os
from uuid import uuid4
from pathlib import Path
import threading
from types import SimpleNamespace

import pytest
from sqlalchemy import create_engine, select, func, event
from sqlalchemy.orm import sessionmaker

from app.models import MarketArchiveEvent as Event, MarketArchivePayload as Payload, MarketArchiveStats as Stats
from app.services.market_archive.spool import Spool
from app.services.market_archive import capture as _public_capture
from app.services.market_archive import reader, writer, importer
import importlib
capture = importlib.import_module('app.services.market_archive.capture')
NOW = datetime(2026,11,18,5,0,tzinfo=timezone.utc)
KEY = 'NSE_FO|EXACT'


@pytest.fixture
def archive(tmp_path, monkeypatch):
    monkeypatch.setenv('MARKET_ARCHIVE_ENABLED','1')
    clock=[NOW.timestamp()]
    spool=Spool(tmp_path/'outbox.sqlite3',clock=lambda:clock[0])
    monkeypatch.setattr(capture,'SPOOL',spool)
    pg_url=os.environ.get('ARCHIVE_TEST_POSTGRES_URL')
    admin_engine=None;schema=None
    if pg_url:
        from sqlalchemy.engine import make_url
        from sqlalchemy import text
        assert make_url(pg_url).database.endswith('_test')
        schema='archive_'+uuid4().hex
        admin_engine=create_engine(pg_url)
        with admin_engine.begin() as db:db.execute(text(f'CREATE SCHEMA "{schema}"'))
        engine=create_engine(pg_url,connect_args={'options':f'-csearch_path={schema}'})
    else:engine=create_engine('sqlite:///'+str(tmp_path/'archive.sqlite3'))
    from app import models
    from app.lite_schema import TABLE_MODELS
    models.Base.metadata.create_all(engine,tables=[getattr(models,name).__table__ for name in TABLE_MODELS])
    factory=sessionmaker(bind=engine)
    try:yield SimpleNamespace(spool=spool,clock=clock,factory=factory,engine=engine,root=tmp_path)
    finally:
        engine.dispose()
        if admin_engine:
            from sqlalchemy import text
            with admin_engine.begin() as db:db.execute(text(f'DROP SCHEMA "{schema}" CASCADE'))
            admin_engine.dispose()


def drain(a):
    issues=[]
    while rows:=a.spool.claim('test'):
        result=writer.export_batch(rows,a.factory);issues+=result['projection_issues'];a.spool.ack('test',rows)
    assert not issues


def history(a,close=101,oi=456,observed=None):
    bar=(NOW-timedelta(minutes=5)).isoformat()
    capture.capture_rest(f'/historical-candle/{KEY}/5minute/2026-11-18/2026-11-18',
        {'status':'success','data':{'candles':[[bar,100,max(102,close),99,close,10,oi]]}},
        observed_at=observed or a.clock[0],received_at=a.clock[0])


















def frame(price=100):
    from app.services.market_data_v3_proto import FeedResponse
    response=FeedResponse();response.currentTs=int(NOW.timestamp()*1000)
    node=response.feeds[KEY].fullFeed.marketFF
    node.ltpc.ltp=price;node.ltpc.ltt=int((NOW-timedelta(minutes=1)).timestamp()*1000)
    node.oi=9876;node.vtt=234
    for i in range(5):
        q=node.marketLevel.bidAskQuote.add();q.bidP=price-.1-i;q.askP=price+.1+i;q.bidQ=100+i;q.askQ=200+i
    bar=node.marketOHLC.ohlc.add();bar.interval='I1';bar.ts=int((NOW-timedelta(minutes=1)).timestamp()*1000)
    bar.open=99;bar.high=102;bar.low=98;bar.close=price;bar.vol=25
    return response.SerializeToString()
