"""
Database connection setup using SQLAlchemy.
Reads DATABASE_URL from the .env file via python-dotenv.
pool_pre_ping=True ensures stale connections are detected and recycled before use.
"""
import os
import time
from contextvars import ContextVar
from contextlib import contextmanager

from dotenv import load_dotenv
from sqlalchemy import create_engine, event, text
from sqlalchemy.engine import make_url
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import QueuePool, NullPool

from app.services import operations_monitor as operations

# Load credentials from .env and non-secret, per-checkout overrides from
# .env.local. This lets two branch checkouts use fully separate databases.
load_dotenv(__import__('pathlib').Path(__import__('app').__file__).resolve().parents[1] / '.env')
# Lite never loads parent or full-app overrides.
if 'lite' not in make_url(os.environ['DATABASE_URL']).database.lower():
    raise RuntimeError('Use a dedicated database with lite in its name')

_database_url = make_url(os.environ["DATABASE_URL"])
DATABASE_URL = _database_url.render_as_string(hide_password=False)

# A new worker thread defaults to background. AnyIO copies the request context
# to synchronous FastAPI handlers, including authentication's off-loop lookup.
_WORKLOAD = ContextVar('database_workload', default='background')


@contextmanager
def database_workload(name):
    token = _WORKLOAD.set(name)
    try:
        yield
    finally:
        _WORKLOAD.reset(token)


class MeasuredPool(QueuePool):
    def _do_get(self):
        started, failed = time.monotonic(), True
        try:
            result = super()._do_get()
            failed = False
            return result
        finally:
            elapsed = time.monotonic()-started
            operations.timing('database:connection wait', elapsed, failed)
            operations.timing(f'database:{self.logging_name or "screens"}:connection wait', elapsed, failed)


# Preserve screen pool capacity. Worker concurrency has a separate, bounded budget.
engine = create_engine(DATABASE_URL, pool_pre_ping=True, poolclass=MeasuredPool,
                       pool_logging_name='screens', pool_size=2, max_overflow=0, pool_timeout=float(os.getenv('DB_SCREEN_POOL_TIMEOUT','5')))
background_engine = create_engine(DATABASE_URL, pool_pre_ping=True, poolclass=MeasuredPool,
    pool_logging_name='background', pool_size=int(os.getenv('DB_BACKGROUND_POOL_SIZE','2')),
    max_overflow=int(os.getenv('DB_BACKGROUND_MAX_OVERFLOW','0')), pool_timeout=float(os.getenv('DB_BACKGROUND_POOL_TIMEOUT','5')))
# Long archive preparation and display builds must not reserve trading-worker
# connections. Bounded pools provide backpressure instead of unbounded overflow.
snapshot_engine = create_engine(DATABASE_URL, pool_pre_ping=True, poolclass=MeasuredPool,
    pool_logging_name='snapshots', pool_size=2, max_overflow=0, pool_timeout=2)
archive_engine = create_engine(DATABASE_URL, pool_pre_ping=True, poolclass=MeasuredPool,
    pool_logging_name='archive', pool_size=2, max_overflow=0, pool_timeout=2)
# Session advisory locks need the same physical connection until released. They
# must never reserve a slot needed by screen reads or ordinary background work.
coordination_engine = create_engine(DATABASE_URL, pool_pre_ping=True, poolclass=NullPool, isolation_level='AUTOCOMMIT')


def _instrument(target, name):
    @event.listens_for(target, 'before_cursor_execute')
    def start(connection, cursor, statement, parameters, context, executemany):
        context._operations_started = time.monotonic()

    @event.listens_for(target, 'after_cursor_execute')
    def end(connection, cursor, statement, parameters, context, executemany):
        started = getattr(context, '_operations_started', None)
        if started is not None:
            operations.timing('database:query', time.monotonic()-started)
            operations.timing(f'database:{name}:query', time.monotonic()-started)

    @event.listens_for(target, 'handle_error')
    def failure(context):
        operations.count('database:errors')
        code = getattr(context.original_exception, 'sqlstate', None)
        reason = {'55P03': 'Lock wait expired; transaction must retry',
                  '57014': 'Database query exceeded its time limit',
                  '40P01': 'Conflicting transactions; transaction must retry'}.get(code, 'Database operation failed')
        operations.error('database:'+name, type(context.original_exception).__name__, reason + '; SQL and parameters are not captured')


for _target, _name in ((engine,'screens'),(background_engine,'background'),(snapshot_engine,'snapshots'),(archive_engine,'archive'),(coordination_engine,'coordination')):
    _instrument(_target, _name)


class WorkloadSession(Session):
    def get_bind(self, mapper=None, clause=None, bind=None, **kwargs):
        # Explicit test, transaction and migration binds are never redirected.
        if bind is None and self.bind is engine:
            return {'screens':engine,'snapshots':snapshot_engine,'archive':archive_engine}.get(_WORKLOAD.get(),background_engine)
        return super().get_bind(mapper, clause=clause, bind=bind, **kwargs)


SessionLocal = sessionmaker(class_=WorkloadSession, bind=engine, autocommit=False, autoflush=False)
CoordinationSessionLocal = sessionmaker(bind=coordination_engine, autocommit=False, autoflush=False)


def pool_status():
    return [{'name':name,'size':target.pool.size(),'checked_out':target.pool.checkedout(),
             'overflow':max(0,target.pool.overflow())} for name,target in (('screens',engine),('background',background_engine),('snapshots',snapshot_engine),('archive',archive_engine))]


def get_db():
    """Yield a database session and ensure it is closed after use.
    Use this as a dependency or context manager in service functions.
    """
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


def test_connection():
    """Return True if the database is reachable, False otherwise.
    Used by the Streamlit UI to show a connection error on startup.
    """
    try:
        with engine.connect() as conn:
            result = conn.execute(text("SELECT 1"))
            return result.scalar() == 1
    except Exception:
        return False


def ensure_ha_option_tick_table() -> None:
    """Deprecated: schema is managed by Alembic migration 7c3d4e5f6a1b."""
    return None


def ensure_elliott_wave_table() -> None:
    """Deprecated: schema is managed by Alembic migration 7c3d4e5f6a1b."""
    return None
