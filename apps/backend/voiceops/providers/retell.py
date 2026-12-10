"""Retell AI adapter.

Contract verified against Retell's documentation (see docs/integrations/retell.md):
  * Header ``X-Retell-Signature: v=<unix ms>,d=<hex>``; digest is
    HMAC-SHA256(key=Retell API key, msg=raw_body + str(timestamp)); the
    timestamp must be within 5 minutes. This mirrors ``retell.lib.webhook_auth``
    in the official ``retell-sdk`` package.
  * Payload shape ``{"event": "...", "call": {...}}``. No event id is sent, so we
    derive the dedup key from (provider, event, call_id) as Retell recommends.
  * Lifecycle events processed: call_started, call_ended, call_analyzed. Other
    documented events (transcript_updated, transfer_*, chat_*) are acknowledged
    and ignored: transcripts are PII, and transfer attempts lack a verified
    per-attempt identifier for safe deduplication.

Only allow-listed fields are read; transcripts, recordings, phone numbers,
metadata and dynamic variables never leave this module.
"""

from __future__ import annotations

import hashlib
import hmac
import re
from collections.abc import Mapping
from datetime import datetime
from decimal import Decimal
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from voiceops.domain.classification import EndCategory
from voiceops.domain.events import CallStatus, EventType, LatencySummary, NormalizedEvent, Provenance
from voiceops.providers.base import BaseVoiceProvider, WebhookRejected, ms_to_dt, safe_errors

SIGNATURE_HEADER = "x-retell-signature"
_SIG_RE = re.compile(r"v=(\d+),d=([0-9a-f]{64})")
PROCESSED_EVENTS = {e.value for e in EventType}
# Retell disconnection_reason values grouped by category, per
# https://docs.retellai.com/reliability/debug-call-disconnect (verified 2026-12).
# Unknown future values map to "unknown" (or "error" when prefixed error_).
NOT_CONNECTED_REASONS = frozenset(
    {
        "dial_busy",
        "dial_failed",
        "dial_no_answer",
        "invalid_destination",
        "telephony_provider_permission_denied",
        "telephony_provider_unavailable",
        "sip_routing_error",
        "marked_as_spam",
        "network_blocked",
        "user_declined",
    }
)
ERROR_REASONS = frozenset(
    {
        "concurrency_limit_reached",
        "no_valid_payment",
        "credit_exhausted",
        "budget_reached",
        "scam_detected",
        "error_llm_websocket_open",
        "error_llm_websocket_lost_connection",
        "error_llm_websocket_runtime",
        "error_llm_websocket_corrupt_payload",
        "error_no_audio_received",
        "error_asr",
        "error_retell",
        "error_unknown",
        "error_user_not_joined",
        "registered_call_timeout",
    }
)
NORMAL_END_REASONS = frozenset(
    {
        "user_hangup",
        "agent_hangup",
        "user_requested_dnc",
        "user_requested_callback",
        "call_transfer",
        "transfer_bridged",
        "transfer_cancelled",
        "call_take_over",
        "voicemail_reached",
        "ivr_reached",
        "inactivity",
        "max_duration_reached",
        "no_concurrency_fallback",
        "manual_stopped",
    }
)


def end_category(reason: str | None) -> EndCategory | None:
    if reason is None:
        return None
    if reason in NOT_CONNECTED_REASONS:
        return EndCategory.NOT_CONNECTED
    if reason in ERROR_REASONS or reason.startswith("error_"):
        return EndCategory.ERROR
    if reason in NORMAL_END_REASONS:
        return EndCategory.NORMAL
    return EndCategory.UNKNOWN


LATENCY_COMPONENTS = ("e2e", "llm", "tts", "asr", "knowledge_base", "s2s", "llm_websocket_network_rtt")


class _RetellAnalysis(BaseModel):
    model_config = ConfigDict(extra="ignore")
    call_successful: bool | None = None
    user_sentiment: str | None = None
    in_voicemail: bool | None = None


class _RetellCost(BaseModel):
    model_config = ConfigDict(extra="ignore")
    combined_cost: Decimal | None = Field(default=None, ge=0)  # cents


class _RetellCall(BaseModel):
    model_config = ConfigDict(extra="ignore")  # everything not listed (transcripts, numbers...) is dropped
    call_id: str = Field(min_length=1, max_length=128)
    agent_id: str | None = Field(default=None, max_length=128)
    agent_name: str | None = Field(default=None, max_length=200)
    agent_version: int | None = None
    call_type: str | None = None
    call_status: str | None = None
    direction: str | None = None
    start_timestamp: int | None = None
    end_timestamp: int | None = None
    duration_ms: int | None = Field(default=None, ge=0)
    disconnection_reason: str | None = Field(default=None, max_length=64)
    latency: dict[str, Any] | None = None
    call_analysis: _RetellAnalysis | None = None
    call_cost: _RetellCost | None = None


class _RetellWebhook(BaseModel):
    model_config = ConfigDict(extra="ignore")
    event: str = Field(min_length=1, max_length=64)
    call: _RetellCall | None = None


def sign(body: bytes, api_key: str, timestamp_ms: int) -> str:
    """Produce a Retell-format signature (used by tests and local tooling)."""
    digest = hmac.new(api_key.encode(), body + str(timestamp_ms).encode(), hashlib.sha256).hexdigest()
    return f"v={timestamp_ms},d={digest}"


class RetellProvider(BaseVoiceProvider):
    name = "retell"
    ack_status_code = 204  # Retell expects a 2xx with no body

    def __init__(self, api_key: str | None, tolerance_seconds: int = 300, allowed_ips: set[str] | None = None) -> None:
        self._api_key = api_key
        self._tolerance_ms = tolerance_seconds * 1000
        self._allowed_ips = allowed_ips or set()

    def verify(self, headers: Mapping[str, str], body: bytes, client_ip: str | None, now: datetime) -> None:
        if not self._api_key:
            raise WebhookRejected(503, "provider_not_configured", "Retell integration is not configured")
        if self._allowed_ips and client_ip not in self._allowed_ips:
            raise WebhookRejected(401, "ip_not_allowed", "Source IP is not allow-listed")
        header = headers.get(SIGNATURE_HEADER)
        if not header:
            raise WebhookRejected(401, "missing_signature", "Missing X-Retell-Signature header")
        match = _SIG_RE.fullmatch(header.strip())
        if not match:
            raise WebhookRejected(401, "invalid_signature", "Malformed X-Retell-Signature header")
        ts = int(match.group(1))
        if abs(int(now.timestamp() * 1000) - ts) > self._tolerance_ms:
            raise WebhookRejected(401, "stale_signature", "Signature timestamp outside tolerance window")
        expected = hmac.new(self._api_key.encode(), body + str(ts).encode(), hashlib.sha256).hexdigest()
        if not hmac.compare_digest(expected, match.group(2)):
            raise WebhookRejected(401, "invalid_signature", "Signature verification failed")

    def parse(self, body: bytes, *, received_at: datetime, correlation_id: str) -> list[NormalizedEvent]:
        raw = self.load_json(body)
        try:
            hook = _RetellWebhook.model_validate(raw)
        except ValidationError as exc:
            raise WebhookRejected(422, "invalid_payload", "Payload failed schema validation", safe_errors(exc)) from exc
        if hook.event not in PROCESSED_EVENTS:
            return []
        if hook.call is None:
            raise WebhookRejected(422, "invalid_payload", "Lifecycle event is missing the call object")
        call = hook.call
        event_type = EventType(hook.event)
        prov: dict[str, Provenance] = {}

        started_at = ms_to_dt(call.start_timestamp)
        ended_at = ms_to_dt(call.end_timestamp)
        if event_type is EventType.CALL_STARTED and started_at:
            occurred_at, prov["occurred_at"] = started_at, "provider"
        elif event_type is EventType.CALL_ENDED and ended_at:
            occurred_at, prov["occurred_at"] = ended_at, "provider"
        else:
            occurred_at, prov["occurred_at"] = received_at, "derived"

        duration_ms = call.duration_ms
        if duration_ms is not None:
            prov["duration_ms"] = "provider"
        elif call.start_timestamp is not None and call.end_timestamp is not None:
            duration_ms, prov["duration_ms"] = max(0, call.end_timestamp - call.start_timestamp), "derived"

        status = _status(call.call_status)
        latency = _latency(call.latency)
        if latency:
            prov["latency"] = "provider"
        analysis = call.call_analysis
        cost = call.call_cost.combined_cost if call.call_cost else None
        if cost is not None:
            prov["cost_cents"] = "provider"

        return [
            NormalizedEvent(
                provider=self.name,
                dedup_key=self.dedup_key(self.name, hook.event, call.call_id),
                event_type=event_type,
                external_call_id=call.call_id,
                external_agent_id=call.agent_id,
                agent_name=call.agent_name,
                agent_version=call.agent_version,
                occurred_at=occurred_at,
                received_at=received_at,
                correlation_id=correlation_id,
                call_status=status,
                call_type=call.call_type,
                direction=call.direction,
                started_at=started_at,
                ended_at=ended_at,
                duration_ms=duration_ms,
                disconnection_reason=call.disconnection_reason,
                end_category=end_category(call.disconnection_reason),
                latency=latency,
                call_successful=analysis.call_successful if analysis else None,
                user_sentiment=analysis.user_sentiment if analysis else None,
                in_voicemail=analysis.in_voicemail if analysis else None,
                cost_cents=cost,
                cost_source="reported" if cost is not None else None,
                pricing_label="retell-reported" if cost is not None else None,
                is_synthetic=False,
                provenance=prov,
            )
        ]


def _status(value: str | None) -> CallStatus | None:
    try:
        return CallStatus(value) if value else None
    except ValueError:
        return None


def _latency(raw: dict[str, Any] | None) -> dict[str, LatencySummary]:
    out: dict[str, LatencySummary] = {}
    for component in LATENCY_COMPONENTS:
        item = (raw or {}).get(component)
        if isinstance(item, dict):
            values = item.get("values")
            if isinstance(values, list):
                item = {**item, "values": [float(v) for v in values[:200] if isinstance(v, int | float)]}
            try:
                out[component] = LatencySummary.model_validate(item)
            except ValidationError:
                continue
    return out
