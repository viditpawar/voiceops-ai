"""Failure simulation lab scenarios.

Each scenario builds a list of signed (or deliberately broken) webhook deliveries and,
optionally, a time-boxed chaos window that the worker reads. Nothing here touches live
provider accounts or cloud resources: traffic is synthetic and goes to the local gateway.
"""

from __future__ import annotations

import random
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any

from voiceops.simulator.client import Delivery
from voiceops.simulator.generator import AGENTS_BY_ID, TrafficGenerator


@dataclass(slots=True)
class ScenarioPlan:
    deliveries: list[Delivery]
    chaos: dict[str, Any] | None = None
    expectations: list[str] = field(default_factory=list)


@dataclass(frozen=True, slots=True)
class Param:
    name: str
    type: str
    default: Any
    min: float | None = None
    max: float | None = None
    description: str = ""


@dataclass(frozen=True, slots=True)
class Scenario:
    key: str
    title: str
    description: str
    params: tuple[Param, ...]
    build: Callable[[TrafficGenerator, dict[str, Any], datetime, str], ScenarioPlan]
    category: str = "traffic"


def _spread(
    gen: TrafficGenerator,
    n: int,
    seconds: float,
    now: datetime,
    run_id: str,
    *,
    agent_id: str | None = None,
    latency_multiplier: float = 1.0,
    error_rate: float | None = None,
    simulation: dict[str, Any] | None = None,
) -> list[Delivery]:
    out: list[Delivery] = []
    agent = AGENTS_BY_ID.get(agent_id) if agent_id else None
    for i in range(n):
        offset = gen.rng.uniform(0, seconds) if seconds > 0 else 0.0
        plan = gen.plan_call(
            now + timedelta(seconds=offset), agent, latency_multiplier=latency_multiplier, error_rate=error_rate
        )
        events = gen.events(plan, simulation={"scenario": run_id, **(simulation or {})} if simulation else None)
        for j, ev in enumerate(events):
            out.append(Delivery(payload=ev, correlation_id=f"sim-{run_id[:8]}-{i:05d}-{j}", at=offset + j * 0.05))
    return out


def _normal(gen: TrafficGenerator, p: dict[str, Any], now: datetime, run_id: str) -> ScenarioPlan:
    return ScenarioPlan(
        _spread(gen, p["calls"], p["duration_seconds"], now, run_id),
        expectations=["Calls appear on Overview and Calls pages", "No retries or DLQ messages"],
    )


def _spike(gen: TrafficGenerator, p: dict[str, Any], now: datetime, run_id: str) -> ScenarioPlan:
    return ScenarioPlan(
        _spread(gen, p["calls"], p["duration_seconds"], now, run_id),
        expectations=[
            "Queue depth rises on the Event processing page, then drains",
            "Event end-to-end latency increases during the spike",
        ],
    )


def _duplicates(gen: TrafficGenerator, p: dict[str, Any], now: datetime, run_id: str) -> ScenarioPlan:
    base = _spread(gen, p["calls"], p["duration_seconds"], now, run_id)
    out: list[Delivery] = []
    for d in base:
        for k in range(p["duplicate_factor"]):
            # Some copies are sent concurrently (same instant), some later, like provider retries.
            out.append(
                Delivery(
                    payload=d.payload,
                    correlation_id=f"{d.correlation_id}-dup{k}",
                    at=d.at + (0 if k % 2 == 0 else gen.rng.uniform(0.5, 3)),
                )
            )
    return ScenarioPlan(
        out,
        expectations=[
            f"{len(base)} unique events are processed once; the rest are acknowledged as duplicates",
            "Call and cost counts increase by the number of unique calls only",
        ],
    )


def _out_of_order(gen: TrafficGenerator, p: dict[str, Any], now: datetime, run_id: str) -> ScenarioPlan:
    out: list[Delivery] = []
    for i in range(p["calls"]):
        plan = gen.plan_call(now + timedelta(seconds=gen.rng.uniform(0, p["duration_seconds"])))
        events = gen.events(plan)
        gen.rng.shuffle(events)
        if len(events) > 1 and events[0]["event_type"] == "call_started":
            events.reverse()
        base_at = gen.rng.uniform(0, p["duration_seconds"])
        for j, ev in enumerate(events):
            out.append(
                Delivery(
                    payload=ev,
                    correlation_id=f"sim-{run_id[:8]}-ooo-{i:04d}-{j}",
                    at=base_at + j * gen.rng.uniform(0.2, 1.0),
                )
            )
    return ScenarioPlan(
        out,
        expectations=[
            "Final call state is identical to in-order delivery (status never regresses)",
            "Late call_started events only fill missing fields",
        ],
    )


def _malformed(gen: TrafficGenerator, p: dict[str, Any], now: datetime, run_id: str) -> ScenarioPlan:
    valid = gen.events(gen.plan_call(now))[1]
    missing_call_id = {**valid, "call": {k: v for k, v in valid["call"].items() if k != "call_id"}}
    variants = [
        Delivery(raw=b'{"schema": "voiceops.event/v1", "event_type": ', signature="valid"),
        Delivery(payload=missing_call_id),
        Delivery(payload={**valid, "event_type": "call_exploded"}),
        Delivery(payload={**valid, "unexpected_field": True}),
        Delivery(payload=valid, signature="invalid"),
        Delivery(payload=valid, signature="missing"),
        Delivery(payload=valid, signature="stale"),
        Delivery(raw=b"x" * (300 * 1024)),
        Delivery(payload=valid, content_type="text/plain"),
    ]
    out = []
    for i in range(p["count"]):
        v = variants[i % len(variants)]
        out.append(
            Delivery(
                payload=v.payload,
                raw=v.raw,
                signature=v.signature,
                content_type=v.content_type,
                correlation_id=f"sim-{run_id[:8]}-bad-{i:04d}",
                at=i * 0.05,
            )
        )
    return ScenarioPlan(
        out,
        expectations=[
            "Every request is rejected at the gateway with 400/401/413/415/422 and a structured error",
            "Nothing is enqueued: no calls, no retries, no DLQ messages",
        ],
    )


def _latency(gen: TrafficGenerator, p: dict[str, Any], now: datetime, run_id: str) -> ScenarioPlan:
    return ScenarioPlan(
        _spread(
            gen,
            p["calls"],
            p["duration_seconds"],
            now,
            run_id,
            agent_id=p.get("agent_id"),
            latency_multiplier=p["latency_multiplier"],
        ),
        expectations=[
            "Turn latency p95 rises on Overview and Reliability",
            "Latency SLO error budget burns; 'High turn latency (p95)' incident opens on the next evaluation",
        ],
    )


def _errors(gen: TrafficGenerator, p: dict[str, Any], now: datetime, run_id: str) -> ScenarioPlan:
    return ScenarioPlan(
        _spread(
            gen, p["calls"], p["duration_seconds"], now, run_id, agent_id=p.get("agent_id"), error_rate=p["error_rate"]
        ),
        expectations=[
            "Failure rate rises; call success SLO burns error budget",
            "Failure-rate and fast-burn incidents open, deduplicated per rule and scope",
        ],
    )


def _transient(gen: TrafficGenerator, p: dict[str, Any], now: datetime, run_id: str) -> ScenarioPlan:
    return ScenarioPlan(
        _spread(
            gen,
            p["calls"],
            p["duration_seconds"],
            now,
            run_id,
            simulation={"fault": "transient", "fail_attempts": p["fail_attempts"]},
        ),
        expectations=[
            f"Each event fails {p['fail_attempts']} time(s), is retried with backoff + jitter, then succeeds",
            "Retry count rises on the Event processing page; nothing reaches the DLQ (if fail_attempts < max attempts)",
        ],
    )


def _permanent(gen: TrafficGenerator, p: dict[str, Any], now: datetime, run_id: str) -> ScenarioPlan:
    out = []
    for i in range(p["count"]):
        plan = gen.plan_call(now)
        ev = gen.events(plan, simulation={"scenario": run_id, "fault": "permanent"})[0]
        out.append(Delivery(payload=ev, correlation_id=f"sim-{run_id[:8]}-poison-{i:04d}", at=i * 0.1))
    return ScenarioPlan(
        out,
        expectations=[
            "Poison messages are dead-lettered on the first attempt (no pointless retries)",
            "DLQ depth rises; 'Events in dead-letter queue' incident opens",
            "Replay from the DLQ: they fail again (fault is in the payload) - inspect, then discard or fix",
        ],
    )


def _worker_failures(gen: TrafficGenerator, p: dict[str, Any], now: datetime, run_id: str) -> ScenarioPlan:
    until = now + timedelta(seconds=p["duration_seconds"])
    return ScenarioPlan(
        _spread(gen, p["calls"], p["duration_seconds"], now, run_id),
        chaos={"worker_failure_rate": p["failure_rate"], "worker_failure_until": until.isoformat()},
        expectations=[
            "A share of processing attempts fail and are retried",
            "All events are eventually processed after the window closes",
        ],
    )


def _db_outage(gen: TrafficGenerator, p: dict[str, Any], now: datetime, run_id: str) -> ScenarioPlan:
    until = now + timedelta(seconds=p["duration_seconds"])
    return ScenarioPlan(
        _spread(gen, p["calls"], p["duration_seconds"] + 10, now, run_id),
        chaos={"db_outage_until": until.isoformat()},
        expectations=[
            "Gateway keeps accepting webhooks (the queue decouples ingestion from the database)",
            "Worker circuit breaker opens and pauses polling; queue backlog grows instead of burning retries",
            "After the outage the breaker half-opens, then closes, and the backlog drains",
        ],
    )


def _slow_processing(gen: TrafficGenerator, p: dict[str, Any], now: datetime, run_id: str) -> ScenarioPlan:
    until = now + timedelta(seconds=p["duration_seconds"])
    return ScenarioPlan(
        _spread(gen, p["calls"], p["duration_seconds"], now, run_id),
        chaos={"processing_delay_ms": p["delay_ms"], "processing_delay_until": until.isoformat()},
        expectations=[
            "Worker throughput drops and queue backlog grows",
            "Event end-to-end latency rises; backlog drains after the window",
        ],
    )


AGENT_PARAM = Param("agent_id", "agent", None, description="Limit to one agent (optional)")
SCENARIOS: dict[str, Scenario] = {
    s.key: s
    for s in (
        Scenario(
            "normal_traffic",
            "Normal traffic",
            "Steady, healthy call traffic.",
            (Param("calls", "int", 60, 1, 2000), Param("duration_seconds", "int", 60, 0, 600)),
            _normal,
        ),
        Scenario(
            "traffic_spike",
            "Traffic spike",
            "A burst of calls in a short window.",
            (Param("calls", "int", 400, 10, 2000), Param("duration_seconds", "int", 10, 0, 120)),
            _spike,
        ),
        Scenario(
            "duplicate_events",
            "Duplicate webhooks",
            "Each event delivered several times, partly concurrently.",
            (
                Param("calls", "int", 25, 1, 500),
                Param("duplicate_factor", "int", 3, 2, 10),
                Param("duration_seconds", "int", 10, 0, 120),
            ),
            _duplicates,
            "delivery",
        ),
        Scenario(
            "out_of_order_events",
            "Out-of-order webhooks",
            "Lifecycle events arrive reversed or shuffled.",
            (Param("calls", "int", 25, 1, 500), Param("duration_seconds", "int", 10, 0, 120)),
            _out_of_order,
            "delivery",
        ),
        Scenario(
            "malformed_payloads",
            "Malformed payloads",
            "Invalid JSON, schema violations, bad/stale signatures, oversized bodies, wrong content type.",
            (Param("count", "int", 27, 1, 500),),
            _malformed,
            "delivery",
        ),
        Scenario(
            "latency_degradation",
            "Elevated voice latency",
            "Turn latency multiplied for new calls.",
            (
                Param("calls", "int", 150, 10, 2000),
                Param("latency_multiplier", "float", 2.8, 1.0, 10.0),
                Param("duration_seconds", "int", 45, 0, 600),
                AGENT_PARAM,
            ),
            _latency,
            "quality",
        ),
        Scenario(
            "error_spike",
            "Call failure spike",
            "Platform errors (LLM timeouts, media loss) end calls.",
            (
                Param("calls", "int", 120, 10, 2000),
                Param("error_rate", "float", 0.4, 0.0, 1.0),
                Param("duration_seconds", "int", 45, 0, 600),
                AGENT_PARAM,
            ),
            _errors,
            "quality",
        ),
        Scenario(
            "transient_worker_failures",
            "Transient processing failures",
            "Events fail N times, then succeed.",
            (
                Param("calls", "int", 20, 1, 500),
                Param("fail_attempts", "int", 2, 1, 10),
                Param("duration_seconds", "int", 5, 0, 120),
            ),
            _transient,
            "processing",
        ),
        Scenario(
            "permanent_failures",
            "Permanent failures (poison messages)",
            "Events that can never be processed.",
            (Param("count", "int", 5, 1, 100),),
            _permanent,
            "processing",
        ),
        Scenario(
            "worker_failure_window",
            "Worker failure window",
            "Random worker failures for a time window.",
            (
                Param("calls", "int", 60, 1, 2000),
                Param("failure_rate", "float", 0.5, 0.0, 1.0),
                Param("duration_seconds", "int", 45, 5, 600),
            ),
            _worker_failures,
            "processing",
        ),
        Scenario(
            "database_outage",
            "Database connectivity interruption",
            "Simulated: the worker cannot reach the "
            "database for a time window. (For a real outage, stop the postgres container.)",
            (Param("calls", "int", 60, 1, 2000), Param("duration_seconds", "int", 40, 5, 300)),
            _db_outage,
            "processing",
        ),
        Scenario(
            "slow_processing",
            "Slow processing",
            "Each event takes longer to process.",
            (
                Param("calls", "int", 120, 1, 2000),
                Param("delay_ms", "int", 800, 10, 10_000),
                Param("duration_seconds", "int", 45, 5, 600),
            ),
            _slow_processing,
            "processing",
        ),
    )
}


def validate_params(scenario: Scenario, raw: dict[str, Any], max_calls: int) -> dict[str, Any]:
    out: dict[str, Any] = {}
    allowed = {p.name for p in scenario.params}
    unknown = set(raw) - allowed
    if unknown:
        raise ValueError(f"Unknown parameters: {sorted(unknown)}")
    for prm in scenario.params:
        value = raw.get(prm.name, prm.default)
        if prm.type == "agent":
            if value is not None and value not in AGENTS_BY_ID:
                raise ValueError(f"Unknown agent_id {value!r}; choose one of {sorted(AGENTS_BY_ID)}")
        elif prm.type == "int":
            value = int(value)
        elif prm.type == "float":
            value = float(value)
        if prm.type in ("int", "float") and (
            (prm.min is not None and value < prm.min) or (prm.max is not None and value > prm.max)
        ):
            raise ValueError(f"{prm.name} must be between {prm.min} and {prm.max}")
        out[prm.name] = value
    for key in ("calls", "count"):
        if out.get(key, 0) > max_calls:
            raise ValueError(f"{key} exceeds SIMULATION_MAX_CALLS ({max_calls})")
    return out


def build_plan(key: str, params: dict[str, Any], run_id: str, seed: int | None = None) -> ScenarioPlan:
    scenario = SCENARIOS[key]
    gen = TrafficGenerator(
        seed=seed if seed is not None else random.SystemRandom().randint(0, 2**31), namespace=f"lab{run_id[:6]}"
    )
    return scenario.build(gen, params, datetime.now(UTC), run_id)
