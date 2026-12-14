"""Saved weekly-tier annotations; only Weekly Option Buying uses the gate."""

import logging
import math
from datetime import date

from sqlalchemy import text

from app.db import SessionLocal

from .pnf_breakout_leadership_shortlist import LEADERSHIP_RANK_CUTOFF, NOISE_SCORE_CUTOFF
from .pnf_cash_auto import latest_completed_friday
from .pnf_cash_store import ROOT, _state_key

LOG = logging.getLogger(__name__)


def load_ranking(now, db=None):
    """Read one compact report, never the entire cash book or provider history."""
    expected = latest_completed_friday(now).isoformat()
    result = {
        "ranking_date": None,
        "expected_week": expected,
        "stocks": {},
        "reason": "Weekly Cash ranking unavailable",
    }
    try:
        if db is None:
            with SessionLocal() as session:
                return load_ranking(now, session)
        row = db.execute(
            text("""
            SELECT r.key AS day, r.value->'stocks' AS stocks
            FROM app_runtime_state s CROSS JOIN LATERAL jsonb_each(
                CASE WHEN jsonb_typeof(s.payload::jsonb->'generated_reports')='object'
                THEN s.payload::jsonb->'generated_reports' ELSE '{}'::jsonb END) r
            WHERE s.key=:key ORDER BY r.key DESC LIMIT 1
        """),
            {"key": _state_key(ROOT)},
        ).first()
        if not row:
            return result
        day = date.fromisoformat(row.day)
        result["ranking_date"] = day.isoformat()
        for raw in row.stocks or []:
            if not isinstance(raw, dict):
                continue
            symbol = str(raw.get("symbol") or "").strip().upper()
            try:
                score = float(raw["score"])
                if isinstance(raw["score"], bool) or not math.isfinite(score):
                    continue
            except (TypeError, ValueError, KeyError):
                continue
            try:
                rank = float(raw.get("rank") or 0)
            except (TypeError, ValueError):
                rank = 0
            tier = (
                ("Leadership" if 0 < rank <= LEADERSHIP_RANK_CUTOFF else "Trend")
                if score >= NOISE_SCORE_CUTOFF
                else "Noise"
            )
            if symbol:
                result["stocks"][symbol] = {
                    "tier": tier,
                    "score": score,
                    "rank": rank if math.isfinite(rank) and rank > 0 else None,
                    "ranking_date": day.isoformat(),
                    "ranking_source": "Weekly Cash",
                }
        result["reason"] = None
        if not expected <= day.isoformat() <= now.date().isoformat():
            result["reason"] = f"Weekly Cash ranking stale or future-dated ({day}); expected week ending {expected}"
    except Exception:
        LOG.warning("Saved option-buying tier ranking unavailable", exc_info=True)
    return result


def annotation(ranking, symbol):
    """Monthly entries remain valid even for Noise or unavailable rankings."""
    evidence = ranking.get("stocks", {}).get(symbol.strip().upper()) or {}
    return {
        "weekly_tier": evidence.get("tier"),
        "weekly_score": evidence.get("score"),
        "weekly_ranking_date": ranking.get("ranking_date"),
        "weekly_ranking_status": "stale"
        if evidence and ranking.get("reason")
        else "current"
        if evidence
        else "unavailable",
        "weekly_ranking_reason": ranking.get("reason")
        or (None if evidence else "Stock has no usable saved weekly score"),
    }


def entry_check(ranking, symbol):
    """Return frozen entry evidence or an explicit rejection; never alter exits."""
    if ranking.get("reason"):
        return None, ranking["reason"] + "; Leadership/Trend required for new weekly option buys"
    evidence = ranking.get("stocks", {}).get(symbol.strip().upper())
    if not evidence:
        return None, "No usable current Weekly Cash tier; Leadership/Trend required for new option buys"
    if evidence["tier"] not in ("Leadership", "Trend"):
        return (
            None,
            f"Weekly Cash tier is {evidence['tier']} ({evidence['ranking_date']}); only Leadership/Trend may enter option buys",
        )
    return dict(evidence), None
