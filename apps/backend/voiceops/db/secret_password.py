"""Database password from AWS Secrets Manager, read when a connection is opened.

RDS can manage and rotate the master password in Secrets Manager. Injecting it as an
environment variable at task start would break new connections after each rotation until
the tasks restart; reading it here (cached briefly) picks up the new value on its own.
"""

from __future__ import annotations

import json
import threading
import time
from collections.abc import Callable
from typing import Any


class SecretPassword:
    def __init__(
        self, fetch: Callable[[], str], ttl_seconds: float = 60.0, clock: Callable[[], float] = time.monotonic
    ):
        self._fetch = fetch
        self._ttl = ttl_seconds
        self._clock = clock
        self._lock = threading.Lock()
        self._value: str | None = None
        self._expires = 0.0

    @classmethod
    def from_secrets_manager(cls, secret_arn: str, region: str, ttl_seconds: float = 60.0) -> SecretPassword:
        import boto3

        client = boto3.client("secretsmanager", region_name=region)

        def fetch() -> str:
            raw = client.get_secret_value(SecretId=secret_arn)["SecretString"]
            return parse_password(raw)

        return cls(fetch, ttl_seconds)

    def get(self) -> str:
        with self._lock:
            if self._value is None or self._clock() >= self._expires:
                self._value = self._fetch()
                self._expires = self._clock() + self._ttl
            return self._value

    def invalidate(self) -> None:
        """Force a re-read on the next connection (e.g. after an authentication failure)."""
        with self._lock:
            self._expires = 0.0


def parse_password(raw: str) -> str:
    """Accept a JSON secret with a "password" key (RDS-managed format) or a plain string."""
    try:
        data: Any = json.loads(raw)
    except ValueError:
        return raw
    if isinstance(data, dict) and isinstance(data.get("password"), str):
        return str(data["password"])
    raise ValueError("secret is JSON but has no string 'password' field")
