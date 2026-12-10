"""Retention: purge bulky/old operational data while keeping dedup keys.

``provider_events`` rows are kept (their unique dedup key is what makes late duplicates
and DLQ replays safe); only the payload is nulled after EVENT_RETENTION_DAYS.
Processing-attempt audit rows are deleted after ATTEMPT_RETENTION_DAYS.
"""

from __future__ import annotations

import logging
from datetime import UTC, datetime, timedelta

from sqlalchemy import delete, update

from voiceops.config import Settings
from voiceops.db.models import EventProcessingAttempt, ProviderEvent
from voiceops.db.session import session_scope

log = logging.getLogger(__name__)


def run_retention(settings: Settings, now: datetime | None = None) -> dict[str, int]:
    now = now or datetime.now(UTC)
    with session_scope() as s:
        purged_result = s.execute(
            update(ProviderEvent)
            .where(
                ProviderEvent.received_at < now - timedelta(days=settings.event_retention_days),
                ProviderEvent.payload.is_not(None),
            )
            .values(payload=None)
        )
        deleted_result = s.execute(
            delete(EventProcessingAttempt).where(
                EventProcessingAttempt.created_at < now - timedelta(days=settings.attempt_retention_days)
            )
        )
        purged = int(getattr(purged_result, "rowcount", 0) or 0)
        deleted = int(getattr(deleted_result, "rowcount", 0) or 0)
    if purged or deleted:
        log.info("retention applied", extra={"payloads_purged": purged, "attempts_deleted": deleted})
    return {"payloads_purged": purged, "attempts_deleted": deleted}
