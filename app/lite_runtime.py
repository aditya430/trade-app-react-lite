"""One application process, one feed, explicitly selected strategy jobs."""

import logging
import os
import threading
from contextlib import asynccontextmanager

from starlette.concurrency import run_in_threadpool

LOG = logging.getLogger(__name__)


def guard_owner(owner, stop, fatal=os._exit):
    """Do not continue placing orders after the session ownership lock is lost."""
    while not stop.wait(15):
        try:
            owner.exec_driver_sql("SELECT 1")
            owner.commit()
        except Exception:
            # Intents are already durable. A fresh owner reconciles uncertain
            # outcomes after restart; stopping the process also stops in-flight
            # jobs that cannot safely run alongside a replacement owner.
            LOG.critical("Lite runtime ownership connection lost; stopping", exc_info=True)
            fatal(1)
            return


def cash_cycle():
    from app.services.upstox_client import UpstoxClient

    if not UpstoxClient().is_authenticated():
        return
    from app.lite_market import prepare_rs_benchmarks

    prepare_rs_benchmarks()
    from app.services.pnf_cash_auto import (
        configure_from_index_universe,
        load_state,
        run_cash_portfolio_jobs,
        run_weekly_cycle,
    )

    if not load_state().get("auto_config", {}).get("enabled"):
        configure_from_index_universe()
    run_weekly_cycle()
    run_cash_portfolio_jobs()


def monthly_futures():
    from app.services.futures_dashboard import sync_fno_monthly_momentum_from_chain
    from app.services.runtime_state import get_runtime_state

    rows = (get_runtime_state("chain_results_cache", {}) or {}).get("results", [])
    if rows:
        sync_fno_monthly_momentum_from_chain(rows)


def pending_cash_quotes():
    from app.services.pnf_cash_growth_momentum import has_pending_growth_momentum_prices, refresh_growth_momentum_prices

    if has_pending_growth_momentum_prices():
        refresh_growth_momentum_prices()


def jobs():
    from app.lite_accounts.worker import cycle as accounts
    from app.lite_telegram import cycle as telegram
    from app.lite_market import divergence
    from app.lite_market import refresh as analysis
    from app.lite_read_models import publish
    from app.lite_scheduler import Job
    from app.services import (
        monthly_options_data,
        nifty_ema_option_service,
        weekly_leadership_futures,
        weekly_leadership_options,
    )
    from app.services.leader_daily.service import run_cycle, run_live_cycle
    from app.services.market_hours import is_market_hours
    from app.services.option_buying_books.service import run_book
    from app.services.weekly_momentum.service import run_cycle as weekly

    def market(fn):
        from app.services.upstox_client import UpstoxClient

        return lambda: fn() if is_market_hours() and UpstoxClient().is_authenticated() else None

    def leader_live():
        from app.services.upstox_client import UpstoxClient

        active = run_live_cycle() if is_market_hours() and UpstoxClient().is_authenticated() else False
        return 2 if active else 30

    return [
        Job("account-dispatch-and-risk", accounts, 3, "accounts"),
        Job("demo-telegram", telegram, 30, dynamic_interval=True),
        Job("monthly-option-risk", market(monthly_options_data.run_monitor_cycle), 10, "risk"),
        Job("nifty-ema-otm", market(nifty_ema_option_service.run_cycle), 60, "risk"),
        Job("ema21-live-fills", leader_live, 30, "risk", dynamic_interval=True),
        Job("weekly-leadership-parent", market(weekly_leadership_futures.run_cycle), 60, "risk"),
        Job("weekly-option-buying", market(weekly_leadership_options.run_cycle), 60, "risk"),
        Job("weekly-momentum-12m", market(weekly), 30, "risk"),
        Job("monthly-futures", market(monthly_futures), 60, "risk"),
        Job("nifty-supertrend", market(lambda: run_book("nifty_supertrend")), 30, "risk"),
        Job("price-action-buying", market(lambda: run_book("price_action")), 30, "risk"),
        Job("cash-portfolios", cash_cycle, 300),
        Job("cash-pending-quotes", market(pending_cash_quotes), 120, "risk"),
        Job("monthly-option-preparation", market(monthly_options_data.run_cycle), 60),
        Job("ema21-preparation", market(run_cycle), 60),
        Job("index-and-divergence-analysis", analysis, 900),
        Job("stored-divergence-batch", divergence, 5),
        Job("selected-read-models", publish, 30),
    ]


@asynccontextmanager
async def lifespan(app):
    from app.lite_schema import initialize

    await run_in_threadpool(initialize)
    if os.getenv("LITE_WORKERS_ENABLED", "1") != "1":
        yield
        return
    from sqlalchemy import text

    from app.db import coordination_engine

    # Holding a dedicated session lock prevents duplicate schedulers across API
    # processes. A lost lock connection is fatal so the supervisor can restart.
    owner = coordination_engine.connect()
    if not owner.scalar(text("SELECT pg_try_advisory_lock(hashtext('trade-app-lite-runtime-v1'))")):
        owner.close()
        raise RuntimeError("Trade App Lite already has a runtime owner; use one API worker")
    owner.commit()
    from app.lite_scheduler import Scheduler
    from app.services.candle_projection import start_worker
    from app.services.market_data_runtime import start_market_data_worker, stop_market_data_worker

    stop = threading.Event()
    start_market_data_worker()
    projection = start_worker(stop)
    scheduler = Scheduler(jobs())
    app.state.scheduler = scheduler
    thread = threading.Thread(target=scheduler.run, name="lite-scheduler", daemon=True)
    owner_stop = threading.Event()
    guard = threading.Thread(target=guard_owner, args=(owner, owner_stop), name="lite-owner-guard", daemon=True)
    guard.start()
    thread.start()
    try:
        yield
    finally:
        from app.lite_telegram import stop as stop_telegram
        stop_telegram()
        scheduler.stop.set()
        thread.join(timeout=2)
        # Keep the ownership lock and its guard until active account/risk work
        # has drained. A replacement owner must never race a shutdown order.
        await run_in_threadpool(scheduler.close)
        stop.set()
        projection.join(timeout=2)
        stop_market_data_worker()
        from app.services.market_archive.history_download import stop_worker

        stop_worker()
        from app.lite_accounts.demo import shutdown

        await run_in_threadpool(shutdown)
        owner_stop.set()
        guard.join(timeout=2)
        owner.close()
