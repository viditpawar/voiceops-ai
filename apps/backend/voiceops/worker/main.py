"""Worker process: SQS long-poll loop + bounded thread pool + background maintenance.

* Receives only as many messages as there are free executor slots (no hoarding of
  visibility timeouts behind a saturated pool).
* Circuit breaker pauses polling during systemic DB failures.
* SIGTERM/SIGINT: stop polling, let in-flight messages finish within the grace period;
  anything unfinished becomes visible again when its visibility timeout expires.
* Background threads: heartbeat, queue-depth gauges, incident evaluator, retention.
"""

from __future__ import annotations

import logging
import os
import signal
import socket
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

from prometheus_client import CONTENT_TYPE_LATEST, generate_latest
from sqlalchemy.dialects.postgresql import insert

from voiceops import metrics
from voiceops.config import Settings, get_settings
from voiceops.db.models import WorkerHeartbeat
from voiceops.db.session import get_session_factory
from voiceops.logs import configure_logging
from voiceops.processing.faults import FaultInjector
from voiceops.queue.sqs import ReceivedMessage, SqsQueue
from voiceops.telemetry import setup_tracing
from voiceops.worker.handler import HandleOutcome, MessageHandler
from voiceops.worker.retry import CircuitBreaker

log = logging.getLogger("voiceops.worker")


class Worker:
    def __init__(self, settings: Settings, queue: SqsQueue | None = None) -> None:
        self.settings = settings
        self.worker_id = f"{socket.gethostname()}-{os.getpid()}-{uuid.uuid4().hex[:6]}"
        self.queue = queue or SqsQueue(settings)
        self.session_factory = get_session_factory()
        self.breaker = CircuitBreaker(
            threshold=settings.worker_circuit_breaker_threshold,
            base_pause=settings.worker_circuit_breaker_pause_seconds,
            max_pause=settings.worker_circuit_breaker_max_pause_seconds,
        )
        self.handler = MessageHandler(
            settings,
            self.queue,
            self.session_factory,
            FaultInjector(settings.simulation_allowed, self.session_factory),
            self.breaker,
            self.worker_id,
        )
        self.stop_event = threading.Event()
        self._slots = threading.Semaphore(settings.worker_concurrency)
        self._in_flight = 0
        self._lock = threading.Lock()
        self.processed_total = 0
        self.failed_total = 0
        self.started_at = datetime.now(UTC)
        self.last_loop_at = time.monotonic()

    # ------------------------------------------------------------------ main loop
    def run(self) -> None:
        if self.settings.sqs_create_queues:
            self.queue.ensure_queues()
        executor = ThreadPoolExecutor(max_workers=self.settings.worker_concurrency, thread_name_prefix="handler")
        threads = [
            threading.Thread(
                target=self._every,
                args=(self.settings.worker_heartbeat_seconds, self._heartbeat),
                daemon=True,
                name="heartbeat",
            ),
            threading.Thread(target=self._every, args=(5.0, self._queue_gauges), daemon=True, name="queue-gauges"),
        ]
        if self.settings.evaluator_enabled:
            from voiceops.incidents.evaluator import IncidentEvaluator
            from voiceops.maintenance import run_retention

            evaluator = IncidentEvaluator(self.settings, self.session_factory, self.queue)
            threads.append(
                threading.Thread(
                    target=self._every,
                    args=(self.settings.evaluator_interval_seconds, evaluator.tick),
                    daemon=True,
                    name="evaluator",
                )
            )
            threads.append(
                threading.Thread(
                    target=self._every,
                    args=(3600.0, lambda: run_retention(self.settings)),
                    daemon=True,
                    name="retention",
                )
            )
        for t in threads:
            t.start()
        log.info("worker started", extra={"worker_id": self.worker_id, "concurrency": self.settings.worker_concurrency})

        while not self.stop_event.is_set():
            self.last_loop_at = time.monotonic()
            state = self.breaker.state
            metrics.WORKER_CIRCUIT_OPEN.set(1 if state != "closed" else 0)
            if state == "open":
                self.stop_event.wait(min(1.0, self.breaker.seconds_until_half_open()) or 0.2)
                continue
            probing = state == "half_open"
            if probing and not self.breaker.try_acquire_probe():
                self.stop_event.wait(0.2)  # the probe is still running
                continue
            free = self._acquire_slots(1 if probing else 10)
            if free == 0:
                if probing:
                    self.breaker.release_probe()
                continue
            try:
                msgs = self.queue.receive(free, self.settings.worker_wait_time_seconds)
            except Exception:
                log.exception("receive failed")
                self._release_slots(free)
                if probing:
                    self.breaker.release_probe()
                self.stop_event.wait(2.0)
                continue
            self._release_slots(free - len(msgs))
            if probing and not msgs:
                self.breaker.release_probe()
            for m in msgs:
                executor.submit(self._run_one, m)

        log.info("shutdown requested; draining in-flight messages", extra={"in_flight": self._in_flight})
        self._heartbeat(status="stopping")
        deadline = time.monotonic() + self.settings.worker_shutdown_grace_seconds
        while self._in_flight and time.monotonic() < deadline:
            time.sleep(0.1)
        executor.shutdown(wait=False, cancel_futures=True)
        log.info("worker stopped", extra={"unfinished": self._in_flight})

    def _acquire_slots(self, maximum: int) -> int:
        """Block (briefly) for at least one free slot, then grab up to ``maximum``."""
        if not self._slots.acquire(timeout=0.5):
            return 0
        got = 1
        while got < maximum and self._slots.acquire(blocking=False):
            got += 1
        return got

    def _release_slots(self, n: int) -> None:
        for _ in range(max(0, n)):
            self._slots.release()

    def _run_one(self, msg: ReceivedMessage) -> None:
        with self._lock:
            self._in_flight += 1
            metrics.WORKER_IN_FLIGHT.set(self._in_flight)
        try:
            result = self.handler.handle(msg)
            with self._lock:
                if result.outcome in (HandleOutcome.PROCESSED, HandleOutcome.DUPLICATE):
                    self.processed_total += 1
                else:
                    self.failed_total += 1
        except Exception:
            log.exception("unhandled error in message handler")
        finally:
            # Outcomes that say nothing about the dependency (e.g. a poison message) must
            # still end the probe, or the breaker would wait for a result forever.
            self.breaker.release_probe()
            with self._lock:
                self._in_flight -= 1
                metrics.WORKER_IN_FLIGHT.set(self._in_flight)
            self._slots.release()

    # ------------------------------------------------------------------ background
    def _every(self, interval: float, fn: Any) -> None:
        while not self.stop_event.is_set():
            try:
                fn()
            except Exception:
                log.exception("background task failed", extra={"task": getattr(fn, "__name__", "task")})
            self.stop_event.wait(interval)

    def _heartbeat(self, status: str | None = None) -> None:
        now = datetime.now(UTC)
        state = status or ("paused" if self.breaker.state != "closed" else "running")
        values = {
            "worker_id": self.worker_id,
            "hostname": socket.gethostname(),
            "started_at": self.started_at,
            "last_seen_at": now,
            "status": state,
            "in_flight": self._in_flight,
            "processed_total": self.processed_total,
            "failed_total": self.failed_total,
        }
        with self.session_factory() as s, s.begin():
            stmt = insert(WorkerHeartbeat).values(**values)
            s.execute(
                stmt.on_conflict_do_update(
                    index_elements=[WorkerHeartbeat.worker_id],
                    set_={k: stmt.excluded[k] for k in values if k not in ("worker_id", "started_at")},
                )
            )

    def _queue_gauges(self) -> None:
        for name in ("events", "dlq"):
            d = self.queue.depth(name)
            metrics.QUEUE_MESSAGES.labels(name, "visible").set(d.visible)
            metrics.QUEUE_MESSAGES.labels(name, "in_flight").set(d.in_flight)
            metrics.QUEUE_MESSAGES.labels(name, "delayed").set(d.delayed)

    def healthy(self) -> bool:
        return time.monotonic() - self.last_loop_at < max(60.0, self.settings.worker_wait_time_seconds * 3)


def _serve_metrics(worker: Worker, port: int) -> ThreadingHTTPServer:
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            if self.path.startswith("/metrics"):
                body, ctype, code = generate_latest(), CONTENT_TYPE_LATEST, 200
            elif self.path.startswith("/healthz"):
                ok = worker.healthy()
                body, ctype, code = (b"ok" if ok else b"stalled"), "text/plain", (200 if ok else 503)
            else:
                body, ctype, code = b"not found", "text/plain", 404
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args: Any) -> None:
            return

    server = ThreadingHTTPServer(("0.0.0.0", port), Handler)  # noqa: S104 - container-internal port
    threading.Thread(target=server.serve_forever, daemon=True, name="metrics-http").start()
    return server


def run() -> None:
    settings = get_settings()
    configure_logging("voiceops-worker", settings.log_level)
    setup_tracing("voiceops-worker", settings.otel_exporter_otlp_endpoint)
    worker = Worker(settings)
    _serve_metrics(worker, settings.worker_metrics_port)

    def _stop(signum: int, _frame: Any) -> None:
        log.info("signal received", extra={"signal": signum})
        worker.stop_event.set()

    signal.signal(signal.SIGTERM, _stop)
    signal.signal(signal.SIGINT, _stop)
    worker.run()


if __name__ == "__main__":
    run()
