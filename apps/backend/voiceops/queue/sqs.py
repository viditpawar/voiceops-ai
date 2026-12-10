"""Thin SQS wrapper used by the gateway, worker, and admin API.

Works against AWS SQS and SQS-compatible local servers (ElasticMQ). Message
attributes carry correlation and trace context so asynchronous processing can be
joined with the originating webhook request.
"""

from __future__ import annotations

import json
import logging
import time
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

import boto3
from botocore.config import Config
from botocore.exceptions import BotoCoreError, ClientError

from voiceops.config import Settings, default_max_receive_count

log = logging.getLogger(__name__)

# SQS allows at most 10 message attributes. Only these are carried from one message to the
# next (dead-letter copy, replay); failure details are packed into a single "failure" JSON
# attribute. Worst case: 7 carried + error_type + failure (DLQ) or + replayed_from (replay).
CARRIED_ATTRS = ("correlation_id", "dedup_key", "provider", "event_type", "traceparent", "tracestate", "replay")
MAX_MESSAGE_ATTRIBUTES = 10


def carried(attrs: dict[str, str]) -> dict[str, str]:
    return {k: attrs[k] for k in CARRIED_ATTRS if attrs.get(k)}


def failure_details(attrs: dict[str, str]) -> dict[str, Any]:
    """Failure metadata of a dead-lettered message (empty for native SQS redrive)."""
    try:
        data = json.loads(attrs.get("failure") or "{}")
    except ValueError:
        return {}
    return data if isinstance(data, dict) else {}


class QueueUnavailable(Exception):
    """Raised when a message could not be durably enqueued."""


@dataclass(slots=True)
class ReceivedMessage:
    message_id: str
    receipt_handle: str
    body: str
    receive_count: int
    attributes: dict[str, str] = field(default_factory=dict)
    sent_at: datetime | None = None


@dataclass(slots=True)
class QueueDepth:
    visible: int
    in_flight: int
    delayed: int


def _attrs(values: dict[str, str]) -> dict[str, Any]:
    out = {k: {"DataType": "String", "StringValue": v[:1024]} for k, v in values.items() if v}
    if len(out) > MAX_MESSAGE_ATTRIBUTES:
        raise ValueError(f"{len(out)} message attributes exceed the SQS limit of {MAX_MESSAGE_ATTRIBUTES}")
    return out


def _parse(msg: Any) -> ReceivedMessage:
    sys_attrs = msg.get("Attributes", {})
    attrs = {k: v.get("StringValue", "") for k, v in msg.get("MessageAttributes", {}).items()}
    sent = sys_attrs.get("SentTimestamp")
    return ReceivedMessage(
        message_id=msg["MessageId"],
        receipt_handle=msg["ReceiptHandle"],
        body=msg["Body"],
        receive_count=int(sys_attrs.get("ApproximateReceiveCount", "1")),
        attributes=attrs,
        sent_at=datetime.fromtimestamp(int(sent) / 1000, UTC) if sent else None,
    )


class SqsQueue:
    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        # General client: long polls need a read timeout longer than the wait time.
        self.client = boto3.client(
            "sqs",
            endpoint_url=settings.sqs_endpoint_url,
            config=Config(
                region_name=settings.aws_region,
                connect_timeout=2,
                read_timeout=settings.worker_wait_time_seconds + 5,
                retries={"max_attempts": 3, "mode": "standard"},
            ),
        )
        # Producer client: the gateway must answer well inside a provider's webhook deadline
        # (often 10 s), so a slow queue yields a 503 and a provider retry instead of a request
        # the provider abandons while the send is still running. Worst case is roughly
        # attempts x (connect + read) plus a short backoff: about 7 s with the defaults.
        self.send_client = boto3.client(
            "sqs",
            endpoint_url=settings.sqs_endpoint_url,
            config=Config(
                region_name=settings.aws_region,
                connect_timeout=min(1.0, settings.sqs_send_timeout_seconds),
                read_timeout=settings.sqs_send_timeout_seconds,
                retries={"max_attempts": settings.sqs_max_send_attempts, "mode": "standard"},
            ),
        )
        self._events_url = settings.sqs_events_queue_url
        self._dlq_url = settings.sqs_dlq_url

    # --- queue resolution -------------------------------------------------------------------
    @property
    def events_url(self) -> str:
        if not self._events_url:
            self._events_url = self._resolve(self.settings.sqs_events_queue_name)
        return self._events_url

    @property
    def dlq_url(self) -> str:
        if not self._dlq_url:
            self._dlq_url = self._resolve(self.settings.sqs_dlq_name)
        return self._dlq_url

    def _resolve(self, name: str) -> str:
        try:
            return str(self.client.get_queue_url(QueueName=name)["QueueUrl"])
        except (ClientError, BotoCoreError) as exc:
            raise QueueUnavailable(f"queue {name!r} unavailable: {exc}") from exc

    def ensure_queues(self) -> None:
        """Create queues + redrive policy. Local/test convenience; Terraform owns this on AWS."""
        dlq = self.client.create_queue(
            QueueName=self.settings.sqs_dlq_name, Attributes={"MessageRetentionPeriod": "1209600"}
        )["QueueUrl"]
        dlq_arn = self.client.get_queue_attributes(QueueUrl=dlq, AttributeNames=["QueueArn"])["Attributes"]["QueueArn"]
        redrive = {"deadLetterTargetArn": dlq_arn, "maxReceiveCount": str(default_max_receive_count(self.settings))}
        main = self.client.create_queue(
            QueueName=self.settings.sqs_events_queue_name,
            Attributes={
                "VisibilityTimeout": str(self.settings.worker_visibility_timeout_seconds),
                "MessageRetentionPeriod": "345600",
                "RedrivePolicy": json.dumps(redrive),
            },
        )["QueueUrl"]
        self._events_url, self._dlq_url = main, dlq

    # --- producer -------------------------------------------------------------------------
    def send_event(self, body: str, attributes: dict[str, str]) -> str:
        """Durably enqueue. Returns the SQS message id, or raises QueueUnavailable."""
        try:
            resp = self.send_client.send_message(
                QueueUrl=self.events_url, MessageBody=body, MessageAttributes=_attrs(attributes)
            )
        except (ClientError, BotoCoreError) as exc:
            raise QueueUnavailable(str(exc)) from exc
        return str(resp["MessageId"])

    # --- consumer -------------------------------------------------------------------------
    def receive(self, max_messages: int, wait_seconds: int) -> list[ReceivedMessage]:
        resp = self.client.receive_message(
            QueueUrl=self.events_url,
            MaxNumberOfMessages=max(1, min(10, max_messages)),
            WaitTimeSeconds=wait_seconds,
            VisibilityTimeout=self.settings.worker_visibility_timeout_seconds,
            MessageAttributeNames=["All"],
            MessageSystemAttributeNames=["ApproximateReceiveCount", "SentTimestamp"],
        )
        return [_parse(m) for m in resp.get("Messages", [])]

    def delete(self, msg: ReceivedMessage) -> None:
        self.client.delete_message(QueueUrl=self.events_url, ReceiptHandle=msg.receipt_handle)

    def retry_later(self, msg: ReceivedMessage, delay_seconds: int) -> None:
        """Leave the message on the queue but hide it for ``delay_seconds`` (max 12h)."""
        self.client.change_message_visibility(
            QueueUrl=self.events_url,
            ReceiptHandle=msg.receipt_handle,
            VisibilityTimeout=max(0, min(delay_seconds, 43_200)),
        )

    def dead_letter(self, msg: ReceivedMessage, error_type: str, error_message: str, worker_id: str) -> None:
        """Copy to the DLQ with error metadata, then delete from the main queue.
        Send-then-delete: a crash in between leaves a duplicate, which replay dedups."""
        attrs = carried(msg.attributes)
        attrs["error_type"] = error_type[:64]
        attrs["failure"] = json.dumps(
            {
                "message": error_message[:500],
                "attempts": msg.receive_count,
                "failed_at": datetime.now(UTC).isoformat(),
                "worker_id": worker_id[:64],
                "original_message_id": msg.message_id,
            },
            separators=(",", ":"),
        )
        self.client.send_message(QueueUrl=self.dlq_url, MessageBody=msg.body, MessageAttributes=_attrs(attrs))
        self.delete(msg)

    # --- metrics ---------------------------------------------------------------------------
    def depth(self, which: str = "events") -> QueueDepth:
        url = self.events_url if which == "events" else self.dlq_url
        a = self.client.get_queue_attributes(
            QueueUrl=url,
            AttributeNames=[
                "ApproximateNumberOfMessages",
                "ApproximateNumberOfMessagesNotVisible",
                "ApproximateNumberOfMessagesDelayed",
            ],
        )["Attributes"]
        return QueueDepth(
            visible=int(a.get("ApproximateNumberOfMessages", 0)),
            in_flight=int(a.get("ApproximateNumberOfMessagesNotVisible", 0)),
            delayed=int(a.get("ApproximateNumberOfMessagesDelayed", 0)),
        )

    def ping(self) -> None:
        self.client.get_queue_attributes(QueueUrl=self.events_url, AttributeNames=["QueueArn"])

    # --- DLQ inspection / replay -------------------------------------------------------------
    def peek_dlq(self, limit: int = 50, hold_seconds: int = 20) -> list[ReceivedMessage]:
        """Browse DLQ messages without consuming them: receive with a short visibility
        timeout, then immediately make them visible again. (SQS has no non-destructive peek;
        this is the same approach the AWS console uses.)"""
        seen: dict[str, ReceivedMessage] = {}
        deadline = time.monotonic() + 5
        while len(seen) < limit and time.monotonic() < deadline:
            resp = self.client.receive_message(
                QueueUrl=self.dlq_url,
                MaxNumberOfMessages=min(10, limit - len(seen)),
                WaitTimeSeconds=0,
                VisibilityTimeout=hold_seconds,
                MessageAttributeNames=["All"],
                MessageSystemAttributeNames=["ApproximateReceiveCount", "SentTimestamp"],
            )
            batch = resp.get("Messages", [])
            if not batch:
                break
            for m in batch:
                parsed = _parse(m)
                seen.setdefault(parsed.message_id, parsed)
        self._release(list(seen.values()))
        return list(seen.values())

    def _release(self, msgs: list[ReceivedMessage]) -> None:
        for m in msgs:
            try:
                self.client.change_message_visibility(
                    QueueUrl=self.dlq_url, ReceiptHandle=m.receipt_handle, VisibilityTimeout=0
                )
            except (ClientError, BotoCoreError):  # message may have been deleted concurrently
                log.debug("dlq release failed", extra={"message_id": m.message_id})

    def replay_from_dlq(self, message_ids: set[str] | None, limit: int) -> dict[str, Any]:
        """Move DLQ messages back to the main queue (all, or only ``message_ids``), tagged
        ``replay=true``. Send-then-delete; the consumer's dedup makes a re-sent duplicate harmless."""
        replayed: list[str] = []
        failed: list[dict[str, str]] = []
        held: list[ReceivedMessage] = []
        deadline = time.monotonic() + 10
        while len(replayed) < limit and time.monotonic() < deadline:
            resp = self.client.receive_message(
                QueueUrl=self.dlq_url,
                MaxNumberOfMessages=10,
                WaitTimeSeconds=0,
                VisibilityTimeout=30,
                MessageAttributeNames=["All"],
                MessageSystemAttributeNames=["ApproximateReceiveCount", "SentTimestamp"],
            )
            batch = [_parse(m) for m in resp.get("Messages", [])]
            if not batch:
                break
            for m in batch:
                if (message_ids is not None and m.message_id not in message_ids) or len(replayed) >= limit:
                    held.append(m)
                    continue
                attrs = carried(m.attributes)
                attrs["replay"] = "true"
                attrs["replayed_from"] = m.message_id
                try:
                    self.send_event(m.body, attrs)
                    self.client.delete_message(QueueUrl=self.dlq_url, ReceiptHandle=m.receipt_handle)
                    replayed.append(m.message_id)
                except (QueueUnavailable, ClientError, BotoCoreError) as exc:
                    failed.append({"message_id": m.message_id, "error": str(exc)[:300]})
                    held.append(m)
            if message_ids is not None and message_ids.issubset(set(replayed) | {f["message_id"] for f in failed}):
                break
        self._release(held)
        not_found = sorted(message_ids - set(replayed) - {f["message_id"] for f in failed}) if message_ids else []
        return {"replayed": replayed, "failed": failed, "not_found": not_found}
