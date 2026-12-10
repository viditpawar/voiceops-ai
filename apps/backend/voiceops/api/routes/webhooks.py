"""Webhook ingestion gateway.

size limit -> provider authentication -> schema validation -> normalization (PII dropped)
-> durable SQS enqueue -> 2xx. If the enqueue fails we return 503 so the provider retries;
we never acknowledge an event we have not durably stored.
"""

from __future__ import annotations

import time
from datetime import UTC, datetime
from typing import Any

from fastapi import APIRouter, Request, Response
from fastapi.concurrency import run_in_threadpool
from pydantic import BaseModel

from voiceops import metrics
from voiceops.api.errors import ERROR_RESPONSES, APIError, ErrorEnvelope
from voiceops.config import Settings
from voiceops.providers.base import BaseVoiceProvider, WebhookRejected
from voiceops.queue.sqs import QueueUnavailable, SqsQueue
from voiceops.telemetry import inject_context

router = APIRouter(tags=["ingestion"])


class AcceptedEvent(BaseModel):
    event_type: str
    dedup_key: str
    message_id: str


class WebhookAccepted(BaseModel):
    status: str
    correlation_id: str
    events: list[AcceptedEvent]


async def read_limited_body(request: Request, limit: int) -> bytes:
    declared = request.headers.get("content-length")
    if declared is not None:
        try:
            if int(declared) > limit:
                raise APIError(413, "payload_too_large", f"Body exceeds {limit} bytes")
        except ValueError as exc:
            raise APIError(400, "bad_content_length", "Invalid Content-Length") from exc
    chunks: list[bytes] = []
    size = 0
    async for chunk in request.stream():
        size += len(chunk)
        if size > limit:
            raise APIError(413, "payload_too_large", f"Body exceeds {limit} bytes")
        chunks.append(chunk)
    return b"".join(chunks)


def client_ip(request: Request, settings: Settings) -> str | None:
    """Source address of the request.

    With TRUST_FORWARDED_FOR the service must sit behind exactly one proxy (the load
    balancer). That proxy appends the address it saw, so the *last* X-Forwarded-For entry
    is the only one a client cannot forge; earlier entries are client-supplied.
    """
    if settings.trust_forwarded_for:
        fwd = request.headers.get("x-forwarded-for")
        if fwd:
            last = fwd.rsplit(",", 1)[-1].strip()
            if last:
                return last
    return request.client.host if request.client else None


@router.post(
    "/webhooks/{provider}",
    status_code=202,
    response_model=WebhookAccepted,
    summary="Ingest a provider webhook",
    description=(
        "Authenticates the request with the provider's signature scheme, validates and normalizes the "
        "payload, and durably enqueues it. 202 means the event is on the queue; 503 means it is not and the "
        "sender should retry. Enabled providers are configured with ENABLED_PROVIDERS."
    ),
    responses={
        **ERROR_RESPONSES,
        413: {"model": ErrorEnvelope, "description": "Body too large"},
        415: {"model": ErrorEnvelope, "description": "Content type must be JSON"},
        503: {"model": ErrorEnvelope, "description": "Queue unavailable or provider not configured; retry"},
    },
)
async def ingest_webhook(provider: str, request: Request) -> Any:
    settings: Settings = request.app.state.settings
    providers: dict[str, BaseVoiceProvider] = request.app.state.providers
    queue: SqsQueue = request.app.state.queue
    adapter = providers.get(provider)
    if adapter is None:
        metrics.WEBHOOKS.labels("unknown", "not_found").inc()
        raise APIError(404, "unknown_provider", "Provider is not enabled")
    if "json" not in request.headers.get("content-type", "").lower():
        metrics.WEBHOOKS.labels(provider, "unsupported_media_type").inc()
        raise APIError(415, "unsupported_media_type", "Content-Type must be application/json")

    body = await read_limited_body(request, settings.max_webhook_body_bytes)
    received_at = datetime.now(UTC)
    correlation_id: str = request.scope["state"]["correlation_id"]
    try:
        adapter.verify(request.headers, body, client_ip(request, settings), received_at)
        events = adapter.parse(body, received_at=received_at, correlation_id=correlation_id)
    except WebhookRejected as exc:
        metrics.WEBHOOKS.labels(provider, exc.code).inc()
        raise

    if not events:
        metrics.WEBHOOKS.labels(provider, "ignored").inc()
        return (
            Response(status_code=adapter.ack_status_code)
            if adapter.ack_status_code == 204
            else WebhookAccepted(status="ignored", correlation_id=correlation_id, events=[])
        )

    accepted: list[AcceptedEvent] = []
    for event in events:
        attributes = {
            "correlation_id": correlation_id,
            "dedup_key": event.dedup_key,
            "provider": event.provider,
            "event_type": event.event_type.value,
            **inject_context(),
        }
        started = time.perf_counter()
        try:
            message_id = await run_in_threadpool(queue.send_event, event.to_message(), attributes)
        except QueueUnavailable as exc:
            metrics.WEBHOOKS.labels(provider, "enqueue_failed").inc()
            raise APIError(
                503,
                "queue_unavailable",
                "Event could not be durably enqueued; retry later",
                headers={"Retry-After": "5"},
            ) from exc
        metrics.ENQUEUE_SECONDS.observe(time.perf_counter() - started)
        accepted.append(
            AcceptedEvent(event_type=event.event_type.value, dedup_key=event.dedup_key, message_id=message_id)
        )
    metrics.WEBHOOKS.labels(provider, "accepted").inc()
    if adapter.ack_status_code == 204:
        return Response(status_code=204)
    return WebhookAccepted(status="accepted", correlation_id=correlation_id, events=accepted)
