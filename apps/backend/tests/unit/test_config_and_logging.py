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
    s = Settings(app_env="production", admin_api_token="x" * 40, enabled_providers="generic")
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
