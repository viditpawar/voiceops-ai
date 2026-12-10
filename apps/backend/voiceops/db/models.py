"""SQLAlchemy ORM models. See docs/architecture.md §5 for the rationale behind each
constraint and index. All timestamps are timezone-aware UTC (timestamptz)."""

from __future__ import annotations

import uuid
from datetime import datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    Numeric,
    SmallInteger,
    String,
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship


class Base(DeclarativeBase):
    type_annotation_map = {dict[str, Any]: JSONB, list[Any]: JSONB}


def _uuid() -> uuid.UUID:
    return uuid.uuid4()


class TimestampMixin:
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )


class Agent(TimestampMixin, Base):
    __tablename__ = "agents"
    __table_args__ = (UniqueConstraint("provider", "external_agent_id", name="uq_agents_provider_external"),)

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=_uuid)
    provider: Mapped[str] = mapped_column(String(32), nullable=False)
    external_agent_id: Mapped[str] = mapped_column(String(128), nullable=False)
    name: Mapped[str | None] = mapped_column(String(200))
    is_synthetic: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)


class Call(TimestampMixin, Base):
    __tablename__ = "calls"
    __table_args__ = (
        UniqueConstraint("provider", "external_call_id", name="uq_calls_provider_external"),
        Index("ix_calls_call_time", "call_time"),
        Index("ix_calls_agent_call_time", "agent_id", "call_time"),
        Index("ix_calls_outcome_call_time", "outcome", "call_time"),
        Index("ix_calls_status_ongoing", "started_at", postgresql_where=text("status = 'ongoing'")),
        CheckConstraint("status_rank BETWEEN 0 AND 2", name="ck_calls_status_rank"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=_uuid)
    provider: Mapped[str] = mapped_column(String(32), nullable=False)
    external_call_id: Mapped[str] = mapped_column(String(128), nullable=False)
    agent_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("agents.id", ondelete="RESTRICT"))

    status: Mapped[str] = mapped_column(String(16), nullable=False, default="registered")
    status_rank: Mapped[int] = mapped_column(SmallInteger, nullable=False, default=0)
    status_event_precedence: Mapped[int] = mapped_column(SmallInteger, nullable=False, default=-1)
    status_occurred_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    outcome: Mapped[str] = mapped_column(String(16), nullable=False, default="in_progress")
    call_type: Mapped[str | None] = mapped_column(String(32))
    direction: Mapped[str | None] = mapped_column(String(16))

    # Reporting timestamp: coalesce(started_at, ended_at, first receipt). Never null, so calls
    # without a call_started event (e.g. dial failures) still appear in time-window analytics.
    call_time: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    ended_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    duration_ms: Mapped[int | None] = mapped_column(BigInteger)
    disconnection_reason: Mapped[str | None] = mapped_column(String(64))  # raw provider vocabulary
    end_category: Mapped[str | None] = mapped_column(String(16))  # provider-neutral category

    analyzed: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    call_successful: Mapped[bool | None] = mapped_column(Boolean)
    user_sentiment: Mapped[str | None] = mapped_column(String(16))
    in_voicemail: Mapped[bool | None] = mapped_column(Boolean)

    # Per-call latency summary (ms) as reported by the provider; turn-level values live in
    # call_latency_samples for cross-call percentiles.
    e2e_p50_ms: Mapped[float | None] = mapped_column(Float)
    e2e_p95_ms: Mapped[float | None] = mapped_column(Float)
    e2e_p99_ms: Mapped[float | None] = mapped_column(Float)
    llm_p50_ms: Mapped[float | None] = mapped_column(Float)
    tts_p50_ms: Mapped[float | None] = mapped_column(Float)

    correlation_id: Mapped[str | None] = mapped_column(String(128))
    is_synthetic: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    first_event_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_event_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    provenance: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False, default=dict)

    agent: Mapped[Agent | None] = relationship(lazy="joined")


class ProviderEvent(Base):
    """One row per unique provider event. UNIQUE(provider, dedup_key) is the idempotency guard."""

    __tablename__ = "provider_events"
    __table_args__ = (
        UniqueConstraint("provider", "dedup_key", name="uq_provider_events_dedup"),
        Index("ix_provider_events_call_occurred", "call_id", "occurred_at"),
        Index("ix_provider_events_received_at", "received_at"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    provider: Mapped[str] = mapped_column(String(32), nullable=False)
    dedup_key: Mapped[str] = mapped_column(String(128), nullable=False)
    event_type: Mapped[str] = mapped_column(String(32), nullable=False)
    external_call_id: Mapped[str] = mapped_column(String(128), nullable=False)
    # Nullable: the dedup row is claimed first, then linked to the call within the same transaction.
    call_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("calls.id", ondelete="SET NULL"))
    occurred_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    received_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    processed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    correlation_id: Mapped[str] = mapped_column(String(128), nullable=False)
    is_replay: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    applied: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)  # false = stale, no state change
    # Redacted normalized event; purged after EVENT_RETENTION_DAYS (the row/dedup key is kept).
    payload: Mapped[dict[str, Any] | None] = mapped_column(JSONB)


class EventProcessingAttempt(Base):
    """Append-only audit of every worker attempt (no FK: failed events may never be persisted)."""

    __tablename__ = "event_processing_attempts"
    __table_args__ = (
        Index("ix_attempts_created_at", "created_at"),
        Index("ix_attempts_outcome_created_at", "outcome", "created_at"),
        Index("ix_attempts_dedup_key", "dedup_key"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    provider: Mapped[str | None] = mapped_column(String(32))
    dedup_key: Mapped[str | None] = mapped_column(String(128))
    message_id: Mapped[str | None] = mapped_column(String(128))
    attempt: Mapped[int] = mapped_column(Integer, nullable=False)
    outcome: Mapped[str] = mapped_column(String(24), nullable=False)
    error_type: Mapped[str | None] = mapped_column(String(64))
    error_message: Mapped[str | None] = mapped_column(Text)
    duration_ms: Mapped[float | None] = mapped_column(Float)
    end_to_end_ms: Mapped[float | None] = mapped_column(Float)
    is_replay: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    worker_id: Mapped[str | None] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)


class CallLatencySample(Base):
    __tablename__ = "call_latency_samples"
    __table_args__ = (
        UniqueConstraint("call_id", "component", "seq", name="uq_latency_samples"),
        Index("ix_latency_component_observed", "component", "observed_at"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    call_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("calls.id", ondelete="CASCADE"), nullable=False)
    component: Mapped[str] = mapped_column(String(32), nullable=False)
    seq: Mapped[int] = mapped_column(SmallInteger, nullable=False)
    value_ms: Mapped[float] = mapped_column(Float, nullable=False)
    observed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class CostRecord(Base):
    """At most one cost per call. A later snapshot (call_analyzed) or a reported cost replaces
    an earlier/estimated one; nothing is ever summed twice."""

    __tablename__ = "cost_records"
    __table_args__ = (
        UniqueConstraint("call_id", name="uq_cost_records_call"),
        Index("ix_cost_records_incurred_at", "incurred_at"),
        CheckConstraint("source IN ('reported', 'estimated')", name="ck_cost_source"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    call_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("calls.id", ondelete="CASCADE"), nullable=False)
    agent_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("agents.id", ondelete="RESTRICT"))
    amount_cents: Mapped[Decimal] = mapped_column(Numeric(14, 4), nullable=False)
    source: Mapped[str] = mapped_column(String(16), nullable=False)
    pricing_label: Mapped[str | None] = mapped_column(String(64))
    snapshot_precedence: Mapped[int] = mapped_column(SmallInteger, nullable=False, default=0)
    duration_ms: Mapped[int | None] = mapped_column(BigInteger)
    incurred_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )


class AlertRule(TimestampMixin, Base):
    __tablename__ = "alert_rules"
    __table_args__ = (
        CheckConstraint("comparator IN ('gt', 'gte', 'lt', 'lte')", name="ck_alert_rules_comparator"),
        CheckConstraint("severity IN ('critical', 'high', 'medium', 'low')", name="ck_alert_rules_severity"),
        CheckConstraint("scope IN ('global', 'per_agent')", name="ck_alert_rules_scope"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=_uuid)
    key: Mapped[str] = mapped_column(String(64), unique=True, nullable=False)
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    description: Mapped[str | None] = mapped_column(Text)
    metric: Mapped[str] = mapped_column(String(64), nullable=False)
    comparator: Mapped[str] = mapped_column(String(4), nullable=False, default="gt")
    threshold: Mapped[float] = mapped_column(Float, nullable=False)
    window_minutes: Mapped[int] = mapped_column(Integer, nullable=False, default=15)
    min_samples: Mapped[int] = mapped_column(Integer, nullable=False, default=10)
    severity: Mapped[str] = mapped_column(String(16), nullable=False, default="medium")
    scope: Mapped[str] = mapped_column(String(16), nullable=False, default="global")
    cooldown_minutes: Mapped[int] = mapped_column(Integer, nullable=False, default=15)
    auto_resolve: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    investigation_steps: Mapped[list[Any]] = mapped_column(JSONB, nullable=False, default=list)


class Incident(Base):
    __tablename__ = "incidents"
    __table_args__ = (
        # Alert deduplication: at most one unresolved incident per (rule, scope).
        Index(
            "uq_incidents_open_rule_scope",
            "rule_id",
            "scope_key",
            unique=True,
            postgresql_where=text("status <> 'resolved'"),
        ),
        Index("ix_incidents_status_opened", "status", "opened_at"),
        Index("ix_incidents_rule_scope_resolved", "rule_id", "scope_key", "resolved_at"),
        CheckConstraint("status IN ('open', 'acknowledged', 'resolved')", name="ck_incidents_status"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=_uuid)
    rule_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("alert_rules.id", ondelete="RESTRICT"), nullable=False)
    scope_key: Mapped[str] = mapped_column(String(160), nullable=False)
    agent_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("agents.id", ondelete="SET NULL"))
    title: Mapped[str] = mapped_column(String(300), nullable=False)
    severity: Mapped[str] = mapped_column(String(16), nullable=False)
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="open")
    metric: Mapped[str] = mapped_column(String(64), nullable=False)
    threshold: Mapped[float] = mapped_column(Float, nullable=False)
    trigger_value: Mapped[float] = mapped_column(Float, nullable=False)
    peak_value: Mapped[float] = mapped_column(Float, nullable=False)
    last_value: Mapped[float] = mapped_column(Float, nullable=False)
    context: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False, default=dict)
    investigation_steps: Mapped[list[Any]] = mapped_column(JSONB, nullable=False, default=list)
    opened_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    last_evaluated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    acknowledged_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    acknowledged_by: Mapped[str | None] = mapped_column(String(128))
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    resolved_by: Mapped[str | None] = mapped_column(String(128))
    resolution_note: Mapped[str | None] = mapped_column(Text)

    rule: Mapped[AlertRule] = relationship(lazy="joined")
    agent: Mapped[Agent | None] = relationship(lazy="joined")


class IncidentEvent(Base):
    __tablename__ = "incident_events"
    __table_args__ = (Index("ix_incident_events_incident_created", "incident_id", "created_at"),)

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    incident_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("incidents.id", ondelete="CASCADE"), nullable=False)
    kind: Mapped[str] = mapped_column(String(32), nullable=False)
    message: Mapped[str] = mapped_column(Text, nullable=False)
    actor: Mapped[str | None] = mapped_column(String(128))
    data: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)


class Notification(Base):
    """Outbox row, created in the same transaction as the incident transition and
    delivered after commit. UNIQUE prevents duplicate notification *rows*; delivery is
    at-least-once (a crash after send but before marking 'sent' can resend)."""

    __tablename__ = "notifications"
    __table_args__ = (
        UniqueConstraint("incident_id", "channel", "kind", name="uq_notifications_once"),
        Index("ix_notifications_status", "status"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    incident_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("incidents.id", ondelete="CASCADE"), nullable=False)
    channel: Mapped[str] = mapped_column(String(16), nullable=False)
    kind: Mapped[str] = mapped_column(String(16), nullable=False)  # opened | resolved
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="pending")  # pending|sent|failed
    attempts: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    error: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    sent_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class SloConfig(TimestampMixin, Base):
    __tablename__ = "slo_configs"
    __table_args__ = (
        CheckConstraint("slo_type IN ('call_success', 'latency')", name="ck_slo_type"),
        CheckConstraint("target > 0 AND target < 1", name="ck_slo_target"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=_uuid)
    key: Mapped[str] = mapped_column(String(64), unique=True, nullable=False)
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    slo_type: Mapped[str] = mapped_column(String(32), nullable=False)
    target: Mapped[float] = mapped_column(Float, nullable=False)
    threshold_ms: Mapped[float | None] = mapped_column(Float)
    window_days: Mapped[int] = mapped_column(Integer, nullable=False, default=7)
    agent_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("agents.id", ondelete="CASCADE"))
    enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)


class AppSetting(Base):
    __tablename__ = "app_settings"

    key: Mapped[str] = mapped_column(String(64), primary_key=True)
    value: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )


class WorkerHeartbeat(Base):
    __tablename__ = "worker_heartbeats"

    worker_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    hostname: Mapped[str | None] = mapped_column(String(128))
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    last_seen_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    status: Mapped[str] = mapped_column(String(16), nullable=False)  # running | paused | stopping
    in_flight: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    processed_total: Mapped[int] = mapped_column(BigInteger, nullable=False, default=0)
    failed_total: Mapped[int] = mapped_column(BigInteger, nullable=False, default=0)


class SimulationRun(Base):
    __tablename__ = "simulation_runs"
    __table_args__ = (Index("ix_simulation_runs_created", "created_at"),)

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=_uuid)
    scenario: Mapped[str] = mapped_column(String(64), nullable=False)
    params: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False, default=dict)
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="running")
    requested_by: Mapped[str | None] = mapped_column(String(128))
    result: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False, default=dict)
    error: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class ReplayRun(Base):
    __tablename__ = "replay_runs"
    __table_args__ = (Index("ix_replay_runs_created", "created_at"),)

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=_uuid)
    requested_by: Mapped[str | None] = mapped_column(String(128))
    requested: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    replayed: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    failed: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    not_found: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    details: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)
