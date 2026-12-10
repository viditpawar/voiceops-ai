"""Deterministic synthetic Voice AI traffic.

Everything is fictional: agents, calls, latencies, outcomes and prices. A given seed
always produces byte-identical events (including IDs), so re-running a backfill is a
no-op for the pipeline (every event is a duplicate) - a useful idempotency demo.

Payloads use the open ``voiceops.event/v1`` format (see providers/generic.py).
"""

from __future__ import annotations

import math
import random
import uuid
from collections.abc import Iterator
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any

PRICING_LABEL = "synthetic-v1"
# Fictional pricing for demo cost analytics: 7.0 cents per connected minute + 0.12 cents per LLM turn.
PRICE_PER_MINUTE_CENTS = 7.0
PRICE_PER_TURN_CENTS = 0.12


@dataclass(frozen=True, slots=True)
class AgentProfile:
    id: str
    name: str
    weight: float
    success_rate: float  # of connected, non-error calls
    error_rate: float
    not_connected_rate: float
    latency_median_ms: float
    latency_sigma: float
    duration_median_s: float
    direction: str


AGENTS: tuple[AgentProfile, ...] = (
    AgentProfile("agt_sched_01", "Appointment Scheduler", 0.30, 0.965, 0.008, 0.05, 780, 0.28, 140, "inbound"),
    AgentProfile("agt_billing_02", "Billing Support", 0.22, 0.93, 0.012, 0.03, 880, 0.30, 260, "inbound"),
    AgentProfile("agt_orders_03", "Order Status", 0.20, 0.97, 0.006, 0.02, 720, 0.26, 95, "inbound"),
    AgentProfile("agt_leads_04", "Lead Qualifier", 0.18, 0.90, 0.010, 0.22, 820, 0.29, 180, "outbound"),
    AgentProfile("agt_triage_05", "After-hours Triage", 0.10, 0.94, 0.014, 0.04, 930, 0.31, 210, "inbound"),
)
AGENTS_BY_ID = {a.id: a for a in AGENTS}

NORMAL_REASONS = (
    ("caller_hangup", 0.62),
    ("agent_hangup", 0.25),
    ("call_transferred", 0.07),
    ("voicemail_detected", 0.04),
    ("inactivity_timeout", 0.02),
)
NOT_CONNECTED_REASONS = (("no_answer", 0.6), ("busy", 0.25), ("dial_failed", 0.15))
ERROR_REASONS = (
    ("llm_timeout", 0.35),
    ("llm_connection_lost", 0.25),
    ("media_stream_lost", 0.15),
    ("asr_error", 0.1),
    ("tts_error", 0.1),
    ("concurrency_limit_reached", 0.05),
)
HOUR_WEIGHTS = (
    0.15,
    0.1,
    0.08,
    0.08,
    0.1,
    0.2,
    0.4,
    0.7,
    1.0,
    1.2,
    1.3,
    1.3,
    1.25,
    1.3,
    1.3,
    1.25,
    1.15,
    1.0,
    0.85,
    0.7,
    0.55,
    0.45,
    0.3,
    0.2,
)


@dataclass(slots=True)
class Degradation:
    """A historical or scenario-level degradation applied to calls in a time window."""

    start: datetime
    end: datetime
    agent_id: str | None = None
    latency_multiplier: float = 1.0
    error_rate: float | None = None

    def applies(self, agent_id: str, at: datetime) -> bool:
        return self.start <= at < self.end and (self.agent_id is None or self.agent_id == agent_id)


@dataclass(slots=True)
class CallPlan:
    call_id: str
    agent: AgentProfile
    started_at: datetime
    ended_at: datetime
    duration_ms: int
    status: str  # ended | not_connected | error
    end_reason: str
    end_category: str
    successful: bool | None
    sentiment: str | None
    e2e: list[float] = field(default_factory=list)
    llm: list[float] = field(default_factory=list)
    tts: list[float] = field(default_factory=list)
    cost_cents: float | None = None

    @property
    def connected(self) -> bool:
        return self.status != "not_connected"


def _pick(rng: random.Random, options: tuple[tuple[str, float], ...]) -> str:
    return rng.choices([o for o, _ in options], weights=[w for _, w in options], k=1)[0]


def _summary(values: list[float]) -> dict[str, Any]:
    if not values:
        return {}
    s = sorted(values)

    def pct(p: float) -> float:
        k = (len(s) - 1) * p
        lo, hi = math.floor(k), math.ceil(k)
        return round(s[lo] + (s[hi] - s[lo]) * (k - lo), 1)

    return {
        "p50": pct(0.5),
        "p90": pct(0.9),
        "p95": pct(0.95),
        "p99": pct(0.99),
        "min": s[0],
        "max": s[-1],
        "num": len(s),
        "values": [round(v, 1) for v in values],
    }


class TrafficGenerator:
    def __init__(self, seed: int = 42, namespace: str = "sim") -> None:
        self.rng = random.Random(seed)
        self.namespace = namespace

    def _uuid(self) -> str:
        return str(uuid.UUID(int=self.rng.getrandbits(128), version=4))

    def pick_agent(self, agent_id: str | None = None) -> AgentProfile:
        if agent_id:
            return AGENTS_BY_ID[agent_id]
        return self.rng.choices(AGENTS, weights=[a.weight for a in AGENTS], k=1)[0]

    def plan_call(
        self,
        ended_at: datetime,
        agent: AgentProfile | None = None,
        *,
        latency_multiplier: float = 1.0,
        error_rate: float | None = None,
    ) -> CallPlan:
        rng = self.rng
        agent = agent or self.pick_agent()
        call_id = f"{self.namespace}_{self._uuid()}"
        err = agent.error_rate if error_rate is None else error_rate
        roll = rng.random()
        if roll < agent.not_connected_rate:
            reason = _pick(rng, NOT_CONNECTED_REASONS)
            return CallPlan(call_id, agent, ended_at, ended_at, 0, "not_connected", reason, "not_connected", None, None)

        duration_s = max(8.0, rng.lognormvariate(math.log(agent.duration_median_s), 0.55))
        is_error = rng.random() < err
        if is_error:
            duration_s *= rng.uniform(0.1, 0.6)  # errors cut calls short
        duration_ms = int(min(duration_s, 3600) * 1000)
        started_at = ended_at - timedelta(milliseconds=duration_ms)
        turns = max(2, min(120, int(duration_s / rng.uniform(7, 11))))
        median = agent.latency_median_ms * latency_multiplier
        e2e, llm, tts = [], [], []
        for _ in range(turns):
            v = rng.lognormvariate(math.log(median), agent.latency_sigma)
            # Occasional long tail (tool calls, cold LLM cache).
            if rng.random() < 0.03:
                v *= rng.uniform(1.8, 3.0)
            v = min(v, 15_000.0)
            e2e.append(v)
            llm.append(v * rng.uniform(0.45, 0.62))
            tts.append(v * rng.uniform(0.15, 0.25))
        if is_error:
            status, reason, category, successful = "ended", _pick(rng, ERROR_REASONS), "error", False
        else:
            # Slow calls are more likely to be judged unsuccessful.
            p95 = sorted(e2e)[int(0.95 * (len(e2e) - 1))]
            penalty = 0.12 if p95 > 2500 else 0.0
            successful = rng.random() < max(0.0, agent.success_rate - penalty)
            status, reason, category = "ended", _pick(rng, NORMAL_REASONS), "normal"
        sentiment = rng.choices(
            ("Positive", "Neutral", "Negative"), weights=(0.55, 0.35, 0.10) if successful else (0.1, 0.4, 0.5), k=1
        )[0]
        cost = round(duration_ms / 60000 * PRICE_PER_MINUTE_CENTS + turns * PRICE_PER_TURN_CENTS, 4)
        return CallPlan(
            call_id,
            agent,
            started_at,
            ended_at,
            duration_ms,
            status,
            reason,
            category,
            successful,
            sentiment,
            e2e,
            llm,
            tts,
            cost,
        )

    def events(
        self, plan: CallPlan, *, now: datetime | None = None, simulation: dict[str, Any] | None = None
    ) -> list[dict[str, Any]]:
        """Lifecycle payloads in natural order: started (connected calls only), ended, analyzed."""
        agent = {"id": plan.agent.id, "name": plan.agent.name}
        base_call: dict[str, Any] = {
            "call_id": plan.call_id,
            "call_type": "phone_call",
            "direction": plan.agent.direction,
        }
        out: list[dict[str, Any]] = []

        def payload(event_type: str, occurred_at: datetime, call: dict[str, Any]) -> dict[str, Any]:
            if now is not None and occurred_at > now:
                occurred_at = now
            p: dict[str, Any] = {
                "schema": "voiceops.event/v1",
                "event_id": f"evt_{plan.call_id}_{event_type}",
                "event_type": event_type,
                "occurred_at": occurred_at.isoformat(),
                "agent": agent,
                "call": call,
            }
            if simulation:
                p["simulation"] = simulation
            return p

        if plan.connected:
            out.append(
                payload(
                    "call_started",
                    plan.started_at,
                    {**base_call, "status": "ongoing", "started_at": plan.started_at.isoformat()},
                )
            )
        ended: dict[str, Any] = {
            **base_call,
            "status": plan.status,
            "ended_at": plan.ended_at.isoformat(),
            "end_reason": plan.end_reason,
            "end_category": plan.end_category,
        }
        if plan.connected:
            ended.update(
                {
                    "started_at": plan.started_at.isoformat(),
                    "duration_ms": plan.duration_ms,
                    "latency_ms": {"e2e": _summary(plan.e2e), "llm": _summary(plan.llm), "tts": _summary(plan.tts)},
                }
            )
        if plan.cost_cents is not None:
            ended["cost"] = {"amount_cents": plan.cost_cents, "source": "estimated", "pricing": PRICING_LABEL}
        out.append(payload("call_ended", plan.ended_at, ended))
        if plan.connected:
            analyzed = {
                **ended,
                "analysis": {
                    "call_successful": plan.successful,
                    "user_sentiment": plan.sentiment,
                    "in_voicemail": plan.end_reason == "voicemail_detected",
                },
            }
            out.append(payload("call_analyzed", plan.ended_at + timedelta(seconds=self.rng.uniform(4, 25)), analyzed))
        return out

    # ------------------------------------------------------------------ history
    def historical_degradations(self, now: datetime) -> list[Degradation]:
        day = now.replace(minute=0, second=0, microsecond=0)
        return [
            # Regional LLM slowdown: all agents, 3 h.
            Degradation(day - timedelta(days=3, hours=5), day - timedelta(days=3, hours=2), latency_multiplier=2.2),
            # Bad deploy: elevated failures across agents, 4 h.
            Degradation(day - timedelta(days=6, hours=7), day - timedelta(days=6, hours=3), error_rate=0.30),
            # Upstream TTS incident hitting one agent, 2 h.
            Degradation(
                day - timedelta(days=9, hours=4),
                day - timedelta(days=9, hours=2),
                agent_id="agt_billing_02",
                latency_multiplier=2.8,
            ),
            # Telephony/media incident: failures across agents, 3 h.
            Degradation(day - timedelta(days=11, hours=8), day - timedelta(days=11, hours=5), error_rate=0.22),
        ]

    def historical(self, days: int, calls_per_day: int, now: datetime) -> Iterator[CallPlan]:
        """Calls over the last ``days`` days with weekday/diurnal shape and injected degradations."""
        degradations = self.historical_degradations(now)
        start = (now - timedelta(days=days)).replace(minute=0, second=0, microsecond=0)
        hours = int((now - start).total_seconds() // 3600)
        total_weight = sum(HOUR_WEIGHTS)
        for h in range(hours):
            hour_start = start + timedelta(hours=h)
            weekday_factor = 0.6 if hour_start.weekday() >= 5 else 1.0
            expected = calls_per_day * HOUR_WEIGHTS[hour_start.hour] / total_weight * weekday_factor
            n = self._poisson(expected)
            for _ in range(n):
                ended_at = hour_start + timedelta(seconds=self.rng.uniform(0, 3600))
                if ended_at >= now:
                    continue
                agent = self.pick_agent()
                mult, err = 1.0, None
                for d in degradations:
                    if d.applies(agent.id, ended_at):
                        mult *= d.latency_multiplier
                        err = d.error_rate if d.error_rate is not None else err
                yield self.plan_call(ended_at, agent, latency_multiplier=mult, error_rate=err)

    def _poisson(self, lam: float) -> int:
        if lam <= 0:
            return 0
        if lam > 30:
            return max(0, round(self.rng.gauss(lam, math.sqrt(lam))))
        l_, k, p = math.exp(-lam), 0, 1.0
        while True:
            k += 1
            p *= self.rng.random()
            if p <= l_:
                return k - 1


def utcnow() -> datetime:
    return datetime.now(UTC)
