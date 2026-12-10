"""The provider-neutral internal event model.

Every provider adapter converts its webhook payload into a ``NormalizedEvent``.
This is the only shape that crosses the queue boundary. It never contains
transcripts, recordings, phone numbers, or free-form metadata.

``provenance`` records, per field, whether a value was supplied by the provider
(``provider``) or computed by VoiceOps (``derived``/``estimated``/``synthetic``).
"""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from enum import StrEnum
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from voiceops.domain.classification import EndCategory

SCHEMA_VERSION = 1
MAX_LATENCY_VALUES = 200


class EventType(StrEnum):
    CALL_STARTED = "call_started"
    CALL_ENDED = "call_ended"
    CALL_ANALYZED = "call_analyzed"


class CallStatus(StrEnum):
    REGISTERED = "registered"
    ONGOING = "ongoing"
    ENDED = "ended"
    NOT_CONNECTED = "not_connected"
    ERROR = "error"


# Monotonic lifecycle rank: status may only move to an equal-or-higher rank.
STATUS_RANK: dict[str, int] = {
    CallStatus.REGISTERED: 0,
    CallStatus.ONGOING: 1,
    CallStatus.ENDED: 2,
    CallStatus.NOT_CONNECTED: 2,
    CallStatus.ERROR: 2,
}

# Tie-breaker among events that carry the same status rank: later lifecycle events
# are later snapshots of the same call object, so they win.
EVENT_PRECEDENCE: dict[str, int] = {
    EventType.CALL_STARTED: 0,
    EventType.CALL_ENDED: 1,
    EventType.CALL_ANALYZED: 2,
}

Provenance = Literal["provider", "derived", "estimated", "synthetic"]


class LatencySummary(BaseModel):
    """Per-call latency for one component, in milliseconds. Mirrors Retell's
    ``latency.<component>`` object (p50/p90/p95/p99/min/max/num/values)."""

    model_config = ConfigDict(extra="ignore")

    p50: float | None = None
    p90: float | None = None
    p95: float | None = None
    p99: float | None = None
    min: float | None = None
    max: float | None = None
    num: int | None = None
    values: list[float] = Field(default_factory=list, max_length=MAX_LATENCY_VALUES)


class SimulationDirective(BaseModel):
    """Fault-injection instructions attached by the synthetic simulator (failure lab).
    Honoured by the worker only when simulation is enabled and provider == synthetic."""

    scenario: str | None = None
    run_id: str | None = None
    fault: Literal["transient", "permanent"] | None = None
    fail_attempts: int = Field(default=0, ge=0, le=20)


class NormalizedEvent(BaseModel):
    model_config = ConfigDict(extra="forbid")

    schema_version: int = SCHEMA_VERSION
    provider: str = Field(min_length=1, max_length=32)
    dedup_key: str = Field(min_length=8, max_length=128)
    event_type: EventType
    external_call_id: str = Field(min_length=1, max_length=128)
    external_agent_id: str | None = Field(default=None, max_length=128)
    agent_name: str | None = Field(default=None, max_length=200)
    agent_version: int | None = None

    occurred_at: datetime  # provider timestamp when available, else receipt time
    received_at: datetime  # when the gateway accepted it (internal)
    correlation_id: str = Field(max_length=128)

    call_status: CallStatus | None = None
    call_type: str | None = Field(default=None, max_length=32)
    direction: str | None = Field(default=None, max_length=16)
    started_at: datetime | None = None
    ended_at: datetime | None = None
    duration_ms: int | None = Field(default=None, ge=0)
    disconnection_reason: str | None = Field(default=None, max_length=64)  # raw, provider vocabulary
    end_category: EndCategory | None = None  # provider-neutral, mapped by the adapter

    latency: dict[str, LatencySummary] = Field(default_factory=dict)

    call_successful: bool | None = None
    user_sentiment: str | None = Field(default=None, max_length=16)
    in_voicemail: bool | None = None

    cost_cents: Decimal | None = Field(default=None, ge=0)
    cost_source: Literal["reported", "estimated"] | None = None
    pricing_label: str | None = Field(default=None, max_length=64)

    is_synthetic: bool = False
    simulation: SimulationDirective | None = None
    provenance: dict[str, Provenance] = Field(default_factory=dict)

    def to_message(self) -> str:
        return self.model_dump_json()

    @classmethod
    def from_message(cls, body: str) -> NormalizedEvent:
        return cls.model_validate_json(body)
