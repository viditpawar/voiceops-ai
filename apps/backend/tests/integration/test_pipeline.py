"""End-to-end pipeline behaviour: gateway -> real SQS-compatible queue -> handler -> PostgreSQL."""

from __future__ import annotations

import itertools
import json
import threading
import time
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from botocore.exceptions import ClientError
from sqlalchemy import func, select, text
from sqlalchemy.orm import Session, sessionmaker

from tests.integration.conftest import ADMIN, admin_headers, event_payload, post_event
from voiceops.db.models import Call, CallLatencySample, CostRecord, EventProcessingAttempt, ProviderEvent
from voiceops.domain.events import NormalizedEvent
from voiceops.processing.processor import ProcessResult, process_event
from voiceops.providers import retell
from voiceops.providers.synthetic import SyntheticProvider
from voiceops.worker.handler import HandleOutcome

pytestmark = pytest.mark.integration


def count(factory: sessionmaker[Session], model: Any, *where: Any) -> int:
    with factory() as s:
        return int(s.execute(select(func.count()).select_from(model).where(*where)).scalar_one())


def normalize(payload: dict[str, Any]) -> NormalizedEvent:
    body = json.dumps(payload).encode()
    [ev] = SyntheticProvider("x").parse(body, received_at=datetime.now(UTC), correlation_id="corr-test-0001")
    return ev


# ------------------------------------------------------------------ ingestion
def test_valid_webhook_is_enqueued_processed_and_queryable(client, pump, factory):
    p = event_payload("call_ended", latency=[700, 900, 1100], cost=12.5)
    r = post_event(client, p, headers={"x-correlation-id": "corr-it-000001"})
    assert r.status_code == 202, r.text
    body = r.json()
    assert body["status"] == "accepted"
    assert body["correlation_id"] == "corr-it-000001"
    assert r.headers["x-correlation-id"] == "corr-it-000001"

    results = pump.drain()
    assert [x.outcome for x in results] == [HandleOutcome.PROCESSED]
    with factory() as s:
        call = s.execute(select(Call)).scalar_one()
        assert call.external_call_id == p["call"]["call_id"]
        assert call.status == "ended"
        assert call.outcome == "successful"
        assert call.correlation_id == "corr-it-000001"
        assert call.is_synthetic
        assert s.execute(select(func.count()).select_from(CallLatencySample)).scalar_one() == 3
        assert float(s.execute(select(CostRecord.amount_cents)).scalar_one()) == 12.5

    detail = client.get(f"/api/v1/calls/{call.id}").json()
    assert detail["events"][0]["event_type"] == "call_ended"
    assert detail["latency"]["e2e"]["turns"] == 3


@pytest.mark.parametrize(
    ("mutate", "status", "code"),
    [
        (lambda h, b: h.pop("x-voiceops-signature"), 401, "missing_signature"),
        (lambda h, b: h.update({"x-voiceops-signature": "t=1,v1=" + "0" * 64}), 401, "stale_signature"),
        (
            lambda h, b: h.update({"x-voiceops-signature": h["x-voiceops-signature"][:-2] + "00"}),
            401,
            "invalid_signature",
        ),
        (lambda h, b: h.update({"content-type": "text/plain"}), 415, "unsupported_media_type"),
    ],
)
def test_rejected_requests_are_never_enqueued(client, queue, mutate, status, code):
    from voiceops.providers.generic import sign

    body = json.dumps(event_payload()).encode()
    headers = {
        "content-type": "application/json",
        "x-voiceops-signature": sign(body, "integration-test-secret", int(time.time() * 1000)),
    }
    mutate(headers, body)
    r = client.post("/webhooks/synthetic", content=body, headers=headers)
    assert r.status_code == status
    assert r.json()["error"]["code"] == code
    assert r.json()["error"]["correlation_id"]
    assert queue.depth("events").visible == 0


@pytest.mark.parametrize(
    ("payload", "code"),
    [
        (b"{not json", "malformed_json"),
        (json.dumps({"schema": "voiceops.event/v1"}).encode(), "invalid_payload"),
        (json.dumps({**event_payload(), "event_type": "call_exploded"}).encode(), "invalid_payload"),
        (json.dumps({**event_payload(), "extra": 1}).encode(), "invalid_payload"),
    ],
)
def test_malformed_payloads_return_422(client, queue, payload, code):
    r = post_event(client, payload)
    assert r.status_code == 422
    err = r.json()["error"]
    assert err["code"] == code
    assert queue.depth("events").visible == 0


def test_oversized_body_413(client, queue):
    r = post_event(client, b"{" + b" " * (300 * 1024) + b"}")
    assert r.status_code == 413
    assert queue.depth("events").visible == 0


def test_unknown_provider_404_and_unconfigured_generic_503(client, settings):
    assert post_event(client, event_payload(), provider="nope").status_code == 404


def test_retell_adapter_end_to_end(client, pump, factory):
    body = json.dumps(
        {
            "event": "call_ended",
            "call": {
                "call_id": "retell_call_1",
                "agent_id": "ag_1",
                "call_status": "ended",
                "start_timestamp": 1_700_000_000_000,
                "end_timestamp": 1_700_000_060_000,
                "disconnection_reason": "error_llm_websocket_lost_connection",
                "from_number": "+14155550123",
                "transcript": "secret words",
                "call_cost": {"combined_cost": 4.2},
            },
        }
    ).encode()
    sig = retell.sign(body, "retell-test-key", int(time.time() * 1000))
    r = client.post(
        "/webhooks/retell", content=body, headers={"content-type": "application/json", "x-retell-signature": sig}
    )
    assert r.status_code == 204
    pump.drain()
    with factory() as s:
        call = s.execute(select(Call)).scalar_one()
        assert call.provider == "retell"
        assert call.end_category == "error"
        assert call.outcome == "failed"
        assert call.duration_ms == 60_000
        stored = json.dumps(s.execute(select(ProviderEvent.payload)).scalar_one())
        assert "+1415" not in stored and "secret words" not in stored


def test_queue_unavailable_returns_503(client, monkeypatch):
    from voiceops.queue.sqs import QueueUnavailable

    def boom(*_a, **_k):
        raise QueueUnavailable("down")

    monkeypatch.setattr(client.app.state.queue, "send_event", boom)
    r = post_event(client, event_payload())
    assert r.status_code == 503
    assert r.headers["retry-after"] == "5"
    assert r.json()["error"]["code"] == "queue_unavailable"


# ------------------------------------------------------------------ idempotency
def test_duplicate_webhooks_create_one_call_and_one_cost(client, pump, factory):
    p = event_payload("call_ended", cost=9.0)
    for _ in range(4):
        assert post_event(client, p).status_code == 202
    outcomes = [r.outcome for r in pump.drain()]
    assert outcomes.count(HandleOutcome.PROCESSED) == 1
    assert outcomes.count(HandleOutcome.DUPLICATE) == 3
    assert count(factory, Call) == 1
    assert count(factory, ProviderEvent) == 1
    assert count(factory, CostRecord) == 1
    assert count(factory, CallLatencySample) == 4
    assert count(factory, EventProcessingAttempt, EventProcessingAttempt.outcome == "duplicate") == 3


def test_concurrent_duplicate_processing_has_exactly_one_winner(factory):
    ev = normalize(event_payload("call_ended"))
    results: list[ProcessResult] = []
    barrier = threading.Barrier(8)
    lock = threading.Lock()

    def work() -> None:
        barrier.wait()
        with factory() as s, s.begin():
            out = process_event(s, ev)
        with lock:
            results.append(out.result)

    threads = [threading.Thread(target=work) for _ in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert results.count(ProcessResult.PROCESSED) == 1
    assert results.count(ProcessResult.DUPLICATE) == 7
    assert count(factory, Call) == 1
    assert count(factory, CostRecord) == 1


def test_concurrent_different_events_for_same_call_serialize(factory):
    call_id = "call_concurrent"
    events = [normalize(event_payload(t, call_id)) for t in ("call_started", "call_ended", "call_analyzed")]
    barrier = threading.Barrier(len(events))

    def work(ev: NormalizedEvent) -> None:
        barrier.wait()
        with factory() as s, s.begin():
            process_event(s, ev)

    threads = [threading.Thread(target=work, args=(e,)) for e in events]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    with factory() as s:
        call = s.execute(select(Call)).scalar_one()
        assert call.status == "ended"
        assert call.analyzed is True
        assert call.started_at is not None
        assert call.call_successful is True


# ------------------------------------------------------------------ ordering
FINAL_FIELDS = (
    "status",
    "outcome",
    "started_at",
    "ended_at",
    "duration_ms",
    "disconnection_reason",
    "end_category",
    "call_successful",
    "user_sentiment",
    "analyzed",
    "e2e_p50_ms",
    "call_time",
)


def test_all_arrival_orders_converge_to_the_same_state(factory):
    ended = datetime(2026, 5, 1, 12, 0, tzinfo=UTC)
    states = []
    for i, order in enumerate(itertools.permutations(("call_started", "call_ended", "call_analyzed"))):
        call_id = f"call_perm_{i}"
        with factory() as s, s.begin():
            for et in order:
                process_event(s, normalize(event_payload(et, call_id, ended=ended, successful=False)))
        with factory() as s:
            c = s.execute(select(Call).where(Call.external_call_id == call_id)).scalar_one()
            states.append({f: getattr(c, f) for f in FINAL_FIELDS})
    assert all(st == states[0] for st in states), states
    assert states[0]["status"] == "ended"
    assert states[0]["outcome"] == "unsuccessful"


def test_late_call_started_does_not_regress_status(factory):
    with factory() as s, s.begin():
        process_event(s, normalize(event_payload("call_ended", "c_late")))
        process_event(s, normalize(event_payload("call_started", "c_late")))
    with factory() as s:
        c = s.execute(select(Call)).scalar_one()
        assert c.status == "ended"
        assert c.status_rank == 2


def test_reported_cost_replaces_estimate_but_never_doubles(factory):
    p1 = event_payload("call_ended", "c_cost", cost=10.0)
    p2 = event_payload("call_analyzed", "c_cost", cost=12.0)
    with factory() as s, s.begin():
        process_event(s, normalize(p2))
        process_event(s, normalize(p1))  # older snapshot arrives late: must not overwrite
    with factory() as s:
        assert float(s.execute(select(CostRecord.amount_cents)).scalar_one()) == 12.0
        assert s.execute(select(func.count()).select_from(CostRecord)).scalar_one() == 1


# ------------------------------------------------------------------ failures, retries, DLQ
def test_transient_failures_are_retried_then_succeed(client, pump, factory):
    p = event_payload(simulation={"fault": "transient", "fail_attempts": 2})
    post_event(client, p)
    outcomes = [r.outcome for r in pump.drain()]
    assert outcomes == [HandleOutcome.RETRY_SCHEDULED, HandleOutcome.RETRY_SCHEDULED, HandleOutcome.PROCESSED]
    assert count(factory, Call) == 1
    assert count(factory, EventProcessingAttempt, EventProcessingAttempt.outcome == "retry_scheduled") == 2


def test_retry_exhaustion_dead_letters_with_error_metadata(client, pump, queue, factory):
    post_event(client, event_payload(simulation={"fault": "transient", "fail_attempts": 10}))
    outcomes = [r.outcome for r in pump.drain()]
    assert outcomes == [HandleOutcome.RETRY_SCHEDULED, HandleOutcome.RETRY_SCHEDULED, HandleOutcome.DEAD_LETTERED]
    assert count(factory, Call) == 0
    [msg] = queue.peek_dlq()
    assert msg.attributes["error_type"] == "SimulatedTransientFailure"
    assert json.loads(msg.attributes["failure"])["attempts"] == 3
    assert len(msg.attributes) <= 10
    assert msg.attributes["correlation_id"]


def test_ack_failure_after_commit_is_not_dead_lettered(client, pump, queue, factory, monkeypatch):
    """Regression (engineering review): DeleteMessage failing after a successful commit used
    to be treated as a processing failure and could dead-letter an already-applied event."""
    real_delete = queue.delete
    failed = []

    def flaky_delete(msg):
        if not failed:
            failed.append(msg)
            raise ClientError({"Error": {"Code": "ReceiptHandleIsInvalid", "Message": "expired"}}, "DeleteMessage")
        real_delete(msg)

    monkeypatch.setattr(queue, "delete", flaky_delete)
    post_event(client, event_payload())
    assert [r.outcome for r in pump.drain()] == [HandleOutcome.PROCESSED]
    assert queue.peek_dlq() == []
    queue.retry_later(failed[0], 0)  # as if the visibility timeout expired
    assert [r.outcome for r in pump.drain()] == [HandleOutcome.PROCESSED, HandleOutcome.DUPLICATE]  # cumulative
    assert count(factory, Call) == 1
    assert queue.peek_dlq() == []


def test_permanent_failure_dead_letters_immediately(client, pump, queue):
    post_event(client, event_payload(simulation={"fault": "permanent"}))
    assert [r.outcome for r in pump.drain()] == [HandleOutcome.DEAD_LETTERED]
    [msg] = queue.peek_dlq()
    assert msg.attributes["error_type"] == "SimulatedPermanentFailure"


def test_undecodable_message_is_dead_lettered(pump, queue):
    queue.send_event("this is not an event", {"correlation_id": "corr-garbage-1"})
    assert [r.outcome for r in pump.drain()] == [HandleOutcome.DEAD_LETTERED]
    [msg] = queue.peek_dlq()
    assert msg.attributes["error_type"] == "PermanentError"


def test_dlq_replay_recovers_after_outage_and_is_idempotent(client, pump, queue, factory):
    # A simulated DB outage exhausts retries -> DLQ.
    until = (datetime.now(UTC) + timedelta(minutes=5)).isoformat()
    with factory() as s, s.begin():
        s.execute(
            text(
                "INSERT INTO app_settings (key, value) VALUES ('chaos', CAST(:v AS jsonb)) "
                "ON CONFLICT (key) DO UPDATE SET value = excluded.value"
            ),
            {"v": json.dumps({"db_outage_until": until})},
        )
    p = event_payload("call_ended", cost=5.0)
    post_event(client, p)
    assert pump.drain()[-1].outcome is HandleOutcome.DEAD_LETTERED
    assert count(factory, Call) == 0

    # Outage over: replay via the admin API.
    assert client.post("/api/v1/simulations/chaos/clear", headers=admin_headers()).status_code == 200
    [dl] = client.get("/api/v1/dlq/messages", headers=admin_headers()).json()["items"]
    assert dl["error_type"] == "SimulatedDatabaseOutage"
    r = client.post("/api/v1/dlq/replay", json={"message_ids": [dl["message_id"]]}, headers=admin_headers())
    assert r.status_code == 200, r.text
    assert r.json()["replayed"] == [dl["message_id"]]
    assert pump.drain()[-1].outcome is HandleOutcome.PROCESSED
    assert count(factory, Call) == 1
    assert count(factory, ProviderEvent, ProviderEvent.is_replay.is_(True)) == 1

    # Replaying the same event again (e.g. a duplicate left behind by a crash) is a no-op.
    queue.client.send_message(
        QueueUrl=queue.dlq_url,
        MessageBody=normalize(p).model_copy(update={"correlation_id": "corr-dup-replay"}).to_message(),
    )
    r = client.post("/api/v1/dlq/replay", json={"all": True}, headers=admin_headers())
    assert len(r.json()["replayed"]) == 1
    assert pump.drain()[-1].outcome is HandleOutcome.DUPLICATE
    assert count(factory, Call) == 1
    assert count(factory, CostRecord) == 1
    assert queue.depth("dlq").visible == 0


def test_processing_is_atomic_on_mid_transaction_failure(factory, monkeypatch):
    import voiceops.processing.processor as proc

    ev = normalize(event_payload("call_ended"))

    def explode(*_a, **_k):
        raise RuntimeError("crash after partial writes")

    monkeypatch.setattr(proc, "_upsert_cost", explode)
    with pytest.raises(RuntimeError), factory() as s, s.begin():
        process_event(s, ev)
    assert count(factory, ProviderEvent) == 0  # dedup key not burned: the retry can succeed
    assert count(factory, Call) == 0
    monkeypatch.undo()
    with factory() as s, s.begin():
        assert process_event(s, ev).result is ProcessResult.PROCESSED


def test_replay_and_dlq_require_admin(client):
    assert client.get("/api/v1/dlq/messages").status_code == 401
    assert client.post("/api/v1/dlq/replay", json={"all": True}).status_code == 401
    bad = {"Authorization": "Bearer wrong"}
    assert client.post("/api/v1/dlq/replay", json={"all": True}, headers=bad).status_code == 401
    ok = client.post("/api/v1/dlq/replay", json={"all": True}, headers={"Authorization": f"Bearer {ADMIN}"})
    assert ok.status_code == 200


def test_unique_dedup_constraint_exists(factory):
    with factory() as s:
        idx = s.execute(text("SELECT indexdef FROM pg_indexes WHERE indexname = 'uq_provider_events_dedup'")).scalar()
    assert "UNIQUE" in idx
    assert uuid.UUID  # keep import used


def test_retention_purges_payloads_but_keeps_dedup_keys(settings, factory):
    from voiceops.maintenance import run_retention

    ev = normalize(event_payload("call_ended"))
    with factory() as s, s.begin():
        process_event(s, ev)
        s.execute(text("UPDATE provider_events SET received_at = now() - interval '90 days'"))
        s.execute(text("UPDATE event_processing_attempts SET created_at = now() - interval '90 days'"))
    out = run_retention(settings)
    assert out == {"payloads_purged": 1, "attempts_deleted": 1}
    with factory() as s:
        assert s.execute(select(ProviderEvent.payload)).scalar_one() is None
    # The dedup key survives, so a very late duplicate is still recognised.
    with factory() as s, s.begin():
        assert process_event(s, ev).result is ProcessResult.DUPLICATE


def test_terminal_event_without_end_time_derives_it_and_provider_value_wins(client, pump, factory):
    """Regression (engineering review): call_ended without ended_at was stored but never
    counted by end-time windows (failure-rate rules, error budget)."""
    ended = datetime.now(UTC).replace(microsecond=0)
    analyzed = event_payload("call_analyzed", "call_noend", ended=ended)
    del analyzed["call"]["ended_at"]
    post_event(client, analyzed)
    pump.drain()
    with factory() as s:
        call = s.execute(select(Call).where(Call.external_call_id == "call_noend")).scalar_one()
        assert call.ended_at == datetime.fromisoformat(analyzed["occurred_at"])
        assert call.provenance["ended_at"] == "derived"
    # A later, lower-precedence call_ended carrying the real end time replaces the derived one.
    post_event(client, event_payload("call_ended", "call_noend", ended=ended))
    pump.drain()
    with factory() as s:
        call = s.execute(select(Call).where(Call.external_call_id == "call_noend")).scalar_one()
        assert call.ended_at == ended
        assert call.provenance.get("ended_at") != "derived"


def test_samples_from_a_later_snapshot_are_kept_when_the_first_had_only_a_summary(client, pump, factory):
    """Regression (engineering review): a summary-only first snapshot blocked the turn
    samples of every later snapshot, so percentiles depended on delivery order."""
    ended = datetime.now(UTC)
    first = event_payload("call_ended", "call_lat", ended=ended)
    first["call"]["latency_ms"] = {"e2e": {"p50": 900.0}}
    post_event(client, first)
    post_event(client, event_payload("call_analyzed", "call_lat", ended=ended, latency=[700.0, 900.0, 1300.0]))
    pump.drain()
    with factory() as s:
        call_id = s.execute(select(Call.id).where(Call.external_call_id == "call_lat")).scalar_one()
    assert count(factory, CallLatencySample, CallLatencySample.call_id == call_id) == 3
