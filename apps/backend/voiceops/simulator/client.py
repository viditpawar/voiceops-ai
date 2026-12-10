"""Signed HTTP sender for synthetic webhooks. Everything goes through the real gateway."""

from __future__ import annotations

import json
import threading
import time
from collections import Counter
from collections.abc import Iterable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from typing import Any, Literal

import httpx

from voiceops.providers.generic import sign

SignatureMode = Literal["valid", "invalid", "missing", "stale"]


@dataclass(slots=True)
class Delivery:
    payload: dict[str, Any] | None = None
    raw: bytes | None = None
    signature: SignatureMode = "valid"
    content_type: str = "application/json"
    correlation_id: str | None = None
    at: float = 0.0  # seconds after scenario start


@dataclass
class SendStats:
    status_counts: Counter[str] = field(default_factory=Counter)
    errors: int = 0
    sent: int = 0
    latencies_ms: list[float] = field(default_factory=list)
    _lock: threading.Lock = field(default_factory=threading.Lock)

    def record(self, status: str, ms: float) -> None:
        with self._lock:
            self.sent += 1
            self.status_counts[status] += 1
            self.latencies_ms.append(ms)

    def as_dict(self) -> dict[str, Any]:
        lat = sorted(self.latencies_ms)

        def pct(p: float) -> float | None:
            return round(lat[min(len(lat) - 1, int(p * len(lat)))], 1) if lat else None

        return {
            "sent": self.sent,
            "status_counts": dict(self.status_counts),
            "transport_errors": self.errors,
            "gateway_latency_ms": {"p50": pct(0.5), "p95": pct(0.95), "p99": pct(0.99)},
        }


class WebhookClient:
    def __init__(
        self, target_url: str, secret: str, provider: str = "synthetic", concurrency: int = 16, timeout: float = 10.0
    ) -> None:
        self.url = f"{target_url.rstrip('/')}/webhooks/{provider}"
        self.secret = secret
        self.concurrency = concurrency
        self.http = httpx.Client(
            timeout=timeout, limits=httpx.Limits(max_connections=concurrency * 2, max_keepalive_connections=concurrency)
        )

    def close(self) -> None:
        self.http.close()

    def send(self, d: Delivery, stats: SendStats) -> None:
        body = d.raw if d.raw is not None else json.dumps(d.payload, separators=(",", ":")).encode()
        headers = {"content-type": d.content_type}
        if d.correlation_id:
            headers["x-correlation-id"] = d.correlation_id
        now_ms = int(time.time() * 1000)
        if d.signature == "valid":
            headers["x-voiceops-signature"] = sign(body, self.secret, now_ms)
        elif d.signature == "invalid":
            headers["x-voiceops-signature"] = sign(body, self.secret + "-wrong", now_ms)
        elif d.signature == "stale":
            headers["x-voiceops-signature"] = sign(body, self.secret, now_ms - 3_600_000)
        started = time.perf_counter()
        for attempt in range(3):
            try:
                r = self.http.post(self.url, content=body, headers=headers)
                if r.status_code == 503 and attempt < 2:  # behave like a provider: retry on 503
                    time.sleep(0.5 * (attempt + 1))
                    continue
                stats.record(str(r.status_code), (time.perf_counter() - started) * 1000)
                return
            except httpx.HTTPError:
                if attempt == 2:
                    with stats._lock:
                        stats.errors += 1
                    return
                time.sleep(0.5 * (attempt + 1))

    def send_all(
        self, deliveries: Iterable[Delivery], stats: SendStats | None = None, stop: threading.Event | None = None
    ) -> SendStats:
        """Send deliveries honouring their ``at`` offsets, with bounded concurrency."""
        stats = stats or SendStats()
        ordered = sorted(deliveries, key=lambda d: d.at)
        start = time.monotonic()
        with ThreadPoolExecutor(max_workers=self.concurrency, thread_name_prefix="sim-send") as pool:
            for d in ordered:
                if stop is not None and stop.is_set():
                    break
                wait = d.at - (time.monotonic() - start)
                if wait > 0:
                    time.sleep(wait)
                pool.submit(self.send, d, stats)
        return stats
