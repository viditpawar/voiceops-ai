"""Synthetic provider used by the simulator and the failure simulation lab.

Wire format (``voiceops.synthetic/v1``)::

    {
      "schema": "voiceops.synthetic/v1",
      "event_id": "evt_...",                # unique per logical event
      "event_type": "call_started" | "call_ended" | "call_analyzed",
      "occurred_at": "2026-01-01T00:00:00Z",
      "agent": {"id": "agent_...", "name": "..."},
      "call": {
        "call_id": "...", "status": "ongoing", "call_type": "phone_call", "direction": "inbound",
        "started_at": "...", "ended_at": "...", "duration_ms": 123000,
        "disconnection_reason": "user_hangup",
        "latency_ms": {"e2e": {"p50": ..., "values": [...]}, "llm": {...}, "tts": {...}},
        "analysis": {"call_successful": true, "user_sentiment": "Positive", "in_voicemail": false},
        "cost": {"amount_cents": 12.5, "pricing": "synthetic-v1"}
      },
      "simulation": {"scenario": "...", "run_id": "...", "fault": "transient", "fail_attempts": 2}
    }

Authentication: ``X-VoiceOps-Signature: t=<unix ms>,v1=<hex>`` where
v1 = HMAC-SHA256(secret, f"{t}." + raw_body). All synthetic costs are labelled
``estimated`` with the synthetic pricing label.
"""

from __future__ import annotations

import hashlib
import hmac
import re
from collections.abc import Mapping
from datetime import datetime
from decimal import Decimal
from typing import Literal

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, ValidationError

from voiceops.domain.events import (
    CallStatus,
    EventType,
    LatencySummary,
    NormalizedEvent,
    Provenance,
    SimulationDirective,
)
from voiceops.providers.base import BaseVoiceProvider, WebhookRejected
from voiceops.providers.retell import _safe_errors

SIGNATURE_HEADER = "x-voiceops-signature"
_SIG_RE = re.compile(r"t=(\d+),v1=([0-9a-f]{64})")


class _Agent(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: str = Field(min_length=1, max_length=128)
    name: str | None = Field(default=None, max_length=200)


class _Analysis(BaseModel):
    model_config = ConfigDict(extra="forbid")
    call_successful: bool | None = None
    user_sentiment: Literal["Positive", "Neutral", "Negative", "Unknown"] | None = None
    in_voicemail: bool | None = None


class _Cost(BaseModel):
    model_config = ConfigDict(extra="forbid")
    amount_cents: Decimal = Field(ge=0, le=Decimal("1000000"))
    pricing: str = Field(default="synthetic-v1", max_length=64)


class _Call(BaseModel):
    model_config = ConfigDict(extra="forbid")
    call_id: str = Field(min_length=1, max_length=128)
    status: CallStatus
    call_type: Literal["phone_call", "web_call"] | None = None
    direction: Literal["inbound", "outbound"] | None = None
    started_at: AwareDatetime | None = None
    ended_at: AwareDatetime | None = None
    duration_ms: int | None = Field(default=None, ge=0, le=4 * 3600 * 1000)
    disconnection_reason: str | None = Field(default=None, max_length=64)
    latency_ms: dict[Literal["e2e", "llm", "tts"], LatencySummary] = Field(default_factory=dict)
    analysis: _Analysis | None = None
    cost: _Cost | None = None


class SyntheticWebhook(BaseModel):
    model_config = ConfigDict(extra="forbid")
    schema_: Literal["voiceops.synthetic/v1"] = Field(alias="schema")
    event_id: str = Field(min_length=8, max_length=128)
    event_type: EventType
    occurred_at: AwareDatetime
    agent: _Agent
    call: _Call
    simulation: SimulationDirective | None = None


def sign(body: bytes, secret: str, timestamp_ms: int) -> str:
    digest = hmac.new(secret.encode(), f"{timestamp_ms}.".encode() + body, hashlib.sha256).hexdigest()
    return f"t={timestamp_ms},v1={digest}"


class SyntheticProvider(BaseVoiceProvider):
    name = "synthetic"

    def __init__(self, secret: str, tolerance_seconds: int = 300, honor_simulation: bool = True) -> None:
        self._secret = secret
        self._tolerance_ms = tolerance_seconds * 1000
        self._honor_simulation = honor_simulation

    def verify(self, headers: Mapping[str, str], body: bytes, client_ip: str | None, now: datetime) -> None:
        header = headers.get(SIGNATURE_HEADER)
        if not header:
            raise WebhookRejected(401, "missing_signature", "Missing X-VoiceOps-Signature header")
        match = _SIG_RE.fullmatch(header.strip())
        if not match:
            raise WebhookRejected(401, "invalid_signature", "Malformed X-VoiceOps-Signature header")
        ts = int(match.group(1))
        if abs(int(now.timestamp() * 1000) - ts) > self._tolerance_ms:
            raise WebhookRejected(401, "stale_signature", "Signature timestamp outside tolerance window")
        expected = hmac.new(self._secret.encode(), f"{ts}.".encode() + body, hashlib.sha256).hexdigest()
        if not hmac.compare_digest(expected, match.group(2)):
            raise WebhookRejected(401, "invalid_signature", "Signature verification failed")

    def parse(self, body: bytes, *, received_at: datetime, correlation_id: str) -> list[NormalizedEvent]:
        raw = self.load_json(body)
        try:
            hook = SyntheticWebhook.model_validate(raw)
        except ValidationError as exc:
            raise WebhookRejected(
                422, "invalid_payload", "Payload failed schema validation", _safe_errors(exc)
            ) from exc
        call = hook.call
        prov: dict[str, Provenance] = {"occurred_at": "synthetic", "latency": "synthetic", "duration_ms": "synthetic"}
        analysis = call.analysis
        cost = call.cost
        if cost is not None:
            prov["cost_cents"] = "estimated"
        return [
            NormalizedEvent(
                provider=self.name,
                dedup_key=self.dedup_key(self.name, hook.event_id),
                event_type=hook.event_type,
                external_call_id=call.call_id,
                external_agent_id=hook.agent.id,
                agent_name=hook.agent.name,
                occurred_at=hook.occurred_at,
                received_at=received_at,
                correlation_id=correlation_id,
                call_status=call.status,
                call_type=call.call_type,
                direction=call.direction,
                started_at=call.started_at,
                ended_at=call.ended_at,
                duration_ms=call.duration_ms,
                disconnection_reason=call.disconnection_reason,
                latency=dict(call.latency_ms),
                call_successful=analysis.call_successful if analysis else None,
                user_sentiment=analysis.user_sentiment if analysis else None,
                in_voicemail=analysis.in_voicemail if analysis else None,
                cost_cents=cost.amount_cents if cost else None,
                cost_source="estimated" if cost else None,
                pricing_label=cost.pricing if cost else None,
                is_synthetic=True,
                simulation=hook.simulation if self._honor_simulation else None,
                provenance=prov,
            )
        ]
