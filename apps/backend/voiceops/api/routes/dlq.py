"""Dead-letter queue inspection and controlled replay (admin only: payloads are operational data)."""

from __future__ import annotations

import json
from typing import Annotated, Any

from fastapi import APIRouter, Query
from fastapi.concurrency import run_in_threadpool
from pydantic import BaseModel, Field, model_validator

from voiceops.api.deps import DB, Admin, Queue
from voiceops.api.errors import APIError
from voiceops.db.models import ReplayRun
from voiceops.queue.sqs import failure_details

router = APIRouter(prefix="/api/v1/dlq", tags=["dead-letter queue"])
MAX_REPLAY = 100


def _summarize(body: str) -> dict[str, Any]:
    try:
        data = json.loads(body)
        return {k: data.get(k) for k in ("provider", "event_type", "external_call_id", "dedup_key", "received_at")}
    except (ValueError, AttributeError):
        return {"undecodable": True}


@router.get("/messages", summary="Peek at dead-lettered messages (admin)")
async def list_messages(queue: Queue, _actor: Admin, limit: Annotated[int, Query(ge=1, le=100)] = 50) -> dict[str, Any]:
    msgs = await run_in_threadpool(queue.peek_dlq, limit)
    items = []
    for m in sorted(msgs, key=lambda x: x.sent_at or 0, reverse=True):
        a = m.attributes
        failure = failure_details(a)
        attempts = failure.get("attempts")
        items.append(
            {
                "message_id": m.message_id,
                "sent_at": m.sent_at,
                "receive_count": m.receive_count,
                "error_type": a.get("error_type") or "unknown (native redrive)",
                "error_message": failure.get("message"),
                "attempts": attempts if isinstance(attempts, int) else None,
                "failed_at": failure.get("failed_at"),
                "correlation_id": a.get("correlation_id"),
                "event": _summarize(m.body),
            }
        )
    return {"items": items, "count": len(items)}


class ReplayRequest(BaseModel):
    message_ids: list[str] | None = Field(default=None, max_length=MAX_REPLAY)
    all: bool = False
    limit: int = Field(default=MAX_REPLAY, ge=1, le=MAX_REPLAY)

    @model_validator(mode="after")
    def _one_of(self) -> ReplayRequest:
        if bool(self.message_ids) == self.all:
            raise ValueError("Provide either message_ids or all=true")
        return self


@router.post("/replay", summary="Replay dead-lettered messages to the main queue (admin)")
async def replay(body: ReplayRequest, queue: Queue, db: DB, actor: Admin) -> dict[str, Any]:
    ids = set(body.message_ids) if body.message_ids else None
    # Audit first: the run is recorded before any message moves, so a replay can never
    # happen without a trace (if the database is down, nothing is replayed).
    run = ReplayRun(
        requested_by=actor,
        requested=len(ids) if ids else body.limit,
        replayed=0,
        failed=0,
        not_found=0,
        details={"status": "started", "message_ids": sorted(ids) if ids else None},
    )
    db.add(run)
    db.commit()
    try:
        result = await run_in_threadpool(queue.replay_from_dlq, ids, body.limit if ids is None else len(ids))
    except Exception as exc:
        run.details = {**run.details, "status": "queue_unavailable"}
        db.commit()
        raise APIError(503, "queue_unavailable", "Dead-letter queue unavailable") from exc
    run.replayed = len(result["replayed"])
    run.failed = len(result["failed"])
    run.not_found = len(result["not_found"])
    run.details = {**result, "status": "completed"}
    db.commit()
    return {
        "id": run.id,
        **result,
        "note": "Replayed events are deduplicated by the worker; already-processed events become no-ops.",
    }
