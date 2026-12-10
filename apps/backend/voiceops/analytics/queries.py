"""Analytics queries. All aggregation happens in PostgreSQL.

Metric definitions (also documented in docs/reliability.md):

* Calls in range: calls whose ``call_time`` (start time, or end time for calls that never
  started) falls in [start, end).
* Success rate = successful / (successful + unsuccessful + failed). Not-connected calls
  (busy, no answer) and in-progress calls are excluded from the denominator.
* Failure rate = failed / (successful + unsuccessful + failed).
* Turn latency percentiles are turn-weighted: computed over every per-turn latency sample
  (``call_latency_samples``), bucketed by call end time; not an average of per-call percentiles.
"""

from __future__ import annotations

import calendar
import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import Decimal
from typing import Any

from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session
from sqlalchemy.sql.elements import ColumnElement

from voiceops.db.models import (
    Agent,
    AppSetting,
    Call,
    CallLatencySample,
    CostRecord,
    EventProcessingAttempt,
    Incident,
    IncidentEvent,
    ProviderEvent,
    ReplayRun,
    SimulationRun,
    SloConfig,
    WorkerHeartbeat,
)

PCTS = (0.5, 0.9, 0.95, 0.99)


@dataclass(slots=True)
class Filters:
    start: datetime
    end: datetime
    agent_id: uuid.UUID | None = None

    @property
    def bucket(self) -> str:
        return "hour" if self.end - self.start <= timedelta(days=2) else "day"


def call_where(f: Filters) -> list[ColumnElement[bool]]:
    clauses: list[ColumnElement[bool]] = [Call.call_time >= f.start, Call.call_time < f.end]
    if f.agent_id:
        clauses.append(Call.agent_id == f.agent_id)
    return clauses


def _ratio(num: float, den: float) -> float | None:
    return (num / den) if den else None


def _f(v: Any) -> float | None:
    return float(v) if v is not None else None


# ----------------------------------------------------------------------------- calls
def outcome_counts(s: Session, f: Filters) -> dict[str, int]:
    rows = s.execute(select(Call.outcome, func.count()).where(*call_where(f)).group_by(Call.outcome)).all()
    counts = dict.fromkeys(("successful", "unsuccessful", "failed", "not_connected", "in_progress"), 0)
    for outcome, n in rows:
        counts[outcome] = int(n)
    return counts


def call_rates(counts: dict[str, int]) -> dict[str, float | None]:
    terminal = counts["successful"] + counts["unsuccessful"] + counts["failed"]
    return {
        "success_rate": _ratio(counts["successful"], terminal),
        "failure_rate": _ratio(counts["failed"], terminal),
        "terminal_connected": terminal,
    }


def call_timeseries(s: Session, f: Filters) -> list[dict[str, Any]]:
    bucket = func.date_trunc(f.bucket, Call.call_time).label("bucket")
    cols = [
        func.count().filter(Call.outcome == o).label(o)
        for o in ("successful", "unsuccessful", "failed", "not_connected", "in_progress")
    ]
    rows = s.execute(select(bucket, *cols).where(*call_where(f)).group_by(bucket).order_by(bucket)).all()
    return [
        {
            "bucket": r.bucket,
            **{o: int(getattr(r, o)) for o in ("successful", "unsuccessful", "failed", "not_connected", "in_progress")},
        }
        for r in rows
    ]


def active_calls(s: Session, now: datetime, agent_id: uuid.UUID | None = None) -> int:
    # Calls that started within the last 2 h and have no terminal event yet. The cutoff keeps
    # calls whose end event was lost from counting as "active" forever.
    q = select(func.count()).where(Call.status == "ongoing", Call.started_at >= now - timedelta(hours=2))
    if agent_id:
        q = q.where(Call.agent_id == agent_id)
    return int(s.execute(q).scalar_one())


# ----------------------------------------------------------------------------- latency
def _samples_where(f: Filters, component: str) -> list[ColumnElement[bool]]:
    clauses: list[ColumnElement[bool]] = [
        CallLatencySample.component == component,
        CallLatencySample.observed_at >= f.start,
        CallLatencySample.observed_at < f.end,
    ]
    return clauses


def _samples_query(f: Filters, component: str, *cols: Any) -> Any:
    q = select(*cols).select_from(CallLatencySample).where(*_samples_where(f, component))
    if f.agent_id:
        q = q.join(Call, Call.id == CallLatencySample.call_id).where(Call.agent_id == f.agent_id)
    return q


def latency_percentiles(s: Session, f: Filters, component: str = "e2e") -> dict[str, float | int | None]:
    v = CallLatencySample.value_ms
    q = _samples_query(
        f,
        component,
        *[func.percentile_cont(p).within_group(v).label(f"p{int(p * 100)}") for p in PCTS],
        func.count().label("n"),
        func.avg(v).label("mean"),
        func.max(v).label("max"),
    )
    r = s.execute(q).one()
    return {
        "p50": _f(r.p50),
        "p90": _f(r.p90),
        "p95": _f(r.p95),
        "p99": _f(r.p99),
        "mean": _f(r.mean),
        "max": _f(r.max),
        "count": int(r.n),
    }


def latency_timeseries(s: Session, f: Filters, component: str = "e2e") -> list[dict[str, Any]]:
    v = CallLatencySample.value_ms
    bucket = func.date_trunc(f.bucket, CallLatencySample.observed_at).label("bucket")
    q = (
        _samples_query(
            f,
            component,
            bucket,
            func.percentile_cont(0.5).within_group(v).label("p50"),
            func.percentile_cont(0.95).within_group(v).label("p95"),
            func.percentile_cont(0.99).within_group(v).label("p99"),
            func.count().label("n"),
        )
        .group_by(bucket)
        .order_by(bucket)
    )
    return [
        {"bucket": r.bucket, "p50": _f(r.p50), "p95": _f(r.p95), "p99": _f(r.p99), "count": int(r.n)}
        for r in s.execute(q).all()
    ]


HISTOGRAM_EDGES = (250, 500, 750, 1000, 1250, 1500, 2000, 2500, 3000, 4000, 5000)


def latency_histogram(s: Session, f: Filters, component: str = "e2e") -> list[dict[str, Any]]:
    v = CallLatencySample.value_ms
    idx = func.width_bucket(v, list(HISTOGRAM_EDGES)).label("idx")
    q = _samples_query(f, component, idx, func.count().label("n")).group_by(idx).order_by(idx)
    counts = {int(r.idx): int(r.n) for r in s.execute(q).all()}
    out = []
    lower = 0
    for i, edge in enumerate((*HISTOGRAM_EDGES, None)):
        label = f"{lower}-{edge}" if edge is not None else f"{lower}+"
        out.append({"range_ms": label, "lower_ms": lower, "upper_ms": edge, "count": counts.get(i, 0)})
        lower = edge or lower
    return out


# ----------------------------------------------------------------------------- agents
def agents_summary(s: Session, f: Filters) -> list[dict[str, Any]]:
    terminal = Call.outcome.in_(("successful", "unsuccessful", "failed"))
    calls_q = (
        select(
            Call.agent_id,
            func.count().label("calls"),
            func.count().filter(Call.outcome == "successful").label("successful"),
            func.count().filter(Call.outcome == "failed").label("failed"),
            func.count().filter(terminal).label("terminal"),
            func.avg(Call.duration_ms).filter(terminal).label("avg_duration_ms"),
        )
        .where(*call_where(Filters(f.start, f.end)))
        .group_by(Call.agent_id)
        .subquery()
    )
    cost_q = (
        select(CostRecord.agent_id, func.sum(CostRecord.amount_cents).label("cost_cents"))
        .where(CostRecord.incurred_at >= f.start, CostRecord.incurred_at < f.end)
        .group_by(CostRecord.agent_id)
        .subquery()
    )
    lat_q = (
        select(
            Call.agent_id,
            func.percentile_cont(0.95).within_group(CallLatencySample.value_ms).label("p95"),
            func.percentile_cont(0.5).within_group(CallLatencySample.value_ms).label("p50"),
        )
        .join(Call, Call.id == CallLatencySample.call_id)
        .where(*_samples_where(f, "e2e"))
        .group_by(Call.agent_id)
        .subquery()
    )
    rows = s.execute(
        select(Agent, calls_q, cost_q.c.cost_cents, lat_q.c.p95, lat_q.c.p50)
        .join(calls_q, calls_q.c.agent_id == Agent.id, isouter=True)
        .join(cost_q, cost_q.c.agent_id == Agent.id, isouter=True)
        .join(lat_q, lat_q.c.agent_id == Agent.id, isouter=True)
        .order_by(Agent.name)
    ).all()
    out = []
    for r in rows:
        agent: Agent = r[0]
        terminal_n = int(r.terminal or 0)
        out.append(
            {
                "id": agent.id,
                "name": agent.name or agent.external_agent_id,
                "external_agent_id": agent.external_agent_id,
                "provider": agent.provider,
                "is_synthetic": agent.is_synthetic,
                "calls": int(r.calls or 0),
                "successful": int(r.successful or 0),
                "failed": int(r.failed or 0),
                "success_rate": _ratio(int(r.successful or 0), terminal_n),
                "failure_rate": _ratio(int(r.failed or 0), terminal_n),
                "avg_duration_ms": _f(r.avg_duration_ms),
                "latency_p50_ms": _f(r.p50),
                "latency_p95_ms": _f(r.p95),
                "cost_cents": _f(r.cost_cents) or 0.0,
            }
        )
    return out


# ----------------------------------------------------------------------------- explorer
SORTS = {
    "call_time": Call.call_time,
    "duration": Call.duration_ms,
    "latency": Call.e2e_p95_ms,
}


def list_calls(
    s: Session,
    f: Filters,
    *,
    page: int,
    page_size: int,
    status: str | None = None,
    outcome: str | None = None,
    q: str | None = None,
    sort: str = "call_time",
    order: str = "desc",
) -> tuple[list[dict[str, Any]], int]:
    where = call_where(f)
    if status:
        where.append(Call.status == status)
    if outcome:
        where.append(Call.outcome == outcome)
    if q:
        needle = q.strip()[:128].replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        where.append(
            or_(
                Call.external_call_id.ilike(f"%{needle}%", escape="\\"),
                Call.correlation_id.ilike(f"%{needle}%", escape="\\"),
                Call.disconnection_reason.ilike(f"%{needle}%", escape="\\"),
            )
        )
    total = int(s.execute(select(func.count()).select_from(Call).where(*where)).scalar_one())
    col = SORTS.get(sort, Call.call_time)
    ordering = col.desc().nulls_last() if order == "desc" else col.asc().nulls_last()
    rows = s.execute(
        select(Call, CostRecord.amount_cents, CostRecord.source)
        .join(CostRecord, CostRecord.call_id == Call.id, isouter=True)
        .where(*where)
        .order_by(ordering, Call.id)
        .limit(page_size)
        .offset((page - 1) * page_size)
    ).all()
    return [call_row(c, cost, src) for c, cost, src in rows], total


def call_row(c: Call, cost: Decimal | None = None, cost_source: str | None = None) -> dict[str, Any]:
    return {
        "id": c.id,
        "provider": c.provider,
        "external_call_id": c.external_call_id,
        "agent_id": c.agent_id,
        "agent_name": (c.agent.name or c.agent.external_agent_id) if c.agent else None,
        "status": c.status,
        "outcome": c.outcome,
        "call_type": c.call_type,
        "direction": c.direction,
        "call_time": c.call_time,
        "started_at": c.started_at,
        "ended_at": c.ended_at,
        "duration_ms": c.duration_ms,
        "disconnection_reason": c.disconnection_reason,
        "end_category": c.end_category,
        "call_successful": c.call_successful,
        "user_sentiment": c.user_sentiment,
        "latency_p50_ms": c.e2e_p50_ms,
        "latency_p95_ms": c.e2e_p95_ms,
        "cost_cents": _f(cost),
        "cost_source": cost_source,
        "correlation_id": c.correlation_id,
        "is_synthetic": c.is_synthetic,
    }


def call_detail(s: Session, call_id: uuid.UUID) -> dict[str, Any] | None:
    row = s.execute(
        select(Call, CostRecord).join(CostRecord, CostRecord.call_id == Call.id, isouter=True).where(Call.id == call_id)
    ).first()
    if row is None:
        return None
    call, cost = row
    events = (
        s.execute(
            select(ProviderEvent)
            .where(ProviderEvent.call_id == call_id)
            .order_by(ProviderEvent.occurred_at, ProviderEvent.received_at)
        )
        .scalars()
        .all()
    )
    keys = [e.dedup_key for e in events]
    attempts = (
        s.execute(
            select(EventProcessingAttempt)
            .where(EventProcessingAttempt.dedup_key.in_(keys))
            .order_by(EventProcessingAttempt.created_at)
        )
        .scalars()
        .all()
        if keys
        else []
    )
    lat = {}
    for comp in ("e2e", "llm", "tts"):
        r = s.execute(
            select(
                *[
                    func.percentile_cont(p).within_group(CallLatencySample.value_ms).label(f"p{int(p * 100)}")
                    for p in PCTS
                ],
                func.count().label("n"),
            ).where(CallLatencySample.call_id == call_id, CallLatencySample.component == comp)
        ).one()
        if r.n:
            lat[comp] = {"p50": r.p50, "p90": r.p90, "p95": r.p95, "p99": r.p99, "turns": int(r.n)}
    samples = s.execute(
        select(CallLatencySample.seq, CallLatencySample.value_ms)
        .where(CallLatencySample.call_id == call_id, CallLatencySample.component == "e2e")
        .order_by(CallLatencySample.seq)
    ).all()
    detail = call_row(call, cost.amount_cents if cost else None, cost.source if cost else None)
    detail.update(
        {
            "analyzed": call.analyzed,
            "in_voicemail": call.in_voicemail,
            "first_event_at": call.first_event_at,
            "last_event_at": call.last_event_at,
            "provenance": call.provenance,
            "pricing_label": cost.pricing_label if cost else None,
            "latency": lat,
            "turn_latency_ms": [float(v) for _, v in samples],
            "events": [
                {
                    "event_type": e.event_type,
                    "occurred_at": e.occurred_at,
                    "received_at": e.received_at,
                    "processed_at": e.processed_at,
                    "correlation_id": e.correlation_id,
                    "is_replay": e.is_replay,
                    "dedup_key": e.dedup_key,
                    "processing_lag_ms": (e.processed_at - e.received_at).total_seconds() * 1000,
                }
                for e in events
            ],
            "attempts": [
                {
                    "dedup_key": a.dedup_key,
                    "attempt": a.attempt,
                    "outcome": a.outcome,
                    "error_type": a.error_type,
                    "error_message": a.error_message,
                    "is_replay": a.is_replay,
                    "created_at": a.created_at,
                }
                for a in attempts
            ],
        }
    )
    return detail


# ----------------------------------------------------------------------------- SLOs
def _success_counts(s: Session, start: datetime, end: datetime, agent_id: uuid.UUID | None) -> tuple[int, int]:
    q = select(
        func.count().filter(Call.outcome == "successful"),
        func.count().filter(Call.outcome.in_(("successful", "unsuccessful", "failed"))),
    ).where(Call.call_time >= start, Call.call_time < end)
    if agent_id:
        q = q.where(Call.agent_id == agent_id)
    good, valid = s.execute(q).one()
    return int(good), int(valid)


def _latency_counts(
    s: Session, start: datetime, end: datetime, threshold: float, agent_id: uuid.UUID | None
) -> tuple[int, int]:
    f = Filters(start, end, agent_id)
    q = _samples_query(
        f,
        "e2e",
        func.count().filter(CallLatencySample.value_ms <= threshold),
        func.count(),
    )
    good, valid = s.execute(q).one()
    return int(good), int(valid)


def slo_counts(s: Session, slo: SloConfig, start: datetime, end: datetime) -> tuple[int, int]:
    if slo.slo_type == "latency":
        return _latency_counts(s, start, end, slo.threshold_ms or 0.0, slo.agent_id)
    return _success_counts(s, start, end, slo.agent_id)


def _daily_slo_series(s: Session, slo: SloConfig, start: datetime, end: datetime) -> list[dict[str, Any]]:
    if slo.slo_type == "latency":
        day = func.date_trunc("day", CallLatencySample.observed_at).label("day")
        q = (
            _samples_query(
                Filters(start, end, slo.agent_id),
                "e2e",
                day,
                func.count().filter(CallLatencySample.value_ms <= (slo.threshold_ms or 0.0)).label("good"),
                func.count().label("valid"),
            )
            .group_by(day)
            .order_by(day)
        )
    else:
        day = func.date_trunc("day", Call.call_time).label("day")
        q = (
            select(
                day,
                func.count().filter(Call.outcome == "successful").label("good"),
                func.count().filter(Call.outcome.in_(("successful", "unsuccessful", "failed"))).label("valid"),
            )
            .where(Call.call_time >= start, Call.call_time < end)
            .group_by(day)
            .order_by(day)
        )
        if slo.agent_id:
            q = q.where(Call.agent_id == slo.agent_id)
    out = []
    for r in s.execute(q).all():
        sli = _ratio(int(r.good), int(r.valid))
        out.append(
            {
                "day": r.day,
                "good": int(r.good),
                "valid": int(r.valid),
                "sli": sli,
                "breached": sli is not None and sli < slo.target,
            }
        )
    return out


def slo_status(s: Session, slo: SloConfig, now: datetime, history_days: int = 30) -> dict[str, Any]:
    start = now - timedelta(days=slo.window_days)
    good, valid = slo_counts(s, slo, start, now)
    bad = valid - good
    allowed_bad = (1 - slo.target) * valid
    consumed = _ratio(bad, allowed_bad)
    burn = {}
    for label, hours in (("1h", 1), ("6h", 6), ("24h", 24)):
        g, v = slo_counts(s, slo, now - timedelta(hours=hours), now)
        burn[label] = (((v - g) / v) / (1 - slo.target)) if v else None
    daily = _daily_slo_series(s, slo, now - timedelta(days=history_days), now)
    return {
        "id": slo.id,
        "key": slo.key,
        "name": slo.name,
        "slo_type": slo.slo_type,
        "target": slo.target,
        "threshold_ms": slo.threshold_ms,
        "window_days": slo.window_days,
        "agent_id": slo.agent_id,
        "enabled": slo.enabled,
        "window_start": start,
        "window_end": now,
        "good_events": good,
        "valid_events": valid,
        "bad_events": bad,
        "sli": _ratio(good, valid),
        "error_budget_events": allowed_bad,
        "error_budget_consumed": consumed,
        "error_budget_remaining": (1 - consumed) if consumed is not None else None,
        "burn_rate": burn,
        "daily": daily,
        "breaches": [d for d in daily if d["breached"]],
        "definition": slo_definition(slo),
    }


def slo_definition(slo: SloConfig) -> str:
    if slo.slo_type == "latency":
        return (
            f"Good event: an agent turn whose end-to-end response latency is <= {slo.threshold_ms:.0f} ms. "
            f"Valid events: all turns with a latency sample. Window: rolling {slo.window_days} days."
        )
    return (
        "Good event: a connected call that ended without a platform error and was not marked unsuccessful "
        "by post-call analysis. Valid events: connected calls that reached a terminal state "
        f"(not-connected and in-progress calls excluded). Window: rolling {slo.window_days} days."
    )


def pipeline_health(s: Session, start: datetime, end: datetime) -> dict[str, Any]:
    q = (
        select(EventProcessingAttempt.outcome, func.count())
        .where(EventProcessingAttempt.created_at >= start, EventProcessingAttempt.created_at < end)
        .group_by(EventProcessingAttempt.outcome)
    )
    counts = {k: int(v) for k, v in s.execute(q).all()}
    ok = counts.get("processed", 0) + counts.get("duplicate", 0)
    final = ok + counts.get("dead_lettered", 0)
    return {
        "processed": counts.get("processed", 0),
        "duplicates": counts.get("duplicate", 0),
        "retries": counts.get("retry_scheduled", 0),
        "dead_lettered": counts.get("dead_lettered", 0),
        "delivery_success_ratio": _ratio(ok, final),
        "definition": "Share of queue messages that reached a final state by being processed (or "
        "acknowledged as a duplicate) rather than dead-lettered. Measures the event "
        "pipeline, not call outcomes.",
    }


def daily_pipeline_series(s: Session, start: datetime, end: datetime) -> list[dict[str, Any]]:
    day = func.date_trunc("day", EventProcessingAttempt.created_at).label("day")
    q = (
        select(
            day,
            func.count().filter(EventProcessingAttempt.outcome.in_(("processed", "duplicate"))).label("ok"),
            func.count().filter(EventProcessingAttempt.outcome == "dead_lettered").label("dlq"),
            func.count().filter(EventProcessingAttempt.outcome == "retry_scheduled").label("retries"),
        )
        .where(EventProcessingAttempt.created_at >= start, EventProcessingAttempt.created_at < end)
        .group_by(day)
        .order_by(day)
    )
    return [
        {
            "day": r.day,
            "ok": int(r.ok),
            "dead_lettered": int(r.dlq),
            "retries": int(r.retries),
            "delivery_success_ratio": _ratio(int(r.ok), int(r.ok) + int(r.dlq)),
        }
        for r in s.execute(q).all()
    ]


def daily_failure_series(s: Session, start: datetime, end: datetime) -> list[dict[str, Any]]:
    day = func.date_trunc("day", Call.call_time).label("day")
    q = (
        select(
            day,
            func.count().filter(Call.outcome == "failed").label("failed"),
            func.count().filter(Call.outcome.in_(("successful", "unsuccessful", "failed"))).label("terminal"),
        )
        .where(Call.call_time >= start, Call.call_time < end)
        .group_by(day)
        .order_by(day)
    )
    return [
        {
            "day": r.day,
            "failed": int(r.failed),
            "terminal": int(r.terminal),
            "failure_rate": _ratio(int(r.failed), int(r.terminal)),
        }
        for r in s.execute(q).all()
    ]


# ----------------------------------------------------------------------------- costs
def get_setting(s: Session, key: str) -> dict[str, Any]:
    return s.execute(select(AppSetting.value).where(AppSetting.key == key)).scalar_one_or_none() or {}


def cost_summary(s: Session, f: Filters, now: datetime) -> dict[str, Any]:
    cr_where = [CostRecord.incurred_at >= f.start, CostRecord.incurred_at < f.end]
    if f.agent_id:
        cr_where.append(CostRecord.agent_id == f.agent_id)
    tot = s.execute(
        select(
            func.coalesce(func.sum(CostRecord.amount_cents), 0).label("total"),
            func.count().label("calls"),
            func.coalesce(func.sum(CostRecord.duration_ms), 0).label("duration_ms"),
            func.coalesce(func.sum(CostRecord.amount_cents).filter(CostRecord.source == "reported"), 0).label(
                "reported"
            ),
            func.coalesce(func.sum(CostRecord.amount_cents).filter(CostRecord.source == "estimated"), 0).label(
                "estimated"
            ),
        ).where(*cr_where)
    ).one()
    total = float(tot.total)
    successful = int(
        s.execute(
            select(func.count())
            .select_from(CostRecord)
            .join(Call, Call.id == CostRecord.call_id)
            .where(*cr_where, Call.outcome == "successful")
        ).scalar_one()
    )
    minutes = float(tot.duration_ms) / 60000.0
    day = func.date_trunc("day", CostRecord.incurred_at).label("day")
    daily = s.execute(
        select(day, func.sum(CostRecord.amount_cents).label("cents"), func.count().label("calls"))
        .where(*cr_where)
        .group_by(day)
        .order_by(day)
    ).all()
    by_agent = s.execute(
        select(
            Agent.id,
            Agent.name,
            func.sum(CostRecord.amount_cents).label("cents"),
            func.count().label("calls"),
            func.sum(CostRecord.duration_ms).label("dur"),
        )
        .join(Agent, Agent.id == CostRecord.agent_id)
        .where(*cr_where)
        .group_by(Agent.id, Agent.name)
        .order_by(func.sum(CostRecord.amount_cents).desc())
    ).all()
    labels = [
        r[0]
        for r in s.execute(select(CostRecord.pricing_label).where(*cr_where).group_by(CostRecord.pricing_label)).all()
        if r[0]
    ]

    # Projection: month-to-date actual + trailing 7-day average daily cost x remaining days.
    month_start = now.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    days_in_month = calendar.monthrange(now.year, now.month)[1]
    mtd = float(
        s.execute(
            select(func.coalesce(func.sum(CostRecord.amount_cents), 0)).where(
                CostRecord.incurred_at >= month_start, CostRecord.incurred_at < now
            )
        ).scalar_one()
    )
    trailing = float(
        s.execute(
            select(func.coalesce(func.sum(CostRecord.amount_cents), 0)).where(
                CostRecord.incurred_at >= now - timedelta(days=7), CostRecord.incurred_at < now
            )
        ).scalar_one()
    )
    avg_daily = trailing / 7.0
    elapsed_days = (now - month_start).total_seconds() / 86400
    projected = mtd + avg_daily * max(0.0, days_in_month - elapsed_days)
    budget = get_setting(s, "budget")
    budget_cents = float(budget.get("monthly_budget_cents") or 0) or None
    return {
        "total_cents": total,
        "reported_cents": float(tot.reported),
        "estimated_cents": float(tot.estimated),
        "calls_with_cost": int(tot.calls),
        "billable_minutes": minutes,
        "cost_per_call_cents": _ratio(total, int(tot.calls)),
        "cost_per_minute_cents": _ratio(total, minutes),
        "cost_per_successful_call_cents": _ratio(total, successful),
        "successful_calls": successful,
        "pricing_labels": labels,
        "daily": [{"day": r.day, "cents": float(r.cents), "calls": int(r.calls)} for r in daily],
        "by_agent": [
            {
                "agent_id": r.id,
                "agent_name": r.name,
                "cents": float(r.cents),
                "calls": int(r.calls),
                "cost_per_minute_cents": _ratio(float(r.cents), float(r.dur or 0) / 60000.0),
            }
            for r in by_agent
        ],
        "projection": {
            "month": month_start.strftime("%Y-%m"),
            "month_to_date_cents": mtd,
            "trailing_7d_avg_daily_cents": avg_daily,
            "projected_month_cents": projected,
            "budget_cents": budget_cents,
            "projected_budget_ratio": _ratio(projected, budget_cents) if budget_cents else None,
            "method": "month-to-date actual + trailing 7-day average daily cost x remaining days in month. "
            "A linear estimate, not a bill.",
        },
    }


# ----------------------------------------------------------------------------- pipeline
def processing_stats(s: Session, now: datetime, window_minutes: int = 60) -> dict[str, Any]:
    start = now - timedelta(minutes=window_minutes)
    minute_e = func.date_trunc("minute", ProviderEvent.processed_at).label("minute")
    throughput = s.execute(
        select(minute_e, func.count().label("n"))
        .where(ProviderEvent.processed_at >= start)
        .group_by(minute_e)
        .order_by(minute_e)
    ).all()
    minute_a = func.date_trunc("minute", EventProcessingAttempt.created_at).label("minute")
    attempts_ts = s.execute(
        select(
            minute_a,
            func.count().filter(EventProcessingAttempt.outcome == "processed").label("processed"),
            func.count().filter(EventProcessingAttempt.outcome == "duplicate").label("duplicate"),
            func.count().filter(EventProcessingAttempt.outcome == "retry_scheduled").label("retry"),
            func.count().filter(EventProcessingAttempt.outcome == "dead_lettered").label("dead"),
        )
        .where(EventProcessingAttempt.created_at >= start)
        .group_by(minute_a)
        .order_by(minute_a)
    ).all()
    e2e = EventProcessingAttempt.end_to_end_ms
    lat = s.execute(
        select(
            *[func.percentile_cont(p).within_group(e2e).label(f"p{int(p * 100)}") for p in PCTS],
            func.count().label("n"),
        ).where(
            EventProcessingAttempt.created_at >= start, EventProcessingAttempt.outcome == "processed", e2e.is_not(None)
        )
    ).one()
    errors = s.execute(
        select(EventProcessingAttempt.error_type, EventProcessingAttempt.outcome, func.count().label("n"))
        .where(EventProcessingAttempt.created_at >= start, EventProcessingAttempt.error_type.is_not(None))
        .group_by(EventProcessingAttempt.error_type, EventProcessingAttempt.outcome)
        .order_by(func.count().desc())
        .limit(10)
    ).all()
    recent_failures = (
        s.execute(
            select(EventProcessingAttempt)
            .where(EventProcessingAttempt.outcome.in_(("retry_scheduled", "dead_lettered")))
            .order_by(EventProcessingAttempt.created_at.desc())
            .limit(20)
        )
        .scalars()
        .all()
    )
    workers = (
        s.execute(
            select(WorkerHeartbeat)
            .where(WorkerHeartbeat.last_seen_at >= now - timedelta(hours=1))
            .order_by(WorkerHeartbeat.worker_id)
        )
        .scalars()
        .all()
    )
    replays = s.execute(select(ReplayRun).order_by(ReplayRun.created_at.desc()).limit(10)).scalars().all()
    health = pipeline_health(s, start, now)
    return {
        "generated_at": now,
        "window_minutes": window_minutes,
        "totals": health,
        "throughput_per_minute": [{"minute": r.minute, "events": int(r.n)} for r in throughput],
        "attempts_per_minute": [
            {
                "minute": r.minute,
                "processed": int(r.processed),
                "duplicate": int(r.duplicate),
                "retry_scheduled": int(r.retry),
                "dead_lettered": int(r.dead),
            }
            for r in attempts_ts
        ],
        "end_to_end_latency_ms": {
            "p50": _f(lat.p50),
            "p90": _f(lat.p90),
            "p95": _f(lat.p95),
            "p99": _f(lat.p99),
            "count": int(lat.n),
        },
        "error_types": [{"error_type": r.error_type, "outcome": r.outcome, "count": int(r.n)} for r in errors],
        "recent_failures": [
            {
                "created_at": a.created_at,
                "dedup_key": a.dedup_key,
                "attempt": a.attempt,
                "outcome": a.outcome,
                "error_type": a.error_type,
                "error_message": a.error_message,
                "is_replay": a.is_replay,
            }
            for a in recent_failures
        ],
        "workers": [
            {
                "worker_id": w.worker_id,
                "status": w.status,
                "last_seen_at": w.last_seen_at,
                "started_at": w.started_at,
                "in_flight": w.in_flight,
                "processed_total": w.processed_total,
                "failed_total": w.failed_total,
                "healthy": w.status != "stopping" and (now - w.last_seen_at) < timedelta(seconds=45),
            }
            for w in workers
        ],
        "replays": [
            {
                "id": r.id,
                "created_at": r.created_at,
                "requested_by": r.requested_by,
                "requested": r.requested,
                "replayed": r.replayed,
                "failed": r.failed,
                "not_found": r.not_found,
            }
            for r in replays
        ],
    }


# ----------------------------------------------------------------------------- activity feed
def recent_activity(s: Session, limit: int = 15) -> list[dict[str, Any]]:
    inc = s.execute(
        select(IncidentEvent, Incident.title, Incident.severity)
        .join(Incident, Incident.id == IncidentEvent.incident_id)
        .where(IncidentEvent.kind.in_(("opened", "acknowledged", "resolved", "auto_resolved", "reopened")))
        .order_by(IncidentEvent.created_at.desc())
        .limit(limit)
    ).all()
    sims = s.execute(select(SimulationRun).order_by(SimulationRun.created_at.desc()).limit(limit)).scalars().all()
    reps = s.execute(select(ReplayRun).order_by(ReplayRun.created_at.desc()).limit(limit)).scalars().all()
    items: list[dict[str, Any]] = [
        {
            "at": e.created_at,
            "type": f"incident.{e.kind}",
            "severity": sev,
            "message": f"{title}: {e.message}",
            "ref": str(e.incident_id),
        }
        for e, title, sev in inc
    ]
    items += [
        {
            "at": r.created_at,
            "type": "simulation",
            "severity": None,
            "message": f"Simulation '{r.scenario}' {r.status}",
            "ref": str(r.id),
        }
        for r in sims
    ]
    items += [
        {
            "at": r.created_at,
            "type": "replay",
            "severity": None,
            "message": f"DLQ replay: {r.replayed} replayed, {r.failed} failed",
            "ref": str(r.id),
        }
        for r in reps
    ]
    items.sort(key=lambda x: x["at"], reverse=True)
    return items[:limit]


def data_profile(s: Session) -> dict[str, Any]:
    r = s.execute(
        select(
            func.count().label("calls"),
            func.count().filter(Call.is_synthetic).label("synthetic"),
            func.min(Call.call_time).label("first"),
            func.max(Call.call_time).label("last"),
        )
    ).one()
    return {
        "calls": int(r.calls),
        "synthetic_calls": int(r.synthetic),
        "first_call_at": r.first,
        "last_call_at": r.last,
        "has_synthetic_data": int(r.synthetic) > 0,
        "all_synthetic": int(r.calls) > 0 and int(r.synthetic) == int(r.calls),
    }
