# Generic webhook (`voiceops.event/v1`)

The generic adapter is the main way to connect a voice agent stack to VoiceOps AI. It is an
open, documented JSON format: send one request per call lifecycle event.

- **Endpoint:** `POST /webhooks/generic`
- **Content type:** `application/json`, at most 256 KiB (`MAX_WEBHOOK_BODY_BYTES`)
- **Authentication:** HMAC-SHA256 signature using `GENERIC_WEBHOOK_SECRET`
- **Enable:** include `generic` in `ENABLED_PROVIDERS` (it is the default in the Terraform deployment)

Source: [apps/backend/voiceops/providers/generic.py](../../apps/backend/voiceops/providers/generic.py).

## Signing a request

```
X-VoiceOps-Signature: t=<unix time in milliseconds>,v1=<hex digest>
v1 = HMAC-SHA256(key = secret, message = "<t>." + raw request body)
```

The timestamp must be within `WEBHOOK_SIGNATURE_TOLERANCE_SECONDS` (default 300) of the
server clock, which limits how long a captured request can be replayed. Even inside that
window, a replayed event is stored once (see [Delivery and retries](#delivery-and-retries)).
The digest is compared in constant time. Sign the exact bytes you send; re-serializing JSON
after signing will break verification.

```python
import hashlib, hmac, json, time, urllib.request

body = json.dumps(event, separators=(",", ":")).encode()
t = int(time.time() * 1000)
sig = hmac.new(SECRET.encode(), f"{t}.".encode() + body, hashlib.sha256).hexdigest()
req = urllib.request.Request(
    "https://voiceops.example.com/webhooks/generic",
    data=body,
    headers={"Content-Type": "application/json", "X-VoiceOps-Signature": f"t={t},v1={sig}"},
)
urllib.request.urlopen(req, timeout=10)
```

```javascript
import { createHmac } from "node:crypto";

const body = JSON.stringify(event);
const t = Date.now();
const v1 = createHmac("sha256", SECRET).update(`${t}.${body}`).digest("hex");
await fetch("https://voiceops.example.com/webhooks/generic", {
  method: "POST",
  headers: { "Content-Type": "application/json", "X-VoiceOps-Signature": `t=${t},v1=${v1}` },
  body,
});
```

## Payload

```json
{
  "schema": "voiceops.event/v1",
  "event_id": "evt_01J9Z6Q2W8K3",
  "event_type": "call_ended",
  "occurred_at": "2026-12-10T18:04:11Z",
  "agent": { "id": "support-en", "name": "Support (EN)" },
  "call": {
    "call_id": "c_7f3a9e",
    "status": "ended",
    "call_type": "phone_call",
    "direction": "inbound",
    "started_at": "2026-12-10T18:01:02Z",
    "ended_at": "2026-12-10T18:04:11Z",
    "end_reason": "caller_hangup",
    "end_category": "normal",
    "latency_ms": {
      "e2e": { "p50": 820, "p95": 1460, "values": [790, 845, 1460] },
      "llm": { "p50": 410, "p95": 690 }
    },
    "cost": { "amount_cents": 14.2, "source": "reported", "pricing": "contract-2026" }
  }
}
```

Unknown fields are rejected (`extra="forbid"`), so a typo fails loudly instead of being
silently dropped.

| Field | Type | Required | Notes |
|---|---|---|---|
| `schema` | `"voiceops.event/v1"` | yes | Format version. |
| `event_id` | string, 8–128 chars | yes | Unique per **logical** event and identical on every retry. This is the deduplication key. |
| `event_type` | `call_started` \| `call_ended` \| `call_analyzed` | yes | |
| `occurred_at` | RFC 3339 timestamp with offset | yes | When the event happened at the source. |
| `agent.id` | string, 1–128 | yes | Your stable agent identifier. |
| `agent.name` | string, ≤ 200 | no | Display name. |
| `call.call_id` | string, 1–128 | yes | Stable across all events of one call. |
| `call.status` | `registered` \| `ongoing` \| `ended` \| `not_connected` \| `error` | yes | |
| `call.call_type` | `phone_call` \| `web_call` | no | |
| `call.direction` | `inbound` \| `outbound` | no | |
| `call.started_at`, `call.ended_at` | timestamp with offset | no | Duration is derived from these when `duration_ms` is absent. |
| `call.duration_ms` | integer, 0 to 24 h | no | |
| `call.end_reason` | string, ≤ 64 | no | Your own vocabulary, for example `caller_hangup` or `llm_timeout`. |
| `call.end_category` | `normal` \| `not_connected` \| `error` \| `unknown` | no | Drives the call-failure SLO. Derived from `status` for `not_connected` and `error` when absent. |
| `call.latency_ms.<component>` | object | no | Components `e2e`, `llm`, `tts`, `asr`. Each may have `p50`, `p90`, `p95`, `p99`, `min`, `max`, `num` and `values` (at most 200 per-turn samples, in ms). Send `values` when you can: they feed the latency percentiles and SLO. |
| `call.analysis` | object | no | `call_successful` (bool), `user_sentiment` (`Positive` \| `Neutral` \| `Negative` \| `Unknown`), `in_voicemail` (bool). |
| `call.cost` | object | no | `amount_cents` (decimal, ≥ 0), `source` (`reported` \| `estimated`), `pricing` (label, ≤ 64). |

There is deliberately no field for transcripts, recordings, phone numbers or caller
details. If your platform's payload contains them, strip them in your relay before
sending.

### Which events to send

You can send any subset of the event types. A typical integration sends `call_started`
when the call connects and `call_ended` with latency and cost. It sends `call_analyzed`
only if you run post-call analysis. Events may arrive in any order: call state is merged
monotonically (status never moves backwards, and each field is owned by one event type),
so a late `call_started` cannot overwrite a finished call.

## Responses

| Status | Body `error.code` | Meaning | Retry? |
|---|---|---|---|
| `202` | — | Durably queued. Body: `{"status":"accepted","correlation_id":…,"events":[{"event_type","dedup_key","message_id"}]}` | no |
| `401` | `missing_signature`, `invalid_signature`, `stale_signature` | Authentication failed. Nothing was queued. | no (fix the signer or clock) |
| `404` | `unknown_provider` | `generic` is not in `ENABLED_PROVIDERS`. | no |
| `413` | `payload_too_large` | Body over the limit. | no |
| `415` | `unsupported_media_type` | Not `application/json`. | no |
| `422` | `malformed_json`, `invalid_payload` | Schema violation. `details` lists field paths and messages, never input values. | no |
| `503` | `queue_unavailable`, `provider_not_configured` | Not queued. Honour `Retry-After`. | **yes** |

Every response carries `X-Correlation-ID`. Send your own (8–128 characters of
`[A-Za-z0-9._:-]`; anything else is replaced with a generated id) to follow one request through the gateway, the worker logs and traces.

## Delivery and retries

- Retry on `503`, on timeouts and on connection errors, with exponential backoff. A `202`
  means the event is on the queue, and it will be processed even if the worker is down at
  that moment.
- Retrying is always safe. Duplicates are discarded by the database constraint
  `UNIQUE(provider, dedup_key)`, where the dedup key is derived from `event_id`. They show
  up as `duplicate` in the Event processing page and never double-count calls or cost.
- **Use the same `event_id` for every retry of an event,** and a different one for each
  distinct event. Reusing an id across different events makes the second one a
  "duplicate" that is silently dropped.

## Testing your integration locally

```bash
make up                 # or: ./scripts/dev.ps1 up
# GENERIC_WEBHOOK_SECRET comes from your .env
curl -i http://localhost:8000/webhooks/generic \
  -H "Content-Type: application/json" \
  -H "X-VoiceOps-Signature: t=$T,v1=$SIG" \
  --data-binary @event.json
```

The end-to-end smoke test ([tests/e2e/smoke.py](../../tests/e2e/smoke.py)) is a working
example. It signs events, sends them out of order and duplicated, and checks the
resulting call state.
