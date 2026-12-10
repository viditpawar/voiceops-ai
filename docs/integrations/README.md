# Integrations

VoiceOps AI is provider-agnostic. The pipeline after the gateway (queue, worker, analytics,
incidents, dashboard) only ever sees a `NormalizedEvent`, so nothing past the webhook edge
knows or cares which platform produced a call.

| Adapter | Endpoint | Status | Use it for |
|---|---|---|---|
| [Generic webhook](generic-webhook.md) | `POST /webhooks/generic` | Implemented, tested | Any voice agent stack: your own pipeline, a self-hosted agent framework, or a platform without a dedicated adapter (send from a small relay). |
| Synthetic | `POST /webhooks/synthetic` | Implemented, tested | The built-in simulator: demo data, load tests and the failure simulation lab. Same format as generic, flagged as synthetic in the UI. |
| [Retell AI](retell.md) | `POST /webhooks/retell` | Optional, implemented against public documentation | Teams already on Retell AI. Off unless listed in `ENABLED_PROVIDERS`. |

Enable adapters with `ENABLED_PROVIDERS` (comma-separated, for example `generic,retell`). An
adapter that is not enabled returns `404 unknown_provider`.

VoiceOps AI is an independent open-source project. Listing an adapter here does not imply
any affiliation with, or endorsement by, the company behind that platform.

## The adapter interface

Every adapter implements `BaseVoiceProvider`
([apps/backend/voiceops/providers/base.py](../../apps/backend/voiceops/providers/base.py)):

```python
class BaseVoiceProvider(ABC):
    name: str
    ack_status_code: int = 202   # some providers document an empty 2xx instead

    def verify(self, headers, body: bytes, client_ip: str | None, now: datetime) -> None:
        """Raise WebhookRejected(401, ...) if the request is not authentic."""

    def parse(self, body: bytes, *, received_at: datetime, correlation_id: str) -> list[NormalizedEvent]:
        """Raise WebhookRejected(422, ...) for malformed payloads.
        Return [] for events that are authentic but intentionally ignored."""
```

An adapter runs at the gateway edge and has three jobs:

1. **Authenticate** using the provider's documented mechanism (signature, timestamp
   tolerance, optionally a source-IP allowlist).
2. **Validate** the payload against an explicit schema. Return errors without the input
   values (`safe_errors`), because inputs may contain personal data.
3. **Normalize** the payload into `NormalizedEvent`s, reading only allow-listed fields.
   Transcripts, recordings, phone numbers and free-form metadata are never copied, so
   they never reach the queue, the database or the logs.

Each normalized value carries a *provenance* label (`provider`, `derived`, `estimated`
or `synthetic`), so the dashboard can tell measured numbers from inferred ones.

### Adding an adapter

1. Implement `BaseVoiceProvider` in `voiceops/providers/<name>.py`. Derive a stable
   `dedup_key` for each logical event: use the provider's event id if it has one;
   otherwise hash the fields that identify the event. Redeliveries must produce the same
   key, and distinct events must produce different keys.
2. Register a factory in `voiceops/providers/registry.py` and add its secret to
   `Settings`.
3. Add unit tests with signed fixtures: valid, forged, stale, malformed, ignored event,
   and a field-stripping check proving that no personal data survives normalization.
4. Write `docs/integrations/<name>.md` describing the verified contract, and list
   anything you could not verify.

No other part of the system needs to change.
