"""Fault injection for the failure simulation lab.

Two mechanisms, both inert unless ``simulation_allowed`` is true:

* Per-event directives attached by the synthetic simulator (deterministic):
  ``fault=transient, fail_attempts=N`` fails the first N attempts; ``fault=permanent``
  always fails (poison message). Only honoured for provider == "synthetic".
* Time-boxed chaos windows stored in ``app_settings['chaos']`` (set by lab scenarios):
  simulated database outage, random worker failures, added processing delay.
"""

from __future__ import annotations

import random
import threading
import time
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from voiceops.db.models import AppSetting
from voiceops.domain.events import NormalizedEvent
from voiceops.processing.errors import (
    SimulatedDatabaseOutage,
    SimulatedPermanentFailure,
    SimulatedTransientFailure,
)

CHAOS_KEY = "chaos"


@dataclass(slots=True)
class ChaosState:
    db_outage_until: datetime | None = None
    worker_failure_rate: float = 0.0
    worker_failure_until: datetime | None = None
    processing_delay_ms: int = 0
    processing_delay_until: datetime | None = None

    @classmethod
    def from_json(cls, value: dict[str, Any]) -> ChaosState:
        def dt(key: str) -> datetime | None:
            raw = value.get(key)
            return datetime.fromisoformat(raw) if raw else None

        return cls(
            db_outage_until=dt("db_outage_until"),
            worker_failure_rate=float(value.get("worker_failure_rate", 0.0)),
            worker_failure_until=dt("worker_failure_until"),
            processing_delay_ms=int(value.get("processing_delay_ms", 0)),
            processing_delay_until=dt("processing_delay_until"),
        )

    def active(self, now: datetime) -> dict[str, Any]:
        out: dict[str, Any] = {}
        if self.db_outage_until and self.db_outage_until > now:
            out["db_outage_until"] = self.db_outage_until.isoformat()
        if self.worker_failure_until and self.worker_failure_until > now:
            out["worker_failure_rate"] = self.worker_failure_rate
            out["worker_failure_until"] = self.worker_failure_until.isoformat()
        if self.processing_delay_until and self.processing_delay_until > now:
            out["processing_delay_ms"] = self.processing_delay_ms
            out["processing_delay_until"] = self.processing_delay_until.isoformat()
        return out


def load_chaos(session: Session) -> ChaosState:
    row = session.execute(select(AppSetting.value).where(AppSetting.key == CHAOS_KEY)).scalar_one_or_none()
    return ChaosState.from_json(row or {})


class FaultInjector:
    def __init__(
        self,
        enabled: bool,
        session_factory: sessionmaker[Session] | None,
        ttl_seconds: float = 2.0,
        rng: random.Random | None = None,
    ) -> None:
        self.enabled = enabled
        self._factory = session_factory
        self._ttl = ttl_seconds
        self._rng = rng or random.Random()
        self._lock = threading.Lock()
        self._cached: ChaosState = ChaosState()
        self._fetched_at = 0.0

    def _chaos(self) -> ChaosState:
        if self._factory is None:
            return self._cached
        with self._lock:
            if time.monotonic() - self._fetched_at > self._ttl:
                try:
                    with self._factory() as s:
                        self._cached = load_chaos(s)
                except Exception:  # noqa: S110 - chaos config is best-effort; real DB errors surface in processing
                    pass
                self._fetched_at = time.monotonic()
            return self._cached

    def before_processing(self, event: NormalizedEvent, attempt: int) -> None:
        if not self.enabled:
            return
        now = datetime.now(UTC)
        chaos = self._chaos()
        if chaos.db_outage_until and chaos.db_outage_until > now:
            raise SimulatedDatabaseOutage("simulated database connectivity interruption")
        if chaos.processing_delay_until and chaos.processing_delay_until > now and chaos.processing_delay_ms > 0:
            time.sleep(min(chaos.processing_delay_ms, 10_000) / 1000)
        if (
            chaos.worker_failure_until
            and chaos.worker_failure_until > now
            and self._rng.random() < chaos.worker_failure_rate
        ):
            raise SimulatedTransientFailure("simulated transient worker failure (chaos window)")
        directive = event.simulation
        if directive is None or event.provider != "synthetic":
            return
        if directive.fault == "permanent":
            raise SimulatedPermanentFailure("simulated permanent processing failure (poison message)")
        if directive.fault == "transient" and attempt <= directive.fail_attempts:
            raise SimulatedTransientFailure(
                f"simulated transient failure (attempt {attempt}/{directive.fail_attempts})"
            )
