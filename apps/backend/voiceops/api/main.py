from __future__ import annotations

import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

import uvicorn
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from voiceops import __version__
from voiceops.api.errors import install_error_handlers
from voiceops.api.middleware import RequestContextMiddleware
from voiceops.api.routes import analytics, calls, config, dlq, health, incidents, simulations, webhooks
from voiceops.bootstrap import ensure_defaults
from voiceops.config import Settings, get_settings
from voiceops.db.session import get_session_factory
from voiceops.logs import configure_logging
from voiceops.providers.registry import build_providers
from voiceops.queue.sqs import SqsQueue
from voiceops.simulator.runner import SimulationRunner
from voiceops.telemetry import setup_tracing

log = logging.getLogger("voiceops.api")

DESCRIPTION = """
Provider-agnostic reliability and observability platform for Voice AI systems.

* **Ingestion** - signed webhooks from pluggable provider adapters are validated, normalized and durably queued.
* **Analytics** - call outcomes, turn latency percentiles, SLOs and error budgets, costs, pipeline health.
* **Operations** - incidents, dead-letter queue inspection and idempotent replay, failure simulation.

Errors use one envelope: `{"error": {"code", "message", "details", "correlation_id"}}`.
Admin endpoints require `Authorization: Bearer <ADMIN_API_TOKEN>`.
"""


def create_app(settings: Settings | None = None, queue: SqsQueue | None = None) -> FastAPI:
    settings = settings or get_settings()

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        if settings.sqs_create_queues:
            app.state.queue.ensure_queues()
        try:
            with get_session_factory()() as s, s.begin():
                ensure_defaults(s)
            app.state.simulation_runner.recover_stale_runs()
        except Exception:
            log.exception("startup bootstrap failed (will serve; readiness reflects DB state)")
        log.info("api started", extra={"env": settings.app_env, "providers": sorted(app.state.providers)})
        yield
        app.state.simulation_runner.shutdown()

    app = FastAPI(
        title="VoiceOps AI",
        version=__version__,
        description=DESCRIPTION,
        lifespan=lifespan,
        docs_url="/docs",
        redoc_url=None,
    )
    app.state.settings = settings
    app.state.providers = build_providers(settings)
    app.state.queue = queue or SqsQueue(settings)
    app.state.simulation_runner = SimulationRunner(settings, get_session_factory())

    install_error_handlers(app)
    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.cors_origins,
        allow_credentials=False,
        allow_methods=["GET", "POST", "PUT", "PATCH"],
        allow_headers=["Authorization", "Content-Type", "X-Correlation-ID", "X-Actor"],
        expose_headers=["X-Correlation-ID"],
    )
    app.add_middleware(RequestContextMiddleware)

    for r in (health, webhooks, analytics, calls, incidents, config, dlq, simulations):
        app.include_router(r.router)
    return app


def run() -> None:
    settings = get_settings()
    configure_logging("voiceops-api", settings.log_level)
    setup_tracing("voiceops-api", settings.otel_exporter_otlp_endpoint)
    app = create_app(settings)
    if settings.otel_exporter_otlp_endpoint:
        from opentelemetry.instrumentation.fastapi import FastAPIInstrumentor

        FastAPIInstrumentor.instrument_app(app, excluded_urls="healthz,readyz,metrics")
    uvicorn.run(
        app,
        host="0.0.0.0",  # noqa: S104 - container port; exposure controlled by compose/ALB
        port=8000,
        log_config=None,
        proxy_headers=settings.trust_forwarded_for,
        timeout_graceful_shutdown=20,
    )


if __name__ == "__main__":
    run()
