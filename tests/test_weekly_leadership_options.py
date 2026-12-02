from datetime import datetime, timedelta
from app.services import weekly_leadership_options as w
from app.services.market_hours import IST

# A trading day: 10 Nov 2026 is an exchange holiday, when no entries are allowed.
NOW = datetime(2026, 11, 11, 10, tzinfo=IST)
EXPIRY = '2026-11-26'


def contracts(kind='CE'):
    return [dict(instrument_key=str(strike), strike=strike, expiry=EXPIRY,
                 option_type=kind, lot_size=100) for strike in (90, 95, 100, 105, 110, 115, 120)]










def _db():
    from sqlalchemy import create_engine, MetaData, Integer
    from sqlalchemy.orm import sessionmaker
    from app.models import PnfShortlistTradeStint as Stint, TradeEvent, WeeklyLeadershipOptionTrade as Trade
    engine = create_engine('sqlite://'); meta = MetaData()
    for model in (Stint, Trade):
        table = model.__table__.to_metadata(meta)
        if 'id' in table.c and model is Stint: table.c.id.type = Integer()
    meta.create_all(engine); TradeEvent.__table__.create(engine)
    db = sessionmaker(bind=engine)()
    db.add(Stint(symbol_name='AAA', source='leadership_trend', active=True, entry_price=100, side='long', setup='test',
                 joined_at=NOW, last_seen_at=NOW, entry_snapshot={'execution_basis': 'futures', 'lineage_id': 'L1'}))
    db.commit()
    return db, Trade
