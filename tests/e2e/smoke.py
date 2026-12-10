"""End-to-end smoke test against a running stack (docker compose up).

Exercises the real path: signed webhook -> gateway -> queue -> worker -> PostgreSQL -> API,
and the dashboard's backend proxy. Sends events out of order and duplicated, and checks
that exactly one correct call results.

    cd apps/backend && uv run python ../../tests/e2e/smoke.py

Environment: API_URL (default http://127.0.0.1:8000), DASHBOARD_URL (default
http://127.0.0.1:3000; set to "" to skip), SYNTHETIC_WEBHOOK_SECRET (default: the local
development value), SMOKE_TIMEOUT_SECONDS (default 90).
"""

from __future__ import annotations

import json
import os
import sys
import time
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx

from voiceops.config import DEV_SYNTHETIC_SECRET
from voiceops.providers.generic import SCHEMA, sign

API = os.environ.get("API_URL", "http://127.0.0.1:8000").rstrip("/")
DASHBOARD = os.environ.get("DASHBOARD_URL", "http://127.0.0.1:3000").rstrip("/")
SECRET = os.environ.get("SYNTHETIC_WEBHOOK_SECRET", DEV_SYNTHETIC_SECRET)
TIMEOUT = float(os.environ.get("SMOKE_TIMEOUT_SECONDS", "90"))

failures: list[str] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    print(f"  [{'PASS' if ok else 'FAIL'}] {name}{f' - {detail}' if detail and not ok else ''}")
    if not ok:
        failures.append(name)


def event(kind: str, call_id: str, started: datetime, ended: datetime) -> dict[str, Any]:
    call: dict[str, Any] = {
        "call_id": call_id,
        "status": "ongoing" if kind == "call_started" else "ended",
        "call_type": "web_call",
        "direction": "inbound",
        "started_at": started.isoformat(),
    }
    if kind != "call_started":
        call |= {
            "ended_at": ended.isoformat(),
            "duration_ms": int((ended - started).total_seconds() * 1000),
            "end_reason": "caller_hangup",
            "end_category": "normal",
            "latency_ms": {"e2e": {"p50": 900.0, "values": [700.0, 900.0, 1100.0, 1300.0]}},
            "cost": {"amount_cents": 12.5, "source": "reported", "pricing": "e2e-smoke"},
        }
    if kind == "call_analyzed":
        call["analysis"] = {"call_successful": True, "user_sentiment": "Positive"}
    return {
        "schema": SCHEMA,
        "event_id": f"{call_id}:{kind}",
        "event_type": kind,
        "occurred_at": (started if kind == "call_started" else ended).isoformat(),
        "agent": {"id": "agt_sched_01", "name": "Appointment Scheduler"},
        "call": call,
    }


def post(client: httpx.Client, payload: dict[str, Any], secret: str = SECRET) -> int:
    body = json.dumps(payload).encode()
    sig = sign(body, secret, int(time.time() * 1000))
    r = client.post(
        f"{API}/webhooks/synthetic",
        content=body,
        headers={"Content-Type": "application/json", "X-VoiceOps-Signature": sig},
    )
    return r.status_code


def main() -> int:
    call_id = f"e2e_{uuid.uuid4().hex[:16]}"
    ended = datetime.now(UTC).replace(microsecond=0)
    started = ended - timedelta(seconds=95)

    with httpx.Client(timeout=10) as client:
        print("1. Health")
        r = client.get(f"{API}/readyz")
        check("API ready (database and queue reachable)", r.status_code == 200, r.text)

        print("2. Ingestion: out of order, duplicated, and one forged delivery")
        analyzed, ended_ev, started_ev = (
            event(k, call_id, started, ended) for k in ("call_analyzed", "call_ended", "call_started")
        )
        codes = [post(client, analyzed), post(client, ended_ev), post(client, ended_ev), post(client, started_ev)]
        check("four deliveries accepted with 202", codes == [202, 202, 202, 202], str(codes))
        check("forged signature rejected with 401", post(client, started_ev, secret="not-the-secret") == 401)  # noqa: S106

        print("3. Processing: wait for the worker to converge")
        deadline = time.monotonic() + TIMEOUT
        detail: dict[str, Any] | None = None
        while time.monotonic() < deadline:
            since = (started - timedelta(hours=1)).isoformat()
            listing = client.get(f"{API}/api/v1/calls", params={"search": call_id, "from": since})
            items = listing.json().get("items", []) if listing.status_code == 200 else []
            if items:
                d = client.get(f"{API}/api/v1/calls/{items[0]['id']}").json()
                # 3 events plus 1 acknowledged duplicate delivery = 4 attempts.
                if d.get("analyzed") and len(d.get("events", [])) >= 3 and len(d.get("attempts", [])) >= 4:
                    detail = d
                    break
            time.sleep(1)
        check("call processed within timeout", detail is not None, f"{TIMEOUT:.0f}s")
        if detail:
            check("exactly one call row for the call id", len(items) == 1, str(len(items)))
            check("status is ended although call_started arrived last", detail["status"] == "ended", detail["status"])
            check("outcome is successful (analysis applied)", detail["outcome"] == "successful", detail["outcome"])
            check("duplicate delivery stored once", len(detail["events"]) == 3, str(len(detail["events"])))
            check("latency summary recorded", detail["latency_p50_ms"] == 900.0, str(detail["latency_p50_ms"]))
            check("reported cost recorded", detail["cost_cents"] == 12.5 and detail["cost_source"] == "reported")
            outcomes = sorted(a["outcome"] for a in detail["attempts"])
            check("one duplicate attempt acknowledged", outcomes.count("duplicate") == 1, str(outcomes))

        if DASHBOARD:
            print("4. Dashboard proxy")
            try:
                r = client.get(f"{DASHBOARD}/api/backend/overview")
                check("dashboard proxies an allowed read", r.status_code in (200, 401), str(r.status_code))
                r = client.get(f"{DASHBOARD}/api/backend/..%2Fhealthz")
                check("dashboard refuses paths outside the allowlist", r.status_code in (401, 404), str(r.status_code))
                r = client.post(
                    f"{DASHBOARD}/api/backend/simulations/chaos/clear",
                    json={},
                    headers={"Origin": "http://attacker.example"},
                )
                check("dashboard refuses cross-origin mutations", r.status_code in (401, 403), str(r.status_code))
            except httpx.ConnectError:
                check("dashboard reachable", False, DASHBOARD)

    print(f"\n{'FAILED' if failures else 'OK'}: {len(failures)} failure(s)")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
