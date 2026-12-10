"""Idempotent, order-independent application of a NormalizedEvent to call state.

Everything happens in one database transaction:

1. Claim the dedup key: ``INSERT provider_events ... ON CONFLICT DO NOTHING``.
   If nothing was inserted the event was already processed (or is being processed
   by a concurrent worker, in which case Postgres blocks until that transaction
   ends) -> DUPLICATE, no side effects.
2. Upsert the agent and the call row, then lock the call (``SELECT ... FOR UPDATE``)
   so concurrent events for the same call serialize.
3. Merge the event into the call deterministically (see ``_merge``).
4. Insert turn-latency samples (unique per call/component/seq) and upsert the single
   cost record (unique per call).

Because every side effect is either in this transaction or keyed by a unique
constraint, at-least-once delivery (SQS duplicates, provider retries, DLQ replay,
crash-after-commit) can never double count calls, latency samples, or cost.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import UTC, datetime
from enum import StrEnum
from typing import Any

from sqlalchemy import select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from voiceops.db.models import Agent, Call, CallLatencySample, CostRecord, EventProcessingAttempt, ProviderEvent
from voiceops.domain.classification import classify
from voiceops.domain.events import EVENT_PRECEDENCE, STATUS_RANK, CallStatus, EventType, NormalizedEvent

LATENCY_SAMPLE_COMPONENTS = ("e2e", "llm", "tts")
_SAMPLE_INSERT = insert(CallLatencySample).on_conflict_do_nothing(constraint="uq_latency_samples")
_EPOCH = datetime(1970, 1, 1, tzinfo=UTC)

# Fields copied from the newest lifecycle snapshot; older snapshots only fill gaps.
SNAPSHOT_FIELDS = (
    "call_type",
    "direction",
    "started_at",
    "ended_at",
    "duration_ms",
    "disconnection_reason",
    "end_category",
    "call_successful",
    "user_sentiment",
    "in_voicemail",
)

# When the provider omits call_status, infer it from the lifecycle event.
_IMPLIED_STATUS = {
    EventType.CALL_STARTED: CallStatus.ONGOING,
    EventType.CALL_ENDED: CallStatus.ENDED,
    EventType.CALL_ANALYZED: CallStatus.ENDED,
}


class ProcessResult(StrEnum):
    PROCESSED = "processed"
    DUPLICATE = "duplicate"


@dataclass(slots=True)
class ProcessOutcome:
    result: ProcessResult
    call_id: uuid.UUID | None = None
    changed_fields: tuple[str, ...] = ()


def process_event(
    session: Session,
    event: NormalizedEvent,
    *,
    message_id: str | None = None,
    attempt: int = 1,
    is_replay: bool = False,
    worker_id: str | None = None,
    started_monotonic_ms: float | None = None,
) -> ProcessOutcome:
    """Apply ``event`` within the caller's transaction. Caller commits."""
    event_id = session.execute(
        insert(ProviderEvent)
        .values(
            provider=event.provider,
            dedup_key=event.dedup_key,
            event_type=event.event_type.value,
            external_call_id=event.external_call_id,
            occurred_at=event.occurred_at,
            received_at=event.received_at,
            correlation_id=event.correlation_id,
            is_replay=is_replay,
            payload=_redacted_payload(event),
        )
        .on_conflict_do_nothing(constraint="uq_provider_events_dedup")
        .returning(ProviderEvent.id)
    ).scalar_one_or_none()
    if event_id is None:
        return ProcessOutcome(ProcessResult.DUPLICATE)

    agent_id = _upsert_agent(session, event)
    call = _lock_call(session, event, agent_id)
    changed = _merge(session, call, event, agent_id)
    session.execute(update(ProviderEvent).where(ProviderEvent.id == event_id).values(call_id=call.id))

    now = datetime.now(UTC)
    session.add(
        EventProcessingAttempt(
            provider=event.provider,
            dedup_key=event.dedup_key,
            message_id=message_id,
            attempt=attempt,
            outcome="processed",
            duration_ms=None,
            end_to_end_ms=(now - event.received_at).total_seconds() * 1000,
            is_replay=is_replay,
            worker_id=worker_id,
        )
    )
    return ProcessOutcome(ProcessResult.PROCESSED, call.id, tuple(changed))


def _redacted_payload(event: NormalizedEvent) -> dict[str, Any]:
    # The normalized event is already PII-free; drop bulky latency arrays (stored as samples).
    data = event.model_dump(mode="json", exclude={"simulation"})
    for summary in data.get("latency", {}).values():
        summary.pop("values", None)
    return data


def _upsert_agent(session: Session, event: NormalizedEvent) -> uuid.UUID | None:
    if not event.external_agent_id:
        return None
    session.execute(
        insert(Agent)
        .values(
            id=uuid.uuid4(),
            provider=event.provider,
            external_agent_id=event.external_agent_id,
            name=event.agent_name,
            is_synthetic=event.is_synthetic,
        )
        .on_conflict_do_nothing(constraint="uq_agents_provider_external")
    )
    row = session.execute(
        select(Agent.id, Agent.name).where(
            Agent.provider == event.provider, Agent.external_agent_id == event.external_agent_id
        )
    ).one()
    if event.agent_name and row.name != event.agent_name:
        session.execute(update(Agent).where(Agent.id == row.id).values(name=event.agent_name))
    return uuid.UUID(str(row.id))


def _lock_call(session: Session, event: NormalizedEvent, agent_id: uuid.UUID | None) -> Call:
    session.execute(
        insert(Call)
        .values(
            id=uuid.uuid4(),
            provider=event.provider,
            external_call_id=event.external_call_id,
            agent_id=agent_id,
            status=CallStatus.REGISTERED.value,
            status_rank=0,
            status_event_precedence=-1,
            outcome="in_progress",
            call_time=event.started_at or event.ended_at or event.occurred_at,
            correlation_id=event.correlation_id,
            is_synthetic=event.is_synthetic,
            first_event_at=event.occurred_at,
            last_event_at=event.occurred_at,
            provenance={},
        )
        .on_conflict_do_nothing(constraint="uq_calls_provider_external")
    )
    call = session.execute(
        select(Call)
        .where(Call.provider == event.provider, Call.external_call_id == event.external_call_id)
        .with_for_update(of=Call)
        .execution_options(populate_existing=True)
    ).scalar_one()
    return call


_TERMINAL_STATUSES = frozenset({CallStatus.ENDED.value, CallStatus.NOT_CONNECTED.value, CallStatus.ERROR.value})


def _merge(session: Session, call: Call, event: NormalizedEvent, agent_id: uuid.UUID | None) -> list[str]:
    changed: list[str] = []
    precedence = EVENT_PRECEDENCE[event.event_type]
    # Total order over snapshots: (lifecycle precedence, provider timestamp). Independent of
    # arrival order, so replays and reordering converge to the same final state.
    newer = (precedence, event.occurred_at) >= (call.status_event_precedence, call.status_occurred_at or _EPOCH)

    if agent_id and call.agent_id is None:
        call.agent_id = agent_id
        changed.append("agent_id")

    status = event.call_status or _IMPLIED_STATUS[event.event_type]
    rank = STATUS_RANK[status]
    if rank > call.status_rank or (rank == call.status_rank and newer):
        if call.status != status.value:
            changed.append("status")
        call.status = status.value
        call.status_rank = rank

    # A provider-supplied value always replaces one VoiceOps derived itself.
    derived = {k for k, v in (call.provenance or {}).items() if v == "derived" and k == "ended_at"}
    for name in SNAPSHOT_FIELDS:
        value = getattr(event, name)
        if value is None:
            continue
        value = value.value if hasattr(value, "value") and not isinstance(value, bool) else value
        if (newer or getattr(call, name) is None or name in derived) and getattr(call, name) != value:
            setattr(call, name, value)
            changed.append(name)
            derived.discard(name)

    if newer:
        call.status_event_precedence = precedence
        call.status_occurred_at = event.occurred_at

    if event.event_type is EventType.CALL_ANALYZED:
        call.analyzed = True

    if status.value in _TERMINAL_STATUSES and call.ended_at is None and call.status_rank == rank:
        # A terminal event without an end time (allowed by the generic format) would otherwise
        # never count in end-time windows (failure-rate rules, error budget).
        call.ended_at = event.occurred_at
        changed.append("ended_at")
        derived_end = True
    else:
        derived_end = False

    if event.latency:
        if newer or call.e2e_p50_ms is None:
            _apply_latency_summary(call, event)
            changed.append("latency")
        # Samples are immutable per call and component, written from the first snapshot that
        # carries them, whichever that is. Gating on the summary instead dropped samples when
        # a summary-only snapshot arrived first.
        if _write_missing_samples(session, call, event):
            changed.append("latency_samples")

    if event.cost_cents is not None and event.cost_source:
        _upsert_cost(session, call, event, precedence)
        changed.append("cost")

    call.call_time = call.started_at or call.ended_at or call.call_time
    call.first_event_at = min(call.first_event_at or event.occurred_at, event.occurred_at)
    call.last_event_at = max(call.last_event_at or event.occurred_at, event.occurred_at)
    call.outcome = classify(call.status, call.end_category, call.call_successful).value
    prov = dict(call.provenance or {})
    for k, v in event.provenance.items():
        if newer or k not in prov:
            prov[k] = v
    if derived_end:
        prov["ended_at"] = "derived"
    elif prov.get("ended_at") == "derived" and "ended_at" in changed:
        del prov["ended_at"]
    call.provenance = prov
    return changed


def _apply_latency_summary(call: Call, event: NormalizedEvent) -> None:
    e2e, llm, tts = (event.latency.get(c) for c in ("e2e", "llm", "tts"))
    if e2e:
        call.e2e_p50_ms, call.e2e_p95_ms, call.e2e_p99_ms = e2e.p50, e2e.p95, e2e.p99
    if llm:
        call.llm_p50_ms = llm.p50
    if tts:
        call.tts_p50_ms = tts.p50


def _write_missing_samples(session: Session, call: Call, event: NormalizedEvent) -> bool:
    offered = [c for c in LATENCY_SAMPLE_COMPONENTS if (summary := event.latency.get(c)) is not None and summary.values]
    if not offered:
        return False
    present = set(
        session.scalars(
            select(CallLatencySample.component)
            .where(CallLatencySample.call_id == call.id, CallLatencySample.component.in_(offered))
            .distinct()
        )
    )
    # Samples are bucketed by call end time (when the full latency summary becomes known).
    observed_at = event.ended_at or call.ended_at or event.occurred_at
    rows = [
        {"call_id": call.id, "component": comp, "seq": i, "value_ms": float(v), "observed_at": observed_at}
        for comp in offered
        if comp not in present
        for i, v in enumerate(event.latency[comp].values)
    ]
    if not rows:
        return False
    # executemany with one cached statement (a multi-row VALUES clause would be recompiled
    # for every distinct row count); ON CONFLICT keeps it idempotent under concurrency.
    session.execute(_SAMPLE_INSERT, rows)
    return True


def _upsert_cost(session: Session, call: Call, event: NormalizedEvent, precedence: int) -> None:
    stmt = insert(CostRecord).values(
        call_id=call.id,
        agent_id=call.agent_id,
        amount_cents=event.cost_cents,
        source=event.cost_source,
        pricing_label=event.pricing_label,
        snapshot_precedence=precedence,
        duration_ms=event.duration_ms,
        incurred_at=event.ended_at or call.ended_at or event.occurred_at,
    )
    excluded = stmt.excluded
    # Replace only with a better snapshot: reported beats estimated; otherwise the later
    # lifecycle snapshot wins (e.g. call_analyzed carries final cost after transfers).
    better = ((excluded.source == "reported") & (CostRecord.source == "estimated")) | (
        (excluded.source == CostRecord.source) & (excluded.snapshot_precedence >= CostRecord.snapshot_precedence)
    )
    session.execute(
        stmt.on_conflict_do_update(
            constraint="uq_cost_records_call",
            set_={
                "amount_cents": excluded.amount_cents,
                "source": excluded.source,
                "pricing_label": excluded.pricing_label,
                "snapshot_precedence": excluded.snapshot_precedence,
                "duration_ms": excluded.duration_ms,
                "incurred_at": excluded.incurred_at,
                "agent_id": excluded.agent_id,
            },
            where=better,
        )
    )
