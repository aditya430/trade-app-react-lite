from datetime import datetime,date,timedelta
import pytest
from sqlalchemy import create_engine,MetaData,Integer,select
from sqlalchemy.orm import sessionmaker
from app.models import PnfShortlistTradeStint as Stint,TradeEvent
from app.services import weekly_leadership_futures as w
from app.services.market_hours import IST
# A trading day: 10 Nov 2026 is an exchange holiday, when no entries are allowed.
NOW=datetime(2026,11,11,10,0,tzinfo=IST)
CONTRACT={'instrument_key':'NFO|1','contract':'AAA NOV FUT','lot_size':100,'expiry':'2026-11-26'}

@pytest.fixture
def db():
    engine=create_engine('sqlite://');meta=MetaData();table=Stint.__table__.to_metadata(meta);table.c.id.type=Integer();meta.create_all(engine);TradeEvent.__table__.create(engine)
    with sessionmaker(bind=engine)() as session: yield session
    engine.dispose()

def quote(v,now=NOW):return {'ltp':v,'bid':v,'ask':v,'bid_qty':10000,'ask_qty':10000,'quoted_at':now.isoformat()}

def test_futures_only_entry_stop_and_dedupe(db):
    ranking={'date':'2026-11-06','long_symbols':['AAA']};contracts={'AAA':CONTRACT};quotes={'NFO|1':quote(101)};levels={'NFO|1':{'level':100,'low':95}}
    for _ in range(2):w.apply(db,ranking,contracts,quotes,levels,{},NOW,set());db.commit()
    rows=list(db.scalars(select(Stint)));assert len(rows)==1 and float(rows[0].entry_price)==101
    assert rows[0].entry_snapshot['futures_instrument_key']=='NFO|1'
    w.apply(db,ranking,contracts,{'NFO|1':quote(94)},levels,{},NOW,set());db.commit()
    assert not rows[0].active and rows[0].exit_reason=='week_low_break' and rows[0].exit_snapshot['pnl_inr']==-700
    w.apply(db,ranking,contracts,quotes,levels,{},NOW,set());db.commit()
    assert len(list(db.scalars(select(Stint))))==1

def test_weekly_rollover_atomic_and_shifted_stop(db):
    ranking={'date':'2026-11-06','long_symbols':['AAA']};levels={'NFO|1':{'level':100,'low':95}}
    w.apply(db,ranking,{'AAA':CONTRACT},{'NFO|1':quote(101)},levels,{},NOW,set());db.commit()
    t=NOW.replace(day=25,hour=15,minute=15);new={**CONTRACT,'instrument_key':'NFO|2','expiry':'2026-12-31'}
    for _ in range(2):w.apply(db,ranking,{}, {'NFO|1':quote(103,t),'NFO|2':quote(105,t)},levels,{'NFO|1':new},t,set());db.commit()
    rows=list(db.scalars(select(Stint).order_by(Stint.id)));assert len(rows)==2
    assert rows[0].exit_reason=='rollover' and rows[1].entry_snapshot['stop_price']==97 and rows[1].active
    assert rows[1].entry_snapshot['rolled_from']==rows[0].id

def test_ranking_exit_not_fake_fill(db):
    ranking={'date':'2026-11-06','long_symbols':['AAA']};levels={'NFO|1':{'level':100,'low':95}}
    w.apply(db,ranking,{'AAA':CONTRACT},{'NFO|1':quote(101)},levels,{},NOW,set());db.commit()
    absent={'date':'2026-11-13','long_symbols':[]}
    w.apply(db,absent,{}, {},levels,{},NOW,set());db.commit()
    row=db.scalars(select(Stint)).one();assert row.active
    w.apply(db,absent,{}, {'NFO|1':quote(99)},levels,{},NOW,set());db.commit()
    assert row.exit_reason=='left_leadership' and float(row.exit_price)==99
