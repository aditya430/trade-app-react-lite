"""Durable per-week, per-stock Cash ranking score history.

Cash's live JSON state (app_runtime_state) keeps `generated_reports` as a
cache for the running app — it's convenient for "this week's" reads, but it
is not meant as a permanent audit trail (it can be pruned or rebuilt).
This module writes the same per-stock score/rank/category data into a
plain SQL table, cash_weekly_stock_scores, every time a weekly report is
published, so any stock's score history can be queried later without
depending on the JSON cache.

record_weekly_scores() is idempotent: calling it again for a week/symbol
that's already recorded overwrites that row (upsert on report_date+symbol),
so a retried or replayed weekly cycle never produces duplicate rows.
"""
from __future__ import annotations

from datetime import date

from sqlalchemy.dialects.postgresql import insert as pg_insert

from app.db import SessionLocal
from app.models import CashWeeklyStockScore


def record_weekly_scores(report: dict) -> int:
    """Persist one weekly report's per-stock scores. Returns rows written."""
    report_date = date.fromisoformat(report["date"])
    stocks = report.get("stocks", [])
    if not stocks:
        return 0
    model_version = report.get("model_version")
    rows = [{
        "report_date": report_date,
        "symbol": row["symbol"],
        "score": row.get("score"),
        "rank": row.get("rank"),
        "category": row.get("category"),
        "r_squared": row.get("r_squared"),
        "annual_return": row.get("annual_return"),
        "directional_efficiency": row.get("directional_efficiency"),
        "last_close": row.get("last_close"),
        "price_date": date.fromisoformat(row["price_date"]) if row.get("price_date") else None,
        "reason": row.get("reason"),
        "model_version": model_version,
    } for row in stocks]

    db = SessionLocal()
    try:
        table = CashWeeklyStockScore.__table__
        stmt = pg_insert(table).values(rows)
        stmt = stmt.on_conflict_do_update(
            index_elements=["report_date", "symbol"],
            set_={c: stmt.excluded[c] for c in
                  ("score", "rank", "category", "r_squared", "annual_return",
                   "directional_efficiency", "last_close", "price_date", "reason",
                   "model_version")},
        )
        db.execute(stmt)
        db.commit()
        return len(rows)
    finally:
        db.close()


def load_score_history(symbol: str, *, limit: int = 104) -> list[dict]:
    """Return a symbol's recorded weekly scores, most recent first."""
    db = SessionLocal()
    try:
        query = (
            db.query(CashWeeklyStockScore)
            .filter(CashWeeklyStockScore.symbol == symbol)
            .order_by(CashWeeklyStockScore.report_date.desc())
            .limit(limit)
        )
        return [{
            "report_date": row.report_date.isoformat(),
            "symbol": row.symbol,
            "score": float(row.score) if row.score is not None else None,
            "rank": row.rank,
            "category": row.category,
            "r_squared": float(row.r_squared) if row.r_squared is not None else None,
            "annual_return": float(row.annual_return) if row.annual_return is not None else None,
            "directional_efficiency": float(row.directional_efficiency) if row.directional_efficiency is not None else None,
            "last_close": float(row.last_close) if row.last_close is not None else None,
            "price_date": row.price_date.isoformat() if row.price_date else None,
            "model_version": row.model_version,
        } for row in query.all()]
    finally:
        db.close()
