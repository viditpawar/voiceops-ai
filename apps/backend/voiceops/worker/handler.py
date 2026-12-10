"""Per-message handling: decode -> fault hooks -> idempotent processing -> ack/retry/DLQ.

Separated from the polling loop so it can be tested deterministically.
"""

from __future__ import annotations

import logging
import random
import time
from dataclasses import dataclass
from enum import StrEnum

from opentelemetry import trace
from pydantic import ValidationError
from sqlalchemy.orm import Session, sessionmaker

from voiceops import metrics
from voiceops.config import Settings
from voiceops.db.models import EventProcessingAttempt
from voiceops.domain.events import SCHEMA_VERSION, NormalizedEvent
from voiceops.logs import correlation_id_var
from voiceops.processing.errors import PermanentError, is_infrastructure_error
from voiceops.processing.faults import FaultInjector
from voiceops.processing.processor import ProcessResult, process_event
from voiceops.queue.sqs import ReceivedMessage, SqsQueue
from voiceops.telemetry import extract_context, tracer
from voiceops.worker.retry import CircuitBreaker, backoff_seconds

log = logging.getLogger(__name__)


class HandleOutcome(StrEnum):
    PROCESSED = "processed"
    DUPLICATE = "duplicate"
    RETRY_SCHEDULED = "retry_scheduled"
    DEAD_LETTERED = "dead_lettered"


@dataclass(slots=True)
class HandleResult:
    outcome: HandleOutcome
    error_type: str | None = None
    retry_in_seconds: int | None = None


class MessageHandler:
    def __init__(
        self,
        settings: Settings,
        queue: SqsQueue,
        session_factory: sessionmaker[Session],
        faults: FaultInjector,
        breaker: CircuitBreaker,
        worker_id: str,
        rng: random.Random | None = None,
    ) -> None:
        self.settings = settings
        self.queue = queue
        self.session_factory = session_factory
        self.faults = faults
        self.breaker = breaker
        self.worker_id = worker_id
        self.rng = rng or random.Random()

    def handle(self, msg: ReceivedMessage) -> HandleResult:
        started = time.perf_counter()
        attempt = msg.receive_count
        is_replay = msg.attributes.get("replay") == "true"
        token = correlation_id_var.set(msg.attributes.get("correlation_id"))
        ctx = extract_context({"traceparent": msg.attributes.get("traceparent", "")})
        event: NormalizedEvent | None = None
        try:
            with tracer.start_as_current_span(
                "voiceops.process_event", context=ctx, kind=trace.SpanKind.CONSUMER
            ) as span:
                span.set_attribute("messaging.message.id", msg.message_id)
                span.set_attribute("voiceops.attempt", attempt)
                try:
                    event = NormalizedEvent.from_message(msg.body)
                except ValidationError as exc:
                    raise PermanentError(f"undecodable message: {exc.error_count()} validation errors") from exc
                if event.schema_version != SCHEMA_VERSION:
                    raise PermanentError(f"unsupported schema_version {event.schema_version}")
                span.set_attribute("voiceops.dedup_key", event.dedup_key)
                span.set_attribute("voiceops.event_type", event.event_type.value)

                self.faults.before_processing(event, attempt)
                with self.session_factory() as session, session.begin():
                    outcome = process_event(
                        session,
                        event,
                        message_id=msg.message_id,
                        attempt=attempt,
                        is_replay=is_replay,
                        worker_id=self.worker_id,
                    )
                self.breaker.record_success()
                try:
                    self.queue.delete(msg)
                except Exception as ack_exc:
                    # The event is committed. Failing to acknowledge it is not a processing
                    # failure: the message reappears after its visibility timeout and is
                    # absorbed as a duplicate. Retrying or dead-lettering here would report
                    # an applied event as failed.
                    metrics.EVENTS_PROCESSED.labels("ack_failed").inc()
                    log.warning(
                        "event committed but acknowledgement failed; redelivery will be deduplicated",
                        extra={"dedup_key": event.dedup_key, "error": type(ack_exc).__name__},
                    )
                elapsed = time.perf_counter() - started
                metrics.PROCESSING_SECONDS.observe(elapsed)
                if outcome.result is ProcessResult.DUPLICATE:
                    metrics.EVENTS_PROCESSED.labels("duplicate").inc()
                    self._record(msg, event, "duplicate", None, None, elapsed, is_replay)
                    log.info("duplicate event acknowledged", extra={"dedup_key": event.dedup_key})
                    return HandleResult(HandleOutcome.DUPLICATE)
                metrics.EVENTS_PROCESSED.labels("processed").inc()
                metrics.END_TO_END_SECONDS.observe(max(0.0, time.time() - event.received_at.timestamp()))
                return HandleResult(HandleOutcome.PROCESSED)
        except PermanentError as exc:
            return self._dead_letter(msg, event, exc, started, is_replay)
        except Exception as exc:
            if is_infrastructure_error(exc) and self.breaker.record_failure():
                metrics.WORKER_CIRCUIT_OPEN.set(1)
                log.warning("circuit opened after infrastructure failures", extra={"error": type(exc).__name__})
            if attempt >= self.settings.worker_max_attempts:
                return self._dead_letter(msg, event, exc, started, is_replay)
            delay = backoff_seconds(
                attempt,
                self.settings.worker_backoff_base_seconds,
                self.settings.worker_backoff_cap_seconds,
                self.rng,
                self.settings.worker_backoff_min_seconds,
            )
            try:
                self.queue.retry_later(msg, delay)
            except Exception:  # visibility timeout expiry will redeliver anyway
                log.exception("failed to extend visibility; message will reappear after visibility timeout")
            metrics.EVENTS_PROCESSED.labels("retry_scheduled").inc()
            self._record(
                msg, event, "retry_scheduled", type(exc).__name__, str(exc), time.perf_counter() - started, is_replay
            )
            log.warning(
                "transient failure, retry scheduled",
                extra={"attempt": attempt, "retry_in_s": delay, "error": type(exc).__name__},
            )
            return HandleResult(HandleOutcome.RETRY_SCHEDULED, type(exc).__name__, delay)
        finally:
            correlation_id_var.reset(token)

    def _dead_letter(
        self, msg: ReceivedMessage, event: NormalizedEvent | None, exc: BaseException, started: float, replay: bool
    ) -> HandleResult:
        error_type = type(exc).__name__
        self.queue.dead_letter(msg, error_type, str(exc), self.worker_id)
        metrics.EVENTS_PROCESSED.labels("dead_lettered").inc()
        self._record(msg, event, "dead_lettered", error_type, str(exc), time.perf_counter() - started, replay)
        log.error("event dead-lettered", extra={"attempt": msg.receive_count, "error": error_type})
        return HandleResult(HandleOutcome.DEAD_LETTERED, error_type)

    def _record(
        self,
        msg: ReceivedMessage,
        event: NormalizedEvent | None,
        outcome: str,
        error_type: str | None,
        error_message: str | None,
        elapsed: float,
        is_replay: bool,
    ) -> None:
        """Best-effort audit row (the DB may be the thing that is failing)."""
        try:
            with self.session_factory() as session, session.begin():
                session.add(
                    EventProcessingAttempt(
                        provider=event.provider if event else None,
                        dedup_key=event.dedup_key if event else msg.attributes.get("dedup_key"),
                        message_id=msg.message_id,
                        attempt=msg.receive_count,
                        outcome=outcome,
                        error_type=error_type,
                        error_message=(error_message or "")[:1000] or None,
                        duration_ms=elapsed * 1000,
                        is_replay=is_replay,
                        worker_id=self.worker_id,
                    )
                )
        except Exception:
            log.debug("could not record processing attempt", exc_info=True)
