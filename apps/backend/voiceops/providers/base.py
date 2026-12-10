"""Provider adapter interface.

An adapter is responsible for three things, all at the gateway edge:
  1. authenticating the request using the provider's documented mechanism,
  2. validating and parsing the provider payload,
  3. converting it into zero or more ``NormalizedEvent`` objects with PII removed.

Returning an empty list means "authenticated and valid, but intentionally not
processed" (e.g. Retell ``transcript_updated``); the gateway still returns 2xx so
the provider doesn't retry.
"""

from __future__ import annotations

import hashlib
import json
from abc import ABC, abstractmethod
from collections.abc import Mapping
from datetime import UTC, datetime
from typing import Any

from pydantic import ValidationError

from voiceops.domain.events import NormalizedEvent


class WebhookRejected(Exception):
    def __init__(self, status_code: int, code: str, message: str, details: object | None = None) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.code = code
        self.message = message
        self.details = details


class BaseVoiceProvider(ABC):
    name: str
    # Status returned on success. Some providers (e.g. Retell) document an empty 2xx body.
    ack_status_code: int = 202

    @abstractmethod
    def verify(self, headers: Mapping[str, str], body: bytes, client_ip: str | None, now: datetime) -> None:
        """Raise ``WebhookRejected(401, ...)`` if the request is not authentic."""

    @abstractmethod
    def parse(self, body: bytes, *, received_at: datetime, correlation_id: str) -> list[NormalizedEvent]:
        """Raise ``WebhookRejected(422, ...)`` for malformed payloads."""

    @staticmethod
    def dedup_key(*parts: object) -> str:
        """Deterministic, unambiguous key: SHA-256 over a JSON array of the parts."""
        encoded = json.dumps([None if p is None else str(p) for p in parts], separators=(",", ":"))
        return hashlib.sha256(encoded.encode()).hexdigest()

    @staticmethod
    def load_json(body: bytes) -> object:
        try:
            return json.loads(body)
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise WebhookRejected(422, "malformed_json", "Request body is not valid JSON") from exc


def ms_to_dt(value: int | float | None) -> datetime | None:
    if value is None:
        return None
    return datetime.fromtimestamp(float(value) / 1000.0, UTC)


def safe_errors(exc: ValidationError) -> list[dict[str, Any]]:
    """Validation errors without input values (which may contain PII)."""
    return [{"loc": list(e["loc"]), "msg": e["msg"], "type": e["type"]} for e in exc.errors()[:20]]
