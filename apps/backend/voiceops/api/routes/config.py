"""SLO, alert-rule and budget configuration."""

from __future__ import annotations

import uuid
from typing import Any, Literal

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field, model_validator
from sqlalchemy import select

from voiceops.analytics.queries import get_setting, slo_definition
from voiceops.api.deps import DB, Admin, require_read
from voiceops.api.errors import ERROR_RESPONSES, APIError
from voiceops.db.models import AlertRule, AppSetting, SloConfig

router = APIRouter(prefix="/api/v1", tags=["configuration"])


def _slo(s: SloConfig) -> dict[str, Any]:
    return {
        "id": s.id,
        "key": s.key,
        "name": s.name,
        "slo_type": s.slo_type,
        "target": s.target,
        "threshold_ms": s.threshold_ms,
        "window_days": s.window_days,
        "agent_id": s.agent_id,
        "enabled": s.enabled,
        "definition": slo_definition(s),
    }


def _rule(r: AlertRule) -> dict[str, Any]:
    return {
        "id": r.id,
        "key": r.key,
        "name": r.name,
        "metric": r.metric,
        "comparator": r.comparator,
        "threshold": r.threshold,
        "window_minutes": r.window_minutes,
        "min_samples": r.min_samples,
        "severity": r.severity,
        "scope": r.scope,
        "cooldown_minutes": r.cooldown_minutes,
        "auto_resolve": r.auto_resolve,
        "enabled": r.enabled,
        "investigation_steps": r.investigation_steps,
    }


@router.get("/slos", summary="List SLO configurations", dependencies=[Depends(require_read)])
def list_slos(db: DB) -> dict[str, Any]:
    return {"items": [_slo(s) for s in db.execute(select(SloConfig).order_by(SloConfig.key)).scalars()]}


class SloUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=200)
    target: float | None = Field(default=None, gt=0.5, lt=1.0)
    threshold_ms: float | None = Field(default=None, gt=0, le=60_000)
    window_days: int | None = Field(default=None, ge=1, le=90)
    enabled: bool | None = None


@router.put("/slos/{slo_id}", summary="Update an SLO (admin)", responses=ERROR_RESPONSES)
def update_slo(slo_id: uuid.UUID, body: SloUpdate, db: DB, _actor: Admin) -> dict[str, Any]:
    with db.begin():
        slo = db.get(SloConfig, slo_id, with_for_update=True)
        if slo is None:
            raise APIError(404, "not_found", "SLO not found")
        if body.threshold_ms is not None and slo.slo_type != "latency":
            raise APIError(422, "invalid_field", "threshold_ms applies only to latency SLOs")
        for k, v in body.model_dump(exclude_none=True).items():
            setattr(slo, k, v)
    return _slo(slo)


@router.get("/alert-rules", summary="List alert rules", dependencies=[Depends(require_read)])
def list_rules(db: DB) -> dict[str, Any]:
    return {"items": [_rule(r) for r in db.execute(select(AlertRule).order_by(AlertRule.key)).scalars()]}


class RuleUpdate(BaseModel):
    threshold: float | None = Field(default=None, ge=0)
    window_minutes: int | None = Field(default=None, ge=1, le=1440)
    min_samples: int | None = Field(default=None, ge=0, le=100_000)
    severity: Literal["critical", "high", "medium", "low"] | None = None
    cooldown_minutes: int | None = Field(default=None, ge=0, le=1440)
    auto_resolve: bool | None = None
    enabled: bool | None = None


@router.patch("/alert-rules/{rule_id}", summary="Update an alert rule (admin)", responses=ERROR_RESPONSES)
def update_rule(rule_id: uuid.UUID, body: RuleUpdate, db: DB, _actor: Admin) -> dict[str, Any]:
    with db.begin():
        rule = db.get(AlertRule, rule_id, with_for_update=True)
        if rule is None:
            raise APIError(404, "not_found", "Alert rule not found")
        for k, v in body.model_dump(exclude_none=True).items():
            setattr(rule, k, v)
    return _rule(rule)


class BudgetUpdate(BaseModel):
    monthly_budget_cents: int = Field(ge=0, le=10_000_000_000)

    @model_validator(mode="after")
    def _ok(self) -> BudgetUpdate:
        return self


@router.get("/settings/budget", summary="Monthly cost budget", dependencies=[Depends(require_read)])
def get_budget(db: DB) -> dict[str, Any]:
    return get_setting(db, "budget")


@router.put("/settings/budget", summary="Set the monthly cost budget (admin)")
def set_budget(body: BudgetUpdate, db: DB, _actor: Admin) -> dict[str, Any]:
    with db.begin():
        row = db.get(AppSetting, "budget", with_for_update=True)
        value = {"monthly_budget_cents": body.monthly_budget_cents, "currency": "USD"}
        if row is None:
            db.add(AppSetting(key="budget", value=value))
        else:
            row.value = value
    return value
