"""OpenTelemetry setup. Exporting is enabled only when OTEL_EXPORTER_OTLP_ENDPOINT is set;
otherwise the API is a no-op and context propagation helpers return empty carriers."""

from __future__ import annotations

import logging
from typing import Any

from opentelemetry import propagate, trace

log = logging.getLogger(__name__)
tracer = trace.get_tracer("voiceops")
_configured = False


def setup_tracing(service_name: str, endpoint: str | None) -> bool:
    global _configured
    if _configured or not endpoint:
        return False
    from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
    from opentelemetry.sdk.resources import Resource
    from opentelemetry.sdk.trace import TracerProvider
    from opentelemetry.sdk.trace.export import BatchSpanProcessor

    provider = TracerProvider(resource=Resource.create({"service.name": service_name}))
    provider.add_span_processor(BatchSpanProcessor(OTLPSpanExporter(endpoint=f"{endpoint.rstrip('/')}/v1/traces")))
    trace.set_tracer_provider(provider)
    _configured = True
    log.info("tracing enabled", extra={"otlp_endpoint": endpoint})
    return True


def instrument_engine(engine: Any) -> None:
    if not _configured:
        return
    from opentelemetry.instrumentation.sqlalchemy import SQLAlchemyInstrumentor

    SQLAlchemyInstrumentor().instrument(engine=engine)  # type: ignore[no-untyped-call]


def inject_context() -> dict[str, str]:
    carrier: dict[str, str] = {}
    propagate.inject(carrier)
    return carrier


def extract_context(carrier: dict[str, str]) -> Any:
    return propagate.extract(carrier)
