"""Bounded, atomic accounting edits; a busy ledger never waits indefinitely."""
from contextlib import contextmanager

from sqlalchemy import text
from sqlalchemy.exc import DBAPIError, TimeoutError


class AccountingBusy(RuntimeError):
    pass


@contextmanager
def accounting_write(factory):
    try:
        with factory() as db, db.begin():
            if db.get_bind().dialect.name == 'postgresql':
                db.execute(text("SET LOCAL lock_timeout = '1500ms'"))
                db.execute(text("SET LOCAL statement_timeout = '10000ms'"))
            yield db
    except TimeoutError as exc:
        raise AccountingBusy('The accounting database is busy. No correction was applied; retry shortly.') from exc
    except DBAPIError as exc:
        if getattr(exc.orig, 'sqlstate', None) in {'55P03', '57014', '40P01'}:
            raise AccountingBusy('The trade is being updated. No correction was applied; retry shortly.') from exc
        raise
