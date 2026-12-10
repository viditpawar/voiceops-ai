"""Integration fixtures: a real PostgreSQL database (voiceops_test) and a real
SQS-compatible queue (ElasticMQ). Start them with `docker compose up -d postgres elasticmq`.

Override with TEST_DATABASE_URL / TEST_SQS_ENDPOINT_URL (CI uses service containers).
"""

from __future__ import annotations

import json
import os
import random
import time
import uuid
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, text
from sqlalchemy.orm import Session, sessionmaker

from voiceops.config import Settings
from voiceops.db import session as db_session
from voiceops.providers.generic import sign
from voiceops.queue.sqs import SqsQueue
from voiceops.worker.handler import HandleResult, MessageHandler
from voiceops.worker.retry import CircuitBreaker

pytestmark = pytest.mark.integration

DB_URL = os.environ.get("TEST_DATABASE_URL", "postgresql+psycopg://voiceops:voiceops@127.0.0.1:55432/voiceops_test")
SQS_URL = os.environ.get("TEST_SQS_ENDPOINT_URL", "http://127.0.0.1:59324")
SECRET = "integration-test-secret"
ADMIN = "integration-admin-token"
RUN = uuid.uuid4().hex[:8]

TABLES = (
    "notifications, incident_events, incidents, call_latency_samples, cost_records, provider_events, "
    "event_processing_attempts, calls, agents, alert_rules, slo_configs, app_settings, worker_heartbeats, "
    "simulation_runs, replay_runs"
)


def make_settings(**overrides: Any) -> Settings:
    base: dict[str, Any] = {
        "app_env": "test",
        "database_url": DB_URL,
        "sqs_endpoint_url": SQS_URL,
        "sqs_events_queue_name": f"test-events-{RUN}",
        "sqs_dlq_name": f"test-dlq-{RUN}",
        "sqs_create_queues": True,
        "synthetic_webhook_secret": SECRET,
        "generic_webhook_secret": SECRET,
        "admin_api_token": ADMIN,
        "enabled_providers": "synthetic,generic,retell",
        "retell_api_key": "retell-test-key",
        "worker_max_attempts": 3,
        "worker_backoff_base_seconds": 0.0,
        "worker_backoff_min_seconds": 0,
        "worker_visibility_timeout_seconds": 30,
        "worker_wait_time_seconds": 0,
        "simulation_enabled": True,
        "evaluator_enabled": False,
    }
    base.update(overrides)
    return Settings(**base)


@pytest.fixture(scope="session", autouse=True)
def _env() -> None:
    os.environ.setdefault("AWS_ACCESS_KEY_ID", "test")
    os.environ.setdefault("AWS_SECRET_ACCESS_KEY", "test")


@pytest.fixture(scope="session")
def migrated() -> None:
    engine = create_engine(DB_URL)
    with engine.begin() as conn:
        conn.execute(text("DROP SCHEMA public CASCADE; CREATE SCHEMA public"))
    engine.dispose()
    cfg = Config(os.path.join(os.path.dirname(__file__), "..", "..", "alembic.ini"))
    cfg.set_main_option("sqlalchemy.url", DB_URL)
    command.upgrade(cfg, "head")


@pytest.fixture
def settings(migrated: None, monkeypatch: pytest.MonkeyPatch) -> Iterator[Settings]:
    s = make_settings()
    monkeypatch.setattr("voiceops.config.get_settings", lambda: s)
    monkeypatch.setattr("voiceops.db.session.get_settings", lambda: s)
    db_session.reset_engine()
    engine = db_session.get_engine()
    with engine.begin() as conn:
        conn.execute(text(f"TRUNCATE {TABLES} RESTART IDENTITY CASCADE"))
    yield s
    db_session.reset_engine()


@pytest.fixture
def factory(settings: Settings) -> sessionmaker[Session]:
    return db_session.get_session_factory()


@pytest.fixture
def queue(settings: Settings) -> SqsQueue:
    q = SqsQueue(settings)
    q.ensure_queues()
    for url in (q.events_url, q.dlq_url):
        _drain(q, url)
    return q


def _drain(q: SqsQueue, url: str) -> None:
    """Delete everything (PurgeQueue is rate-limited to once per 60 s on SQS)."""
    for _ in range(100):
        msgs = q.client.receive_message(
            QueueUrl=url, MaxNumberOfMessages=10, WaitTimeSeconds=0, VisibilityTimeout=0
        ).get("Messages", [])
        if not msgs:
            attrs = q.client.get_queue_attributes(QueueUrl=url, AttributeNames=["All"])["Attributes"]
            if (
                int(attrs.get("ApproximateNumberOfMessagesNotVisible", 0)) == 0
                and int(attrs.get("ApproximateNumberOfMessagesDelayed", 0)) == 0
            ):
                return
            q.client.purge_queue(QueueUrl=url)
            return
        for m in msgs:
            q.client.delete_message(QueueUrl=url, ReceiptHandle=m["ReceiptHandle"])


@pytest.fixture
def client(settings: Settings, queue: SqsQueue) -> Iterator[TestClient]:
    from voiceops.api.main import create_app

    with TestClient(create_app(settings, queue)) as c:
        yield c


class Pump:
    """Drives the real MessageHandler synchronously (a deterministic stand-in for the worker loop)."""

    def __init__(self, settings: Settings, queue: SqsQueue, factory: sessionmaker[Session]) -> None:
        from voiceops.processing.faults import FaultInjector

        self.queue = queue
        self.handler = MessageHandler(
            settings,
            queue,
            factory,
            FaultInjector(True, factory, ttl_seconds=0),
            CircuitBreaker(threshold=1000),
            "test-worker",
            rng=random.Random(1),
        )
        self.results: list[HandleResult] = []

    def drain(self, timeout: float = 20.0, idle_rounds: int = 3) -> list[HandleResult]:
        deadline = time.monotonic() + timeout
        idle = 0
        while time.monotonic() < deadline and idle < idle_rounds:
            msgs = self.queue.receive(10, 0)
            if not msgs:
                depth = self.queue.depth("events")
                if depth.visible == 0 and depth.in_flight == 0 and depth.delayed == 0:
                    idle += 1
                time.sleep(0.2)
                continue
            idle = 0
            for m in msgs:
                self.results.append(self.handler.handle(m))
        return self.results


@pytest.fixture
def pump(settings: Settings, queue: SqsQueue, factory: sessionmaker[Session]) -> Pump:
    return Pump(settings, queue, factory)


def event_payload(
    event_type: str = "call_ended",
    call_id: str | None = None,
    *,
    event_id: str | None = None,
    agent_id: str = "agent_it",
    status: str | None = None,
    started: datetime | None = None,
    ended: datetime | None = None,
    end_category: str | None = "normal",
    latency: list[float] | None = None,
    cost: float | None = 10.0,
    successful: bool | None = None,
    simulation: dict[str, Any] | None = None,
) -> dict[str, Any]:
    call_id = call_id or f"call_{uuid.uuid4().hex[:12]}"
    ended = ended or datetime.now(UTC)
    started = started or ended - timedelta(seconds=120)
    status = status or ("ongoing" if event_type == "call_started" else "ended")
    call: dict[str, Any] = {
        "call_id": call_id,
        "status": status,
        "started_at": started.isoformat(),
        "call_type": "phone_call",
        "direction": "inbound",
    }
    occurred = started
    if event_type != "call_started":
        occurred = ended
        call.update(
            {
                "ended_at": ended.isoformat(),
                "duration_ms": int((ended - started).total_seconds() * 1000),
                "end_reason": "caller_hangup" if end_category == "normal" else "llm_timeout",
                "end_category": end_category,
            }
        )
        values = latency if latency is not None else [800.0, 900.0, 1000.0, 1100.0]
        if values:
            call["latency_ms"] = {"e2e": {"p50": sorted(values)[len(values) // 2], "values": values}}
        if cost is not None:
            call["cost"] = {"amount_cents": cost, "source": "estimated", "pricing": "test"}
    if event_type == "call_analyzed":
        occurred = ended + timedelta(seconds=5)
        call["analysis"] = {"call_successful": True if successful is None else successful, "user_sentiment": "Positive"}
    p: dict[str, Any] = {
        "schema": "voiceops.event/v1",
        "event_id": event_id or f"evt_{call_id}_{event_type}",
        "event_type": event_type,
        "occurred_at": occurred.isoformat(),
        "agent": {"id": agent_id, "name": f"Agent {agent_id}"},
        "call": call,
    }
    if simulation:
        p["simulation"] = simulation
    return p


def post_event(
    client: TestClient,
    payload: dict[str, Any] | bytes,
    provider: str = "synthetic",
    secret: str = SECRET,
    headers: dict[str, str] | None = None,
) -> Any:
    body = payload if isinstance(payload, bytes) else json.dumps(payload).encode()
    h = {"content-type": "application/json", "x-voiceops-signature": sign(body, secret, int(time.time() * 1000))}
    h.update(headers or {})
    return client.post(f"/webhooks/{provider}", content=body, headers=h)


def admin_headers() -> dict[str, str]:
    return {"Authorization": f"Bearer {ADMIN}", "X-Actor": "tester"}
