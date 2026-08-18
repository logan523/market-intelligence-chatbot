from __future__ import annotations
import uuid
from datetime import datetime, timezone
from sqlalchemy import Boolean, Date, DateTime, Float, ForeignKey, Integer, PrimaryKeyConstraint, String, Text
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship
from sqlalchemy.types import JSON

class Base(DeclarativeBase):
    pass

def _utcnow() -> datetime:
    return datetime.now(timezone.utc)

def _new_id() -> str:
    return str(uuid.uuid4())

class Conversation(Base):
    __tablename__ = 'conversations'
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_new_id)
    user_id: Mapped[int] = mapped_column(Integer, index=True)
    session_id: Mapped[str] = mapped_column(String(36), index=True)
    title: Mapped[str] = mapped_column(String(100), default='New conversation')
    message_count: Mapped[int] = mapped_column(Integer, default=0)
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow)
    ended_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow, onupdate=_utcnow)
    is_deleted: Mapped[bool] = mapped_column(Boolean, default=False)
    is_saved: Mapped[bool] = mapped_column(Boolean, default=False)
    summary: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    messages: Mapped[list[Message]] = relationship(back_populates='conversation', cascade='all, delete-orphan')
    feedbacks: Mapped[list[Feedback]] = relationship(back_populates='conversation', cascade='all, delete-orphan')

class Message(Base):
    __tablename__ = 'messages'
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_new_id)
    conversation_id: Mapped[str] = mapped_column(String(36), ForeignKey('conversations.id'), index=True)
    role: Mapped[str] = mapped_column(String(20))
    content: Mapped[str] = mapped_column(Text)
    intent: Mapped[str | None] = mapped_column(String(50), nullable=True)
    dsl: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    latency_ms: Mapped[int | None] = mapped_column(Integer, nullable=True)
    token_usage: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    error_type: Mapped[str | None] = mapped_column(String(50), nullable=True)
    error_detail: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow)
    classification_metrics: Mapped[list | None] = mapped_column(JSON, nullable=True)
    classification_pop_filter: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    full_response_preview: Mapped[str | None] = mapped_column(Text, nullable=True)
    cost_usd: Mapped[float | None] = mapped_column(Float, nullable=True)
    source: Mapped[str | None] = mapped_column(String(20), nullable=True)
    query_metadata: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    charts_json: Mapped[list | None] = mapped_column(JSON, nullable=True)
    conversation: Mapped[Conversation] = relationship(back_populates='messages')

class Feedback(Base):
    __tablename__ = 'feedback'
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_new_id)
    conversation_id: Mapped[str] = mapped_column(String(36), ForeignKey('conversations.id'), index=True)
    user_id: Mapped[int] = mapped_column(Integer, index=True)
    rating: Mapped[int] = mapped_column(Integer)
    comment: Mapped[str | None] = mapped_column(Text, nullable=True)
    user_name: Mapped[str | None] = mapped_column(String(120), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow)
    conversation: Mapped[Conversation] = relationship(back_populates='feedbacks')

class MessageFeedback(Base):
    __tablename__ = 'message_feedback'
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_new_id)
    message_id: Mapped[str] = mapped_column(String(36), ForeignKey('messages.id'), index=True)
    user_id: Mapped[int] = mapped_column(Integer, index=True)
    is_positive: Mapped[bool] = mapped_column(Boolean)
    user_name: Mapped[str | None] = mapped_column(String(120), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow)

class SavedArtifact(Base):
    __tablename__ = 'saved_artifacts'
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_new_id)
    user_id: Mapped[int] = mapped_column(Integer, index=True)
    label: Mapped[str] = mapped_column(String(140))
    query_id: Mapped[str] = mapped_column(String(36), index=True)
    dsl: Mapped[dict] = mapped_column(JSON)
    table_kind: Mapped[str] = mapped_column(String(20), default='aggregate')
    source_conversation_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow)
    is_deleted: Mapped[bool] = mapped_column(Boolean, default=False)

class UserPreference(Base):
    __tablename__ = 'user_preferences'
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_new_id)
    user_id: Mapped[int] = mapped_column(Integer, unique=True, index=True)
    preferences: Mapped[dict | None] = mapped_column(JSON, nullable=True, default=dict)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow, onupdate=_utcnow)

class MarketSnapshot(Base):
    __tablename__ = 'market_snapshots'
    snapshot_date: Mapped[datetime] = mapped_column(Date, primary_key=True)
    fips: Mapped[str] = mapped_column(String(5), primary_key=True)
    dom_median: Mapped[float | None] = mapped_column(Float, nullable=True)
    str_ratio: Mapped[float | None] = mapped_column(Float, nullable=True)
    price_per_acre_median: Mapped[float | None] = mapped_column(Float, nullable=True)
    listing_count: Mapped[int] = mapped_column(Integer, default=0)
    sold_count: Mapped[int | None] = mapped_column(Integer, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow)
    __table_args__ = (PrimaryKeyConstraint('snapshot_date', 'fips', name='pk_market_snapshot'),)

class UserMarketInterest(Base):
    __tablename__ = 'user_market_interests'
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_new_id)
    user_id: Mapped[int] = mapped_column(Integer, index=True)
    fips: Mapped[str] = mapped_column(String(5), index=True)
    first_explored: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow)
    last_explored: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow, onupdate=_utcnow)

class UserActivity(Base):
    __tablename__ = 'user_activity'
    user_id: Mapped[int] = mapped_column(Integer, primary_key=True)
    last_seen_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow)

class UserDossier(Base):
    __tablename__ = 'user_dossier'
    user_id: Mapped[int] = mapped_column(Integer, primary_key=True)
    goals: Mapped[list[str] | None] = mapped_column(JSON, nullable=True, default=list)
    goals_confidence: Mapped[float] = mapped_column(Float, default=0.0)
    sophistication: Mapped[str | None] = mapped_column(String(20), nullable=True)
    sophistication_confidence: Mapped[float] = mapped_column(Float, default=0.0)
    style_preference: Mapped[str | None] = mapped_column(String(20), nullable=True)
    style_preference_confidence: Mapped[float] = mapped_column(Float, default=0.0)
    budget_band: Mapped[str | None] = mapped_column(String(30), nullable=True)
    budget_band_confidence: Mapped[float] = mapped_column(Float, default=0.0)
    risk_tolerance: Mapped[str | None] = mapped_column(String(20), nullable=True)
    risk_tolerance_confidence: Mapped[float] = mapped_column(Float, default=0.0)
    markets_explored: Mapped[list | None] = mapped_column(JSON, nullable=True, default=list)
    markets_last_seen_at: Mapped[dict | None] = mapped_column(JSON, nullable=True, default=dict)
    metrics_explored: Mapped[list | None] = mapped_column(JSON, nullable=True, default=list)
    session_count: Mapped[int] = mapped_column(Integer, default=0)
    recent_takeaway: Mapped[str | None] = mapped_column(Text, nullable=True)
    first_seen_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow)
    last_updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow, onupdate=_utcnow)

class UserQuota(Base):
    __tablename__ = 'user_quotas'
    user_id: Mapped[int] = mapped_column(Integer, primary_key=True)
    tier: Mapped[str] = mapped_column(String(20), default='starter')
    daily_property_report_limit: Mapped[int] = mapped_column(Integer, default=5)
    daily_comp_search_limit: Mapped[int] = mapped_column(Integer, default=5)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow, onupdate=_utcnow)

class UserQuotaUsage(Base):
    __tablename__ = 'user_quota_usage'
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_new_id)
    user_id: Mapped[int] = mapped_column(Integer, index=True)
    intent: Mapped[str] = mapped_column(String(50))
    used_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow, index=True)

class SnapshotLock(Base):
    __tablename__ = 'snapshot_locks'
    snapshot_date: Mapped[datetime] = mapped_column(Date, primary_key=True)
    acquired_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow)
    holder: Mapped[str | None] = mapped_column(String(100), nullable=True)
