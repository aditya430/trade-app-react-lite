"""Weekly automatic cash rankings and paper allocation reviews.

Runs in the existing collector's own background thread, including weekends.
Nothing in this module places orders. A cross-process lock prevents duplicate
work when a dashboard check and the collector happen at the same time.
"""
from __future__ import annotations

import fcntl
import hashlib
import json
import logging
import os
import tempfile
import threading
from datetime import date, datetime, time, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

from app.services.pnf_cash_breadth import fetch_breadth, fetch_index_observation
from app.services.pnf_cash_ranking import MODEL_VERSION, build_ranking, calibrate
from app.services.pnf_cash_store import ROOT, change_state, load_state, restore_legacy_state_if_empty
from app.services.pnf_cash_weekly import MIN_COVERAGE_PCT, apply_plan, index_gate, plan_week, week_key

IST = ZoneInfo("Asia/Kolkata")
logger = logging.getLogger(__name__)
_THREAD = None
_THREAD_LOCK = threading.Lock()
_STOP = threading.Event()
# Check the weekly job near the close and retry missing history promptly. The
# other portfolio jobs share session-aware checks, independent of startup time.
WEEKLY_CHECK_INTERVAL_SECONDS = 5 * 60


def latest_completed_friday(now: datetime) -> date:
    """Use Friday after its close, and catch up the same completed week after downtime."""
    if now.tzinfo is None:
        raise ValueError("Weekly scheduler requires a timezone-aware clock")
    local = now.astimezone(IST)
    if local.weekday() == 4 and local.time() >= time(15, 30):
        return local.date()
    yesterday = local.date() - timedelta(days=1)
    return yesterday - timedelta(days=(yesterday.weekday() - 4) % 7)


def _atomic_json(path: Path, payload: dict) -> None:
    fd, temporary = tempfile.mkstemp(dir=path.parent, prefix=".cash-", suffix=".json")
    try:
        with os.fdopen(fd, "w") as output:
            json.dump(payload, output, allow_nan=False)
            output.flush()
            os.fsync(output.fileno())
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def configure_from_references(*, root: Path = ROOT, fetcher=None) -> dict:
    """Explicit one-time model selection. Normal weekly runs never refit."""
    state = load_state(root)
    reports = sorted(state.get("reports", {}).values(), key=lambda report: report["date"])
    if len(reports) < 3:
        raise ValueError("Import at least three dated reference reports for initial model selection.")
    if state.get("portfolio", {}).get("holdings") or state.get("auto_config", {}).get("enabled"):
        raise ValueError("Pause automation and resolve existing model holdings before changing the scoring model.")
    symbols = sorted(row["symbol"] for row in reports[-1]["stocks"])
    market = (fetcher or fetch_breadth)(reports[-1], include_history=True)
    histories = {symbol: row.get("daily_closes", []) for symbol, row in market["rows"].items()}
    comparison = calibrate(reports, histories)
    root.mkdir(parents=True, exist_ok=True)
    _atomic_json(root / f"market-history-{reports[-1]['date']}.json", {"universe": symbols, "snapshot": market})
    def save(current):
        if current.get("auto_config", {}).get("enabled") or current["portfolio"]["holdings"]:
            raise ValueError("Portfolio or automation changed during model selection")
        current["calibration"] = comparison
        current["auto_config"] = {"enabled": True, "model": comparison["selected_model"], "symbols": symbols,
                                  "universe_source": reports[-1].get("filename"), "universe_as_of": reports[-1]["date"],
                                  "reference_hashes": {r["date"]: r["sha256"] for r in reports}}
    return change_state(save, root)


def configure_from_index_universe(*, root: Path = ROOT, now: datetime | None = None, fetcher=None) -> dict:
    """Zero-upload one-time setup: use the live Nifty Total Market constituent
    list directly (falling back to a bundled snapshot if unreachable) with
    the already-validated 52-week-return x efficiency ranking model — no
    reference report upload or per-model calibration against one is needed.

    This is an alternative to configure_from_references(), not a replacement
    for it: skip this and use the upload flow instead if you specifically
    want to compare against an external reference ranking's own formula.
    """
    from app.services.pnf_cash_ranking import EFFICIENCY_MODEL
    from app.services.pnf_cash_v2 import load_total_market_universe

    state = load_state(root)
    if state.get("portfolio", {}).get("holdings") or state.get("auto_config", {}).get("enabled"):
        raise ValueError("Pause automation and resolve existing model holdings before reconfiguring the universe.")
    universe = load_total_market_universe()
    symbols = sorted({row["symbol"] for row in universe})
    if len(symbols) < 500:
        raise ValueError("Nifty Total Market constituent list looks incomplete; refusing to configure.")

    now = now or datetime.now(IST)
    cutoff = latest_completed_friday(now)
    report = {"date": cutoff.isoformat(), "stocks": [{"symbol": s} for s in symbols]}
    market = (fetcher or fetch_breadth)(report, include_history=True)
    root.mkdir(parents=True, exist_ok=True)
    _atomic_json(root / f"market-history-{cutoff.isoformat()}.json", {"universe": symbols, "snapshot": market})

    def save(current):
        if current.get("auto_config", {}).get("enabled") or current["portfolio"]["holdings"]:
            raise ValueError("Portfolio or automation changed during configuration")
        current["auto_config"] = {"enabled": True, "model": EFFICIENCY_MODEL, "symbols": symbols,
                                  "universe_source": "niftyindices.com Nifty Total Market constituent list",
                                  "universe_as_of": cutoff.isoformat(), "universe_count": len(symbols)}
    return change_state(save, root)


def run_weekly_cycle(*, now: datetime | None = None, root: Path = ROOT,
                     fetcher=None, retry_now: bool = False) -> dict:
    now = now or datetime.now(IST)
    cutoff = latest_completed_friday(now)
    root.mkdir(parents=True, exist_ok=True)
    with (root / "auto.lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return {"status": "running"}
        # Stamped unconditionally (once the lock is held), before any
        # early-return below, so the admin panel can show "last triggered"
        # separately from "last successful" -- i.e. whether the worker/button
        # is reaching this function at all, regardless of outcome.
        change_state(lambda current: current.update(last_weekly_cycle_triggered_at=now.isoformat()), root)
        state = load_state(root)
        config = state.get("auto_config", {})
        if not config.get("enabled"):
            return {"status": "disabled"}
        week = week_key(cutoff.isoformat())
        current_status = state.get("auto_status", {})
        cash_review_due = current_status.get("cash_review_pending") and now.astimezone(IST).date() > cutoff
        if current_status.get("last_success_week") == week and not cash_review_due:
            return current_status
        next_retry = current_status.get("retry_after")
        if not retry_now and next_retry and now < datetime.fromisoformat(next_retry):
            return current_status
        symbols = config.get("symbols", [])
        # Universe size tracks the real current constituent count (Nifty Total
        # Market drifts a little around its nominal 750), not a fixed literal.
        if not symbols or len(symbols) != len(set(symbols)) or not config.get("model"):
            return {"status": "setup_required"}
        model = dict(config["model"])
        signature = hashlib.sha256(json.dumps({"symbols": sorted(symbols), "model": model}, sort_keys=True).encode()).hexdigest()
        started = now.isoformat()

        def status_update(status, **values):
            def mutate(current):
                current["auto_status"] = {**current.get("auto_status", {}), "status": status,
                                          "target_date": cutoff.isoformat(), "started_at": started, **values}
            return change_state(mutate, root)

        status_update("running", progress_completed=0, progress_total=len(symbols), error=None)
        try:
            # No rank or score from a source workbook is used by the calculator.
            universe = {"date": cutoff.isoformat(), "stocks": [{"symbol": s} for s in symbols]}
            cache_path = root / f"market-history-{cutoff.isoformat()}.json"
            cached = json.loads(cache_path.read_text()) if cache_path.exists() else {}
            if cached.get("universe") == sorted(symbols):
                market = cached["snapshot"]
            else:
                def progress(done, total):
                    if done % 100 == 0 or done == total:
                        status_update("running", progress_completed=done, progress_total=total)
                market = (fetcher or fetch_breadth)(universe, progress=progress, include_history=True)
                _atomic_json(cache_path, {"universe": sorted(symbols), "snapshot": market})
            if "index" not in market:
                market["index"] = fetch_index_observation(universe["date"], market["session_date"])
                _atomic_json(cache_path, {"universe": sorted(symbols), "snapshot": market})
            # Some providers publish Friday's daily candle a little after the
            # close. Never freeze Thursday as this week's Friday prematurely.
            # Weekend catch-up still permits a genuine Friday market holiday.
            if now.astimezone(IST).date() == cutoff and market.get("session_date") != cutoff.isoformat():
                cache_path.unlink(missing_ok=True)
                raise ValueError("Waiting for the completed Friday candle")
            histories = {s: row.get("daily_closes", []) for s, row in market["rows"].items()}
            report = build_ranking(symbols, histories, cutoff, model)
            report["generated_at"] = datetime.now(IST).isoformat()
            report["session_date"] = market["session_date"]
            report["universe_source"] = config.get("universe_source")
            # A frozen week's output must never rank a stale constituent candle.
            for row in report["stocks"]:
                if row.get("price_date") != market["session_date"]:
                    row["score"] = None
            report["stocks"].sort(key=lambda r: (r["score"] is None, -(r["score"] or 0), r["symbol"]))
            for i, row in enumerate(report["stocks"], 1):
                row["rank"] = i
            report["ranking_coverage_percent"] = 100 * sum(r["score"] is not None for r in report["stocks"]) / len(symbols)
            compact = {**market, "rows": {s: {k: v for k, v in row.items() if k != "daily_closes"}
                                         for s, row in market["rows"].items()}}
            if report["ranking_coverage_percent"] < MIN_COVERAGE_PCT or index_gate(report, compact)["status"] == "Unavailable":
                cache_path.unlink(missing_ok=True)  # allow transient quote failures to recover on retry
                raise ValueError("Insufficient valid price history")

            def publish(current):
                active = current.get("auto_config", {})
                active_signature = hashlib.sha256(json.dumps({"symbols": sorted(active.get("symbols", [])),
                    "model": active.get("model")}, sort_keys=True).encode()).hexdigest()
                if not active.get("enabled") or active_signature != signature:
                    raise ValueError("Automatic ranking settings changed during calculation")
                portfolio = current["portfolio"]
                plan = plan_week(report, portfolio["holdings"], as_of=now.astimezone(IST).date(),
                    threshold=current["threshold"], breadth_snapshot=compact,
                    processed_weeks=portfolio.get("processed_weeks", []),
                    blocked_entries=portfolio.get("exited_by_week", {}).get(week, []))
                current.setdefault("generated_reports", {})[report["date"]] = report
                try:
                    from app.services.pnf_cash_score_history import record_weekly_scores
                    record_weekly_scores(report)
                except Exception:
                    # Durable score history is a nice-to-have; never block
                    # this week's live ranking/portfolio update on it.
                    logger.warning("Could not persist weekly stock scores to cash_weekly_stock_scores", exc_info=True)
                current.setdefault("auto_breadth", {})[report["date"]] = compact
                current["portfolio"] = apply_plan(portfolio, plan, as_of=now.astimezone(IST).date())
                current["auto_status"] = {"status": "ready", "last_success_week": week,
                    # Cash's existing allocation rule waits until the following
                    # day. Publishing Friday ranks for Leadership must not mark
                    # that still-pending allocation review as already finished.
                    "cash_review_pending": now.astimezone(IST).date() == cutoff,
                    "target_date": cutoff.isoformat(), "completed_at": datetime.now(IST).isoformat(),
                    "progress_completed": len(symbols), "progress_total": len(symbols), "breadth_status": plan["breadth"]["status"],
                    "message": plan["message"], "model_version": MODEL_VERSION, "error": None}
            return change_state(publish, root)["auto_status"]
        except Exception as exc:
            logger.warning("Cash automatic ranking did not finish: %s", type(exc).__name__)
            status_update("error", error=f"{type(exc).__name__}: ranking or price history unavailable; existing positions preserved",
                          retry_after=(now + timedelta(hours=1)).isoformat())
            return load_state(root)["auto_status"]


_DAILY_ATTEMPT = None
_DAILY_ERROR = False
_CATCH_UP_ATTEMPT = None
CATCH_UP_RETRY_SECONDS = 30 * 60


def _catch_up_daily_history(now: datetime) -> None:
    """Outside 09:15-15:45, store a missed completed session's closes only.

    The worker loop can take longer than the 15-minute evening window, so the
    completed candle is often missed until the next morning. This refreshes
    price history alone; strategy and position jobs stay on the session clock.
    """
    global _CATCH_UP_ATTEMPT
    from app.services.cash_daily_history import completed_exchange_session, load_daily_history, refresh_daily_history
    try:
        expected = completed_exchange_session(now).isoformat()
    except ValueError:
        return
    if (load_daily_history().get("through") or "") >= expected:
        return
    if _CATCH_UP_ATTEMPT is not None and (now - _CATCH_UP_ATTEMPT).total_seconds() < CATCH_UP_RETRY_SECONDS:
        return
    _CATCH_UP_ATTEMPT = now
    try:
        refresh_daily_history(now=now)
        logger.info("Daily cash history caught up through %s", expected)
    except Exception as exc:
        logger.warning("Daily cash history catch-up for %s not available yet: %s", expected, type(exc).__name__)


def run_cash_portfolio_jobs(*, now=None):
    """Session-clock scheduling, independent of process startup and browser visits."""
    from app.services.market_hours import is_market_hours
    from app.services.pnf_cash_v2 import run_cash_v2_cycle
    from app.services.pnf_cash_performance import refresh_prices
    from app.services.pnf_cash_growth_momentum import refresh_growth_momentum_prices
    now = now or datetime.now(IST)
    # Prepared Friday reports still need a later application, even on weekends.
    try:
        run_cash_v2_cycle(now=now)
    except Exception:
        logger.exception("Cash v2 cycle failed")
    local = now.astimezone(IST)
    if local.weekday() >= 5 or not time(9, 15) <= local.time() <= time(15, 45):
        _catch_up_daily_history(now)
        return
    if is_market_hours(now):
        for job in (refresh_prices, refresh_growth_momentum_prices):
            try:
                job(now=now)
            except Exception:
                logger.exception("Cash quote fill failed: %s", job.__name__)
    from app.services.cash_daily_history import refresh_daily_history, load_daily_history, publish_monthly_watchlists, asof_market, completed_day
    from app.services.pnf_cash_growth_momentum import run_growth_momentum_cycle
    from app.services.cash_monthly_10 import run_monthly10_cycle
    from app.services.pnf_cash_vcp import run_vcp_cycle
    global _DAILY_ATTEMPT, _DAILY_ERROR
    payload = load_daily_history()
    # Daily candles may be published a few minutes after 15:30. A 30-minute
    # retry would miss the collector's 15:45 cutoff and leave yesterday saved.
    if not _DAILY_ERROR or _DAILY_ATTEMPT is None or (now - _DAILY_ATTEMPT).total_seconds() >= 60:
        try:
            _DAILY_ATTEMPT = now
            payload = refresh_daily_history(now=now)
            _DAILY_ERROR = False
        except Exception:
            _DAILY_ERROR = True
            logger.exception("Daily cash history unavailable; prior positions preserved")
    if payload.get("requested_date") == completed_day(now).isoformat():
        fetch = lambda report, **kwargs: asof_market(payload, date.fromisoformat(report["date"]))
        jobs = [lambda: publish_monthly_watchlists(payload),
                lambda: run_growth_momentum_cycle(now=now, fetcher=fetch)]
        for job in jobs:
            try:
                job()
            except Exception:
                logger.exception("Monthly cash job failed; other scanners continue")
    try:
        # A failed equity refresh must not stop VCP exits. Unknown session data
        # may mark quotes, but cannot turn old rows into new positions.
        session = payload.get("through") if payload.get("requested_date") == completed_day(now).isoformat() else completed_day(now).isoformat()
        run_vcp_cycle(now=now, session_date=session)
    except Exception:
        logger.exception("VCP paper cycle failed")
    if payload.get("requested_date") == completed_day(now).isoformat():
        try:
            # Advisory checks run after position/exit work and do not require
            # a browser visit. Their failures cannot prevent cash exits.
            from app.relative_strength_api import monitor_rotation_alerts
            monitor_rotation_alerts(now=now, payload=payload)
        except Exception:
            logger.exception("RS rotation monitor unavailable; cash strategies continue")
        try:
            from app.relative_strength_api import strength_snapshot
            strength_snapshot(now=now, universe='nifty750', payload=payload, archive_observed=True)
        except Exception:
            logger.exception("RS strength rating archive unavailable; cash strategies continue")


def start_cash_weekly_worker() -> None:
    from .cash_trade_alerts import start_worker
    start_worker()
    global _THREAD
    with _THREAD_LOCK:
        if _THREAD is not None and _THREAD.is_alive():
            return
        def work():
            last_daily_check = None
            while not _STOP.is_set():
                try:
                    restore_legacy_state_if_empty()
                    state = load_state()
                    if not state.get("auto_config", {}).get("enabled"):
                        # One-time setup, done automatically instead of
                        # waiting on a manual click. Prefer already-uploaded
                        # reference reports (>=3) if present -- they were
                        # deliberately supplied to calibrate against an
                        # external formula -- otherwise fall back to the live
                        # Nifty Total Market universe with the already-
                        # validated efficiency model. Retries on the next
                        # tick if either fails (e.g. no network yet).
                        try:
                            if len(state.get("reports", {})) >= 3:
                                configure_from_references()
                            else:
                                configure_from_index_universe()
                        except Exception:
                            logger.exception("Cash automatic initial configuration failed")
                    run_weekly_cycle()
                except Exception:
                    logger.exception("Cash weekly worker check failed")
                daily_now = datetime.now(IST)
                try:
                    run_cash_portfolio_jobs(now=daily_now)
                except Exception:
                    # A temporary database/history failure must not kill all future checks.
                    logger.exception("Cash portfolio worker tick failed; retrying next scheduled tick")
                # Preserve the unrelated F&O shortlist's existing daily cadence.
                if last_daily_check is None or (daily_now - last_daily_check).total_seconds() >= 24 * 60 * 60:
                    last_daily_check = daily_now
                    try:
                        from app.services.pnf_breakout_shortlist import run_breakout_shortlist_cycle
                        run_breakout_shortlist_cycle()
                    except Exception:
                        logger.exception("Breakout F&O shortlist worker check failed")
                _STOP.wait(WEEKLY_CHECK_INTERVAL_SECONDS)
        _THREAD = threading.Thread(target=work, daemon=True, name="pnf-cash-weekly")
        _THREAD.start()
        logger.info("Automatic PnF Cash weekly worker started")


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(description="Automatic weekly cash model; never sends broker orders")
    parser.add_argument("--setup-from-references", action="store_true", help="Fit once from saved reference reports")
    args = parser.parse_args()
    if args.setup_from_references:
        configure_from_references()
    print(json.dumps(run_weekly_cycle(retry_now=True), indent=2))
