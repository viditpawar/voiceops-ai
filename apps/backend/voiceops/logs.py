"""Structured JSON logging with correlation IDs and redaction of sensitive values."""

from __future__ import annotations

import contextvars
import json
import logging
import re
import sys
from datetime import UTC, datetime
from typing import Any

correlation_id_var: contextvars.ContextVar[str | None] = contextvars.ContextVar("correlation_id", default=None)

_SENSITIVE_KEY = re.compile(r"(secret|token|password|passwd|api[_-]?key|authorization|signature|cookie)", re.I)
# Phone-like runs as standalone tokens; never inside identifiers (hex keys, UUIDs) or dates.
_PHONE = re.compile(r"(?<![A-Za-z0-9_])\+?\(?\d[\d\-\s().]{8,}\d(?![A-Za-z0-9_])")
_DATE_LIKE = re.compile(r"\d{4}-\d{2}-\d{2}")
_EMAIL = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
_BEARER = re.compile(r"(?i)bearer\s+[A-Za-z0-9._\-~+/=]+")

_RESERVED = set(logging.LogRecord("", 0, "", 0, "", (), None).__dict__) | {"message", "asctime"}


def redact_text(value: str) -> str:
    value = _BEARER.sub("Bearer [REDACTED]", value)
    value = _EMAIL.sub("[REDACTED_EMAIL]", value)
    return _PHONE.sub(_phone_replacement, value)


def _phone_replacement(m: re.Match[str]) -> str:
    text = m.group(0)
    digits = sum(c.isdigit() for c in text)
    if digits < 10 or digits > 15 or _DATE_LIKE.search(text):
        return text
    return "[REDACTED_PHONE]"


def redact(value: Any, key: str | None = None) -> Any:
    """Recursively redact secrets (by key name) and PII patterns (by value)."""
    if key is not None and _SENSITIVE_KEY.search(key):
        return "[REDACTED]"
    if isinstance(value, dict):
        return {k: redact(v, str(k)) for k, v in value.items()}
    if isinstance(value, list | tuple):
        return [redact(v) for v in value]
    if isinstance(value, str):
        return redact_text(value)
    return value


class JsonFormatter(logging.Formatter):
    def __init__(self, service: str) -> None:
        super().__init__()
        self.service = service

    def format(self, record: logging.LogRecord) -> str:
        payload: dict[str, Any] = {
            "ts": datetime.fromtimestamp(record.created, UTC).isoformat(timespec="milliseconds"),
            "level": record.levelname.lower(),
            "logger": record.name,
            "service": self.service,
            "msg": redact_text(record.getMessage()),
        }
        cid = correlation_id_var.get()
        if cid:
            payload["correlation_id"] = cid
        try:
            from opentelemetry import trace

            span_ctx = trace.get_current_span().get_span_context()
            if span_ctx.is_valid:
                payload["trace_id"] = format(span_ctx.trace_id, "032x")
                payload["span_id"] = format(span_ctx.span_id, "016x")
        except Exception:  # noqa: S110 # pragma: no cover - tracing is optional and must never break logging
            pass
        for k, v in record.__dict__.items():
            if k not in _RESERVED and not k.startswith("_"):
                payload[k] = redact(v, k)
        if record.exc_info:
            payload["exc"] = redact_text(self.formatException(record.exc_info))
        return json.dumps(payload, default=str)


def configure_logging(service: str, level: str = "INFO") -> None:
    root = logging.getLogger()
    root.handlers.clear()
    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(JsonFormatter(service))
    root.addHandler(handler)
    root.setLevel(level.upper())
    for noisy in ("botocore", "boto3", "urllib3", "httpx", "httpcore"):
        logging.getLogger(noisy).setLevel(logging.WARNING)
    # Uvicorn's access log duplicates our request metrics/log; keep errors.
    logging.getLogger("uvicorn.access").setLevel(logging.WARNING)
    for name in ("uvicorn", "uvicorn.error"):
        lg = logging.getLogger(name)
        lg.handlers.clear()
        lg.propagate = True
