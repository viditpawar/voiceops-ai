"""Runs lab scenarios in the background inside the API process and records the outcome."""

from __future__ import annotations

import logging
import threading
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session, sessionmaker

from voiceops.config import Settings
from voiceops.db.models import AppSetting, SimulationRun
from voiceops.processing.faults import CHAOS_KEY, ChaosState
from voiceops.simulator.client import SendStats, WebhookClient
from voiceops.simulator.scenarios import SCENARIOS, build_plan, validate_params

log = logging.getLogger(__name__)
MAX_CONCURRENT_RUNS = 2


class SimulationBusy(Exception):
    pass


class SimulationRunner:
    def __init__(self, settings: Settings, session_factory: sessionmaker[Session]) -> None:
        self.settings = settings
        self.session_factory = session_factory
        self.executor = ThreadPoolExecutor(max_workers=MAX_CONCURRENT_RUNS, thread_name_prefix="simulation")
        self.stop_event = threading.Event()

    def start(self, key: str, raw_params: dict[str, Any], actor: str) -> SimulationRun:
        scenario = SCENARIOS[key]
        params = validate_params(scenario, raw_params, self.settings.simulation_max_calls)
        with self.session_factory() as s, s.begin():
            running = s.execute(
                select(func.count()).select_from(SimulationRun).where(SimulationRun.status == "running")
            ).scalar_one()
            if running >= MAX_CONCURRENT_RUNS:
                raise SimulationBusy("Too many simulations running; wait for one to finish")
            run = SimulationRun(id=uuid.uuid4(), scenario=key, params=params, status="running", requested_by=actor)
            s.add(run)
        self.executor.submit(self._run, run.id, key, params)
        return run

    def _run(self, run_id: uuid.UUID, key: str, params: dict[str, Any]) -> None:
        client = WebhookClient(
            self.settings.simulation_target_url,
            self.settings.synthetic_webhook_secret.get_secret_value(),
            concurrency=16,
        )
        try:
            plan = build_plan(key, params, str(run_id))
            if plan.chaos:
                self._apply_chaos(plan.chaos)
            stats: SendStats = client.send_all(plan.deliveries, stop=self.stop_event)
            result = {
                **stats.as_dict(),
                "planned_deliveries": len(plan.deliveries),
                "expectations": plan.expectations,
                "chaos": plan.chaos,
            }
            self._finish(run_id, "completed", result, None)
        except Exception as exc:
            log.exception("simulation failed", extra={"scenario": key})
            self._finish(run_id, "failed", {}, str(exc)[:500])
        finally:
            client.close()

    def _apply_chaos(self, chaos: dict[str, Any]) -> None:
        with self.session_factory() as s, s.begin():
            row = s.get(AppSetting, CHAOS_KEY, with_for_update=True)
            current = ChaosState.from_json(row.value if row else {}).active(datetime.now(UTC))
            value = {**current, **chaos}
            if row is None:
                s.add(AppSetting(key=CHAOS_KEY, value=value))
            else:
                row.value = value

    def _finish(self, run_id: uuid.UUID, status: str, result: dict[str, Any], error: str | None) -> None:
        with self.session_factory() as s, s.begin():
            run = s.get(SimulationRun, run_id)
            if run is not None:
                run.status, run.result, run.error, run.finished_at = status, result, error, datetime.now(UTC)

    def clear_chaos(self) -> None:
        with self.session_factory() as s, s.begin():
            row = s.get(AppSetting, CHAOS_KEY, with_for_update=True)
            if row is not None:
                row.value = {}

    def recover_stale_runs(self) -> None:
        """Runs left 'running' by a previous API process can never finish; mark them."""
        with self.session_factory() as s, s.begin():
            for run in s.execute(select(SimulationRun).where(SimulationRun.status == "running")).scalars():
                run.status, run.error, run.finished_at = "failed", "interrupted by API restart", datetime.now(UTC)

    def shutdown(self) -> None:
        self.stop_event.set()
        self.executor.shutdown(wait=False, cancel_futures=True)
