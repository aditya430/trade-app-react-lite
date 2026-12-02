from sqlalchemy import JSON, Boolean, Column, DateTime, ForeignKey, String, Text, UniqueConstraint

from app.models import Base, utcnow


class TelegramTradingSettings(Base):
    __tablename__ = "telegram_trading_settings"
    id = Column(String(30), primary_key=True)
    config = Column(JSON, nullable=False, default=dict)
    secrets = Column(JSON, nullable=False, default=dict)
    runtime = Column(JSON, nullable=False, default=dict)
    updated_at = Column(DateTime(timezone=True), nullable=False, default=utcnow, onupdate=utcnow)


class TelegramTradingChannel(Base):
    __tablename__ = "telegram_trading_channels"
    id = Column(String(40), primary_key=True)
    telegram_id = Column(String(40), nullable=False, unique=True)
    name = Column(String(160), nullable=False)
    enabled = Column(Boolean, nullable=False, default=True)
    config = Column(JSON, nullable=False, default=dict)
    started_at = Column(DateTime(timezone=True), nullable=False, default=utcnow)
    created_at = Column(DateTime(timezone=True), nullable=False, default=utcnow)


class TelegramTradingMessage(Base):
    __tablename__ = "telegram_trading_messages"
    id = Column(String(64), primary_key=True)
    channel_id = Column(String(40), ForeignKey("telegram_trading_channels.id"), nullable=False, index=True)
    message_id = Column(String(40), nullable=False)
    version = Column(String(64), nullable=False)
    call_id = Column(String(40), nullable=True, index=True)
    text = Column(Text, nullable=False, default="")
    evidence = Column(JSON, nullable=False, default=dict)
    source_at = Column(DateTime(timezone=True), nullable=False)
    received_at = Column(DateTime(timezone=True), nullable=False, default=utcnow)
    __table_args__ = (UniqueConstraint("channel_id", "message_id", "version", name="uq_tg_message_version"),)


class TelegramTradingCall(Base):
    __tablename__ = "telegram_trading_calls"
    id = Column(String(40), primary_key=True)
    channel_id = Column(String(40), ForeignKey("telegram_trading_channels.id"), nullable=False, index=True)
    version = Column(String(64), nullable=False)
    state = Column(String(40), nullable=False, default="Awaiting Details")
    payload = Column(JSON, nullable=False, default=dict)
    created_at = Column(DateTime(timezone=True), nullable=False, default=utcnow)
    updated_at = Column(DateTime(timezone=True), nullable=False, default=utcnow, onupdate=utcnow)


class TelegramTradingExecution(Base):
    __tablename__ = "telegram_trading_executions"
    id = Column(String(40), primary_key=True)
    call_id = Column(String(40), ForeignKey("telegram_trading_calls.id"), nullable=False, index=True)
    channel_id = Column(String(40), ForeignKey("telegram_trading_channels.id"), nullable=False, index=True)
    mode = Column(String(10), nullable=False)
    state = Column(String(40), nullable=False)
    payload = Column(JSON, nullable=False, default=dict)
    created_at = Column(DateTime(timezone=True), nullable=False, default=utcnow)
    updated_at = Column(DateTime(timezone=True), nullable=False, default=utcnow, onupdate=utcnow)
    __table_args__ = (UniqueConstraint("call_id", "mode", name="uq_tg_call_mode"),)


class TelegramTradingFill(Base):
    __tablename__ = "telegram_trading_fills"
    id = Column(String(64), primary_key=True)
    execution_id = Column(String(40), ForeignKey("telegram_trading_executions.id"), nullable=False, index=True)
    payload = Column(JSON, nullable=False)
    created_at = Column(DateTime(timezone=True), nullable=False, default=utcnow)


class TelegramTradingApproval(Base):
    __tablename__ = "telegram_trading_approvals"
    id = Column(String(40), primary_key=True)
    call_id = Column(String(40), ForeignKey("telegram_trading_calls.id"), nullable=False, index=True)
    version = Column(String(64), nullable=False)
    mode = Column(String(10), nullable=False)
    token_hash = Column(String(64), nullable=False, unique=True)
    state = Column(String(20), nullable=False, default="pending")
    expires_at = Column(DateTime(timezone=True), nullable=False)
    payload = Column(JSON, nullable=False, default=dict)
    created_at = Column(DateTime(timezone=True), nullable=False, default=utcnow)


class TelegramTradingEvent(Base):
    __tablename__ = "telegram_trading_events"
    id = Column(String(64), primary_key=True)
    call_id = Column(String(40), nullable=True, index=True)
    kind = Column(String(40), nullable=False)
    actor = Column(String(100), nullable=False)
    payload = Column(JSON, nullable=False, default=dict)
    created_at = Column(DateTime(timezone=True), nullable=False, default=utcnow)


class TelegramTradingOutbox(Base):
    __tablename__ = "telegram_trading_outbox"
    id = Column(String(64), primary_key=True)
    destination = Column(String(60), nullable=False)
    payload = Column(JSON, nullable=False)
    state = Column(String(20), nullable=False, default="pending")
    created_at = Column(DateTime(timezone=True), nullable=False, default=utcnow)
