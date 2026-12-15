"""Publish only retained books. Screen reads never launch strategy evaluation."""

import logging

LOG = logging.getLogger(__name__)


def readers():
    from app import api_server as api
    from app.services.futures_dashboard import fno_monthly_momentum_payload
    from app.services.leader_daily.service import read_payload as leaders
    from app.services.monthly_options_data import read_payload as monthly
    from app.services.nifty_ema_option_service import read_payload as ema
    from app.services.option_buying_books.service import read_payload as options
    from app.services.weekly_leadership_options import payload as weekly
    from app.services.weekly_momentum.service import read_payload as momentum

    return dict(
        cash=api.cash,
        cashv2=api.cash_v2,
        vcp=api.vcp,
        momentum15=api.growth_momentum_15,
        futuresMomentum=lambda: fno_monthly_momentum_payload(refresh=False),
        weeklyMomentum12m=momentum,
        leaderPullback21=lambda: leaders("leaderPullback21"),
        monthlyOptionBuying=lambda: monthly("monthlyOptionBuying"),
        weeklyOptionBuying=lambda: weekly("weeklyOptionBuying"),
        niftyEmaOtm=ema,
        priceActionOptions=lambda: options("priceActionOptions"),
        niftySupertrend=lambda: options("niftySupertrend"),
    )


def publish():
    from app.services.pnf_breakout_leadership_shortlist import load_fo_leadership_trend_list
    from app.services.strategy_read_models import publish as save

    readers_with_parent = {
        **readers(),
        "fnoLeadership": lambda: {"status": "ok", "watchlist": load_fo_leadership_trend_list().get("stocks", [])},
    }
    for scanner, reader in readers_with_parent.items():
        try:
            save(scanner, reader())
        except Exception:
            LOG.warning("Saved view unavailable: %s", scanner, exc_info=True)
    try:
        from app.services.ema_screener_live import refresh as refresh_emas,refresh_completed
        refresh_emas()
        refresh_completed()
    except Exception:
        LOG.warning('EMA read-only snapshot unavailable',exc_info=True)
    try:
        from app.services.terminal_refresh import run as prepare_day_end

        prepare_day_end()
    except Exception:
        LOG.warning('Day-end saved screener preparation unavailable',exc_info=True)
