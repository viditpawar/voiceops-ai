"""Pure-ASGI middleware: correlation IDs, RED metrics, request logging, security headers."""

from __future__ import annotations

import logging
import re
import time
import uuid

from starlette.types import ASGIApp, Message, Receive, Scope, Send

from voiceops import metrics
from voiceops.logs import correlation_id_var

log = logging.getLogger("voiceops.http")
_CID_RE = re.compile(r"^[A-Za-z0-9._:\-]{8,128}$")
SECURITY_HEADERS = [
    (b"x-content-type-options", b"nosniff"),
    (b"x-frame-options", b"DENY"),
    (b"referrer-policy", b"no-referrer"),
    (b"cache-control", b"no-store"),
]


class RequestContextMiddleware:
    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        headers = dict(scope.get("headers") or [])
        incoming = headers.get(b"x-correlation-id", b"").decode("latin-1")
        # Must contain a letter: a bare digit string (e.g. a phone number) would otherwise be
        # logged verbatim, since correlation IDs are deliberately exempt from redaction.
        valid = _CID_RE.match(incoming) and any(c.isalpha() for c in incoming)
        cid = incoming if valid else f"req-{uuid.uuid4().hex}"
        token = correlation_id_var.set(cid)
        scope.setdefault("state", {})["correlation_id"] = cid
        started = time.perf_counter()
        status_holder = {"status": 500}

        async def _send(message: Message) -> None:
            if message["type"] == "http.response.start":
                status_holder["status"] = message["status"]
                hdrs = list(message.get("headers", []))
                hdrs.append((b"x-correlation-id", cid.encode()))
                hdrs.extend(SECURITY_HEADERS)
                message["headers"] = hdrs
            await send(message)

        try:
            await self.app(scope, receive, _send)
        finally:
            elapsed = time.perf_counter() - started
            route = scope.get("route")
            template = getattr(route, "path", None) or "unmatched"
            method = scope.get("method", "GET")
            status = status_holder["status"]
            if template not in ("/metrics", "/healthz", "/readyz"):
                metrics.HTTP_REQUESTS.labels(method, template, str(status)).inc()
                metrics.HTTP_SECONDS.labels(method, template).observe(elapsed)
                log.info(
                    "request",
                    extra={
                        "method": method,
                        "route": template,
                        "status": status,
                        "duration_ms": round(elapsed * 1000, 2),
                    },
                )
            correlation_id_var.reset(token)
