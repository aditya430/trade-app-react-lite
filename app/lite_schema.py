"""Fresh, isolated schema. No import of full-app users, tokens or paper books."""

from sqlalchemy import text

from app import models
from app.db import engine
from app.lite_accounts import models as accounts

# Shared market history, permissions and retained strategy evidence only.
TABLE_MODELS = (
    "Symbol",
    "OptionSnapshot",
    "Indicator",
    "Signal",
    "SignalOutcome",
    "Alert",
    "TradeSuggestionLog",
    "TradeEvent",
    "BrokerOrderIntent",
    "AppRuntimeState",
    "AppUser",
    "AppWorkspaceView",
    "CashWeeklyStockScore",
    "PnfShortlistTradeStint",
    "CashBacktestRun",
    "FnoMomentumTrade",
    "FnoMomentumPositionLeg",
    "WeeklyLeadershipOptionTrade",
    "WeeklyMomentumSetup",
    "WeeklyMomentumTrade",
    "OptionBuyingSignal",
    "OptionBuyingTrade",
    "LeaderDailySetup",
    "LeaderDailyTrade",
    "MarketArchivePayload",
    "MarketArchiveEvent",
    "MarketArchiveStats",
    "MarketHistoryJob",
    "MarketHistoryTask",
    "MarketHistoryControl",
    "ArchiveMaintenanceState",
    "ArchiveRetention",
    "ArchiveProtection",
    "ArchivePayloadDependency",
    "ArchiveSample",
    "ArchiveGcCandidate",
    "ArchiveMaintenanceJob",
    "QueryableCandle",
    "CandleRollupDirty",
    "PerformanceBuildState",
    "StrategyReadModel",
)


def initialize():
    tables = [getattr(models, name).__table__ for name in TABLE_MODELS]
    tables += [
        cls.__table__
        for cls in (
            accounts.Account,
            accounts.Position,
            accounts.Intent,
            accounts.Fill,
            accounts.Audit,
            accounts.OAuthState,
        )
    ]
    from app.services.telegram_trading.models import TelegramTradingOutbox
    tables.append(TelegramTradingOutbox.__table__)
    models.Base.metadata.create_all(engine, tables=tables)
    with engine.begin() as db:
        db.execute(text("CREATE TABLE IF NOT EXISTS lite_schema_version (version integer PRIMARY KEY)"))
        db.execute(text("INSERT INTO lite_schema_version(version) VALUES (1) ON CONFLICT DO NOTHING"))
    from app.services.app_auth import ensure_auth_tables

    ensure_auth_tables()


if __name__ == "__main__":
    initialize()
    print("Trade App Lite schema ready")
