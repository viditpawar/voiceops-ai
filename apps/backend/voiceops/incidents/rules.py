"""Metric providers for alert rules. Each returns one ``Observation`` per scope."""

from __future__ import annotations

import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from voiceops.analytics.queries import Filters, cost_summary
from voiceops.db.models import Agent, AlertRule, Call, CallLatencySample, EventProcessingAttempt, SloConfig
from voiceops.queue.sqs import SqsQueue

TERMINAL = ("successful", "unsuccessful", "failed")


@dataclass(slots=True)
class Observation:
    scope_key: str
    value: float | None
    samples: int
    agent_id: uuid.UUID | None = None
    agent_name: str | None = None
    context: dict[str, Any] = field(default_factory=dict)


def compare(value: float, comparator: str, threshold: float) -> bool:
    return {
        "gt": value > threshold,
        "gte": value >= threshold,
        "lt": value < threshold,
        "lte": value <= threshold,
    }[comparator]


def _window(rule: AlertRule, now: datetime) -> tuple[datetime, datetime]:
    return now - timedelta(minutes=rule.window_minutes), now


def call_failure_rate(s: Session, rule: AlertRule, now: datetime, _q: SqsQueue | None) -> list[Observation]:
    start, end = _window(rule, now)
    where = [Call.ended_at >= start, Call.ended_at < end, Call.outcome.in_(TERMINAL)]
    failed = func.count().filter(Call.outcome == "failed")
    if rule.scope == "per_agent":
        rows = s.execute(
            select(Call.agent_id, Agent.name, failed.label("failed"), func.count().label("n"))
            .select_from(Call)
            .join(Agent, Agent.id == Call.agent_id)
            .where(*where)
            .group_by(Call.agent_id, Agent.name)
        ).all()
        return [
            Observation(
                f"agent:{r.agent_id}",
                r.failed / r.n if r.n else None,
                int(r.n),
                r.agent_id,
                r.name,
                {"failed": int(r.failed), "terminal_calls": int(r.n)},
            )
            for r in rows
        ]
    r = s.execute(select(failed.label("failed"), func.count().label("n")).where(*where)).one()
    reasons = s.execute(
        select(Call.disconnection_reason, func.count().label("n"))
        .where(*where, Call.outcome == "failed")
        .group_by(Call.disconnection_reason)
        .order_by(func.count().desc())
        .limit(5)
    ).all()
    agents = s.execute(
        select(Agent.name, func.count().label("n"))
        .select_from(Call)
        .join(Agent, Agent.id == Call.agent_id)
        .where(*where, Call.outcome == "failed")
        .group_by(Agent.name)
        .order_by(func.count().desc())
        .limit(5)
    ).all()
    return [
        Observation(
            "global",
            r.failed / r.n if r.n else None,
            int(r.n),
            context={
                "failed": int(r.failed),
                "terminal_calls": int(r.n),
                "top_end_reasons": {x.disconnection_reason or "unknown": int(x.n) for x in reasons},
                "affected_agents": {x.name: int(x.n) for x in agents},
            },
        )
    ]


def latency_p95_ms(s: Session, rule: AlertRule, now: datetime, _q: SqsQueue | None) -> list[Observation]:
    start, end = _window(rule, now)
    v = CallLatencySample.value_ms
    where = [
        CallLatencySample.component == "e2e",
        CallLatencySample.observed_at >= start,
        CallLatencySample.observed_at < end,
    ]
    p95 = func.percentile_cont(0.95).within_group(v)
    if rule.scope == "per_agent":
        rows = s.execute(
            select(Call.agent_id, Agent.name, p95.label("p95"), func.count().label("n"))
            .select_from(CallLatencySample)
            .join(Call, Call.id == CallLatencySample.call_id)
            .select_from(Call)
            .join(Agent, Agent.id == Call.agent_id)
            .where(*where)
            .group_by(Call.agent_id, Agent.name)
        ).all()
        return [
            Observation(f"agent:{r.agent_id}", r.p95, int(r.n), r.agent_id, r.name, {"turns": int(r.n)}) for r in rows
        ]
    r = s.execute(
        select(p95.label("p95"), func.percentile_cont(0.5).within_group(v).label("p50"), func.count().label("n")).where(
            *where
        )
    ).one()
    agents = s.execute(
        select(Agent.name, p95.label("p95"))
        .select_from(CallLatencySample)
        .join(Call, Call.id == CallLatencySample.call_id)
        .select_from(Call)
        .join(Agent, Agent.id == Call.agent_id)
        .where(*where)
        .group_by(Agent.name)
        .order_by(p95.desc())
        .limit(5)
    ).all()
    return [
        Observation(
            "global",
            r.p95,
            int(r.n),
            context={
                "turns": int(r.n),
                "p50_ms": r.p50,
                "slowest_agents_p95_ms": {x.name: round(float(x.p95)) for x in agents if x.p95 is not None},
            },
        )
    ]


def dlq_depth(s: Session, rule: AlertRule, now: datetime, q: SqsQueue | None) -> list[Observation]:
    if q is None:
        return []
    d = q.depth("dlq")
    return [Observation("global", float(d.visible + d.in_flight), 1, context={"visible": d.visible})]


def queue_backlog(s: Session, rule: AlertRule, now: datetime, q: SqsQueue | None) -> list[Observation]:
    if q is None:
        return []
    d = q.depth("events")
    return [
        Observation(
            "global",
            float(d.visible),
            1,
            context={"visible": d.visible, "in_flight": d.in_flight, "delayed": d.delayed},
        )
    ]


def processing_failure_rate(s: Session, rule: AlertRule, now: datetime, _q: SqsQueue | None) -> list[Observation]:
    start, end = _window(rule, now)
    bad = func.count().filter(EventProcessingAttempt.outcome.in_(("retry_scheduled", "dead_lettered")))
    r = s.execute(
        select(bad.label("bad"), func.count().label("n")).where(
            EventProcessingAttempt.created_at >= start, EventProcessingAttempt.created_at < end
        )
    ).one()
    return [
        Observation(
            "global",
            r.bad / r.n if r.n else None,
            int(r.n),
            context={"failed_attempts": int(r.bad), "attempts": int(r.n)},
        )
    ]


def error_budget_burn_rate(s: Session, rule: AlertRule, now: datetime, _q: SqsQueue | None) -> list[Observation]:
    slo = s.execute(
        select(SloConfig)
        .where(SloConfig.slo_type == "call_success", SloConfig.enabled, SloConfig.agent_id.is_(None))
        .order_by(SloConfig.key)
        .limit(1)
    ).scalar_one_or_none()
    if slo is None:
        return []
    start, end = _window(rule, now)
    r = s.execute(
        select(func.count().filter(Call.outcome == "successful").label("good"), func.count().label("n")).where(
            Call.ended_at >= start, Call.ended_at < end, Call.outcome.in_(TERMINAL)
        )
    ).one()
    if not r.n:
        return [Observation("global", None, 0)]
    burn = ((r.n - r.good) / r.n) / (1 - slo.target)
    return [
        Observation(
            "global",
            burn,
            int(r.n),
            context={"slo": slo.key, "target": slo.target, "bad": int(r.n - r.good), "valid": int(r.n)},
        )
    ]


def projected_cost_budget_ratio(s: Session, rule: AlertRule, now: datetime, _q: SqsQueue | None) -> list[Observation]:
    summary = cost_summary(s, Filters(now - timedelta(days=30), now), now)
    proj = summary["projection"]
    ratio = proj["projected_budget_ratio"]
    return [
        Observation(
            "global",
            ratio,
            1 if ratio is not None else 0,
            context={
                "projected_month_cents": round(proj["projected_month_cents"], 2),
                "budget_cents": proj["budget_cents"],
            },
        )
    ]


MetricFn = Callable[[Session, AlertRule, datetime, SqsQueue | None], list[Observation]]

METRICS: dict[str, MetricFn] = {
    "call_failure_rate": call_failure_rate,
    "latency_p95_ms": latency_p95_ms,
    "dlq_depth": dlq_depth,
    "queue_backlog": queue_backlog,
    "processing_failure_rate": processing_failure_rate,
    "error_budget_burn_rate": error_budget_burn_rate,
    "projected_cost_budget_ratio": projected_cost_budget_ratio,
}

METRIC_UNITS = {
    "call_failure_rate": "ratio",
    "latency_p95_ms": "ms",
    "dlq_depth": "messages",
    "queue_backlog": "messages",
    "processing_failure_rate": "ratio",
    "error_budget_burn_rate": "x",
    "projected_cost_budget_ratio": "ratio",
}
