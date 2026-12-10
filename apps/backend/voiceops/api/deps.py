from __future__ import annotations

import hmac
import re
import uuid
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from typing import Annotated

from fastapi import Depends, Header, Query, Request
from sqlalchemy.orm import Session

from voiceops.analytics.queries import Filters
from voiceops.api.errors import APIError
from voiceops.config import Settings
from voiceops.db.session import get_session_factory
from voiceops.queue.sqs import SqsQueue

_ACTOR_RE = re.compile(r"^[A-Za-z0-9 ._@:\-]{1,64}$")


def get_settings_dep(request: Request) -> Settings:
    settings: Settings = request.app.state.settings
    return settings


def get_db() -> Iterator[Session]:
    session = get_session_factory()()
    try:
        yield session
    finally:
        session.close()


def get_queue(request: Request) -> SqsQueue:
    queue: SqsQueue = request.app.state.queue
    return queue


DB = Annotated[Session, Depends(get_db)]
Queue = Annotated[SqsQueue, Depends(get_queue)]
SettingsDep = Annotated[Settings, Depends(get_settings_dep)]


def _bearer(authorization: str | None) -> str | None:
    if not authorization or not authorization.lower().startswith("bearer "):
        return None
    return authorization[7:].strip() or None


def _matches(token: str | None, expected: str | None) -> bool:
    return bool(token and expected and hmac.compare_digest(token.encode(), expected.encode()))


def require_admin(
    settings: SettingsDep,
    authorization: Annotated[str | None, Header()] = None,
    x_actor: Annotated[str | None, Header(description="Human operator name for audit trails")] = None,
) -> str:
    """Admin bearer token for mutating/sensitive operations. Returns the audit actor."""
    if not _matches(_bearer(authorization), settings.admin_api_token.get_secret_value()):
        raise APIError(401, "unauthorized", "Admin bearer token required", headers={"WWW-Authenticate": "Bearer"})
    if x_actor and _ACTOR_RE.match(x_actor):
        return x_actor
    return "admin"


def require_read(settings: SettingsDep, authorization: Annotated[str | None, Header()] = None) -> None:
    """Read endpoints are open unless READ_API_TOKEN is configured."""
    if settings.read_api_token is None:
        return
    token = _bearer(authorization)
    if _matches(token, settings.read_api_token.get_secret_value()) or _matches(
        token, settings.admin_api_token.get_secret_value()
    ):
        return
    raise APIError(401, "unauthorized", "Read token required", headers={"WWW-Authenticate": "Bearer"})


Admin = Annotated[str, Depends(require_admin)]


def range_filters(
    start: Annotated[
        datetime | None, Query(alias="from", description="ISO-8601 start (inclusive), default now-24h")
    ] = None,
    end: Annotated[datetime | None, Query(alias="to", description="ISO-8601 end (exclusive), default now")] = None,
    agent_id: Annotated[uuid.UUID | None, Query()] = None,
) -> Filters:
    now = datetime.now(UTC)
    end = _aware(end) if end else now
    start = _aware(start) if start else end - timedelta(hours=24)
    if start >= end:
        raise APIError(422, "invalid_range", "'from' must be earlier than 'to'")
    if end - start > timedelta(days=400):
        raise APIError(422, "invalid_range", "Range may not exceed 400 days")
    return Filters(start, end, agent_id)


def _aware(dt: datetime) -> datetime:
    return dt if dt.tzinfo else dt.replace(tzinfo=UTC)


RangeFilters = Annotated[Filters, Depends(range_filters)]
