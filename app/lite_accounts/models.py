"""Account ownership is part of every broker order, fill and position key."""

from sqlalchemy import JSON, Boolean, Column, DateTime, ForeignKey, Integer, String, UniqueConstraint

from app.models import Base, utcnow


class Account(Base):
    __tablename__ = "lite_trading_accounts"
    id = Column(String(36), primary_key=True)
    name = Column(String(80), nullable=False)
    broker = Column(String(12), nullable=False)
    expected_identity = Column(String(80), nullable=False)
    verified_identity = Column(String(80))
    armed = Column(Boolean, nullable=False, default=False)
    config = Column(JSON, nullable=False, default=dict)
    credentials = Column(String, nullable=False, default="")
    health = Column(JSON, nullable=False, default=dict)
    created_at = Column(DateTime(timezone=True), default=utcnow, nullable=False)
    updated_at = Column(DateTime(timezone=True), default=utcnow, onupdate=utcnow, nullable=False)


class Position(Base):
    __tablename__ = "lite_positions"
    id = Column(String(64), primary_key=True)
    account_id = Column(String(36), ForeignKey("lite_trading_accounts.id"), index=True, nullable=False)
    scanner_id = Column(String(80), nullable=False, index=True)
    source_id = Column(String(180), nullable=False)
    status = Column(String(24), nullable=False, index=True)
    payload = Column(JSON, nullable=False)
    created_at = Column(DateTime(timezone=True), default=utcnow, nullable=False)
    updated_at = Column(DateTime(timezone=True), default=utcnow, onupdate=utcnow, nullable=False)
    __table_args__ = (UniqueConstraint("account_id", "scanner_id", "source_id"),)


class Intent(Base):
    __tablename__ = "lite_order_intents"
    id = Column(String(64), primary_key=True)
    account_id = Column(String(36), ForeignKey("lite_trading_accounts.id"), index=True, nullable=False)
    position_id = Column(String(64), ForeignKey("lite_positions.id"), index=True, nullable=False)
    tag = Column(String(40), nullable=False)
    side = Column(String(4), nullable=False)
    quantity = Column(Integer, nullable=False)
    status = Column(String(24), nullable=False, index=True)
    payload = Column(JSON, nullable=False)
    created_at = Column(DateTime(timezone=True), default=utcnow, nullable=False)
    updated_at = Column(DateTime(timezone=True), default=utcnow, onupdate=utcnow, nullable=False)
    __table_args__ = (UniqueConstraint("account_id", "tag"),)


class Fill(Base):
    __tablename__ = "lite_fills"
    id = Column(String(64), primary_key=True)
    account_id = Column(String(36), ForeignKey("lite_trading_accounts.id"), nullable=False, index=True)
    intent_id = Column(String(64), ForeignKey("lite_order_intents.id"), nullable=False, index=True)
    payload = Column(JSON, nullable=False)
    created_at = Column(DateTime(timezone=True), default=utcnow, nullable=False)


class Audit(Base):
    __tablename__ = "lite_account_audit"
    id = Column(String(36), primary_key=True)
    account_id = Column(String(36), ForeignKey("lite_trading_accounts.id"), index=True, nullable=False)
    event = Column(String(60), nullable=False)
    actor = Column(String(80), nullable=False)
    details = Column(JSON, nullable=False, default=dict)
    created_at = Column(DateTime(timezone=True), default=utcnow, nullable=False)


class OAuthState(Base):
    __tablename__ = "lite_oauth_states"
    digest = Column(String(64), primary_key=True)
    account_id = Column(String(36), ForeignKey("lite_trading_accounts.id"), nullable=False)
    actor = Column(String(80), nullable=False)
    expires_at = Column(DateTime(timezone=True), nullable=False)
