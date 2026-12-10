"""Provider-neutral call outcome classification.

Provider adapters map their own disconnection/end reasons into an ``EndCategory``;
the core never interprets provider-specific reason strings. The raw reason is kept
for display and drill-down.

Outcomes (internal, derived):
  in_progress   - call not yet terminal
  not_connected - the call never connected (busy, no answer, dial failure ...)
  failed        - a platform/system error ended the call
  unsuccessful  - call ended normally but post-call analysis marked it unsuccessful
  successful    - call ended normally and was not marked unsuccessful
"""

from __future__ import annotations

from enum import StrEnum


class EndCategory(StrEnum):
    NORMAL = "normal"
    NOT_CONNECTED = "not_connected"
    ERROR = "error"
    UNKNOWN = "unknown"


class Outcome(StrEnum):
    IN_PROGRESS = "in_progress"
    NOT_CONNECTED = "not_connected"
    FAILED = "failed"
    UNSUCCESSFUL = "unsuccessful"
    SUCCESSFUL = "successful"


TERMINAL_CONNECTED = (Outcome.SUCCESSFUL, Outcome.UNSUCCESSFUL, Outcome.FAILED)
TERMINAL_STATUSES = frozenset({"ended", "not_connected", "error"})


def classify(status: str | None, end_category: str | None, call_successful: bool | None) -> Outcome:
    if end_category == EndCategory.NOT_CONNECTED or status == "not_connected":
        return Outcome.NOT_CONNECTED
    if end_category == EndCategory.ERROR or status == "error":
        return Outcome.FAILED
    if status not in TERMINAL_STATUSES and end_category is None:
        return Outcome.IN_PROGRESS
    if call_successful is False:
        return Outcome.UNSUCCESSFUL
    return Outcome.SUCCESSFUL
