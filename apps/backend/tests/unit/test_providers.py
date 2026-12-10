import json
from datetime import UTC, datetime, timedelta

import pytest

from voiceops.domain.events import CallStatus, EventType
from voiceops.providers import retell, synthetic
from voiceops.providers.base import WebhookRejected
from voiceops.providers.generic import GenericWebhookProvider
from voiceops.providers.retell import RetellProvider
from voiceops.providers.synthetic import SyntheticProvider

NOW = datetime(2026, 6, 1, 12, 0, tzinfo=UTC)
NOW_MS = int(NOW.timestamp() * 1000)
API_KEY = "test-retell-key"


def retell_body(event: str = "call_ended", **call_overrides: object) -> bytes:
    call = {
        "call_type": "phone_call",
        "from_number": "+12137771234",
        "to_number": "+12137771235",
        "direction": "inbound",
        "call_id": "Jabr9TXYYJHfvl6Syypi88rdAHYHmcq6",
        "agent_id": "oBeDLoLOeuAbiuaMFXRtDOLriTJ5tSxD",
        "call_status": "ended",
        "metadata": {"customer_email": "someone@example.com"},
        "start_timestamp": 1714608475945,
        "end_timestamp": 1714608491736,
        "duration_ms": 15791,
        "disconnection_reason": "user_hangup",
        "transcript": "Agent: hi how are you doing?\nUser: Doing pretty well.",
        "recording_url": "https://example.invalid/recording.wav",
        "latency": {
            "e2e": {
                "p50": 800,
                "p90": 1200,
                "p95": 1500,
                "p99": 2500,
                "max": 2700,
                "min": 500,
                "num": 4,
                "values": [500, 800, 1200, 2700],
            }
        },
        "call_cost": {
            "product_costs": [],
            "total_duration_seconds": 16,
            "total_duration_unit_price": 0.1,
            "combined_cost": 7.0,
        },
    }
    call.update(call_overrides)
    return json.dumps({"event": event, "call": call}).encode()


class TestRetellSignature:
    def provider(self) -> RetellProvider:
        return RetellProvider(api_key=API_KEY)

    def test_valid_signature(self) -> None:
        body = retell_body()
        self.provider().verify({"x-retell-signature": retell.sign(body, API_KEY, NOW_MS)}, body, None, NOW)

    def test_matches_official_sdk_algorithm(self) -> None:
        # retell-sdk: signer(input_str + str(timestamp)) with HMAC-SHA256 hex over the API key.
        import hashlib
        import hmac

        body = retell_body()
        digest = hmac.new(API_KEY.encode(), (body.decode() + str(NOW_MS)).encode(), hashlib.sha256).hexdigest()
        self.provider().verify({"x-retell-signature": f"v={NOW_MS},d={digest}"}, body, None, NOW)

    @pytest.mark.parametrize(
        ("header", "code"),
        [
            (None, "missing_signature"),
            ("garbage", "invalid_signature"),
            (f"v={NOW_MS},d={'0' * 64}", "invalid_signature"),
        ],
    )
    def test_rejects_bad_signatures(self, header: str | None, code: str) -> None:
        headers = {} if header is None else {"x-retell-signature": header}
        with pytest.raises(WebhookRejected) as exc:
            self.provider().verify(headers, retell_body(), None, NOW)
        assert exc.value.status_code == 401
        assert exc.value.code == code

    def test_rejects_tampered_body(self) -> None:
        sig = retell.sign(retell_body(), API_KEY, NOW_MS)
        with pytest.raises(WebhookRejected):
            self.provider().verify({"x-retell-signature": sig}, retell_body(duration_ms=1), None, NOW)

    def test_rejects_stale_timestamp(self) -> None:
        old = NOW - timedelta(minutes=6)
        body = retell_body()
        sig = retell.sign(body, API_KEY, int(old.timestamp() * 1000))
        with pytest.raises(WebhookRejected) as exc:
            self.provider().verify({"x-retell-signature": sig}, body, None, NOW)
        assert exc.value.code == "stale_signature"

    def test_unconfigured_key_is_503(self) -> None:
        with pytest.raises(WebhookRejected) as exc:
            RetellProvider(api_key=None).verify({}, b"{}", None, NOW)
        assert exc.value.status_code == 503

    def test_ip_allowlist(self) -> None:
        p = RetellProvider(api_key=API_KEY, allowed_ips={"100.20.5.228"})
        body = retell_body()
        sig = {"x-retell-signature": retell.sign(body, API_KEY, NOW_MS)}
        p.verify(sig, body, "100.20.5.228", NOW)
        with pytest.raises(WebhookRejected):
            p.verify(sig, body, "203.0.113.9", NOW)


class TestRetellParse:
    def parse(self, body: bytes):
        return RetellProvider(api_key=API_KEY).parse(body, received_at=NOW, correlation_id="cid-1")

    def test_call_ended_normalized_without_pii(self) -> None:
        [ev] = self.parse(retell_body())
        assert ev.event_type is EventType.CALL_ENDED
        assert ev.call_status is CallStatus.ENDED
        assert ev.duration_ms == 15791
        assert ev.provenance["duration_ms"] == "provider"
        assert ev.latency["e2e"].p95 == 1500
        assert ev.latency["e2e"].values == [500, 800, 1200, 2700]
        assert str(ev.cost_cents) == "7.0" and ev.cost_source == "reported"
        assert ev.occurred_at == datetime.fromtimestamp(1714608491.736, UTC)
        dumped = ev.model_dump_json()
        for pii in ("+1213777", "someone@example.com", "transcript", "recording", "how are you"):
            assert pii not in dumped

    def test_dedup_key_is_deterministic_and_event_specific(self) -> None:
        [a] = self.parse(retell_body())
        [b] = self.parse(retell_body())
        [c] = self.parse(retell_body(event="call_analyzed"))
        assert a.dedup_key == b.dedup_key
        assert a.dedup_key != c.dedup_key

    def test_missing_optional_fields(self) -> None:
        body = json.dumps({"event": "call_started", "call": {"call_id": "c1"}}).encode()
        [ev] = self.parse(body)
        assert ev.external_agent_id is None and ev.latency == {} and ev.cost_cents is None
        assert ev.provenance["occurred_at"] == "derived"

    def test_derives_duration_when_absent(self) -> None:
        [ev] = self.parse(retell_body(duration_ms=None))
        assert ev.duration_ms == 1714608491736 - 1714608475945
        assert ev.provenance["duration_ms"] == "derived"

    def test_analysis_fields(self) -> None:
        [ev] = self.parse(
            retell_body(
                event="call_analyzed",
                call_analysis={
                    "call_summary": "secret summary",
                    "in_voicemail": False,
                    "user_sentiment": "Positive",
                    "call_successful": True,
                },
            )
        )
        assert ev.call_successful is True and ev.user_sentiment == "Positive"
        assert "secret summary" not in ev.model_dump_json()

    @pytest.mark.parametrize("event", ["transcript_updated", "transfer_started", "chat_started"])
    def test_non_lifecycle_events_ignored(self, event: str) -> None:
        assert self.parse(retell_body(event=event)) == []

    @pytest.mark.parametrize(
        "body",
        [
            b"not json",
            b"[]",
            b'{"call": {}}',
            b'{"event": "call_ended"}',
            b'{"event": "call_ended", "call": {"call_id": ""}}',
        ],
    )
    def test_malformed(self, body: bytes) -> None:
        with pytest.raises(WebhookRejected) as exc:
            self.parse(body)
        assert exc.value.status_code == 422


def synthetic_body(**overrides: object) -> bytes:
    payload = {
        "schema": "voiceops.event/v1",
        "event_id": "evt_0000000001",
        "event_type": "call_ended",
        "occurred_at": "2026-06-01T11:59:00Z",
        "agent": {"id": "agent_1", "name": "Scheduler"},
        "call": {
            "call_id": "call_1",
            "status": "ended",
            "started_at": "2026-06-01T11:57:00Z",
            "ended_at": "2026-06-01T11:59:00Z",
            "duration_ms": 120000,
            "end_reason": "caller_hangup",
            "end_category": "normal",
            "latency_ms": {"e2e": {"p50": 900, "values": [800, 900, 1000]}},
            "cost": {"amount_cents": "14.0", "source": "estimated", "pricing": "synthetic-v1"},
        },
    }
    payload.update(overrides)
    return json.dumps(payload).encode()


class TestSynthetic:
    def test_round_trip(self) -> None:
        p = SyntheticProvider(secret="s3cret")
        body = synthetic_body()
        p.verify({"x-voiceops-signature": synthetic.sign(body, "s3cret", NOW_MS)}, body, None, NOW)
        [ev] = p.parse(body, received_at=NOW, correlation_id="c")
        assert ev.is_synthetic and ev.cost_source == "estimated"
        assert ev.dedup_key == SyntheticProvider.dedup_key("synthetic", "evt_0000000001")

    def test_wrong_secret(self) -> None:
        body = synthetic_body()
        with pytest.raises(WebhookRejected):
            SyntheticProvider(secret="a").verify(
                {"x-voiceops-signature": synthetic.sign(body, "b", NOW_MS)}, body, None, NOW
            )

    def test_unknown_fields_rejected(self) -> None:
        with pytest.raises(WebhookRejected):
            SyntheticProvider(secret="a").parse(synthetic_body(extra="x"), received_at=NOW, correlation_id="c")

    def test_simulation_directive_dropped_when_disabled(self) -> None:
        body = synthetic_body(simulation={"fault": "permanent"})
        [on] = SyntheticProvider("a", honor_simulation=True).parse(body, received_at=NOW, correlation_id="c")
        [off] = SyntheticProvider("a", honor_simulation=False).parse(body, received_at=NOW, correlation_id="c")
        assert on.simulation is not None and on.simulation.fault == "permanent"
        assert off.simulation is None


class TestGeneric:
    def test_generic_is_not_synthetic_and_ignores_simulation(self) -> None:
        body = synthetic_body(simulation={"fault": "permanent"})
        p = GenericWebhookProvider(secret="k")
        p.verify({"x-voiceops-signature": synthetic.sign(body, "k", NOW_MS)}, body, None, NOW)
        [ev] = p.parse(body, received_at=NOW, correlation_id="c")
        assert ev.provider == "generic"
        assert not ev.is_synthetic
        assert ev.simulation is None
        assert ev.end_category == "normal"
        assert ev.disconnection_reason == "caller_hangup"
        assert ev.cost_source == "estimated"

    def test_unconfigured_secret_is_503(self) -> None:
        with pytest.raises(WebhookRejected) as exc:
            GenericWebhookProvider(secret=None).verify({}, b"{}", None, NOW)
        assert exc.value.status_code == 503

    def test_status_implies_category(self) -> None:
        body = synthetic_body(call={"call_id": "c9", "status": "not_connected", "end_reason": "busy"})
        [ev] = GenericWebhookProvider(secret="k").parse(body, received_at=NOW, correlation_id="c")
        assert ev.end_category == "not_connected"
        assert ev.provenance["end_category"] == "derived"
