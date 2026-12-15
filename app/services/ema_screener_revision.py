"""One compact invalidation token for recent canonical cash daily changes."""
from datetime import datetime,timedelta,timezone
from sqlalchemy import select
from app.models import AppRuntimeState

STATE='ema:recent-daily-revision:v1'


def recent_daily_revision(db):
    return db.scalar(select(AppRuntimeState.updated_at).where(AppRuntimeState.key==STATE))


def changed(db,rows,now=None):
    now=now or datetime.now(timezone.utc)
    def utc(value):return value if value.tzinfo else value.replace(tzinfo=timezone.utc)
    stamps=[utc(row.updated_at) for row in rows if row.interval=='day'
            and row.instrument_key.startswith('NSE_EQ|') and utc(row.bar_time)>=now-timedelta(days=600)]
    if not stamps:return
    from .candle_projection import insert
    stamp=max(stamps)
    statement=insert(db,AppRuntimeState).values(key=STATE,payload={},updated_at=stamp)
    db.execute(statement.on_conflict_do_update(index_elements=['key'],set_={'updated_at':stamp},
        where=AppRuntimeState.updated_at<stamp))
