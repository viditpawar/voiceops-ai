"""Notification adapters. Disabled unless configured (console is on by default in local
mode and only writes a structured log line; Slack requires SLACK_WEBHOOK_URL)."""

from __future__ import annotations

import logging
from abc import ABC, abstractmethod
from typing import Any

import httpx

from voiceops.config import Settings

log = logging.getLogger("voiceops.notifications")


class Notifier(ABC):
    channel: str

    @abstractmethod
    def send(self, kind: str, incident: dict[str, Any]) -> None: ...


class ConsoleNotifier(Notifier):
    channel = "console"

    def send(self, kind: str, incident: dict[str, Any]) -> None:
        log.warning(
            "incident %s: [%s] %s",
            kind,
            incident["severity"].upper(),
            incident["title"],
            extra={
                "incident_id": incident["id"],
                "metric": incident["metric"],
                "value": incident["value"],
                "threshold": incident["threshold"],
            },
        )


class NotificationError(Exception):
    """Delivery failure with a message that is safe to store and display."""


class SlackNotifier(Notifier):
    channel = "slack"

    def __init__(self, webhook_url: str, timeout: float = 5.0) -> None:
        self._url = webhook_url
        self._timeout = timeout

    def send(self, kind: str, incident: dict[str, Any]) -> None:
        emoji = {"opened": ":rotating_light:", "resolved": ":white_check_mark:"}.get(kind, ":bell:")
        text = (
            f"{emoji} *{kind.upper()}* [{incident['severity']}] {incident['title']}\n"
            f"metric `{incident['metric']}` = {incident['value']:.4g} (threshold {incident['threshold']:.4g})"
        )
        # Errors are re-raised without the request URL: the incoming-webhook URL is itself the
        # credential, and delivery errors are stored and shown on the incident timeline.
        try:
            resp = httpx.post(self._url, json={"text": text}, timeout=self._timeout)
        except httpx.HTTPError as exc:
            raise NotificationError(f"slack: {type(exc).__name__}") from None
        if resp.status_code >= 400:
            raise NotificationError(f"slack: HTTP {resp.status_code}")


def build_notifiers(settings: Settings) -> list[Notifier]:
    out: list[Notifier] = []
    if settings.console_notifications_enabled:
        out.append(ConsoleNotifier())
    if settings.slack_webhook_url is not None and settings.slack_webhook_url.get_secret_value():
        out.append(SlackNotifier(settings.slack_webhook_url.get_secret_value()))
    return out
