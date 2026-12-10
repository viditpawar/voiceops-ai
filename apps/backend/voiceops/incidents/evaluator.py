"""Incident evaluator.

One tick = one transaction guarded by ``pg_try_advisory_xact_lock`` so that with several
worker replicas exactly one evaluates at a time (the lock is released at commit and can't
leak through the connection pool).

Per rule and scope:
  firing & no open incident  -> open (unless the same rule/scope resolved within cooldown)
  firing & open incident     -> update last/peak value (timeline entry at most every 5 min)
  clear  & open incident     -> auto-resolve (if rule.auto_resolve)
  insufficient samples       -> no change (0 samples in window counts as clear)

Dedup guarantees come from the database: the partial unique index
``uq_incidents_open_rule_scope`` makes a second open incident for the same rule/scope
impossible, and ``uq_notifications_once`` makes a second notification row impossible.
Notifications are written as outbox rows in the same transaction and delivered after commit.
"""

from __future__ import annotations

import logging
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session, sessionmaker

from voiceops import metrics
from voiceops.config import Settings
from voiceops.db.models import AlertRule, Incident, IncidentEvent, Notification
from voiceops.incidents.notifiers import Notifier, build_notifiers
from voiceops.incidents.rules import METRIC_UNITS, METRICS, Observation, compare
from voiceops.queue.sqs import SqsQueue

log = logging.getLogger(__name__)

EVALUATOR_LOCK_ID = 0x564F_4F50  # "VOOP"
TIMELINE_UPDATE_INTERVAL = timedelta(minutes=5)


def format_value(metric: str, value: float) -> str:
    unit = METRIC_UNITS.get(metric, "")
    if unit == "ratio":
        return f"{value * 100:.1f}%"
    if unit == "ms":
        return f"{value:.0f} ms"
    if unit == "x":
        return f"{value:.1f}x"
    return f"{value:.0f} {unit}".strip()


class IncidentEvaluator:
    def __init__(
        self,
        settings: Settings,
        session_factory: sessionmaker[Session],
        queue: SqsQueue | None,
        notifiers: list[Notifier] | None = None,
    ) -> None:
        self.settings = settings
        self.session_factory = session_factory
        self.queue = queue
        self.notifiers = notifiers if notifiers is not None else build_notifiers(settings)

    def tick(self, now: datetime | None = None) -> dict[str, int]:
        now = now or datetime.now(UTC)
        stats = {"opened": 0, "updated": 0, "resolved": 0, "suppressed": 0}
        with self.session_factory() as s, s.begin():
            if not s.execute(select(func.pg_try_advisory_xact_lock(EVALUATOR_LOCK_ID))).scalar_one():
                return stats
            rules = s.execute(select(AlertRule).where(AlertRule.enabled).order_by(AlertRule.key)).scalars().all()
            for rule in rules:
                fn = METRICS.get(rule.metric)
                if fn is None:
                    continue
                try:
                    with s.begin_nested():
                        observations = fn(s, rule, now, self.queue)
                except Exception:
                    log.exception("metric evaluation failed", extra={"rule": rule.key})
                    continue
                seen = set()
                for obs in observations:
                    seen.add(obs.scope_key)
                    self._apply(s, rule, obs, now, stats)
                # Per-agent scopes that produced no data at all this window count as clear.
                if rule.scope == "per_agent":
                    for inc in self._open_for_rule(s, rule):
                        if inc.scope_key not in seen and rule.auto_resolve:
                            self._resolve(s, inc, now, "No traffic for this agent in the evaluation window", stats)
            self._update_gauges(s)
        self.deliver_notifications()
        if any(stats.values()):
            log.info("evaluation tick", extra=stats)
        return stats

    # ------------------------------------------------------------------ transitions
    def _open_for_rule(self, s: Session, rule: AlertRule) -> list[Incident]:
        return list(
            s.execute(
                select(Incident)
                .where(Incident.rule_id == rule.id, Incident.status != "resolved")
                .with_for_update(of=Incident)
            )
            .scalars()
            .all()
        )

    def _apply(self, s: Session, rule: AlertRule, obs: Observation, now: datetime, stats: dict[str, int]) -> None:
        current = s.execute(
            select(Incident)
            .where(Incident.rule_id == rule.id, Incident.scope_key == obs.scope_key, Incident.status != "resolved")
            .with_for_update(of=Incident)
        ).scalar_one_or_none()
        enough = obs.value is not None and obs.samples >= rule.min_samples
        firing = enough and compare(float(obs.value or 0), rule.comparator, rule.threshold)
        clear = (obs.samples == 0) or (enough and not firing)

        if firing:
            value = float(obs.value or 0)
            if current is None:
                self._open(s, rule, obs, value, now, stats)
            else:
                self._update(s, current, rule, obs, value, now, stats)
        elif clear and current is not None and rule.auto_resolve:
            msg = (
                "No samples in the evaluation window"
                if obs.samples == 0
                else f"{rule.metric} back to {format_value(rule.metric, float(obs.value or 0))} "
                f"(threshold {format_value(rule.metric, rule.threshold)})"
            )
            self._resolve(s, current, now, msg, stats)

    def _open(
        self, s: Session, rule: AlertRule, obs: Observation, value: float, now: datetime, stats: dict[str, int]
    ) -> None:
        last_resolved = s.execute(
            select(func.max(Incident.resolved_at)).where(
                Incident.rule_id == rule.id, Incident.scope_key == obs.scope_key
            )
        ).scalar_one_or_none()
        if last_resolved and last_resolved > now - timedelta(minutes=rule.cooldown_minutes):
            stats["suppressed"] += 1
            metrics.INCIDENT_TRANSITIONS.labels("suppressed_cooldown").inc()
            return
        title = rule.name + (f" - {obs.agent_name}" if obs.agent_name else "")
        incident_id = uuid.uuid4()
        inserted = s.execute(
            insert(Incident)
            .values(
                id=incident_id,
                rule_id=rule.id,
                scope_key=obs.scope_key,
                agent_id=obs.agent_id,
                title=title,
                severity=rule.severity,
                status="open",
                metric=rule.metric,
                threshold=rule.threshold,
                trigger_value=value,
                peak_value=value,
                last_value=value,
                context={**obs.context, "samples": obs.samples, "window_minutes": rule.window_minutes},
                investigation_steps=rule.investigation_steps,
                opened_at=now,
                last_evaluated_at=now,
            )
            .on_conflict_do_nothing(index_elements=["rule_id", "scope_key"], index_where=Incident.status != "resolved")
            .returning(Incident.id)
        ).scalar_one_or_none()
        if inserted is None:  # lost a race with another evaluator; it owns the incident
            return
        s.add(
            IncidentEvent(
                incident_id=incident_id,
                kind="opened",
                actor="evaluator",
                message=f"{rule.metric} = {format_value(rule.metric, value)} breached threshold "
                f"{format_value(rule.metric, rule.threshold)} over {rule.window_minutes} min "
                f"({obs.samples} samples)",
                data={"value": value, "threshold": rule.threshold, "samples": obs.samples, **obs.context},
            )
        )
        self._outbox(s, incident_id, "opened")
        stats["opened"] += 1
        metrics.INCIDENT_TRANSITIONS.labels("opened").inc()

    def _update(
        self,
        s: Session,
        inc: Incident,
        rule: AlertRule,
        obs: Observation,
        value: float,
        now: datetime,
        stats: dict[str, int],
    ) -> None:
        worse = compare(value, rule.comparator, inc.peak_value)
        if worse:
            inc.peak_value = value
        inc.last_value = value
        if now - inc.last_evaluated_at >= TIMELINE_UPDATE_INTERVAL:
            s.add(
                IncidentEvent(
                    incident_id=inc.id,
                    kind="metric_update",
                    actor="evaluator",
                    message=f"Still firing: {format_value(rule.metric, value)} "
                    f"(peak {format_value(rule.metric, inc.peak_value)})",
                    data={"value": value, "samples": obs.samples},
                )
            )
            inc.last_evaluated_at = now
        stats["updated"] += 1

    def _resolve(self, s: Session, inc: Incident, now: datetime, message: str, stats: dict[str, int]) -> None:
        inc.status = "resolved"
        inc.resolved_at = now
        inc.resolved_by = "auto"
        inc.resolution_note = message
        s.add(IncidentEvent(incident_id=inc.id, kind="auto_resolved", actor="evaluator", message=message))
        self._outbox(s, inc.id, "resolved")
        stats["resolved"] += 1
        metrics.INCIDENT_TRANSITIONS.labels("auto_resolved").inc()

    def _outbox(self, s: Session, incident_id: uuid.UUID, kind: str) -> None:
        for n in self.notifiers:
            s.execute(
                insert(Notification)
                .values(incident_id=incident_id, channel=n.channel, kind=kind, status="pending")
                .on_conflict_do_nothing(constraint="uq_notifications_once")
            )

    def _update_gauges(self, s: Session) -> None:
        counts = dict(
            s.execute(
                select(Incident.severity, func.count()).where(Incident.status != "resolved").group_by(Incident.severity)
            ).all()
        )
        for sev in ("critical", "high", "medium", "low"):
            metrics.INCIDENTS_OPEN.labels(sev).set(counts.get(sev, 0))

    # ------------------------------------------------------------------ delivery
    def deliver_notifications(self, limit: int = 50) -> int:
        by_channel = {n.channel: n for n in self.notifiers}
        delivered = 0
        with self.session_factory() as s, s.begin():
            pending = s.execute(
                select(Notification, Incident)
                .join(Incident, Incident.id == Notification.incident_id)
                .where(Notification.status == "pending")
                .order_by(Notification.id)
                .limit(limit)
                .with_for_update(of=Notification, skip_locked=True)
            ).all()
            for note, inc in pending:
                notifier = by_channel.get(note.channel)
                if notifier is None:
                    note.status, note.error = "skipped", "channel not configured"
                    continue
                payload: dict[str, Any] = {
                    "id": str(inc.id),
                    "title": inc.title,
                    "severity": inc.severity,
                    "metric": inc.metric,
                    "value": inc.last_value,
                    "threshold": inc.threshold,
                }
                note.attempts += 1
                try:
                    notifier.send(note.kind, payload)
                    note.status, note.sent_at, note.error = "sent", datetime.now(UTC), None
                    delivered += 1
                    metrics.NOTIFICATIONS.labels(note.channel, "sent").inc()
                    s.add(
                        IncidentEvent(
                            incident_id=inc.id,
                            kind="notification_sent",
                            actor=note.channel,
                            message=f"{note.kind} notification sent via {note.channel}",
                        )
                    )
                except Exception as exc:
                    note.error = str(exc)[:500]
                    note.status = "failed" if note.attempts >= 3 else "pending"
                    metrics.NOTIFICATIONS.labels(note.channel, "failed").inc()
        return delivered
