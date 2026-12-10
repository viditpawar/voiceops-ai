"""Call outcome classification.

Disconnection reason groupings follow Retell's documented enum
(https://docs.retellai.com/reliability/debug-call-disconnect). Unknown reasons
are classified by status only, so new provider values degrade gracefully.

Outcomes (internal, derived):
  in_progress   - call not yet terminal
  not_connected - the call never connected (busy, no answer, dial failure ...)
  failed        - platform/system error ended the call
  unsuccessful  - call ended normally but post-call analysis marked it unsuccessful
  successful    - call ended normally and was not marked unsuccessful
"""

from __future__ import annotations

from enum import StrEnum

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


class Outcome(StrEnum):
    IN_PROGRESS = "in_progress"
    NOT_CONNECTED = "not_connected"
    FAILED = "failed"
    UNSUCCESSFUL = "unsuccessful"
    SUCCESSFUL = "successful"


TERMINAL_CONNECTED = (Outcome.SUCCESSFUL, Outcome.UNSUCCESSFUL, Outcome.FAILED)


def reason_category(reason: str | None) -> str:
    if reason is None:
        return "none"
    if reason in NOT_CONNECTED_REASONS:
        return "not_connected"
    if reason in ERROR_REASONS or reason.startswith("error_"):
        return "error"
    if reason in NORMAL_END_REASONS:
        return "normal"
    return "unknown"


def classify(status: str | None, disconnection_reason: str | None, call_successful: bool | None) -> Outcome:
    category = reason_category(disconnection_reason)
    if category == "not_connected" or status == "not_connected":
        return Outcome.NOT_CONNECTED
    if category == "error" or status == "error":
        return Outcome.FAILED
    if status not in ("ended",) and disconnection_reason is None:
        return Outcome.IN_PROGRESS
    if call_successful is False:
        return Outcome.UNSUCCESSFUL
    return Outcome.SUCCESSFUL
