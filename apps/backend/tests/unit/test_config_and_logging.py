import json
import logging

import pytest
from pydantic import ValidationError

from voiceops.config import Settings
from voiceops.logs import JsonFormatter, redact, redact_text
from voiceops.providers.registry import build_providers


def test_production_refuses_default_admin_token():
    with pytest.raises(ValidationError, match="ADMIN_API_TOKEN"):
        Settings(app_env="production")


def test_production_refuses_default_synthetic_secret():
    with pytest.raises(ValidationError, match="SYNTHETIC_WEBHOOK_SECRET"):
        Settings(app_env="production", admin_api_token="x" * 40)


def test_production_ok_without_synthetic_and_simulation_off_by_default():
    s = Settings(app_env="production", admin_api_token="x" * 40, read_api_token="r" * 40, enabled_providers="generic")
    assert s.simulation_allowed is False
    assert Settings(app_env="local").simulation_allowed is True


def test_production_rejects_wildcard_cors():
    with pytest.raises(ValidationError, match="CORS"):
        Settings(app_env="production", admin_api_token="x" * 40, enabled_providers="generic", cors_allow_origins="*")


def test_unknown_provider_rejected():
    with pytest.raises(ValueError, match="Unknown providers"):
        build_providers(Settings(enabled_providers="synthetic,acme"))


def test_redaction():
    out = redact(
        {
            "api_key": "abc",
            "nested": {"Authorization": "Bearer xyz"},
            "note": "call +1 (415) 555-0100 or mail jo@example.com",
            "count": 3,
        }
    )
    assert out["api_key"] == "[REDACTED]"
    assert out["nested"]["Authorization"] == "[REDACTED]"
    assert "555" not in out["note"] and "example.com" not in out["note"]
    assert out["count"] == 3


def test_json_formatter_redacts_message_and_extras():
    rec = logging.LogRecord("t", logging.INFO, __file__, 1, "token Bearer abc.def from +14155550100", None, None)
    rec.secret_token = "s3cr3t"
    line = json.loads(JsonFormatter("svc").format(rec))
    assert "abc.def" not in line["msg"] and "4155550100" not in line["msg"]
    assert line["secret_token"] == "[REDACTED]"
    assert line["service"] == "svc"


@pytest.mark.parametrize(
    "text",
    [
        "dedup_key=2863cd61037412345678901234c58beb09e937fed4e896b13cf229224c2e",
        "call 0242876c-5308-4964-b2cf-0dda9eace865 ended",
        "at 2026-12-10 21:13:38 and 2026-12-10T21:13:38Z",
        "processed 1234567 events",
    ],
)
def test_redaction_leaves_identifiers_dates_and_counts_intact(text):
    assert redact_text(text) == text


@pytest.mark.parametrize("phone", ["+1 (415) 555-0100", "415-555-0100", "+447911123456", "(415) 555 0100"])
def test_redaction_masks_phone_numbers(phone):
    assert redact_text(f"caller {phone} hung up") == "caller [REDACTED_PHONE] hung up"


def _request(xff: str | None, peer: str = "10.0.1.5"):
    from starlette.requests import Request

    headers = [(b"x-forwarded-for", xff.encode())] if xff is not None else []
    return Request({"type": "http", "headers": headers, "client": (peer, 1234)})


@pytest.mark.parametrize(
    ("trust", "xff", "expected"),
    [
        (False, "203.0.113.9", "10.0.1.5"),  # header ignored unless trusted
        (True, None, "10.0.1.5"),
        (True, "198.51.100.7", "198.51.100.7"),
        # A client can prepend anything; only the entry the load balancer appended counts.
        (True, "100.20.5.228, 198.51.100.7", "198.51.100.7"),
        (True, " , ", "10.0.1.5"),
    ],
)
def test_client_ip_uses_the_proxy_appended_forwarded_for_entry(trust, xff, expected):
    from voiceops.api.routes.webhooks import client_ip

    settings = Settings(trust_forwarded_for=trust)
    assert client_ip(_request(xff), settings) == expected


def test_production_requires_a_read_token():
    """Regression (engineering review): reads were anonymous when READ_API_TOKEN was unset."""
    with pytest.raises(ValidationError, match="READ_API_TOKEN"):
        Settings(app_env="production", admin_api_token="x" * 40, enabled_providers="generic")


def test_separately_injected_database_password_is_applied_and_encoded():
    s = Settings(
        database_url="postgresql+psycopg://app@db:5432/voiceops?sslmode=require", database_password="p@ss/w:rd"
    )
    assert s.sqlalchemy_url == "postgresql+psycopg://app:p%40ss%2Fw%3Ard@db:5432/voiceops?sslmode=require"
    assert Settings(database_url="postgresql+psycopg://u:x@h/d").sqlalchemy_url == "postgresql+psycopg://u:x@h/d"


@pytest.mark.parametrize(
    ("incoming", "kept"),
    [("trace-abc-123", True), ("req:2026.12.10", True), ("14155550100", False), ("+1-415-555-0100", False)],
)
def test_correlation_ids_without_letters_are_replaced(incoming, kept):
    import asyncio

    from voiceops.api.middleware import RequestContextMiddleware

    seen = {}

    async def app(scope, receive, send):
        seen["cid"] = scope["state"]["correlation_id"]

    scope = {"type": "http", "method": "GET", "path": "/", "headers": [(b"x-correlation-id", incoming.encode())]}

    async def run():
        await RequestContextMiddleware(app)(scope, None, None)

    asyncio.run(run())
    assert (seen["cid"] == incoming) is kept


def test_slack_errors_never_contain_the_webhook_url(monkeypatch):
    import httpx

    from voiceops.incidents.notifiers import NotificationError, SlackNotifier

    url = "https://hooks.slack.com/services/T000/B000/SECRETPART"

    def fake_post(*_a, **_k):
        return httpx.Response(404, request=httpx.Request("POST", url))

    monkeypatch.setattr(httpx, "post", fake_post)
    with pytest.raises(NotificationError) as exc_info:
        SlackNotifier(url).send(
            "opened", {"severity": "high", "title": "t", "metric": "m", "value": 1.0, "threshold": 0.5}
        )
    assert "SECRETPART" not in str(exc_info.value)
    assert str(exc_info.value) == "slack: HTTP 404"


def test_dashboard_actor_format_is_accepted():
    from voiceops.api.deps import _ACTOR_RE

    assert _ACTOR_RE.match("dashboard:operator")
    assert _ACTOR_RE.match("local-operator")
    assert not _ACTOR_RE.match("bad\nactor")
