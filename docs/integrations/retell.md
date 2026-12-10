# Retell AI adapter (optional)

An optional adapter for teams whose voice agents run on Retell AI. It is off unless
`retell` is listed in `ENABLED_PROVIDERS`.

> VoiceOps AI is an independent open-source project with no affiliation with, or
> endorsement by, Retell AI. "Retell AI" is used here only to identify the platform this
> adapter is compatible with.

**Verification status.** The adapter was built against Retell's public documentation
(re-checked December 2026):
[Webhook overview](https://docs.retellai.com/features/webhook-overview),
[Secure the webhook](https://docs.retellai.com/features/secure-webhook) and
[Debug call disconnect](https://docs.retellai.com/reliability/debug-call-disconnect).
Its signature check matches the documented algorithm and is tested with locally signed
fixtures. It has **not** yet been tested against a live Retell account. Treat the first
real deployment as the final verification step, and use the Event processing page to
confirm that events arrive as `accepted`.

Source: [apps/backend/voiceops/providers/retell.py](../../apps/backend/voiceops/providers/retell.py).

## Setup

1. In Retell, set the webhook URL (account-level or per agent) to
   `https://<your-voiceops-host>/webhooks/retell`. Retell does not call localhost or
   private addresses, so the endpoint must be publicly reachable.
2. Set `RETELL_API_KEY` to the Retell API key marked with the webhook badge. Retell signs
   webhooks with that key.
3. Optionally set `RETELL_ALLOWED_IPS=100.20.5.228`, the source address Retell publishes
   for allowlisting. Retell does not promise that this address is the only one or that it
   will never change, so the signature remains the primary control. Behind a load balancer,
   also set `TRUST_FORWARDED_FOR=true`, so the address the load balancer appends is used.
4. Add `retell` to `ENABLED_PROVIDERS` and restart the API.

## Documented contract, and what the adapter does with it

| Topic | Retell documentation | Adapter behaviour |
|---|---|---|
| Signature | `X-Retell-Signature: v=<unix ms>,d=<hex>`, where the digest is HMAC-SHA256 over raw body + timestamp, keyed with the API key. The documentation says to reject timestamps more than 5 minutes old. | Verified in constant time over the raw body, with `WEBHOOK_SIGNATURE_TOLERANCE_SECONDS` (default 300). |
| Events | Voice: `call_started`, `call_ended`, `call_analyzed`, `transcript_updated`, `transfer_started`, `transfer_bridged`, `transfer_cancelled`, `transfer_ended`. Chat: `chat_*`. Agents receive the three lifecycle events by default. | The three lifecycle events are processed. All other events are authenticated, acknowledged with `204`, and ignored (`ignored` in metrics). Transcripts are personal data; transfer events are not used yet. |
| Payload | `{"event": "...", "call": {...}}`; no event or delivery id. | Only allow-listed `call` fields are read (below). Everything else, including transcripts, phone numbers, metadata and dynamic variables, is discarded inside the adapter. |
| Deduplication | Retell recommends keying lifecycle events on `event` + `call_id`. Lifecycle events fire at most once per call, but retries can deliver them again. | `dedup_key = sha256(["retell", event, call_id])`, enforced by `UNIQUE(provider, dedup_key)`. |
| Acknowledgement | Any 2xx with no body. Without a 2xx within 10 s, Retell retries up to 3 times. | `204` once the event is durably queued (typically milliseconds). `503` if the queue is unavailable, so that Retell's retry delivers it later. |
| Ordering | Events are "triggered in order, but not blocking"; `call_started` does not fire for calls that never connected. | Call state is a monotonic merge, so late, missing or out-of-order events never move a call backwards. |

### Fields read

`call_id`, `agent_id`, `agent_name`, `agent_version`, `call_type`, `call_status`,
`direction`, `start_timestamp`, `end_timestamp`, `duration_ms`, `disconnection_reason`,
`latency.<component>` (`e2e`, `llm`, `tts`, `asr`, `knowledge_base`, `s2s`,
`llm_websocket_network_rtt`), `call_analysis.call_successful`,
`call_analysis.user_sentiment`, `call_analysis.in_voicemail` and
`call_cost.combined_cost` (cents).

### Disconnection reasons

`disconnection_reason` is mapped to an end category, using the values listed on Retell's
"Debug call disconnect" page:

- **not_connected:** `dial_busy`, `dial_failed`, `dial_no_answer`, `invalid_destination`,
  `telephony_provider_*`, `sip_routing_error`, `marked_as_spam`, `network_blocked`,
  `user_declined`
- **error:** `error_*`, `concurrency_limit_reached`, `no_valid_payment`,
  `credit_exhausted`, `budget_reached`, `scam_detected`, `registered_call_timeout`
- **normal:** hang-ups, transfers, voicemail or IVR reached, inactivity, maximum duration
  reached, manual stop
- **unknown:** any value not in these lists, so a new reason never breaks ingestion

The exact sets are in `retell.py`. The `error` category counts against the call-failure SLO.

## Not supported

- Chat agents (`chat_*` events).
- Transfer analytics. Retell suggests a dedup key of `event` + `call_id` +
  `start_timestamp`, but VoiceOps needs a per-attempt identifier it can trust before it
  counts attempts.
- `transcript_updated`, by design.
- Pulling data from Retell's REST API. The adapter only receives webhooks.
