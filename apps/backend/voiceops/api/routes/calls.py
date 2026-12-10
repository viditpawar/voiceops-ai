from __future__ import annotations

import uuid
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, Query

from voiceops.analytics import queries as q
from voiceops.api.deps import DB, RangeFilters, require_read
from voiceops.api.errors import ERROR_RESPONSES, APIError

router = APIRouter(prefix="/api/v1/calls", tags=["calls"], dependencies=[Depends(require_read)])

Outcome = Literal["successful", "unsuccessful", "failed", "not_connected", "in_progress"]
Status = Literal["registered", "ongoing", "ended", "not_connected", "error"]


@router.get("", summary="Search and paginate call history")
def list_calls(
    db: DB,
    f: RangeFilters,
    page: Annotated[int, Query(ge=1, le=10_000)] = 1,
    page_size: Annotated[int, Query(ge=1, le=200)] = 25,
    status: Annotated[Status | None, Query()] = None,
    outcome: Annotated[Outcome | None, Query()] = None,
    search: Annotated[str | None, Query(max_length=128, description="call id, correlation id or end reason")] = None,
    sort: Annotated[Literal["call_time", "duration", "latency"], Query()] = "call_time",
    order: Annotated[Literal["asc", "desc"], Query()] = "desc",
) -> dict[str, Any]:
    items, total = q.list_calls(
        db, f, page=page, page_size=page_size, status=status, outcome=outcome, q=search, sort=sort, order=order
    )
    return {
        "items": items,
        "page": page,
        "page_size": page_size,
        "total": total,
        "pages": (total + page_size - 1) // page_size,
    }


@router.get("/{call_id}", summary="Call detail with lifecycle timeline", responses=ERROR_RESPONSES)
def get_call(call_id: uuid.UUID, db: DB) -> dict[str, Any]:
    detail = q.call_detail(db, call_id)
    if detail is None:
        raise APIError(404, "not_found", "Call not found")
    return detail
