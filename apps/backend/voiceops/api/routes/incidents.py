from __future__ import annotations

import uuid
from datetime import UTC, datetime
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, Field
from sqlalchemy import func, select

from voiceops.api.deps import DB, Admin, require_read
from voiceops.api.errors import ERROR_RESPONSES, APIError
from voiceops.db.models import Incident, IncidentEvent, Notification

router = APIRouter(prefix="/api/v1/incidents", tags=["incidents"])


def _incident(i: Incident) -> dict[str, Any]:
    return {
        "id": i.id,
        "title": i.title,
        "severity": i.severity,
        "status": i.status,
        "rule_key": i.rule.key if i.rule else None,
        "rule_name": i.rule.name if i.rule else None,
        "scope_key": i.scope_key,
        "agent_id": i.agent_id,
        "agent_name": i.agent.name if i.agent else None,
        "metric": i.metric,
        "threshold": i.threshold,
        "trigger_value": i.trigger_value,
        "peak_value": i.peak_value,
        "last_value": i.last_value,
        "context": i.context,
        "investigation_steps": i.investigation_steps,
        "opened_at": i.opened_at,
        "acknowledged_at": i.acknowledged_at,
        "acknowledged_by": i.acknowledged_by,
        "resolved_at": i.resolved_at,
        "resolved_by": i.resolved_by,
        "resolution_note": i.resolution_note,
        "duration_seconds": ((i.resolved_at or datetime.now(UTC)) - i.opened_at).total_seconds(),
    }


@router.get("", summary="List incidents", dependencies=[Depends(require_read)])
def list_incidents(
    db: DB,
    status: Annotated[Literal["open", "acknowledged", "resolved", "active"] | None, Query()] = None,
    severity: Annotated[Literal["critical", "high", "medium", "low"] | None, Query()] = None,
    page: Annotated[int, Query(ge=1)] = 1,
    page_size: Annotated[int, Query(ge=1, le=100)] = 25,
) -> dict[str, Any]:
    where = []
    if status == "active":
        where.append(Incident.status != "resolved")
    elif status:
        where.append(Incident.status == status)
    if severity:
        where.append(Incident.severity == severity)
    total = db.execute(select(func.count()).select_from(Incident).where(*where)).scalar_one()
    rows = (
        db.execute(
            select(Incident)
            .where(*where)
            .order_by(Incident.opened_at.desc())
            .limit(page_size)
            .offset((page - 1) * page_size)
        )
        .scalars()
        .all()
    )
    counts = dict(db.execute(select(Incident.status, func.count()).group_by(Incident.status)).all())
    return {
        "items": [_incident(i) for i in rows],
        "total": int(total),
        "page": page,
        "page_size": page_size,
        "counts": {k: int(v) for k, v in counts.items()},
    }


@router.get(
    "/{incident_id}",
    summary="Incident detail with timeline",
    dependencies=[Depends(require_read)],
    responses=ERROR_RESPONSES,
)
def get_incident(incident_id: uuid.UUID, db: DB) -> dict[str, Any]:
    inc = db.get(Incident, incident_id)
    if inc is None:
        raise APIError(404, "not_found", "Incident not found")
    timeline = (
        db.execute(
            select(IncidentEvent)
            .where(IncidentEvent.incident_id == incident_id)
            .order_by(IncidentEvent.created_at, IncidentEvent.id)
        )
        .scalars()
        .all()
    )
    notes = (
        db.execute(select(Notification).where(Notification.incident_id == incident_id).order_by(Notification.id))
        .scalars()
        .all()
    )
    return {
        **_incident(inc),
        "timeline": [
            {"kind": e.kind, "message": e.message, "actor": e.actor, "data": e.data, "created_at": e.created_at}
            for e in timeline
        ],
        "notifications": [
            {
                "channel": n.channel,
                "kind": n.kind,
                "status": n.status,
                "attempts": n.attempts,
                "error": n.error,
                "sent_at": n.sent_at,
            }
            for n in notes
        ],
    }


class AckRequest(BaseModel):
    note: str | None = Field(default=None, max_length=1000)


class ResolveRequest(BaseModel):
    note: str = Field(min_length=1, max_length=2000)


def _locked(db: DB, incident_id: uuid.UUID) -> Incident:
    inc = db.execute(
        select(Incident).where(Incident.id == incident_id).with_for_update(of=Incident)
    ).scalar_one_or_none()
    if inc is None:
        raise APIError(404, "not_found", "Incident not found")
    return inc


@router.post("/{incident_id}/acknowledge", summary="Acknowledge an incident (admin)", responses=ERROR_RESPONSES)
def acknowledge(incident_id: uuid.UUID, body: AckRequest, db: DB, actor: Admin) -> dict[str, Any]:
    with db.begin():
        inc = _locked(db, incident_id)
        if inc.status != "open":
            raise APIError(409, "invalid_transition", f"Cannot acknowledge an incident that is {inc.status}")
        inc.status, inc.acknowledged_at, inc.acknowledged_by = "acknowledged", datetime.now(UTC), actor
        db.add(
            IncidentEvent(
                incident_id=inc.id, kind="acknowledged", actor=actor, message=body.note or f"Acknowledged by {actor}"
            )
        )
    return _incident(inc)


@router.post("/{incident_id}/resolve", summary="Resolve an incident (admin)", responses=ERROR_RESPONSES)
def resolve(incident_id: uuid.UUID, body: ResolveRequest, db: DB, actor: Admin) -> dict[str, Any]:
    with db.begin():
        inc = _locked(db, incident_id)
        if inc.status == "resolved":
            raise APIError(409, "invalid_transition", "Incident is already resolved")
        now = datetime.now(UTC)
        inc.status, inc.resolved_at, inc.resolved_by, inc.resolution_note = "resolved", now, actor, body.note
        db.add(IncidentEvent(incident_id=inc.id, kind="resolved", actor=actor, message=body.note))
    return _incident(inc)
