"""
SQLAlchemy ORM models for the trading dashboard.
Each class maps to one table in trade_app_db.
Relationships allow navigation between related records (e.g., symbol.signals).
All timestamps are stored in UTC using timezone=True.
"""
from datetime import datetime, timezone

from sqlalchemy import (
    JSON,
    BigInteger,
    LargeBinary,
    Boolean,
    Column,
    Date,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    Numeric,
    String,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy.orm import declarative_base, relationship

Base = declarative_base()


def utcnow():
    """Return current UTC datetime. Used as a column default."""
    return datetime.now(timezone.utc)


class Symbol(Base):
    """
    Master list of tradeable instruments.
    Spot index rows (NIFTY, BANKNIFTY) have NULL expiry/strike/option_type.
    Option rows carry full contract details.
    """
    __tablename__ = "symbols"

    id = Column(BigInteger, primary_key=True)
    underlying = Column(String(20), nullable=False)        # NIFTY, BANKNIFTY
    exchange = Column(String(10), nullable=False, default="NSE")
    instrument_type = Column(String(20), nullable=False)   # INDEX, OPTION
    symbol = Column(String(60), nullable=False)            # full trading symbol
    expiry_date = Column(Date, nullable=True)
    strike_price = Column(Numeric(10, 2), nullable=True)
    option_type = Column(String(2), nullable=True)         # CE or PE
    tick_size = Column(Numeric(10, 4), nullable=True)
    lot_size = Column(Integer, nullable=True)
    is_active = Column(Boolean, nullable=False, default=True)
    created_at = Column(DateTime(timezone=True), nullable=False, default=utcnow)
    updated_at = Column(DateTime(timezone=True), nullable=False, default=utcnow, onupdate=utcnow)

    # Relationships: allows symbol.snapshots, symbol.indicators, etc.
    snapshots = relationship("OptionSnapshot", back_populates="symbol", cascade="all, delete-orphan")
    indicators = relationship("Indicator", back_populates="symbol", cascade="all, delete-orphan")
    signals = relationship("Signal", back_populates="symbol", cascade="all, delete-orphan")
    alerts = relationship("Alert", back_populates="symbol")
    trade_suggestion_logs = relationship("TradeSuggestionLog", back_populates="symbol", cascade="all, delete-orphan")


class OptionSnapshot(Base):
    """
    Raw market data snapshot captured from Upstox at each polling interval.
    Stores LTP, OI, IV, PCR, and bid/ask per symbol per timestamp.
    """
    __tablename__ = "option_snapshots"

    id = Column(BigInteger, primary_key=True)
    symbol_id = Column(BigInteger, ForeignKey("symbols.id", ondelete="CASCADE"), nullable=False)
    snapshot_time = Column(DateTime(timezone=True), nullable=False)  # UTC time of capture
    underlying_price = Column(Numeric(12, 4))   # spot/index price at snapshot time
    ltp = Column(Numeric(12, 4))                # last traded price
    bid = Column(Numeric(12, 4))
    ask = Column(Numeric(12, 4))
    volume = Column(BigInteger)
    open_interest = Column(BigInteger)
    oi_change = Column(BigInteger)              # OI delta vs previous snapshot
    implied_volatility = Column(Numeric(8, 4))
    pcr = Column(Numeric(10, 4))               # put-call ratio (computed or from feed)
    source = Column(String(30), nullable=False, default="upstox")
    created_at = Column(DateTime(timezone=True), nullable=False, default=utcnow)

    symbol = relationship("Symbol", back_populates="snapshots")


class Indicator(Base):
    """
    Derived technical indicators computed from OHLCV candles and option data.
    One row per symbol + timeframe + timestamp combination.
    Stores VWAP, EMAs, pivots, S/R levels, trend and momentum scores.
    """
    __tablename__ = "indicators"

    id = Column(BigInteger, primary_key=True)
    symbol_id = Column(BigInteger, ForeignKey("symbols.id", ondelete="CASCADE"), nullable=False)
    ts = Column(DateTime(timezone=True), nullable=False)       # candle/bar close time in UTC
    timeframe = Column(String(10), nullable=False)             # 1m, 5m, 15m, 1h, 1d

    # Price-based indicators
    vwap = Column(Numeric(12, 4))
    ema_21 = Column(Numeric(12, 4))
    ema_50 = Column(Numeric(12, 4))
    ema_63 = Column(Numeric(12, 4))

    # Classic floor-trader pivot and derived S/R
    pivot = Column(Numeric(12, 4))
    support_1 = Column(Numeric(12, 4))
    support_2 = Column(Numeric(12, 4))
    support_3 = Column(Numeric(12, 4))
    resistance_1 = Column(Numeric(12, 4))
    resistance_2 = Column(Numeric(12, 4))
    resistance_3 = Column(Numeric(12, 4))

    # Session high/low reference levels
    prev_day_high = Column(Numeric(12, 4))
    prev_day_low = Column(Numeric(12, 4))
    prev_week_high = Column(Numeric(12, 4))
    prev_week_low = Column(Numeric(12, 4))

    # Composite scores: -100 (strongly bearish) to +100 (strongly bullish)
    trend_score = Column(Numeric(6, 2))
    momentum_score = Column(Numeric(6, 2))

    # Divergence between price action and OI/momentum
    divergence_label = Column(String(30))      # bullish, bearish, none

    # Ranked confluence score for S/R strength (higher = stronger level)
    sr_rank_score = Column(Numeric(8, 4))

    created_at = Column(DateTime(timezone=True), nullable=False, default=utcnow)

    symbol = relationship("Symbol", back_populates="indicators")


class Signal(Base):
    """
    Trade signal generated by the rule engine for intraday or swing horizons.
    Captures direction, entry/SL/target, confidence score, and setup type.
    Status tracks signal lifecycle: open -> hit_t1/hit_t2/stopped/expired.
    """
    __tablename__ = "signals"

    id = Column(BigInteger, primary_key=True)
    symbol_id = Column(BigInteger, ForeignKey("symbols.id", ondelete="CASCADE"), nullable=False)
    generated_at = Column(DateTime(timezone=True), nullable=False, default=utcnow)
    horizon = Column(String(20), nullable=False)           # intraday, swing
    setup_type = Column(String(50), nullable=False)        # e.g. oi_buildup_breakout, sr_confluence
    direction = Column(String(10), nullable=False)         # long, short
    confidence_score = Column(Numeric(6, 2), nullable=False)  # 0 to 100

    # Risk levels
    entry_price = Column(Numeric(12, 4))
    stop_loss = Column(Numeric(12, 4))
    target_1 = Column(Numeric(12, 4))
    target_2 = Column(Numeric(12, 4))
    rr_ratio = Column(Numeric(8, 4))                      # reward-to-risk ratio

    invalidation_note = Column(Text)                       # condition that cancels the setup
    reason = Column(Text, nullable=False)                  # human-readable explanation of the signal

    # Lifecycle
    status = Column(String(20), nullable=False, default="open")
    closed_at = Column(DateTime(timezone=True))
    created_at = Column(DateTime(timezone=True), nullable=False, default=utcnow)

    symbol = relationship("Symbol", back_populates="signals")
    alerts = relationship("Alert", back_populates="signal")
    outcome = relationship("SignalOutcome", back_populates="signal", uselist=False, cascade="all, delete-orphan")


class SignalOutcome(Base):
    """
    Standardized signal lifecycle record for future ML / analytics.
    Captures market context at entry (feature_snapshot) and terminal outcome.
    """
    __tablename__ = "signal_outcomes"

    id = Column(BigInteger, primary_key=True)
    signal_id = Column(BigInteger, ForeignKey("signals.id", ondelete="CASCADE"), nullable=True, unique=True)
    symbol_id = Column(BigInteger, ForeignKey("symbols.id", ondelete="CASCADE"), nullable=False)
    symbol_name = Column(String(60), nullable=False)
    setup_type = Column(String(50), nullable=False)
    direction = Column(String(10), nullable=False)
    source = Column(String(20), nullable=False, default="live")

    entry_at = Column(DateTime(timezone=True), nullable=False)
    entry_price = Column(Numeric(12, 4))
    stop_loss = Column(Numeric(12, 4))
    target_1 = Column(Numeric(12, 4))
    target_2 = Column(Numeric(12, 4))
    rr_ratio = Column(Numeric(8, 4))
    confidence_score = Column(Numeric(6, 2))
    feature_snapshot = Column(JSON)

    outcome = Column(String(20), nullable=False, default="open")
    closed_at = Column(DateTime(timezone=True))
    exit_price = Column(Numeric(12, 4))
    pnl_points = Column(Numeric(12, 4))
    pnl_pct = Column(Numeric(8, 4))
    close_reason = Column(Text)

    created_at = Column(DateTime(timezone=True), nullable=False, default=utcnow)
    updated_at = Column(DateTime(timezone=True), nullable=False, default=utcnow, onupdate=utcnow)

    signal = relationship("Signal", back_populates="outcome")


class Alert(Base):
    """
    Outbound alert record for each notification sent via Telegram or email.
    dedupe_key prevents the same alert being sent twice within a cooldown window.
    delivery_status tracks whether the send succeeded, failed, or is queued.
    """
    __tablename__ = "alerts"

    id = Column(BigInteger, primary_key=True)
    signal_id = Column(BigInteger, ForeignKey("signals.id", ondelete="SET NULL"), nullable=True)
    symbol_id = Column(BigInteger, ForeignKey("symbols.id", ondelete="CASCADE"), nullable=False)
    alert_time = Column(DateTime(timezone=True), nullable=False, default=utcnow)
    alert_type = Column(String(30), nullable=False)        # signal_new, signal_update, risk_event
    channel = Column(String(20), nullable=False)           # telegram, email, ui
    title = Column(String(200))
    message = Column(Text, nullable=False)
    dedupe_key = Column(String(120))                       # unique key to prevent duplicate sends
    delivery_status = Column(String(20), nullable=False, default="queued")  # queued, sent, failed
    provider_message_id = Column(String(120))              # Telegram message_id or email message-id
    error_text = Column(Text)
    created_at = Column(DateTime(timezone=True), nullable=False, default=utcnow)

    signal = relationship("Signal", back_populates="alerts")
    symbol = relationship("Symbol", back_populates="alerts")


class TradeSuggestionLog(Base):
    """
    Audit trail of every distinct trade suggestion (futures + option setup)
    proposed by the engine, whether or not it was actually shown as an
    actionable "open trade" suggestion in the UI.

    One row is written the first time a given setup (symbol + option_side +
    strike + direction) is observed, capturing the entry/SL/target levels,
    the confirmations that were satisfied (reasons_confirmed), the
    confirmations still missing (reasons_missing), and — when the setup was
    blocked from being shown as an actionable suggestion (e.g. RR gate) —
    the specific block_reason explaining why.
    """
    __tablename__ = "trade_suggestion_logs"

    id = Column(BigInteger, primary_key=True)
    symbol_id = Column(BigInteger, ForeignKey("symbols.id", ondelete="CASCADE"), nullable=False)
    symbol_name = Column(String(20), nullable=False)
    logged_at = Column(DateTime(timezone=True), nullable=False, default=utcnow)
    strategy_type = Column(String(50), nullable=False, default="trade_engine_v2")

    direction = Column(String(10), nullable=False)          # long, short, neutral
    option_side = Column(String(2))                          # CE or PE
    strike_price = Column(Numeric(12, 2))

    suggestion_included = Column(Boolean, nullable=False, default=False)  # shown as actionable open trade suggestion
    confidence_score = Column(Numeric(6, 2))                 # overall decision confidence % at log time

    option_entry_price = Column(Numeric(12, 4))
    option_sl_price = Column(Numeric(12, 4))
    option_target_1_price = Column(Numeric(12, 4))
    option_target_2_price = Column(Numeric(12, 4))
    option_rr_ratio = Column(Numeric(8, 4))

    future_entry_price = Column(Numeric(12, 4))
    future_sl_price = Column(Numeric(12, 4))
    future_target_1_price = Column(Numeric(12, 4))
    future_target_2_price = Column(Numeric(12, 4))

    reasons_confirmed = Column(Text)                         # JSON list of confirmations satisfied
    reasons_missing = Column(Text)                            # JSON list of confirmations still pending
    block_reason = Column(Text)                               # why it was excluded from open trade suggestion (if any)

    # Independent closure tracking for the futures leg and the option leg —
    # each side can hit its target/SL at a different time, so they are
    # tracked separately rather than as one combined "trade" status.
    # Status lifecycle: ACTIVE -> TARGET 1 HIT (still tracked, not terminal)
    #   -> TARGET 2 HIT (terminal) or SL HIT AFTER T1 (terminal, reversed
    #   post-T1). ACTIVE -> SL HIT (terminal) if SL is breached before T1.
    futures_status = Column(String(20), nullable=False, default="ACTIVE")
    futures_closed_at = Column(DateTime(timezone=True))
    futures_exit_price = Column(Numeric(12, 4))
    futures_pnl_points = Column(Numeric(12, 4))            # P&L expressed in price points
    futures_pnl_currency = Column(Numeric(14, 2))          # P&L in actual currency (pnl_points * lot_size)

    option_status = Column(String(20), nullable=False, default="ACTIVE")
    option_closed_at = Column(DateTime(timezone=True))
    option_exit_price = Column(Numeric(12, 4))
    option_pnl_points = Column(Numeric(12, 4))             # P&L expressed in price points
    option_pnl_currency = Column(Numeric(14, 2))           # P&L in actual currency (pnl_points * lot_size)

    trade_key = Column(String(160), nullable=False)           # strategy|option_side|strike|direction dedupe key
    created_at = Column(DateTime(timezone=True), nullable=False, default=utcnow)

    symbol = relationship("Symbol", back_populates="trade_suggestion_logs")


class ElliottWaveTradeMixin:
    """Shared columns for index and F&O Elliott Wave trade logs."""

    id = Column(BigInteger, primary_key=True)
    symbol_name = Column(String(20), nullable=False)
    logged_at = Column(DateTime(timezone=True), nullable=False, default=utcnow)
    trading_date = Column(Date, nullable=False)

    timeframe = Column(String(10), nullable=False)
    wave_label = Column(String(30))
    direction = Column(String(10), nullable=False)
    confidence = Column(Numeric(6, 2), nullable=False)

    entry_price = Column(Numeric(12, 4))
    stop_loss = Column(Numeric(12, 4))
    target_1 = Column(Numeric(12, 4))
    target_2 = Column(Numeric(12, 4))
    rr_ratio = Column(Numeric(8, 4))

    reasons = Column(Text)

    status = Column(String(20), nullable=False, default="ACTIVE")
    closed_at = Column(DateTime(timezone=True))
    exit_price = Column(Numeric(12, 4))
    pnl_points = Column(Numeric(12, 4))
    pnl_currency = Column(Numeric(14, 2))

    dedupe_key = Column(String(200), nullable=False)

    created_at = Column(DateTime(timezone=True), nullable=False, default=utcnow)
    updated_at = Column(DateTime(timezone=True), nullable=False, default=utcnow, onupdate=utcnow)


class ElliottWaveIndexTrade(ElliottWaveTradeMixin, Base):
    """
    EW trade log for indices and commodities (NIFTY, BANKNIFTY, CRUDE, …).

    Dedupe key: {symbol}|{timeframe}|{wave_label}|{direction}|{YYYY-MM-DD}
    """
    __tablename__ = "elliott_wave_index_trades"
    __table_args__ = (
        Index("ix_ew_index_trades_dedupe", "dedupe_key", unique=True),
        Index("ix_ew_index_trades_symbol_date", "symbol_name", "trading_date"),
    )


class ElliottWaveFoTrade(ElliottWaveTradeMixin, Base):
    """
    EW trade log for F&O stocks (RELIANCE, TCS, …).

    Dedupe key: {symbol}|fo|{YYYY-MM-DD}
    """
    __tablename__ = "elliott_wave_fo_trades"
    __table_args__ = (
        Index("ix_ew_fo_trades_dedupe", "dedupe_key", unique=True),
        Index("ix_ew_fo_trades_symbol_date", "symbol_name", "trading_date"),
    )


class SignalTimelineEvent(Base):
    """Persistent per-symbol intraday timeline events for audit trail in UI.

    This stores the first time a specific event text occurs for a symbol on a
    given trading day so the timeline survives Streamlit refreshes/restarts.
    """
    __tablename__ = "signal_timeline_events"

    id = Column(BigInteger, primary_key=True)
    symbol_name = Column(String(20), nullable=False)
    trading_date = Column(Date, nullable=False)
    event_time = Column(DateTime(timezone=True), nullable=False, default=utcnow)
    event_text = Column(Text, nullable=False)
    created_at = Column(DateTime(timezone=True), nullable=False, default=utcnow)


class TradeEvent(Base):
    """Auditable scanner lifecycle transition captured from live API snapshots."""

    __tablename__ = "trade_events"
    __table_args__ = (
        Index("idx_trade_events_scanner_observed", "scanner_id", "observed_at"),
        Index("idx_trade_events_symbol_observed", "symbol", "observed_at"),
        Index('idx_trade_events_scanner_trade_state','scanner_id','trade_key','current_state'),
    )

    event_key = Column(String(64), primary_key=True)
    scanner_id = Column(String(60), nullable=False)
    trade_key = Column(String(180), nullable=False)
    symbol = Column(String(80), nullable=False)
    event_type = Column(String(40), nullable=False)
    previous_state = Column(String(24), nullable=True)
    current_state = Column(String(24), nullable=False)
    event_time = Column(DateTime(timezone=True), nullable=False)
    observed_at = Column(DateTime(timezone=True), nullable=False, default=utcnow)
    side = Column(String(20), nullable=True)
    price = Column(Numeric(16, 4), nullable=True)
    entry_price = Column(Numeric(16, 4), nullable=True)
    details = Column(JSON, nullable=False, default=dict)


class BrokerOrderIntent(Base):
    """Durable, idempotent order intent and broker-reconciliation snapshot.

    A deterministic key is reserved before making a broker request. A timeout
    remains unresolved until reconciliation, preventing a blind duplicate.
    """

    __tablename__ = "broker_order_intents"
    __table_args__ = (
        Index("idx_broker_order_intents_status_updated", "status", "updated_at"),
        Index("idx_broker_order_intents_scanner_created", "scanner_id", "created_at"),
    )

    client_order_key = Column(String(180), primary_key=True)
    broker_order_id = Column(String(120), nullable=True, unique=True)
    scanner_id = Column(String(60), nullable=False)
    business_key = Column(String(220), nullable=False)
    symbol = Column(String(80), nullable=False)
    action = Column(String(16), nullable=False)  # entry / exit
    side = Column(String(12), nullable=False)
    quantity = Column(Integer, nullable=False)
    filled_quantity = Column(Integer, nullable=False, default=0)
    average_fill_price = Column(Numeric(16, 4), nullable=True)
    status = Column(String(32), nullable=False, default="submitting")
    request_fingerprint = Column(String(64), nullable=False)
    order_payload = Column(JSON, nullable=False, default=dict)
    broker_snapshot = Column(JSON, nullable=False, default=dict)
    error_summary = Column(String(500), nullable=True)
    created_at = Column(DateTime(timezone=True), nullable=False, default=utcnow)
    submitted_at = Column(DateTime(timezone=True), nullable=True)
    updated_at = Column(DateTime(timezone=True), nullable=False, default=utcnow, onupdate=utcnow)
    last_reconciled_at = Column(DateTime(timezone=True), nullable=True)


class StrategyLiveTrade(Base):
    """Separate Zerodha allocation, backed exclusively by confirmed broker fills."""
    __tablename__ = 'strategy_live_trades'
    __table_args__ = (Index('idx_strategy_live_status', 'status', 'updated_at'),)
    trade_id = Column(String(64), primary_key=True)
    scanner_id = Column(String(60), nullable=False)
    source_id = Column(String(180), nullable=False)
    account_id = Column(String(40), nullable=False)
    symbol = Column(String(80), nullable=False)
    status = Column(String(32), nullable=False)
    payload = Column(JSON, nullable=False, default=dict)
    created_at = Column(DateTime(timezone=True), nullable=False, default=utcnow)
    updated_at = Column(DateTime(timezone=True), nullable=False, default=utcnow, onupdate=utcnow)


class StrategyLiveAudit(Base):
    __tablename__ = 'strategy_live_audit'
    audit_id = Column(String(64), primary_key=True)
    actor = Column(String(100), nullable=False)
    action = Column(String(60), nullable=False)
    details = Column(JSON, nullable=False, default=dict)
    created_at = Column(DateTime(timezone=True), nullable=False, default=utcnow)


class PersonalTrade(Base):
    """Manual personal trade journal with automatic SL/target closure updates."""
    __tablename__ = "personal_trades"

    id = Column(BigInteger, primary_key=True)
    entry_date = Column(Date, nullable=False)
    instrument_name = Column(String(30), nullable=False)       # NIFTY/BANKNIFTY/SENSEX...
    month_year = Column(String(20), nullable=False)            # e.g. Jul-2026
    status = Column(String(30), nullable=False, default="OPEN")

    instrument_kind = Column(String(20), nullable=False)       # FUTURE / OPTION
    option_strike_price = Column(Numeric(12, 2))
    option_side = Column(String(2))                             # CE / PE

    entry_price = Column(Numeric(12, 4), nullable=False)
    exit_price = Column(Numeric(12, 4))
    exit_date = Column(Date)

    target_price = Column(Numeric(12, 4))
    sl_price = Column(Numeric(12, 4))
    sl_timing = Column(String(20), nullable=False, default="immediate")
    sl_breach_started_at = Column(DateTime(timezone=True))

    lot_size = Column(Integer, nullable=False, default=1)
    qty = Column(Integer, nullable=False, default=1)
    pnl_points = Column(Numeric(12, 4))
    pnl_currency = Column(Numeric(14, 2))

    reason_to_take_entry = Column(Text)
    close_reason = Column(String(40))                           # TARGET HIT / SL HIT

    created_at = Column(DateTime(timezone=True), nullable=False, default=utcnow)
    updated_at = Column(DateTime(timezone=True), nullable=False, default=utcnow, onupdate=utcnow)


class HaOptionTick(Base):
    """
    Persistent per-tick option LTP stream for the Heikin Ashi strategy engine.

    Every time the HA engine polls the option chain it appends one row here
    for the locked OTM strike awaiting confirmation.  Persisting ticks in the
    database means 3-minute HA option candles can be rebuilt after a restart,
    so the confirmation sequence never has to restart from zero.

    Columns:
        symbol_name  - underlying index name (SENSEX, NIFTY, BANKNIFTY)
        option_side  - CE or PE
        strike       - contract strike price
        ltp          - last-traded premium at tick time
        tick_time    - UTC timestamp of the tick
    """
    __tablename__ = "ha_option_ticks"

    id = Column(BigInteger, primary_key=True)
    symbol_name = Column(String(20), nullable=False)
    option_side = Column(String(2), nullable=False)       # CE or PE
    strike = Column(Numeric(12, 2), nullable=False)
    ltp = Column(Numeric(12, 4), nullable=False)
    tick_time = Column(DateTime(timezone=True), nullable=False)
    created_at = Column(DateTime(timezone=True), nullable=False, default=utcnow)


class FoScannerActiveSelection(Base):
    """Persisted F&O scanner Buy/Sell picks for the IST trading day."""

    __tablename__ = "fo_scanner_active_selections"
    __table_args__ = (
        UniqueConstraint("symbol_name", "trading_date", "direction", name="uq_fo_scanner_active_sel"),
        Index("idx_fo_scanner_active_sel_date", "trading_date"),
    )

    id = Column(BigInteger, primary_key=True)
    symbol_name = Column(String(30), nullable=False)
    trading_date = Column(Date, nullable=False)
    direction = Column(String(10), nullable=False)
    setup = Column(String(20), nullable=False)
    entry_price = Column(Numeric(12, 4), nullable=False)
    entry_at = Column(DateTime(timezone=True), nullable=False, default=utcnow)
    high_since_entry = Column(Numeric(12, 4), nullable=False)
    low_since_entry = Column(Numeric(12, 4), nullable=False)
    last_ltp = Column(Numeric(12, 4))
    entry_score = Column(Numeric(6, 1))
    entry_scan_time = Column(String(40))
    status = Column(String(10), nullable=False, default="active")
    exit_price = Column(Numeric(12, 4))
    exit_at = Column(DateTime(timezone=True))
    pnl_points = Column(Numeric(12, 4))
    pnl_pct = Column(Numeric(8, 4))
    move_pct_at_close = Column(Numeric(8, 4))
    investment_inr = Column(Numeric(12, 2), nullable=False, default=50000)
    pnl_inr = Column(Numeric(12, 2))
    close_reason = Column(String(20))
    created_at = Column(DateTime(timezone=True), nullable=False, default=utcnow)
    updated_at = Column(DateTime(timezone=True), nullable=False, default=utcnow, onupdate=utcnow)


class FoScannerDailySession(Base):
    """End-of-day F&O scanner session summary (₹50k per stock, persisted for history)."""

    __tablename__ = "fo_scanner_daily_sessions"
    __table_args__ = (
        Index("idx_fo_scanner_daily_sess_date", "trading_date"),
    )

    id = Column(BigInteger, primary_key=True)
    trading_date = Column(Date, nullable=False, unique=True)
    total_closed = Column(Integer, nullable=False, default=0)
    wins = Column(Integer, nullable=False, default=0)
    losses = Column(Integer, nullable=False, default=0)
    breakeven = Column(Integer, nullable=False, default=0)
    win_rate_pct = Column(Numeric(6, 2))
    total_investment_inr = Column(Numeric(14, 2), nullable=False, default=0)
    total_pnl_inr = Column(Numeric(14, 2), nullable=False, default=0)
    avg_pnl_pct = Column(Numeric(8, 4))
    avg_pnl_inr = Column(Numeric(12, 2))
    strong_buy_count = Column(Integer, nullable=False, default=0)
    strong_buy_pnl_inr = Column(Numeric(14, 2), nullable=False, default=0)
    strong_sell_count = Column(Integer, nullable=False, default=0)
    strong_sell_pnl_inr = Column(Numeric(14, 2), nullable=False, default=0)
    setup_breakdown = Column(JSON)
    computed_at = Column(DateTime(timezone=True), nullable=False, default=utcnow)
    created_at = Column(DateTime(timezone=True), nullable=False, default=utcnow)
    updated_at = Column(DateTime(timezone=True), nullable=False, default=utcnow, onupdate=utcnow)


class PnfLeaderEntry(Base):
    """Immutable join-time entry for PnF swing long/short leaders (survives list removal)."""

    __tablename__ = "pnf_leader_entries"
    __table_args__ = (
        UniqueConstraint("symbol_name", "side", name="uq_pnf_leader_entry"),
        Index("idx_pnf_leader_entry_side_active", "side", "active"),
    )

    id = Column(BigInteger, primary_key=True)
    symbol_name = Column(String(30), nullable=False)
    side = Column(String(10), nullable=False)  # long | short
    entry_price = Column(Numeric(12, 4), nullable=False)
    first_seen = Column(DateTime(timezone=True), nullable=False)
    initial_sl = Column(Numeric(12, 4), nullable=True)
    active = Column(Boolean, nullable=False, default=True)
    exited_at = Column(DateTime(timezone=True), nullable=True)
    created_at = Column(DateTime(timezone=True), nullable=False, default=utcnow)
    updated_at = Column(DateTime(timezone=True), nullable=False, default=utcnow, onupdate=utcnow)


class PnfLeaderStint(Base):
    """One leaders-table appearance: join snapshot, exit snapshot, and prices."""

    __tablename__ = "pnf_leader_stints"
    __table_args__ = (
        Index("idx_pnf_leader_stint_symbol_side", "symbol_name", "side"),
        Index("idx_pnf_leader_stint_active", "side", "active"),
        Index("idx_pnf_leader_stint_joined_at", "joined_at"),
    )

    id = Column(BigInteger, primary_key=True)
    symbol_name = Column(String(30), nullable=False)
    side = Column(String(10), nullable=False)  # long | short
    setup = Column(String(40), nullable=True)
    entry_price = Column(Numeric(12, 4), nullable=False)
    joined_at = Column(DateTime(timezone=True), nullable=False)
    entry_snapshot = Column(JSON, nullable=True)
    exit_price = Column(Numeric(12, 4), nullable=True)
    exited_at = Column(DateTime(timezone=True), nullable=True)
    exit_setup = Column(String(40), nullable=True)
    exit_reason = Column(String(64), nullable=True)
    exit_snapshot = Column(JSON, nullable=True)
    active = Column(Boolean, nullable=False, default=True)
    created_at = Column(DateTime(timezone=True), nullable=False, default=utcnow)
    updated_at = Column(DateTime(timezone=True), nullable=False, default=utcnow, onupdate=utcnow)


class PnfTelegramAlertReceipt(Base):
    """Idempotent send ledger for trade Telegram alerts (one row per dedup key)."""

    __tablename__ = "pnf_telegram_alert_receipts"
    __table_args__ = (
        UniqueConstraint("dedup_key", name="uq_pnf_telegram_alert_dedup_key"),
        Index("idx_pnf_telegram_alert_type_sent", "alert_type", "sent_at"),
    )

    id = Column(BigInteger, primary_key=True)
    dedup_key = Column(String(160), nullable=False)
    alert_type = Column(String(40), nullable=False)
    symbol_name = Column(String(30), nullable=True)
    side = Column(String(10), nullable=True)
    sent_at = Column(DateTime(timezone=True), nullable=False, default=utcnow)
    created_at = Column(DateTime(timezone=True), nullable=False, default=utcnow)


class PnfBreakoutStint(Base):
    """Breakout desk stint: entry lock, sticky retention, and exit for historical analysis."""

    __tablename__ = "pnf_breakout_stints"
    __table_args__ = (
        Index("idx_pnf_breakout_stint_symbol_side", "symbol_name", "side"),
        Index("idx_pnf_breakout_stint_active", "side", "active"),
        Index("idx_pnf_breakout_stint_joined_at", "joined_at"),
    )

    id = Column(BigInteger, primary_key=True)
    symbol_name = Column(String(30), nullable=False)
    side = Column(String(10), nullable=False)  # long | short
    setup = Column(String(40), nullable=True)
    peak_setup = Column(String(40), nullable=True)
    entry_price = Column(Numeric(12, 4), nullable=False)
    joined_at = Column(DateTime(timezone=True), nullable=False)
    last_seen_at = Column(DateTime(timezone=True), nullable=False)
    exit_price = Column(Numeric(12, 4), nullable=True)
    exited_at = Column(DateTime(timezone=True), nullable=True)
    exit_reason = Column(String(32), nullable=True)
    entry_snapshot = Column(JSON, nullable=True)
    exit_snapshot = Column(JSON, nullable=True)
    active = Column(Boolean, nullable=False, default=True)
    created_at = Column(DateTime(timezone=True), nullable=False, default=utcnow)
    updated_at = Column(DateTime(timezone=True), nullable=False, default=utcnow, onupdate=utcnow)


class PnfIndexStintFields:
    """Columns shared by the index PnF trade tables (v1 targets and v2 structural books)."""

    symbol_name = Column(String(30), nullable=False)
    origin = Column(String(16), nullable=False, default="live")  # live | backtest
    backtest_run_key = Column(String(80), nullable=True)
    source = Column(String(32), nullable=False)  # pnf_trigger | divergence_overlay
    side = Column(String(10), nullable=False)  # long | short
    signal_key = Column(String(180), nullable=False)
    entry_price = Column(Numeric(12, 4), nullable=False)
    lots = Column(Integer, nullable=False)
    lot_size = Column(Integer, nullable=False)
    stop_price = Column(Numeric(12, 4), nullable=True)
    target_1 = Column(Numeric(12, 4), nullable=True)
    target_2 = Column(Numeric(12, 4), nullable=True)
    joined_at = Column(DateTime(timezone=True), nullable=False)
    last_seen_at = Column(DateTime(timezone=True), nullable=False)
    t1_hit_at = Column(DateTime(timezone=True), nullable=True)
    t1_exit_price = Column(Numeric(12, 4), nullable=True)
    t1_closed_lots = Column(Integer, nullable=False, default=0)
    remaining_lots = Column(Integer, nullable=False)
    exit_price = Column(Numeric(12, 4), nullable=True)
    exited_at = Column(DateTime(timezone=True), nullable=True)
    exit_reason = Column(String(32), nullable=True)
    entry_snapshot = Column(JSON, nullable=True)
    feature_snapshot = Column(JSON, nullable=True)
    exit_snapshot = Column(JSON, nullable=True)
    pnl_points = Column(Numeric(12, 4), nullable=True)
    pnl_inr = Column(Numeric(14, 2), nullable=True)
    costs_inr = Column(Numeric(12, 2), nullable=True)
    ml_win_probability = Column(Numeric(6, 2), nullable=True)
    ml_probability_basis = Column(Text, nullable=True)
    active = Column(Boolean, nullable=False, default=True)
    # Optional ~200-point-ITM option shadow of this same stint, captured for
    # comparison against the index-level P&L above (see pnf_index_stints.py's
    # option resolution/entry/exit capture). A SHORT signal shadows a PE
    # bought ITM (strike above spot); a LONG signal shadows a CE bought ITM
    # (strike below spot). Both entry and exit are real live premiums
    # captured at the same moments as the index-level entry/exit, not a
    # backtest replay -- so these stay null until each leg is captured.
    option_type = Column(String(2), nullable=True)  # CE | PE
    option_strike = Column(Numeric(12, 2), nullable=True)
    option_expiry = Column(String(32), nullable=True)
    option_instrument_key = Column(String(64), nullable=True)
    option_lot_size = Column(Integer, nullable=True)
    option_entry_price = Column(Numeric(12, 4), nullable=True)
    option_entry_at = Column(DateTime(timezone=True), nullable=True)
    option_exit_price = Column(Numeric(12, 4), nullable=True)
    option_exit_at = Column(DateTime(timezone=True), nullable=True)
    option_pnl_points = Column(Numeric(12, 4), nullable=True)
    option_pnl_inr = Column(Numeric(14, 2), nullable=True)
    option_status = Column(String(24), nullable=True)  # pending | open | closed | unavailable
    created_at = Column(DateTime(timezone=True), nullable=False, default=utcnow)
    updated_at = Column(DateTime(timezone=True), nullable=False, default=utcnow, onupdate=utcnow)


class PnfIndexStint(PnfIndexStintFields, Base):
    """Persisted lifecycle for index PnF and provisional-divergence entries (the 0.03% target book)."""

    __tablename__ = "pnf_index_stints"
    __table_args__ = (
        UniqueConstraint(
            "symbol_name",
            "source",
            "side",
            "signal_key",
            name="uq_pnf_index_stint_signal",
        ),
        Index("idx_pnf_index_stint_symbol_source_active", "symbol_name", "source", "active"),
        Index("idx_pnf_index_stint_origin_run", "origin", "backtest_run_key"),
        Index("idx_pnf_index_stint_joined_at", "joined_at"),
        Index("idx_pnf_index_stint_exited_at", "exited_at"),
    )

    id = Column(BigInteger, primary_key=True)


class PnfIndexStructuralStint(PnfIndexStintFields, Base):
    """Index PnF v2 (structural no-target) trades, kept apart from pnf_index_stints.

    Ids come from pnf_index_stints' sequence, so a trade id is unique across both books.
    """

    __tablename__ = "pnf_index_structural_stints"
    __table_args__ = (
        UniqueConstraint("symbol_name", "source", "side", "signal_key", name="uq_pnf_index_structural_signal"),
        Index("idx_pnf_index_structural_symbol_active", "symbol_name", "active"),
        Index("idx_pnf_index_structural_joined_at", "joined_at"),
        Index("idx_pnf_index_structural_exited_at", "exited_at"),
    )

    id = Column(BigInteger, primary_key=True, server_default=text("nextval('pnf_index_stints_id_seq')"))


class CashWeeklyStockScore(Base):
    """
    Per-stock, per-week snapshot of Cash's automatic ranking score.

    One row per (report_date, symbol) every time Cash's weekly cycle
    successfully publishes a report (see pnf_cash_auto.run_weekly_cycle).
    report_date is the week's cutoff (the completed Friday), matching
    generated_reports' key in the JSON state. Kept indefinitely so any
    stock's score/rank/category history can be looked up later — the JSON
    state in app_runtime_state is a cache for the running app, this table is
    the durable weekly record.
    """

    __tablename__ = "cash_weekly_stock_scores"
    __table_args__ = (
        UniqueConstraint("report_date", "symbol", name="uq_cash_weekly_stock_score"),
        Index("idx_cash_weekly_stock_score_symbol", "symbol", "report_date"),
        Index("idx_cash_weekly_stock_score_date", "report_date"),
    )

    id = Column(BigInteger, primary_key=True)
    report_date = Column(Date, nullable=False)
    symbol = Column(String(30), nullable=False)
    score = Column(Numeric(14, 6), nullable=True)
    rank = Column(Integer, nullable=True)
    category = Column(String(30), nullable=True)
    r_squared = Column(Numeric(8, 6), nullable=True)
    annual_return = Column(Numeric(14, 6), nullable=True)
    directional_efficiency = Column(Numeric(8, 6), nullable=True)
    last_close = Column(Numeric(12, 4), nullable=True)
    price_date = Column(Date, nullable=True)
    reason = Column(Text, nullable=True)             # why score is null, if applicable
    model_version = Column(String(60), nullable=True)
    created_at = Column(DateTime(timezone=True), nullable=False, default=utcnow)
    updated_at = Column(DateTime(timezone=True), nullable=False, default=utcnow, onupdate=utcnow)


class PnfShortlistTradeStint(Base):
    """
    Trade lifecycle (entry, tracking, exit) for the three shortlist-derived
    F&O sections, distinguished by `source`:

      fno_cash_v2         - FnO Shortlist (Cash v2.0 formula), long + short
      leadership_trend    - FnO Shortlist (Leadership/Trend/Noise), long + short
      long_only_shortlist - Shortlisted candidates (long-only PnF)

    One row per stint: a symbol joins a section's live PnF-triggered trade
    list (joined_at, entry_price), stays active while it's still on that
    list (last_seen_at keeps advancing), and closes (active=False,
    exited_at/exit_price/exit_reason) once it drops off or is reported
    closed by that section's own tracker. This is a durable audit trail
    alongside each section's own live JSON/state view, not a replacement
    for it.
    """

    __tablename__ = "pnf_shortlist_trade_stints"
    __table_args__ = (
        Index("idx_pnf_shortlist_stint_source_side_active", "source", "side", "active"),
        Index("idx_pnf_shortlist_stint_symbol", "symbol_name", "source", "side"),
        Index("idx_pnf_shortlist_stint_joined_at", "joined_at"),
    )

    id = Column(BigInteger, primary_key=True)
    source = Column(String(40), nullable=False)
    symbol_name = Column(String(30), nullable=False)
    side = Column(String(10), nullable=False)  # long | short
    setup = Column(String(60), nullable=True)
    entry_price = Column(Numeric(12, 4), nullable=False)
    joined_at = Column(DateTime(timezone=True), nullable=False)
    last_seen_at = Column(DateTime(timezone=True), nullable=False)
    exit_price = Column(Numeric(12, 4), nullable=True)
    exited_at = Column(DateTime(timezone=True), nullable=True)
    exit_reason = Column(String(32), nullable=True)
    entry_snapshot = Column(JSON, nullable=True)
    exit_snapshot = Column(JSON, nullable=True)
    active = Column(Boolean, nullable=False, default=True)
    created_at = Column(DateTime(timezone=True), nullable=False, default=utcnow)
    updated_at = Column(DateTime(timezone=True), nullable=False, default=utcnow, onupdate=utcnow)


class CashBacktestRun(Base):
    """
    Durable record of a completed Cash backtest / same-capital comparison run.

    Both pnf_cash_backtest.run_cash_backtest() (Cash v1's own 10-year replay)
    and pnf_cash_comparison.run_cash_comparison() (the same-capital
    comparison across cash_v1_fixed / cash_v1_compounding / cash_v2, each
    over several periods) write their JSON result files as before — this
    table mirrors the summary stats (plus the full result) into SQL each
    time either finishes, so past runs can be queried later even if the
    JSON cache file is overwritten by a subsequent run.

    One row per (source, strategy, period) per run:
      source   - "cash_v1_backtest" | "cash_comparison"
      strategy - "cash_v1" (the v1 backtest) | "cash_v1_fixed" |
                 "cash_v1_compounding" | "cash_v2" (comparison variants)
      period   - comparison period key ("full_period", "decade_2016_2025", …)
                 or NULL for the standalone cash_v1_backtest run
    """

    __tablename__ = "cash_backtest_runs"
    __table_args__ = (
        Index("idx_cash_backtest_run_lookup", "source", "strategy", "period", "computed_at"),
    )

    id = Column(BigInteger, primary_key=True)
    source = Column(String(40), nullable=False)
    strategy = Column(String(40), nullable=False)
    period = Column(String(40), nullable=True)
    period_label = Column(String(120), nullable=True)
    computed_at = Column(DateTime(timezone=True), nullable=False)
    cagr_pct = Column(Numeric(10, 4), nullable=True)
    total_return_pct = Column(Numeric(12, 4), nullable=True)
    max_drawdown_pct = Column(Numeric(10, 4), nullable=True)
    closed_trades = Column(Integer, nullable=True)
    win_rate_pct = Column(Numeric(6, 2), nullable=True)
    final_value = Column(Numeric(16, 2), nullable=True)
    benchmark_total_return_pct = Column(Numeric(12, 4), nullable=True)
    annual_returns = Column(JSON, nullable=True)
    equity_curve = Column(JSON, nullable=True)
    raw_result = Column(JSON, nullable=True)
    created_at = Column(DateTime(timezone=True), nullable=False, default=utcnow)


class AppRuntimeState(Base):
    """Key/value JSON store for shared runtime caches and dedup state."""

    __tablename__ = "app_runtime_state"

    key = Column(String(120), primary_key=True)
    payload = Column(JSON, nullable=False)
    updated_at = Column(DateTime(timezone=True), nullable=False, default=utcnow, onupdate=utcnow)


class FnoMomentumTrade(Base):
    """Futures-dashboard F&O Monthly Momentum: one row per stock per monthly review.

    Lifecycle: Candidate (qualified in the review) -> Selected (top 5) -> Open
    (current-month future + ATM put recorded) -> Closed; Blocked when a selected
    stock could not be opened. Paper trading only; no broker orders.
    """

    __tablename__ = "fno_momentum_trades"
    __table_args__ = (
        UniqueConstraint("review_date", "symbol", name="uq_fno_momentum_review_symbol"),
        Index("idx_fno_momentum_status", "status"),
    )

    id = Column(BigInteger, primary_key=True)
    review_date = Column(Date, nullable=False)
    symbol = Column(String(40), nullable=False)
    status = Column(String(16), nullable=False)  # Candidate | Selected | Open | Closed | Blocked
    rank = Column(Integer, nullable=True)
    score = Column(Numeric(14, 4), nullable=True)
    selection_reason = Column(Text, nullable=True)
    blocked_reason = Column(String(80), nullable=True)
    cash_entry_price = Column(Numeric(12, 4), nullable=True)
    cash_last_price = Column(Numeric(12, 4), nullable=True)
    futures_instrument_key = Column(String(60), nullable=True)
    futures_contract = Column(String(80), nullable=True)
    futures_expiry = Column(Date, nullable=True)
    futures_entry_price = Column(Numeric(12, 4), nullable=True)
    futures_last_price = Column(Numeric(12, 4), nullable=True)
    lot_size = Column(Integer, nullable=True)
    lots = Column(Integer, nullable=True)
    hedge_type = Column(String(40), nullable=True)
    hedge_status = Column(String(20), nullable=True)
    hedge_instrument_key = Column(String(60), nullable=True)
    hedge_contract = Column(String(80), nullable=True)
    hedge_expiry = Column(Date, nullable=True)
    hedge_strike = Column(Numeric(12, 4), nullable=True)
    hedge_lot_size = Column(Integer, nullable=True)
    hedge_entry_price = Column(Numeric(12, 4), nullable=True)
    hedge_last_price = Column(Numeric(12, 4), nullable=True)
    entry_at = Column(Date, nullable=True)
    rolled_at = Column(Date, nullable=True)
    roll_count = Column(Integer, nullable=False, default=0)
    exit_at = Column(Date, nullable=True)
    exit_price = Column(Numeric(12, 4), nullable=True)
    exit_reason = Column(String(80), nullable=True)
    details = Column(JSON, nullable=True)  # remaining review fields (returns, data_through, ...)
    created_at = Column(DateTime(timezone=True), nullable=False, default=utcnow)
    updated_at = Column(DateTime(timezone=True), nullable=False, default=utcnow, onupdate=utcnow)


class FnoMomentumPositionLeg(Base):
    """Persistent contract-level ledger for monthly momentum futures/hedge legs.

    A symbol can stay selected while its monthly futures and put contracts are
    closed and replaced.  Keeping each contract cycle under its own key avoids
    overwriting realized history when the active position rolls.
    """

    __tablename__ = "fno_momentum_position_legs"
    __table_args__ = (
        Index("idx_fno_momentum_legs_status", "status"),
        Index("idx_fno_momentum_legs_symbol_entry", "symbol", "entry_at"),
    )

    position_key = Column(String(80), primary_key=True)
    symbol = Column(String(40), nullable=False)
    status = Column(String(16), nullable=False)  # Open | Closed
    review_date = Column(Date, nullable=True)
    entry_at = Column(Date, nullable=True)
    exit_at = Column(Date, nullable=True)
    futures_contract = Column(String(80), nullable=True)
    futures_expiry = Column(Date, nullable=True)
    futures_entry_price = Column(Numeric(12, 4), nullable=True)
    futures_last_price = Column(Numeric(12, 4), nullable=True)
    futures_exit_price = Column(Numeric(12, 4), nullable=True)
    lot_size = Column(Integer, nullable=True)
    lots = Column(Integer, nullable=True)
    hedge_contract = Column(String(80), nullable=True)
    hedge_expiry = Column(Date, nullable=True)
    hedge_strike = Column(Numeric(12, 4), nullable=True)
    hedge_entry_price = Column(Numeric(12, 4), nullable=True)
    hedge_last_price = Column(Numeric(12, 4), nullable=True)
    hedge_exit_price = Column(Numeric(12, 4), nullable=True)
    hedge_lot_size = Column(Integer, nullable=True)
    exit_reason = Column(String(100), nullable=True)
    details = Column(JSON, nullable=True)
    created_at = Column(DateTime(timezone=True), nullable=False, default=utcnow)
    updated_at = Column(DateTime(timezone=True), nullable=False, default=utcnow, onupdate=utcnow)


class InsideBarRsiRvolTrade(Base):
    """Inside Bar + RSI Breakout + RVOL>=1.5 swing-futures scanner.

    Capital rule:
      - Start: 5 lots at ₹5 lakh capital.
      - Every ₹5 lakh increase in realised equity adds 1 lot (up to 10 lots).
      - At 10 lots hold — no further increase until capital reaches ₹80 lakh.
      - At ₹80 lakh double the current lot count and continue the ₹5 lakh step
        rule from that doubled base.

    One row per trade. Research rows share the same table (origin='research').
    """

    __tablename__ = "inside_bar_rsi_rvol_trades"
    __table_args__ = (
        UniqueConstraint("symbol", "entry_at", "origin", name="uq_ibr_trade_symbol_entry_origin"),
        Index("idx_ibr_trade_status", "status"),
        Index("idx_ibr_trade_entry_at", "entry_at"),
        Index("idx_ibr_trade_symbol", "symbol"),
    )

    id = Column(BigInteger, primary_key=True)
    origin = Column(String(16), nullable=False, default="live")  # live | research

    # Instrument
    symbol = Column(String(40), nullable=False)
    futures_contract = Column(String(80), nullable=True)
    futures_expiry = Column(Date, nullable=True)
    lot_size = Column(Integer, nullable=True)
    lots = Column(Integer, nullable=False, default=5)

    # Signal details
    signal_timeframe = Column(String(10), nullable=False, default="1d")  # candle timeframe of inside bar
    inside_bar_high = Column(Numeric(12, 4), nullable=True)   # mother bar high (breakout level)
    inside_bar_low = Column(Numeric(12, 4), nullable=True)    # mother bar low (breakdown level)
    rsi_at_entry = Column(Numeric(8, 4), nullable=True)       # RSI(14) at signal candle close
    rvol_at_entry = Column(Numeric(8, 4), nullable=True)      # RVOL vs 20-bar avg at breakout
    entry_trigger = Column(String(20), nullable=False, default="breakout")  # breakout | breakdown

    # Trade levels
    entry_price = Column(Numeric(12, 4), nullable=True)
    stop_price = Column(Numeric(12, 4), nullable=True)
    target_1 = Column(Numeric(12, 4), nullable=True)
    target_2 = Column(Numeric(12, 4), nullable=True)

    # Capital state at entry
    capital_at_entry = Column(Numeric(14, 2), nullable=True)  # realised equity before this trade
    capital_tier = Column(String(20), nullable=True)           # "base_5L" | "scaled_10" | "doubled_80L"

    # Lifecycle
    status = Column(String(16), nullable=False, default="Open")  # Open | T1_Hit | Closed
    entry_at = Column(DateTime(timezone=True), nullable=True)
    t1_hit_at = Column(DateTime(timezone=True), nullable=True)
    t1_exit_price = Column(Numeric(12, 4), nullable=True)
    t1_closed_lots = Column(Integer, nullable=False, default=0)
    remaining_lots = Column(Integer, nullable=False, default=5)
    exit_at = Column(DateTime(timezone=True), nullable=True)
    exit_price = Column(Numeric(12, 4), nullable=True)
    exit_reason = Column(String(40), nullable=True)  # SL_HIT | T2_HIT | MANUAL | EOD

    # P&L
    pnl_points = Column(Numeric(12, 4), nullable=True)
    pnl_inr = Column(Numeric(14, 2), nullable=True)
    costs_inr = Column(Numeric(12, 2), nullable=True)

    # Feature snapshot for ML/research
    entry_snapshot = Column(JSON, nullable=True)
    exit_snapshot = Column(JSON, nullable=True)
    research_run_key = Column(String(80), nullable=True)  # groups research batch rows

    created_at = Column(DateTime(timezone=True), nullable=False, default=utcnow)
    updated_at = Column(DateTime(timezone=True), nullable=False, default=utcnow, onupdate=utcnow)


class InsideBarRsiRvolResearchRun(Base):
    """Summary of a completed historical research / backtest run for the IBR scanner.

    Stores aggregate stats and the full result JSON so the React dashboard
    can show historical performance without re-running the replay.
    """

    __tablename__ = "inside_bar_rsi_rvol_research_runs"
    __table_args__ = (
        UniqueConstraint("run_key", name="uq_ibr_research_run_key"),
        Index("idx_ibr_research_run_computed_at", "computed_at"),
    )

    id = Column(BigInteger, primary_key=True)
    run_key = Column(String(80), nullable=False)       # e.g. "ibr_5y_2021_2026_v1"
    label = Column(String(120), nullable=True)          # human-readable description
    period_start = Column(Date, nullable=True)
    period_end = Column(Date, nullable=True)
    universe = Column(String(60), nullable=True)        # e.g. "FnO equity F&O universe"
    computed_at = Column(DateTime(timezone=True), nullable=False, default=utcnow)

    # Aggregate stats
    total_trades = Column(Integer, nullable=True)
    win_rate_pct = Column(Numeric(6, 2), nullable=True)
    cagr_pct = Column(Numeric(10, 4), nullable=True)
    total_return_pct = Column(Numeric(12, 4), nullable=True)
    max_drawdown_pct = Column(Numeric(10, 4), nullable=True)
    profit_factor = Column(Numeric(8, 4), nullable=True)
    avg_rr_achieved = Column(Numeric(8, 4), nullable=True)

    # Full result for equity curve / annual breakdown
    annual_returns = Column(JSON, nullable=True)
    equity_curve = Column(JSON, nullable=True)
    raw_result = Column(JSON, nullable=True)

    created_at = Column(DateTime(timezone=True), nullable=False, default=utcnow)


class IndexPnfTrade(Base):
    """Futures-dashboard Index PnF trades, copied from live pnf_index_stints (read only)."""

    __tablename__ = "index_pnf_trades"
    __table_args__ = (
        UniqueConstraint("stint_id", name="uq_index_pnf_trades_stint"),
        Index("idx_index_pnf_trades_status", "status"),
        Index("idx_index_pnf_trades_entry_at", "entry_at"),
    )

    id = Column(BigInteger, primary_key=True)
    stint_id = Column(BigInteger, nullable=False)  # pnf_index_stints.id
    symbol = Column(String(30), nullable=False)
    source = Column(String(32), nullable=True)
    side = Column(String(10), nullable=False)
    status = Column(String(10), nullable=False)  # Open | Closed
    lots = Column(Integer, nullable=True)
    entry_at = Column(DateTime(timezone=True), nullable=True)
    entry_price = Column(Numeric(12, 4), nullable=True)
    last_price = Column(Numeric(12, 4), nullable=True)
    stop_price = Column(Numeric(12, 4), nullable=True)
    target_1 = Column(Numeric(12, 4), nullable=True)
    target_2 = Column(Numeric(12, 4), nullable=True)
    exit_at = Column(DateTime(timezone=True), nullable=True)
    exit_price = Column(Numeric(12, 4), nullable=True)
    exit_reason = Column(String(32), nullable=True)
    pnl_points = Column(Numeric(12, 4), nullable=True)
    pnl_inr = Column(Numeric(14, 2), nullable=True)
    # Current-month index future at entry; prices are that contract's, not the spot index.
    futures_instrument_key = Column(String(60), nullable=True)
    futures_contract = Column(String(80), nullable=True)
    futures_expiry = Column(Date, nullable=True)
    futures_lot_size = Column(Integer, nullable=True)
    futures_entry_price = Column(Numeric(12, 4), nullable=True)
    futures_last_price = Column(Numeric(12, 4), nullable=True)
    futures_exit_price = Column(Numeric(12, 4), nullable=True)
    # Lots, the target-1 partial exit and costs, so P&L can be recomputed on futures prices.
    lot_size = Column(Integer, nullable=True)
    t1_hit_at = Column(DateTime(timezone=True), nullable=True)
    t1_closed_lots = Column(Integer, nullable=True)
    costs_inr = Column(Numeric(12, 2), nullable=True)
    futures_t1_exit_price = Column(Numeric(12, 4), nullable=True)
    futures_pnl_inr = Column(Numeric(14, 2), nullable=True)
    synced_at = Column(DateTime(timezone=True), nullable=False, default=utcnow)
    created_at = Column(DateTime(timezone=True), nullable=False, default=utcnow)
    updated_at = Column(DateTime(timezone=True), nullable=False, default=utcnow, onupdate=utcnow)


class TimeAndPriceEvidence(Base):
    """Evidence records for the Time & Price analysis section.

    Each row is one analyst observation/call: a timestamp, price level(s),
    direction, timeframe, and the original text.  Outcomes are filled in
    retroactively after the window passes.
    """

    __tablename__ = "time_and_price_evidence"
    __table_args__ = (
        Index("idx_tap_evidence_instrument", "instrument"),
        Index("idx_tap_evidence_published_at", "published_at"),
    )

    id = Column(Integer, primary_key=True, autoincrement=True)
    instrument = Column(String(40), nullable=False, default="NIFTY")
    published_at = Column(DateTime(timezone=True), nullable=False)
    source = Column(String(80), nullable=True)
    timeframe = Column(String(20), nullable=True)
    direction = Column(String(10), nullable=True)
    level_low = Column(Numeric(10, 2), nullable=True)
    level_high = Column(Numeric(10, 2), nullable=True)
    original_text = Column(Text, nullable=False)
    window_start = Column(DateTime(timezone=True), nullable=True)
    window_end = Column(DateTime(timezone=True), nullable=True)
    outcome = Column(String(20), nullable=True)
    outcome_price = Column(Numeric(10, 2), nullable=True)
    outcome_note = Column(Text, nullable=True)
    tags = Column(JSON, nullable=True)
    created_at = Column(DateTime(timezone=True), nullable=False, default=utcnow)
    updated_at = Column(DateTime(timezone=True), nullable=False, default=utcnow, onupdate=utcnow)


class TimeAndPricePaperTrade(Base):
    """Paper ledger for Time & Price analysis — no real orders.

    One open NIFTY position at a time; close at 15:20 IST or on stop/target.
    """

    __tablename__ = "time_and_price_paper_trades"
    __table_args__ = (
        Index("idx_tap_paper_instrument", "instrument"),
        Index("idx_tap_paper_entry_at", "entry_at"),
    )

    id = Column(Integer, primary_key=True, autoincrement=True)
    instrument = Column(String(40), nullable=False, default="NIFTY")
    side = Column(String(10), nullable=False)
    entry_at = Column(DateTime(timezone=True), nullable=False)
    entry_price = Column(Numeric(10, 2), nullable=False)
    stop_price = Column(Numeric(10, 2), nullable=False)
    target_price = Column(Numeric(10, 2), nullable=True)
    exit_at = Column(DateTime(timezone=True), nullable=True)
    exit_price = Column(Numeric(10, 2), nullable=True)
    exit_reason = Column(String(40), nullable=True)
    pnl_points = Column(Numeric(10, 2), nullable=True)
    evidence_ids = Column(JSON, nullable=True)
    notes = Column(Text, nullable=True)
    active = Column(Boolean, nullable=False, default=True)
    created_at = Column(DateTime(timezone=True), nullable=False, default=utcnow)
    updated_at = Column(DateTime(timezone=True), nullable=False, default=utcnow, onupdate=utcnow)


class AppUser(Base):
    """Local dashboard login user with per-scanner permissions."""

    __tablename__ = "app_users"
    __table_args__ = (
        UniqueConstraint("username", name="uq_app_users_username"),
        Index("idx_app_users_role", "role"),
    )

    id = Column(Integer, primary_key=True, autoincrement=True)
    username = Column(String(80), nullable=False)
    password_hash = Column(Text, nullable=False)
    role = Column(String(20), nullable=False, default="user")
    is_active = Column(Boolean, nullable=False, default=True)
    scanner_permissions = Column(JSON, nullable=False, default=list)
    last_login_at = Column(DateTime(timezone=True), nullable=True)
    created_at = Column(DateTime(timezone=True), nullable=False, default=utcnow)
    updated_at = Column(DateTime(timezone=True), nullable=False, default=utcnow, onupdate=utcnow)


class AppWorkspaceView(Base):
    """Personal presentation choices; never strategy or execution settings."""

    __tablename__ = "app_workspace_views"
    user_id = Column(Integer, ForeignKey("app_users.id", ondelete="CASCADE"), primary_key=True)
    workspace = Column(String(20), primary_key=True)
    view = Column(String(20), nullable=False, default="classic")
    updated_at = Column(DateTime(timezone=True), nullable=False, default=utcnow, onupdate=utcnow)


class InsideBarProSetup(Base):
    """Durable detected setups, including rejected and consumed signals."""
    __tablename__ = 'inside_bar_pro_setups'
    setup_id = Column(String(64), primary_key=True)
    symbol = Column(String(80), nullable=False, index=True)
    mother_date = Column(Date, nullable=False)
    detected_at = Column(DateTime(timezone=True), nullable=False)
    updated_at = Column(DateTime(timezone=True), nullable=False)
    state = Column(String(32), nullable=False, default='watching', index=True)
    settings_version = Column(String(64), nullable=False)
    payload = Column(JSON, nullable=False)
    decision = Column(JSON, nullable=False, default=dict)


class InsideBarProTrade(Base):
    __tablename__ = 'inside_bar_pro_trades'
    trade_id = Column(String(64), primary_key=True)
    setup_id = Column(String(64), ForeignKey('inside_bar_pro_setups.setup_id'), nullable=False, unique=True)
    symbol = Column(String(80), nullable=False)
    profile = Column(String(24), nullable=False)
    side = Column(String(8), nullable=False)
    status = Column(String(12), nullable=False, index=True)
    entry_at = Column(DateTime(timezone=True), nullable=False)
    exit_at = Column(DateTime(timezone=True))
    entry_price = Column(Numeric(16,4), nullable=False)
    exit_price = Column(Numeric(16,4))
    quantity = Column(Integer, nullable=False)
    net_pnl = Column(Numeric(18,2))
    payload = Column(JSON, nullable=False)
    __table_args__ = (Index('uq_ib_pro_open_symbol', 'symbol', unique=True,
        postgresql_where=text("status = 'open'"), sqlite_where=text("status = 'open'")),)


class InsideBarProEvent(Base):
    __tablename__ = 'inside_bar_pro_events'
    event_id = Column(String(64), primary_key=True)
    setup_id = Column(String(64), ForeignKey('inside_bar_pro_setups.setup_id'), nullable=False, index=True)
    trade_id = Column(String(64), ForeignKey('inside_bar_pro_trades.trade_id'))
    event_type = Column(String(32), nullable=False)
    occurred_at = Column(DateTime(timezone=True), nullable=False, index=True)
    payload = Column(JSON, nullable=False)


class InsideBarProModel(Base):
    __tablename__ = 'inside_bar_pro_models'
    model_id = Column(String(64), primary_key=True)
    trained_at = Column(DateTime(timezone=True), nullable=False)
    train_end = Column(DateTime(timezone=True), nullable=False)
    sample_count = Column(Integer, nullable=False)
    payload = Column(JSON, nullable=False)


class InsideBarProLeg(Base):
    __tablename__ = 'inside_bar_pro_legs'
    leg_id = Column(String(160), primary_key=True)
    trade_id = Column(String(64), ForeignKey('inside_bar_pro_trades.trade_id'), nullable=False, index=True)
    contract_key = Column(String(120), nullable=False)
    entry_at = Column(DateTime(timezone=True), nullable=False)
    exit_at = Column(DateTime(timezone=True))
    payload = Column(JSON, nullable=False)


class WeeklyLeadershipOptionTrade(Base):
    """One open stock-option structure per leadership lineage, mode and expiry."""
    __tablename__ = 'weekly_leadership_option_trades'
    trade_id = Column(String(64), primary_key=True)
    lineage_id = Column(String(64), nullable=False)
    source_stint_id = Column(BigInteger, ForeignKey('pnf_shortlist_trade_stints.id'), nullable=False)
    scanner_id = Column(String(40), nullable=False)
    symbol = Column(String(80), nullable=False)
    expiry = Column(Date, nullable=False)
    status = Column(String(12), nullable=False)
    entry_at = Column(DateTime(timezone=True), nullable=False)
    exit_at = Column(DateTime(timezone=True))
    payload = Column(JSON, nullable=False)
    __table_args__ = (Index('uq_weekly_option_open_lineage_expiry','lineage_id','scanner_id','expiry',unique=True,postgresql_where=text("status='open'"),sqlite_where=text("status='open'")),Index('ix_weekly_option_scanner_status','scanner_id','status'))


class GapFiboSignal(Base):
    __tablename__='gap_fibo_signals'
    signal_id=Column(String(64),primary_key=True)
    symbol=Column(String(80),nullable=False,index=True)
    session_date=Column(Date,nullable=False,index=True)
    instrument_key=Column(String(160),nullable=False)
    state=Column(String(30),nullable=False)
    observed_at=Column(DateTime(timezone=True),nullable=False)
    payload=Column(JSON,nullable=False)


class GapFiboTrade(Base):
    __tablename__='gap_fibo_trades'
    trade_id=Column(String(64),primary_key=True)
    signal_id=Column(String(64),ForeignKey('gap_fibo_signals.signal_id'),nullable=False)
    symbol=Column(String(80),nullable=False)
    session_date=Column(Date,nullable=False)
    instrument_key=Column(String(160),nullable=False)
    status=Column(String(12),nullable=False)
    entry_at=Column(DateTime(timezone=True),nullable=False)
    exit_at=Column(DateTime(timezone=True))
    payload=Column(JSON,nullable=False)
    __table_args__=(Index('uq_gap_fibo_open_symbol','symbol',unique=True,postgresql_where=text("status='open'"),sqlite_where=text("status='open'")),Index('ix_gap_fibo_status_date','status','session_date'))


class GapFiboFill(Base):
    __tablename__='gap_fibo_fills'
    fill_id=Column(String(64),primary_key=True)
    trade_id=Column(String(64),ForeignKey('gap_fibo_trades.trade_id'),nullable=False,index=True)
    observed_at=Column(DateTime(timezone=True),nullable=False)
    payload=Column(JSON,nullable=False)


class SmartMoneyInstrument(Base):
    __tablename__ = 'smart_money_instruments'
    instrument_key = Column(String(160), primary_key=True)
    provider = Column(String(40), nullable=False)
    exchange = Column(String(24), nullable=False)
    symbol = Column(String(80), nullable=False, index=True)
    underlying = Column(String(80), index=True)
    kind = Column(String(16), nullable=False)
    expiry = Column(Date)
    strike = Column(Numeric(20, 6))
    option_type = Column(String(4))
    lot_size = Column(Integer)
    valid_from = Column(DateTime(timezone=True), nullable=False)
    valid_to = Column(DateTime(timezone=True))
    payload = Column(JSON, nullable=False)


class SmartMoneyIngestionRun(Base):
    __tablename__ = 'smart_money_ingestion_runs'
    run_id = Column(String(64), primary_key=True)
    source = Column(String(80), nullable=False)
    dataset = Column(String(40), nullable=False)
    status = Column(String(24), nullable=False)
    started_at = Column(DateTime(timezone=True), nullable=False, index=True)
    finished_at = Column(DateTime(timezone=True))
    payload = Column(JSON, nullable=False)


class SmartMoneyObservation(Base):
    """Append-only source revisions. Availability is distinct from the market event."""
    __tablename__ = 'smart_money_observations'
    observation_id = Column(String(64), primary_key=True)
    event_key = Column(String(64), nullable=False, index=True)
    content_hash = Column(String(64), nullable=False)
    instrument_key = Column(String(160), ForeignKey('smart_money_instruments.instrument_key'))
    symbol = Column(String(80), index=True)
    dataset = Column(String(40), nullable=False)
    timeframe = Column(String(16))
    source = Column(String(80), nullable=False)
    event_time = Column(DateTime(timezone=True), nullable=False)
    available_at = Column(DateTime(timezone=True), nullable=False)
    received_at = Column(DateTime(timezone=True), nullable=False)
    run_id = Column(String(64), ForeignKey('smart_money_ingestion_runs.run_id'), nullable=False)
    quality_status = Column(String(24), nullable=False)
    payload = Column(JSON, nullable=False)
    __table_args__ = (UniqueConstraint('event_key', 'content_hash', name='uq_sm_observation_revision'),
                     Index('ix_sm_observation_time', 'instrument_key', 'dataset', 'event_time'),
                     Index('ix_sm_observation_availability', 'available_at', 'event_time'))


class SmartMoneyMembership(Base):
    __tablename__ = 'smart_money_memberships'
    membership_id = Column(String(64), primary_key=True)
    instrument_key = Column(String(160), ForeignKey('smart_money_instruments.instrument_key'), nullable=False)
    dimension = Column(String(20), nullable=False)
    name = Column(String(160), nullable=False)
    valid_from = Column(DateTime(timezone=True), nullable=False)
    valid_to = Column(DateTime(timezone=True))
    available_at = Column(DateTime(timezone=True), nullable=False)
    payload = Column(JSON, nullable=False)


class SmartMoneyFeatureSnapshot(Base):
    __tablename__ = 'smart_money_feature_snapshots'
    snapshot_id = Column(String(64), primary_key=True)
    symbol = Column(String(80), nullable=False, index=True)
    horizon = Column(String(16), nullable=False)
    event_time = Column(DateTime(timezone=True), nullable=False)
    available_at = Column(DateTime(timezone=True), nullable=False)
    model_version = Column(String(40), nullable=False)
    payload = Column(JSON, nullable=False)


class SmartMoneySignal(Base):
    __tablename__ = 'smart_money_signals'
    signal_id = Column(String(64), primary_key=True)
    snapshot_id = Column(String(64), ForeignKey('smart_money_feature_snapshots.snapshot_id'), nullable=False)
    symbol = Column(String(80), nullable=False, index=True)
    horizon = Column(String(16), nullable=False)
    signal_type = Column(String(48), nullable=False)
    direction = Column(String(16), nullable=False)
    score = Column(Numeric(7, 3))
    evidence_coverage = Column(Numeric(7, 5), nullable=False)
    status = Column(String(24), nullable=False)
    event_time = Column(DateTime(timezone=True), nullable=False)
    available_at = Column(DateTime(timezone=True), nullable=False)
    model_version = Column(String(40), nullable=False)
    payload = Column(JSON, nullable=False)
    __table_args__ = (Index('ix_sm_signal_ranking', 'horizon', 'event_time', 'score'),)


class SmartMoneyEvidence(Base):
    __tablename__ = 'smart_money_evidence'
    evidence_id = Column(String(64), primary_key=True)
    signal_id = Column(String(64), ForeignKey('smart_money_signals.signal_id'), nullable=False, index=True)
    feature = Column(String(80), nullable=False)
    payload = Column(JSON, nullable=False)


class SmartMoneySignalEvent(Base):
    __tablename__ = 'smart_money_signal_events'
    event_id = Column(String(64), primary_key=True)
    signal_id = Column(String(64), ForeignKey('smart_money_signals.signal_id'), nullable=False, index=True)
    event_time = Column(DateTime(timezone=True), nullable=False)
    state = Column(String(24), nullable=False)
    payload = Column(JSON, nullable=False)


class SrRejectionSetup(Base):
    __tablename__ = "sr_rejection_setups"
    setup_id = Column(String(64), primary_key=True)
    symbol = Column(String(80), nullable=False, index=True)
    instrument_key = Column(String(160), nullable=False)
    rejection_at = Column(DateTime(timezone=True), nullable=False)
    status = Column(String(24), nullable=False)
    settings_version = Column(String(64), nullable=False)
    observed_at = Column(DateTime(timezone=True), nullable=False)
    payload = Column(JSON, nullable=False)


class SrRejectionTrade(Base):
    __tablename__ = "sr_rejection_trades"
    trade_id = Column(String(64), primary_key=True)
    setup_id = Column(String(64), ForeignKey("sr_rejection_setups.setup_id"), nullable=False, unique=True)
    symbol = Column(String(80), nullable=False, index=True)
    status = Column(String(24), nullable=False)
    entry_at = Column(DateTime(timezone=True), nullable=False)
    exit_at = Column(DateTime(timezone=True))
    payload = Column(JSON, nullable=False)
    __table_args__ = (Index("uq_sr_rejection_open_symbol", "symbol", unique=True,
        postgresql_where=text("status='open'"), sqlite_where=text("status='open'")),)


class DailyTrendSetup(Base):
    __tablename__ = 'daily_trend_setups'
    setup_id = Column(String(64), primary_key=True)
    symbol = Column(String(80), nullable=False, index=True)
    signal_date = Column(String(10), nullable=False)
    status = Column(String(24), nullable=False)
    settings_version = Column(String(64), nullable=False)
    observed_at = Column(DateTime(timezone=True), nullable=False)
    payload = Column(JSON, nullable=False)


class DailyTrendTrade(Base):
    __tablename__ = 'daily_trend_trades'
    trade_id = Column(String(64), primary_key=True)
    setup_id = Column(String(64), ForeignKey('daily_trend_setups.setup_id'), nullable=False, unique=True)
    symbol = Column(String(80), nullable=False, index=True)
    status = Column(String(24), nullable=False)
    entry_at = Column(DateTime(timezone=True), nullable=False)
    exit_at = Column(DateTime(timezone=True))
    payload = Column(JSON, nullable=False)
    __table_args__ = (Index('uq_daily_trend_open_symbol', 'symbol', unique=True,
        postgresql_where=text("status='open'"), sqlite_where=text("status='open'")),)


class WeeklyMomentumSetup(Base):
    __tablename__ = 'weekly_momentum_12m_setups'
    setup_id = Column(String(64), primary_key=True)
    symbol = Column(String(80), nullable=False, index=True)
    signal_date = Column(String(10), nullable=False)
    status = Column(String(24), nullable=False)
    settings_version = Column(String(64), nullable=False)
    observed_at = Column(DateTime(timezone=True), nullable=False)
    payload = Column(JSON, nullable=False)


class WeeklyMomentumTrade(Base):
    __tablename__ = 'weekly_momentum_12m_trades'
    trade_id = Column(String(64), primary_key=True)
    setup_id = Column(String(64), ForeignKey('weekly_momentum_12m_setups.setup_id'), nullable=False, unique=True)
    symbol = Column(String(80), nullable=False, index=True)
    status = Column(String(24), nullable=False)
    entry_at = Column(DateTime(timezone=True), nullable=False)
    exit_at = Column(DateTime(timezone=True))
    payload = Column(JSON, nullable=False)
    __table_args__ = (Index('uq_weekly_momentum_12m_open_symbol', 'symbol', unique=True,
        postgresql_where=text("status='open'"), sqlite_where=text("status='open'")),)


class OptionBuyingSignal(Base):
    __tablename__ = 'option_buying_signals'
    setup_id = Column(String(64), primary_key=True)
    book = Column(String(32), nullable=False, index=True)
    scanner_id = Column(String(48), nullable=False, index=True)
    symbol = Column(String(80), nullable=False)
    signal_at = Column(DateTime(timezone=True), nullable=False)
    status = Column(String(24), nullable=False)
    settings_version = Column(String(64), nullable=False)
    observed_at = Column(DateTime(timezone=True), nullable=False)
    payload = Column(JSON, nullable=False)


class OptionBuyingTrade(Base):
    __tablename__ = 'option_buying_trades'
    trade_id = Column(String(64), primary_key=True)
    setup_id = Column(String(64), ForeignKey('option_buying_signals.setup_id'), nullable=False, unique=True)
    book = Column(String(32), nullable=False, index=True)
    scanner_id = Column(String(48), nullable=False, index=True)
    symbol = Column(String(80), nullable=False)
    status = Column(String(24), nullable=False)
    entry_at = Column(DateTime(timezone=True), nullable=False)
    exit_at = Column(DateTime(timezone=True))
    payload = Column(JSON, nullable=False)
    __table_args__ = (Index('uq_option_buying_book_symbol_open', 'book', 'symbol', unique=True,
        postgresql_where=text("status='open'"), sqlite_where=text("status='open'")),)


class MarketArchivePayload(Base):
    """Content-addressed compressed originals; never pruned by live-cache cleanup."""
    __tablename__='market_archive_payloads'
    sha256=Column(String(64),primary_key=True)
    media_type=Column(String(128),nullable=False)
    compression=Column(String(16),nullable=False)
    raw_bytes=Column(BigInteger,nullable=False)
    stored_bytes=Column(BigInteger,nullable=False)
    data=Column(LargeBinary,nullable=False)
    created_at=Column(DateTime(timezone=True),nullable=False,default=utcnow)


class MarketArchiveEvent(Base):
    """Append-only observations. Provider time can be unknown; receipt is explicit."""
    __tablename__='market_archive_events'
    event_id=Column(String(128),primary_key=True)
    kind=Column(String(40),nullable=False)
    source=Column(String(48),nullable=False)
    dataset=Column(String(160),nullable=False,default='')
    instrument_key=Column(String(160))
    interval=Column(String(24))
    event_at=Column(DateTime(timezone=True))
    observed_at=Column(DateTime(timezone=True),nullable=False)
    received_at=Column(DateTime(timezone=True),nullable=False)
    complete=Column(Boolean)
    quality=Column(String(24),nullable=False,default='original')
    payload_sha=Column(String(64),ForeignKey('market_archive_payloads.sha256'),nullable=False)
    context=Column(JSON,nullable=False,default=dict)
    __table_args__=(
        Index('ix_archive_instrument_time','instrument_key','kind','event_at','event_id'),
        Index('ix_archive_received','received_at',postgresql_using='brin'),
        Index('ix_archive_receipt_page','received_at','event_id'),
        Index('ix_archive_event_payload','payload_sha'),
    )


class MarketArchiveStats(Base):
    __tablename__='market_archive_stats'
    name=Column(String(64),primary_key=True)
    events=Column(BigInteger,nullable=False,default=0)
    payloads=Column(BigInteger,nullable=False,default=0)
    raw_bytes=Column(BigInteger,nullable=False,default=0)
    stored_bytes=Column(BigInteger,nullable=False,default=0)
    updated_at=Column(DateTime(timezone=True),nullable=False,default=utcnow)


class MarketHistoryJob(Base):
    """Frozen one-year universe and user-controlled background download."""
    __tablename__ = "market_history_jobs"
    id = Column(String(32), primary_key=True)
    created_by = Column(String(120), nullable=False)
    created_at = Column(DateTime(timezone=True), nullable=False)
    updated_at = Column(DateTime(timezone=True), nullable=False)
    start_date = Column(Date, nullable=False)
    end_date = Column(Date, nullable=False)
    intervals = Column(JSON, nullable=False)
    off_hours_only = Column(Boolean, nullable=False, default=True)
    paused = Column(Boolean, nullable=False, default=False)
    state = Column(String(40), nullable=False)
    universe = Column(JSON, nullable=False, default=list)
    sessions = Column(JSON)  # Actual NIFTY daily dates; never invented sessions.
    message = Column(Text)
    next_attempt_at = Column(DateTime(timezone=True))
    blocked_auth_hash = Column(String(64))


class MarketHistoryTask(Base):
    __tablename__ = "market_history_tasks"
    id = Column(String(32), primary_key=True)
    job_id = Column(String(32), ForeignKey("market_history_jobs.id"), nullable=False)
    ordinal = Column(Integer, nullable=False)
    symbol = Column(String(100), nullable=False)
    instrument_key = Column(String(160))
    interval = Column(String(24), nullable=False)
    start_date = Column(Date, nullable=False)
    end_date = Column(Date, nullable=False)
    state = Column(String(24), nullable=False, default="pending")
    attempts = Column(Integer, nullable=False, default=0)
    failures = Column(Integer, nullable=False, default=0)
    retry_at = Column(DateTime(timezone=True))
    delivery_id = Column(String(32))
    lease_until = Column(DateTime(timezone=True))
    candle_count = Column(Integer, nullable=False, default=0)
    source_event_id = Column(String(128))
    diagnostics = Column(JSON, nullable=False, default=dict)
    updated_at = Column(DateTime(timezone=True), nullable=False)
    __table_args__ = (
        UniqueConstraint("job_id", "symbol", "interval", "start_date", "end_date", name="uq_history_task_range"),
        Index("ix_history_task_claim", "job_id", "state", "retry_at", "ordinal"),
    )


class MarketHistoryControl(Base):
    """One persistent active job and exporter-independent PostgreSQL worker lease."""
    __tablename__ = "market_history_control"
    name = Column(String(40), primary_key=True)
    active_job_id = Column(String(32), ForeignKey("market_history_jobs.id"))
    owner = Column(String(32))
    lease_until = Column(DateTime(timezone=True))


class LeaderDailySetup(Base):
    __tablename__='leader_daily_setups'
    setup_id=Column(String(64),primary_key=True)
    scanner_id=Column(String(48),nullable=False,index=True)
    symbol=Column(String(80),nullable=False,index=True)
    signal_date=Column(String(10),nullable=False)
    status=Column(String(24),nullable=False)
    settings_version=Column(String(64),nullable=False)
    observed_at=Column(DateTime(timezone=True),nullable=False)
    payload=Column(JSON,nullable=False)


class LeaderDailyTrade(Base):
    __tablename__='leader_daily_trades'
    trade_id=Column(String(64),primary_key=True)
    setup_id=Column(String(64),ForeignKey('leader_daily_setups.setup_id'),nullable=False,unique=True)
    scanner_id=Column(String(48),nullable=False,index=True)
    symbol=Column(String(80),nullable=False,index=True)
    status=Column(String(24),nullable=False)
    entry_at=Column(DateTime(timezone=True),nullable=False)
    exit_at=Column(DateTime(timezone=True))
    payload=Column(JSON,nullable=False)
    __table_args__=(Index('uq_leader_daily_open_symbol','scanner_id','symbol',unique=True,
        postgresql_where=text("status='open'"),sqlite_where=text("status='open'")),)


class ArchiveMaintenanceState(Base):
    __tablename__ = 'archive_maintenance_state'
    name = Column(String(100), primary_key=True)
    payload = Column(JSON, nullable=False, default=dict)
    updated_at = Column(DateTime(timezone=True), nullable=False, default=utcnow)


class ArchiveRetention(Base):
    __tablename__ = 'archive_retention'
    event_id = Column(String(128), ForeignKey('market_archive_events.event_id', ondelete='CASCADE'), primary_key=True)
    category = Column(String(40), nullable=False)
    expires_at = Column(DateTime(timezone=True), nullable=False)
    __table_args__ = (Index('ix_archive_retention_due', 'category', 'expires_at', 'event_id'),)


class ArchiveProtection(Base):
    __tablename__ = 'archive_protections'
    id = Column(String(64), primary_key=True)
    owner = Column(String(240), nullable=False)
    event_id = Column(String(128), index=True)
    instrument_key = Column(String(160), index=True)
    start_at = Column(DateTime(timezone=True))
    end_at = Column(DateTime(timezone=True))
    reason = Column(String(240), nullable=False)
    expires_at = Column(DateTime(timezone=True))
    __table_args__ = (Index('ix_archive_hold_window', 'instrument_key', 'start_at', 'end_at'),)


class ArchivePayloadDependency(Base):
    __tablename__ = 'archive_payload_dependencies'
    parent_sha = Column(String(64), ForeignKey('market_archive_payloads.sha256'), primary_key=True)
    child_sha = Column(String(64), ForeignKey('market_archive_payloads.sha256'), primary_key=True)
    __table_args__ = (Index('ix_archive_dependency_child', 'child_sha'),)


class ArchiveSample(Base):
    __tablename__ = 'archive_samples'
    key = Column(String(64), primary_key=True)
    observed_at = Column(DateTime(timezone=True), nullable=False)
    digest = Column(String(64), nullable=False)


class ArchiveGcCandidate(Base):
    __tablename__ = 'archive_gc_candidates'
    sha256 = Column(String(64), ForeignKey('market_archive_payloads.sha256'), primary_key=True)
    queued_at = Column(DateTime(timezone=True), nullable=False, default=utcnow)


class ArchiveMaintenanceJob(Base):
    __tablename__ = 'archive_maintenance_jobs'
    id = Column(String(32), primary_key=True)
    kind = Column(String(20), nullable=False)
    state = Column(String(32), nullable=False)
    actor = Column(String(120), nullable=False)
    created_at = Column(DateTime(timezone=True), nullable=False, default=utcnow)
    updated_at = Column(DateTime(timezone=True), nullable=False, default=utcnow)
    cutoff_at = Column(DateTime(timezone=True), nullable=False)
    policy_revision = Column(Integer, nullable=False)
    selection = Column(JSON, nullable=False, default=dict)
    progress = Column(JSON, nullable=False, default=dict)
    cursor = Column(JSON, nullable=False, default=dict)
    owner = Column(String(32))
    lease_until = Column(DateTime(timezone=True))
    message = Column(Text)


# Register the isolated Telegram ledger with the shared Alembic metadata.
from app.services.telegram_trading import models as _telegram_trading_models  # noqa: E402,F401


class QueryableCandle(Base):
    """Latest complete candle; immutable source revisions remain in the archive."""
    __tablename__ = 'queryable_candles'
    instrument_key = Column(String(160), primary_key=True)
    interval = Column(String(24), primary_key=True)
    bar_time = Column(DateTime(timezone=True), primary_key=True)
    open = Column(Numeric(24,8), nullable=False)
    high = Column(Numeric(24,8), nullable=False)
    low = Column(Numeric(24,8), nullable=False)
    close = Column(Numeric(24,8), nullable=False)
    volume = Column(Numeric(30,6), nullable=True)
    oi = Column(Numeric(30,6), nullable=True)
    origin = Column(String(20), nullable=False)
    source_event_id = Column(String(128), nullable=False)
    observed_at = Column(DateTime(timezone=True), nullable=False)
    received_at = Column(DateTime(timezone=True), nullable=False)
    updated_at = Column(DateTime(timezone=True), nullable=False, default=utcnow)
    fingerprint = Column(String(64), nullable=False)
    __table_args__ = (Index('idx_queryable_candle_revision','instrument_key','interval','updated_at'),
                      Index('idx_queryable_candle_retention','interval','bar_time'))


class CandleRollupDirty(Base):
    __tablename__ = 'candle_rollup_dirty'
    instrument_key = Column(String(160), primary_key=True)
    first_at = Column(DateTime(timezone=True), nullable=False)
    last_at = Column(DateTime(timezone=True), nullable=False)
    updated_at = Column(DateTime(timezone=True), nullable=False, default=utcnow)


class PerformanceBuildState(Base):
    __tablename__ = 'performance_build_state'
    key = Column(String(100), primary_key=True)
    payload = Column(JSON, nullable=False)
    updated_at = Column(DateTime(timezone=True), nullable=False, default=utcnow)


class StrategyReadModel(Base):
    __tablename__ = 'strategy_read_models'
    strategy_id = Column(String(80), primary_key=True)
    source_at = Column(DateTime(timezone=True), nullable=True)
    updated_at = Column(DateTime(timezone=True), nullable=False, default=utcnow)
    summary = Column(JSON, nullable=False)
    open_rows = Column(JSON, nullable=False)
    watchlist_rows = Column(JSON, nullable=False)
    closed_rows = Column(JSON, nullable=False)
    metadata_json = Column(JSON, nullable=False)
    versions = Column(JSON, nullable=False)
