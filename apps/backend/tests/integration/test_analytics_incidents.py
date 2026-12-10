"""Analytics, SLO math, incident detection/dedup/cooldown, and admin authorization."""

from __future__ import annotations

import json
import math
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from sqlalchemy import func, select

from tests.integration.conftest import ADMIN, admin_headers, event_payload, make_settings
from voiceops.bootstrap import ensure_defaults
from voiceops.db.models import Incident, IncidentEvent, Notification
from voiceops.incidents.evaluator import IncidentEvaluator
from voiceops.incidents.notifiers import Notifier
from voiceops.processing.processor import process_event
from voiceops.providers.synthetic import SyntheticProvider

pytestmark = pytest.mark.integration


def ingest(factory, payloads: list[dict[str, Any]]) -> None:
    provider = SyntheticProvider("x")
    with factory() as s, s.begin():
        for p in payloads:
            [ev] = provider.parse(json.dumps(p).encode(), received_at=datetime.now(UTC), correlation_id="corr-a-0001")
            process_event(s, ev)


def percentile_cont(values: list[float], p: float) -> float:
    s = sorted(values)
    k = (len(s) - 1) * p
    lo, hi = math.floor(k), math.ceil(k)
    return s[lo] + (s[hi] - s[lo]) * (k - lo)


@pytest.fixture
def dataset(factory):
    now = datetime.now(UTC)
    lat = {
        "c1": [100.0, 200.0, 300.0, 400.0],
        "c2": [500.0, 600.0, 700.0],
        "c3": [800.0, 900.0, 1000.0, 1600.0],
        "c4": [2000.0, 2500.0],
    }
    cost = {"c1": 10.0, "c2": 20.0, "c3": 30.0, "c4": 40.0}
    payloads = []
    for cid, values in lat.items():
        ended = now - timedelta(minutes=5)
        failed = cid == "c4"
        payloads.append(event_payload("call_started", cid, ended=ended))
        payloads.append(
            event_payload(
                "call_ended",
                cid,
                ended=ended,
                latency=values,
                cost=cost[cid],
                end_category="error" if failed else "normal",
            )
        )
        if not failed:
            payloads.append(
                event_payload("call_analyzed", cid, ended=ended, latency=values, cost=cost[cid], successful=True)
            )
    nc = event_payload(
        "call_ended",
        "c5",
        status="not_connected",
        end_category="not_connected",
        cost=None,
        latency=[],
        ended=now - timedelta(minutes=5),
    )
    payloads.append(nc)
    ingest(factory, payloads)
    with factory() as s, s.begin():
        ensure_defaults(s)
    return {"latency": [v for vs in lat.values() for v in vs], "cost": cost}


def test_overview_counts_rates_latency_and_cost(client, dataset):
    o = client.get("/api/v1/overview").json()
    calls = o["calls"]
    assert calls["total"] == 5
    assert calls["successful"] == 3
    assert calls["failed"] == 1
    assert calls["not_connected"] == 1
    assert calls["success_rate"] == pytest.approx(3 / 4)
    assert calls["failure_rate"] == pytest.approx(1 / 4)
    assert calls["avg_duration_ms"] == pytest.approx(120_000)
    values = dataset["latency"]
    lat = o["latency_ms"]
    assert lat["count"] == len(values)
    for key, p in (("p50", 0.5), ("p95", 0.95), ("p99", 0.99)):
        assert lat[key] == pytest.approx(percentile_cont(values, p))
    assert o["cost"]["total_cents"] == pytest.approx(100.0)
    assert o["cost"]["estimated_share"] == 1.0
    assert sum(b["successful"] for b in o["timeseries"]) == 3


def test_call_explorer_filters_pagination_and_search(client, dataset):
    r = client.get("/api/v1/calls", params={"page_size": 2}).json()
    assert r["total"] == 5
    assert r["pages"] == 3
    assert len(r["items"]) == 2
    failed = client.get("/api/v1/calls", params={"outcome": "failed"}).json()
    assert [c["external_call_id"] for c in failed["items"]] == ["c4"]
    assert failed["items"][0]["end_category"] == "error"
    assert client.get("/api/v1/calls", params={"search": "c3"}).json()["total"] == 1
    # LIKE wildcards are escaped: "%" must not match everything.
    assert client.get("/api/v1/calls", params={"search": "%"}).json()["total"] == 0
    assert client.get("/api/v1/calls", params={"outcome": "bogus"}).status_code == 422
    assert client.get("/api/v1/calls/00000000-0000-0000-0000-000000000000").status_code == 404


def test_latency_endpoint_components_and_histogram(client, dataset):
    r = client.get("/api/v1/analytics/latency").json()
    assert sum(b["count"] for b in r["histogram"]) == len(dataset["latency"])
    assert r["percentiles"]["e2e"]["p50"] == pytest.approx(percentile_cont(dataset["latency"], 0.5))


def test_cost_aggregation(client, dataset):
    c = client.get("/api/v1/costs").json()
    assert c["total_cents"] == pytest.approx(100.0)
    assert c["calls_with_cost"] == 4
    assert c["cost_per_call_cents"] == pytest.approx(25.0)
    assert c["billable_minutes"] == pytest.approx(8.0)
    assert c["cost_per_minute_cents"] == pytest.approx(12.5)
    assert c["cost_per_successful_call_cents"] == pytest.approx(100 / 3)
    assert c["estimated_cents"] == pytest.approx(100.0)
    assert c["projection"]["budget_cents"] == 300_000
    assert "not a bill" in c["projection"]["method"]
    assert sum(a["cents"] for a in c["by_agent"]) == pytest.approx(100.0)


def test_slo_and_error_budget_math(client, dataset):
    r = client.get("/api/v1/reliability").json()
    slos = {s["key"]: s for s in r["slos"]}
    success = slos["call-success"]
    assert success["good_events"] == 3
    assert success["valid_events"] == 4
    assert success["sli"] == pytest.approx(0.75)
    assert success["error_budget_events"] == pytest.approx(0.4)
    assert success["error_budget_consumed"] == pytest.approx(2.5)
    assert success["error_budget_remaining"] == pytest.approx(-1.5)
    assert success["burn_rate"]["1h"] == pytest.approx(0.25 / 0.10)
    assert success["breaches"]  # today is below target
    latency = slos["turn-latency"]
    under = sum(1 for v in dataset["latency"] if v <= latency["threshold_ms"])
    assert latency["good_events"] == under
    assert latency["valid_events"] == len(dataset["latency"])
    assert "Valid events" in latency["definition"]


def test_slo_update_requires_admin_and_validates(client, dataset):
    slo = client.get("/api/v1/slos").json()["items"][0]
    assert client.put(f"/api/v1/slos/{slo['id']}", json={"target": 0.99}).status_code == 401
    assert client.put(f"/api/v1/slos/{slo['id']}", json={"target": 1.5}, headers=admin_headers()).status_code == 422
    r = client.put(f"/api/v1/slos/{slo['id']}", json={"target": 0.99}, headers=admin_headers())
    assert r.status_code == 200
    assert r.json()["target"] == 0.99


# ------------------------------------------------------------------ incidents
class FakeNotifier(Notifier):
    channel = "console"

    def __init__(self) -> None:
        self.sent: list[tuple[str, str]] = []

    def send(self, kind: str, incident: dict[str, Any]) -> None:
        self.sent.append((kind, incident["title"]))


def failing_traffic(factory, n: int = 24, failure_every: int = 2) -> None:
    now = datetime.now(UTC)
    payloads = []
    for i in range(n):
        cat = "error" if i % failure_every == 0 else "normal"
        payloads.append(
            event_payload(
                "call_ended", f"inc_{i}", ended=now - timedelta(minutes=2), end_category=cat, agent_id="agent_bad"
            )
        )
    ingest(factory, payloads)


def patch_rule(client, key: str, **changes: Any) -> None:
    rules = {r["key"]: r for r in client.get("/api/v1/alert-rules").json()["items"]}
    r = client.patch(f"/api/v1/alert-rules/{rules[key]['id']}", json=changes, headers=admin_headers())
    assert r.status_code == 200, r.text


def test_incident_lifecycle_dedup_cooldown_and_notifications(client, settings, factory, queue):
    with factory() as s, s.begin():
        ensure_defaults(s)
    failing_traffic(factory)
    notifier = FakeNotifier()
    ev = IncidentEvaluator(settings, factory, queue, notifiers=[notifier])

    stats = ev.tick()
    assert stats["opened"] >= 2  # global + per-agent failure-rate
    with factory() as s:
        titles = set(s.execute(select(Incident.title).where(Incident.status == "open")).scalars())
    assert "Elevated call failure rate" in titles
    assert "Agent failure rate - Agent agent_bad" in titles
    assert ("opened", "Elevated call failure rate") in notifier.sent

    # Second evaluation: still firing, no duplicate incidents or notifications.
    sent_before = len(notifier.sent)
    stats = ev.tick()
    assert stats["opened"] == 0
    assert len(notifier.sent) == sent_before
    with factory() as s:
        assert s.execute(select(func.count()).select_from(Incident)).scalar_one() == len(titles)
        assert s.execute(select(func.count()).select_from(Notification)).scalar_one() == len(titles)

    inc = client.get("/api/v1/incidents", params={"status": "active"}).json()["items"]
    target = next(i for i in inc if i["rule_key"] == "call-failure-rate")
    assert target["investigation_steps"]
    assert target["context"]["affected_agents"] == {"Agent agent_bad": 12}

    # Condition clears -> auto-resolve; then cooldown suppresses an immediate re-open.
    patch_rule(client, "call-failure-rate", threshold=0.9)
    assert ev.tick()["resolved"] >= 1
    patch_rule(client, "call-failure-rate", threshold=0.1)
    stats = ev.tick()
    assert stats["suppressed"] >= 1
    with factory() as s:
        open_ = s.execute(
            select(func.count())
            .select_from(Incident)
            .where(Incident.status != "resolved", Incident.title == "Elevated call failure rate")
        ).scalar_one()
    assert open_ == 0

    # Cooldown 0 -> a new incident opens; history keeps both.
    patch_rule(client, "call-failure-rate", cooldown_minutes=0)
    assert ev.tick()["opened"] == 1
    detail = client.get(f"/api/v1/incidents/{target['id']}").json()
    kinds = [e["kind"] for e in detail["timeline"]]
    assert kinds[0] == "opened"
    assert "auto_resolved" in kinds
    assert "notification_sent" in kinds


def test_incident_ack_resolve_transitions_and_auth(client, settings, factory, queue):
    with factory() as s, s.begin():
        ensure_defaults(s)
    failing_traffic(factory)
    IncidentEvaluator(settings, factory, queue, notifiers=[]).tick()
    inc_id = client.get("/api/v1/incidents", params={"status": "open"}).json()["items"][0]["id"]

    assert client.post(f"/api/v1/incidents/{inc_id}/acknowledge", json={}).status_code == 401
    r = client.post(f"/api/v1/incidents/{inc_id}/acknowledge", json={"note": "looking"}, headers=admin_headers())
    assert r.status_code == 200
    assert r.json()["acknowledged_by"] == "tester"
    assert client.post(f"/api/v1/incidents/{inc_id}/acknowledge", json={}, headers=admin_headers()).status_code == 409
    assert (
        client.post(f"/api/v1/incidents/{inc_id}/resolve", json={"note": ""}, headers=admin_headers()).status_code
        == 422
    )
    r = client.post(f"/api/v1/incidents/{inc_id}/resolve", json={"note": "rolled back"}, headers=admin_headers())
    assert r.json()["status"] == "resolved"
    with factory() as s:
        kinds = s.execute(select(IncidentEvent.kind).where(IncidentEvent.incident_id == inc_id)).scalars().all()
    assert kinds == ["opened", "acknowledged", "resolved"]


def test_dlq_depth_rule_opens_and_auto_resolves(client, settings, factory, queue):
    with factory() as s, s.begin():
        ensure_defaults(s)
    ev = IncidentEvaluator(settings, factory, queue, notifiers=[])
    queue.client.send_message(QueueUrl=queue.dlq_url, MessageBody="{}")
    ev.tick()
    with factory() as s:
        assert s.execute(select(Incident.status).where(Incident.metric == "dlq_depth")).scalar_one() == "open"
    msgs = queue.client.receive_message(QueueUrl=queue.dlq_url, MaxNumberOfMessages=10, VisibilityTimeout=30)
    for m in msgs["Messages"]:
        queue.client.delete_message(QueueUrl=queue.dlq_url, ReceiptHandle=m["ReceiptHandle"])
    ev.tick()
    with factory() as s:
        assert s.execute(select(Incident.status).where(Incident.metric == "dlq_depth")).scalar_one() == "resolved"


def test_evaluator_lock_allows_one_concurrent_evaluator(settings, factory, queue):
    """Two evaluators ticking at once: the advisory xact lock lets only one evaluate."""
    from voiceops.incidents.evaluator import EVALUATOR_LOCK_ID

    with factory() as s, s.begin():
        ensure_defaults(s)
    failing_traffic(factory)
    with factory() as holder, holder.begin():
        assert holder.execute(select(func.pg_try_advisory_xact_lock(EVALUATOR_LOCK_ID))).scalar_one()
        assert IncidentEvaluator(settings, factory, queue, notifiers=[]).tick()["opened"] == 0
    assert IncidentEvaluator(settings, factory, queue, notifiers=[]).tick()["opened"] >= 1


# ------------------------------------------------------------------ authorization & environment
ADMIN_ROUTES = [
    ("put", "/api/v1/settings/budget", {"monthly_budget_cents": 100}),
    ("post", "/api/v1/simulations", {"scenario": "normal_traffic", "params": {"calls": 1}}),
    ("post", "/api/v1/simulations/chaos/clear", None),
    ("get", "/api/v1/dlq/messages", None),
    ("post", "/api/v1/dlq/replay", {"all": True}),
]


@pytest.mark.parametrize(("method", "path", "body"), ADMIN_ROUTES)
def test_admin_routes_reject_missing_token(client, method, path, body):
    r = getattr(client, method)(path, **({"json": body} if body is not None else {}))
    assert r.status_code == 401
    assert r.json()["error"]["code"] == "unauthorized"
    assert r.headers["www-authenticate"] == "Bearer"


def test_read_token_when_configured(queue, monkeypatch):
    from fastapi.testclient import TestClient

    from voiceops.api.main import create_app

    s = make_settings(read_api_token="reader-token")
    with TestClient(create_app(s, queue)) as c:
        assert c.get("/api/v1/overview").status_code == 401
        assert c.get("/api/v1/overview", headers={"Authorization": "Bearer reader-token"}).status_code == 200
        assert c.get("/api/v1/overview", headers={"Authorization": f"Bearer {ADMIN}"}).status_code == 200
        assert c.get("/healthz").status_code == 200


def test_simulation_lab_disabled_in_production(queue):
    from fastapi.testclient import TestClient

    from voiceops.api.main import create_app

    s = make_settings(
        app_env="production",
        simulation_enabled=None,
        admin_api_token="p" * 40,
        read_api_token="r" * 40,
        synthetic_webhook_secret="s" * 40,
    )
    assert s.simulation_allowed is False
    with TestClient(create_app(s, queue)) as c:
        r = c.post(
            "/api/v1/simulations", json={"scenario": "normal_traffic"}, headers={"Authorization": f"Bearer {'p' * 40}"}
        )
        assert r.status_code == 404
        assert r.json()["error"]["code"] == "simulation_disabled"


def test_budget_update_and_metrics_exposition(client, dataset):
    r = client.put("/api/v1/settings/budget", json={"monthly_budget_cents": 12345}, headers=admin_headers())
    assert r.json()["monthly_budget_cents"] == 12345
    assert client.get("/api/v1/costs").json()["projection"]["budget_cents"] == 12345
    client.post("/webhooks/synthetic", content=b"{}", headers={"content-type": "application/json"})
    text = client.get("/metrics").text
    assert 'voiceops_webhooks_total{provider="synthetic",result="missing_signature"}' in text
    assert 'route="/webhooks/{provider}"' in text


def test_readiness_and_meta(client, dataset):
    r = client.get("/readyz")
    assert r.status_code == 200
    assert r.json()["checks"] == {"database": "ok", "queue": "ok"}
    meta = client.get("/api/v1/meta").json()
    assert meta["data"]["has_synthetic_data"] is True
    assert meta["simulation_enabled"] is True


def test_agents_and_processing_stats(client, dataset, pump):
    agents = client.get("/api/v1/agents").json()["items"]
    [a] = agents
    assert a["calls"] == 5
    assert a["successful"] == 3
    assert a["failure_rate"] == pytest.approx(0.25)
    assert a["cost_cents"] == pytest.approx(100.0)
    assert a["latency_p95_ms"] is not None
    stats = client.get("/api/v1/processing/stats").json()
    assert stats["queue"]["available"] is True
    assert stats["totals"]["processed"] >= 0
    assert "workers" in stats
