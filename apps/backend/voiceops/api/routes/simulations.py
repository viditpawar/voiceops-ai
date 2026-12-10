"""Failure simulation lab. Disabled unless simulation is allowed (off by default in production)."""

from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, Depends, Query, Request
from pydantic import BaseModel, Field
from sqlalchemy import select

from voiceops.api.deps import DB, Admin, SettingsDep, require_read
from voiceops.api.errors import APIError
from voiceops.db.models import SimulationRun
from voiceops.processing.faults import load_chaos
from voiceops.simulator.generator import AGENTS
from voiceops.simulator.runner import SimulationBusy, SimulationRunner
from voiceops.simulator.scenarios import SCENARIOS

router = APIRouter(prefix="/api/v1/simulations", tags=["simulation lab"])


def _enabled(settings: SettingsDep) -> None:
    if not settings.simulation_allowed:
        raise APIError(404, "simulation_disabled", "The simulation lab is disabled in this environment")


def _run(r: SimulationRun) -> dict[str, Any]:
    return {
        "id": r.id,
        "scenario": r.scenario,
        "title": SCENARIOS[r.scenario].title if r.scenario in SCENARIOS else r.scenario,
        "params": r.params,
        "status": r.status,
        "requested_by": r.requested_by,
        "result": r.result,
        "error": r.error,
        "created_at": r.created_at,
        "finished_at": r.finished_at,
    }


@router.get(
    "/scenarios", summary="Available scenarios and parameters", dependencies=[Depends(require_read), Depends(_enabled)]
)
def scenarios() -> dict[str, Any]:
    return {
        "items": [
            {
                "key": s.key,
                "title": s.title,
                "description": s.description,
                "category": s.category,
                "params": [
                    {
                        "name": p.name,
                        "type": p.type,
                        "default": p.default,
                        "min": p.min,
                        "max": p.max,
                        "description": p.description,
                    }
                    for p in s.params
                ],
            }
            for s in SCENARIOS.values()
        ],
        "agents": [{"id": a.id, "name": a.name} for a in AGENTS],
    }


@router.get(
    "",
    summary="Recent simulation runs and active chaos windows",
    dependencies=[Depends(require_read), Depends(_enabled)],
)
def list_runs(db: DB, limit: Annotated[int, Query(ge=1, le=100)] = 20) -> dict[str, Any]:
    from datetime import UTC, datetime

    runs = db.execute(select(SimulationRun).order_by(SimulationRun.created_at.desc()).limit(limit)).scalars().all()
    return {"items": [_run(r) for r in runs], "chaos": load_chaos(db).active(datetime.now(UTC))}


class SimulationRequest(BaseModel):
    scenario: str = Field(min_length=1, max_length=64)
    params: dict[str, Any] = Field(default_factory=dict)


@router.post("", status_code=202, summary="Start a simulation run (admin)", dependencies=[Depends(_enabled)])
def start(body: SimulationRequest, request: Request, actor: Admin) -> dict[str, Any]:
    if body.scenario not in SCENARIOS:
        raise APIError(422, "unknown_scenario", f"Unknown scenario {body.scenario!r}")
    runner: SimulationRunner = request.app.state.simulation_runner
    try:
        run = runner.start(body.scenario, body.params, actor)
    except ValueError as exc:
        raise APIError(422, "invalid_params", str(exc)) from exc
    except SimulationBusy as exc:
        raise APIError(409, "simulation_busy", str(exc)) from exc
    return _run(run)


@router.post("/chaos/clear", summary="End all active chaos windows now (admin)", dependencies=[Depends(_enabled)])
def clear_chaos(request: Request, _actor: Admin) -> dict[str, str]:
    runner: SimulationRunner = request.app.state.simulation_runner
    runner.clear_chaos()
    return {"status": "cleared"}
