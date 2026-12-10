from __future__ import annotations

import logging
from datetime import UTC, datetime, timedelta
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, Query
from fastapi.concurrency import run_in_threadpool
from sqlalchemy import func, select

from voiceops.analytics import queries as q
from voiceops.api.deps import DB, Queue, RangeFilters, SettingsDep, require_read
from voiceops.db.models import Call, CostRecord, Incident, SloConfig
from voiceops.queue.sqs import SqsQueue

log = logging.getLogger(__name__)
router = APIRouter(prefix="/api/v1", tags=["analytics"], dependencies=[Depends(require_read)])


def queue_snapshot(queue: SqsQueue) -> dict[str, Any]:
    try:
        main, dlq = queue.depth("events"), queue.depth("dlq")
        return {
            "available": True,
            "events": {"visible": main.visible, "in_flight": main.in_flight, "delayed": main.delayed},
            "dlq": {"visible": dlq.visible, "in_flight": dlq.in_flight},
        }
    except Exception as exc:
        log.warning("queue depth unavailable", extra={"error": type(exc).__name__})
        return {"available": False, "events": None, "dlq": None}


@router.get("/overview", summary="Dashboard summary for a time range")
async def overview(db: DB, queue: Queue, f: RangeFilters) -> dict[str, Any]:
    now = datetime.now(UTC)
    counts = q.outcome_counts(db, f)
    rates = q.call_rates(counts)
    avg_duration = db.execute(
        select(func.avg(Call.duration_ms)).where(
            *q.call_where(f), Call.outcome.in_(("successful", "unsuccessful", "failed"))
        )
    ).scalar_one()
    cost = db.execute(
        select(
            func.coalesce(func.sum(CostRecord.amount_cents), 0),
            func.count().filter(CostRecord.source == "estimated"),
            func.count(),
        )
        .join(Call, Call.id == CostRecord.call_id)
        .where(*q.call_where(f))
    ).one()
    open_incidents = db.execute(
        select(Incident.severity, func.count()).where(Incident.status != "resolved").group_by(Incident.severity)
    ).all()
    pipeline = q.pipeline_health(db, f.start, f.end)
    return {
        "range": {"from": f.start, "to": f.end, "agent_id": f.agent_id, "bucket": f.bucket},
        "calls": {
            "total": sum(counts.values()),
            "active": q.active_calls(db, now, f.agent_id),
            **counts,
            **rates,
            "avg_duration_ms": float(avg_duration) if avg_duration is not None else None,
        },
        "latency_ms": q.latency_percentiles(db, f, "e2e"),
        "cost": {
            "total_cents": float(cost[0]),
            "estimated_share": (cost[1] / cost[2]) if cost[2] else None,
            "calls_with_cost": int(cost[2]),
        },
        "queue": await run_in_threadpool(queue_snapshot, queue),
        "processing": pipeline,
        "incidents": {
            "open": sum(int(n) for _, n in open_incidents),
            "by_severity": {sev: int(n) for sev, n in open_incidents},
        },
        "timeseries": q.call_timeseries(db, f),
        "recent_activity": q.recent_activity(db),
    }


@router.get("/agents", summary="Per-agent call, latency and cost metrics")
def agents(db: DB, f: RangeFilters) -> dict[str, Any]:
    return {"items": q.agents_summary(db, f)}


@router.get("/analytics/latency", summary="Turn latency percentiles, distribution and trend")
def latency(
    db: DB,
    f: RangeFilters,
    component: Annotated[Literal["e2e", "llm", "tts"], Query()] = "e2e",
) -> dict[str, Any]:
    return {
        "component": component,
        "definition": "Turn-weighted percentiles over every per-turn latency sample whose call ended in range.",
        "percentiles": {c: q.latency_percentiles(db, f, c) for c in ("e2e", "llm", "tts")},
        "histogram": q.latency_histogram(db, f, component),
        "timeseries": q.latency_timeseries(db, f, component),
    }


@router.get("/reliability", summary="SLO status, error budgets, trends and breach history")
def reliability(
    db: DB,
    history_days: Annotated[int, Query(ge=1, le=90)] = 30,
) -> dict[str, Any]:
    now = datetime.now(UTC)
    slos = db.execute(select(SloConfig).order_by(SloConfig.key)).scalars().all()
    start = now - timedelta(days=history_days)
    return {
        "generated_at": now,
        "slos": [q.slo_status(db, s, now, history_days) for s in slos],
        "call_failure_trend": q.daily_failure_series(db, start, now),
        "pipeline": {
            "window": q.pipeline_health(db, start, now),
            "daily": q.daily_pipeline_series(db, start, now),
        },
        "notes": [
            "Call success SLOs measure application-level call outcomes reported by the voice platform.",
            "Pipeline delivery ratio measures VoiceOps' own event processing. The two are deliberately separate:"
            " a healthy pipeline can carry unhealthy calls, and vice versa.",
        ],
    }


@router.get("/costs", summary="Cost analytics, unit economics and monthly projection")
def costs(db: DB, f: RangeFilters) -> dict[str, Any]:
    return q.cost_summary(db, f, datetime.now(UTC))


@router.get("/processing/stats", summary="Event pipeline throughput, latency, retries, DLQ and workers")
async def processing_stats(
    db: DB,
    queue: Queue,
    window_minutes: Annotated[int, Query(ge=5, le=1440)] = 60,
) -> dict[str, Any]:
    stats = q.processing_stats(db, datetime.now(UTC), window_minutes)
    stats["queue"] = await run_in_threadpool(queue_snapshot, queue)
    return stats


@router.get("/meta", summary="Environment and data profile for the dashboard")
def meta(db: DB, settings: SettingsDep) -> dict[str, Any]:
    return {
        "app_env": settings.app_env,
        "providers": sorted(settings.provider_names),
        "simulation_enabled": settings.simulation_allowed,
        "data": q.data_profile(db),
        "version": "0.1.0",
    }
