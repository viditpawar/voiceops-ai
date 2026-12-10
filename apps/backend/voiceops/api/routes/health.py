from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Request, Response
from fastapi.concurrency import run_in_threadpool
from prometheus_client import CONTENT_TYPE_LATEST, generate_latest
from sqlalchemy import text

from voiceops.db.session import get_engine

router = APIRouter(tags=["health"])


@router.get("/healthz", summary="Liveness: the process is serving requests")
def healthz() -> dict[str, str]:
    return {"status": "ok"}


@router.get("/readyz", summary="Readiness: database and queue reachable")
async def readyz(request: Request, response: Response) -> dict[str, Any]:
    checks: dict[str, str] = {}

    def db_check() -> None:
        with get_engine().connect() as conn:
            conn.execute(text("SELECT 1"))

    for name, fn in (("database", db_check), ("queue", request.app.state.queue.ping)):
        try:
            await run_in_threadpool(fn)
            checks[name] = "ok"
        except Exception as exc:
            checks[name] = f"error: {type(exc).__name__}"
    ready = all(v == "ok" for v in checks.values())
    response.status_code = 200 if ready else 503
    return {"status": "ready" if ready else "not_ready", "checks": checks}


@router.get("/metrics", summary="Prometheus metrics", include_in_schema=True)
def prometheus_metrics() -> Response:
    return Response(generate_latest(), media_type=CONTENT_TYPE_LATEST)
