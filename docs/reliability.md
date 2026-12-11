# Reliability

This document covers what VoiceOps AI guarantees, how each failure is handled, how SLOs
and incidents work, and what was tested by actually breaking things. Numbers come from
local runs on a laptop (see [performance.md](performance.md) for the environment). They
are measurements of this setup, not promises about yours.

## Guarantees

| Guarantee | Mechanism |
|---|---|
| An acknowledged webhook is not lost | The gateway returns `2xx` only after `SendMessage` succeeds. If the queue is unavailable it returns `503` with `Retry-After`, so the sender retries. |
| Each logical event is applied once | `UNIQUE(provider, dedup_key)` on `provider_events`, in the same transaction as every state change the event causes. A redelivery either loses the unique race and rolls back, or finds the row already committed. It is recorded as a `duplicate` attempt. |
| Event order doesn't matter | Call state is a monotonic merge. Status only moves forward (`registered < ongoing < ended / not_connected / error`), each field is owned by one event type, and the call row is locked (`SELECT … FOR UPDATE`) while merging. |
| Cost is never double-counted | `UNIQUE(call_id)` on `cost_records`; latency samples are unique on `(call_id, component, seq)`. |
| One open incident per rule and scope | Partial unique index `uq_incidents_open_rule_scope WHERE status <> 'resolved'`. |
| A notification is recorded once per incident, channel and kind | `uq_notifications_once`. The outbox row is written in the incident's transaction and delivered after commit. Delivery is at-least-once: if the process dies after sending but before committing, the notification is sent again. |

Not guaranteed: exactly-once *processing* (work can be repeated, but its effects are
deduplicated), cross-region durability, and ordering between different calls.

## Failure handling

| What fails | What happens | Recovery |
|---|---|---|
| Queue unavailable | Gateway returns `503 queue_unavailable` with `Retry-After: 5`. Nothing is half-accepted. | Sender retries. `voiceops_webhooks_total{result="enqueue_failed"}` and the ALB 5xx alarm fire. |
| Database unavailable | Gateway keeps accepting, because ingestion does not touch the database. The worker's transient failures trip the **circuit breaker**, which stops polling, so queued messages don't burn their retry budget. The backlog grows on the queue. | After the pause (15 s, doubling to a 60 s cap) exactly one probe message is processed; the others wait. A probe success closes the breaker and the backlog drains. Failures and successes from messages already in flight when it opened are ignored, so they can neither double the pause nor close it early. |
| Acknowledgement fails after commit (`DeleteMessage` error) | The event is already applied. The worker logs a warning and counts it as `ack_failed`; it does not retry or dead-letter the message. | The redelivery is recorded as a `duplicate` attempt. |
| Worker crash or kill | Messages in flight stay invisible until their visibility timeout (60 s) expires, then are redelivered. A message that committed before the crash is detected as a duplicate. | Automatic. No operator action. |
| Transient processing error (DB timeout, lock timeout) | Visibility is extended to `min(120 s, 2 s · 2^(n-1))` with full jitter (floor 1 s), so retries spread out instead of stampeding. | After 5 attempts the worker dead-letters the message itself. SQS redrive at `maxReceiveCount = 8` is the safety net if a worker dies before it can. |
| Permanent error (domain validation, unknown version, poison message) | Dead-lettered on the first attempt. Retrying can't help. | Inspect in the dashboard (Event processing → Dead-letter queue), fix the cause, then replay. |
| Slow processing | Workers process up to `WORKER_CONCURRENCY` messages at a time and only receive messages for free slots, so a slow database doesn't hold messages past their visibility timeout. | Backlog alarm, then worker scale-out on queue depth (Terraform). |
| Notification channel down | Up to 3 delivery attempts per notification (one per evaluator tick), then `failed`, recorded on the incident timeline. | The incident itself is unaffected. |
| Bad deploy | ECS deployment circuit breaker rolls back automatically (Terraform). | — |

### Dead-letter queue and replay

Dead-lettered messages keep their original body and an allowlisted set of attributes
(correlation ID, dedup key, provider, event type, trace context). They gain `error_type`
and a single `failure` JSON attribute holding the error message, attempt count, failure
time, worker ID and original message ID. Packing these into one attribute keeps every copy
within SQS's limit of 10 message attributes, which the code also enforces before sending
(ElasticMQ does not enforce it, so local tests would not catch a violation). The SQS DLQ
is the source of truth, so inspection works even while PostgreSQL is down.

- **Peek** (`GET /api/v1/dlq/messages`, admin) receives messages with a short visibility
  timeout and doesn't delete them.
- **Replay** (`POST /api/v1/dlq/replay`, admin; selected messages or all) sends each
  message back to the main queue tagged `replay=true` *before* deleting it from the DLQ.
  A crash in between leaves a copy in both places, never in neither, and the duplicate is
  absorbed by the dedup key. Every replay is recorded in `replay_runs` with the operator,
  committed as `started` *before* any message moves, so a database failure mid-replay
  cannot leave an unaudited move.
- A message reported `not_found` during a selected replay was not seen during that scan,
  for example because a concurrent peek held it invisible. It is still in the DLQ;
  retry the replay.
- A message whose fault is in its payload (a poison message) fails again on replay and
  returns to the DLQ. That is the intended signal that the producer must be fixed.

## SLOs and error budgets

Defaults, editable on the Settings page:

| SLO | Good event | Valid events | Target | Window |
|---|---|---|---|---|
| Call success rate | Connected call that ended without a platform error and was not marked unsuccessful by post-call analysis | Connected calls in a terminal state (not-connected and in-progress calls excluded) | 90% | rolling 7 days |
| Turn response latency under 2 s | Agent turn with end-to-end latency ≤ 2000 ms | Every turn with a latency sample | 95% | rolling 7 days |

- **Error budget** = `(1 − target) × valid events`. *Consumed* = bad events / budget.
- **Burn rate** over 1 h, 6 h and 24 h = (bad / valid in that window) / (1 − target). A
  burn rate of 1 uses exactly the budget over the window; 10 empties a 7-day budget in
  about 17 hours.
- The Reliability page shows the SLI, the budget remaining, burn rates, a daily SLI
  series with breached days, and the definition text above. That way nobody has to guess
  what "success" means.

## Alert rules and incidents

The evaluator runs every 30 s inside the worker. Each tick is one transaction guarded by
`pg_try_advisory_xact_lock`. With several workers, only one evaluates at a time, and the
lock cannot leak through the connection pool.

| Rule | Metric | Fires when | Window | Min samples | Severity | Scope |
|---|---|---|---|---|---|---|
| Elevated call failure rate | `call_failure_rate` | > 10% | 15 min | 20 | high | global |
| Agent failure rate | `call_failure_rate` | > 25% | 15 min | 10 | medium | per agent |
| High turn latency (p95) | `latency_p95_ms` | > 2000 ms | 10 min | 50 | high | global |
| Agent turn latency (p95) | `latency_p95_ms` | > 2500 ms | 10 min | 30 | medium | per agent |
| Events in dead-letter queue | `dlq_depth` | ≥ 1 | 1 min | 0 | medium | global |
| Event queue backlog | `queue_backlog` | ≥ 500 | 1 min | 0 | high | global |
| Event processing failures | `processing_failure_rate` | > 20% | 10 min | 20 | medium | global |
| Call success SLO fast burn | `error_budget_burn_rate` | > 10× | 60 min | 30 | critical | global |
| Projected monthly cost over budget | `projected_cost_budget_ratio` | > 1.0 | 60 min | 0 | low | global |

Thresholds, windows, minimum samples, severity and cooldown are editable on the Settings page. Minimum samples keep a single failed call at 3 a.m. from opening a 100% failure-rate incident.

The lifecycle for each rule and scope is:

- **Firing, no open incident:** open an incident, unless the same rule and scope resolved
  within its cooldown (default 15 minutes). That suppresses flapping.
- **Firing, open incident:** update the last and peak values. A timeline entry is added at
  most every 5 minutes.
- **Clear, open incident:** auto-resolve, if the rule allows it.
- **Too few samples:** no change. A window with zero samples counts as clear, so incidents
  close when traffic stops.

Operators acknowledge and resolve incidents from the dashboard. Resolving requires a note.
Every transition is written to the incident timeline with its actor (`evaluator`,
`dashboard:<user>` or a notification channel). Each rule carries investigation steps, which
the incident page shows.

The same failure modes also page in AWS through CloudWatch alarms (DLQ not empty, oldest
message older than 5 minutes, API 5xx, no healthy targets, database CPU and storage). See
[infra/terraform/monitoring.tf](../infra/terraform/monitoring.tf).

## Failure simulation lab

Each scenario posts signed synthetic webhooks to the real gateway. Some also set a
time-boxed *chaos window* that the worker reads. Each run states its expected outcome,
and the dashboard shows the run next to the incidents and pipeline metrics it caused.
Simulation is disabled in production unless it is explicitly enabled, and fault
directives are honoured only from the synthetic provider.

| Scenario | What it does | What you should see |
|---|---|---|
| `normal_traffic`, `traffic_spike` | Healthy calls, steady or bursty | No incidents. The backlog rises and falls during a spike. |
| `duplicate_events` | Each event 2–10×, partly concurrent | `duplicate` attempts, one call per call id, cost counted once |
| `out_of_order_events` | Lifecycle events reversed or shuffled | Correct final status and fields |
| `malformed_payloads` | Bad JSON, schema violations, bad or stale signatures, oversized body, wrong content type | 4xx at the gateway, nothing queued |
| `latency_degradation` | Turn latency × N for new calls, optionally one agent | Latency incident, latency SLO burn |
| `error_spike` | High share of failed calls | Global and per-agent failure incidents, success SLO burn |
| `transient_worker_failures` | Events fail their first N attempts | Retries with backoff, then success. Nothing dead-lettered. |
| `permanent_failures` | Poison messages | DLQ incident. Replay sends them back to the DLQ. |
| `worker_failure_window` | Random worker failures for a period | Retries, possibly DLQ entries, processing-failure incident |
| `database_outage` | Worker sees connection errors for a period | Gateway keeps accepting, the circuit breaker opens, the backlog grows, then drains |
| `slow_processing` | Added processing delay | Backlog incident, then recovery |

## Drills: breaking the real thing

The lab simulates faults inside the application. These drills broke the actual
infrastructure under traffic. Setup: 20 signed events/s for 90 s, one worker, Docker
Compose on one laptop, and every accepted event checked in the database afterwards.

| Drill | Result |
|---|---|
| `docker compose stop postgres` for 45 s mid-stream | 1,800 / 1,800 accepted (`202` throughout). 1,800 stored, 0 dead-lettered. Processing resumed about 7 s after PostgreSQL returned, and the backlog of about 900 events drained in about 20 s. |
| `docker compose kill -s SIGKILL worker`, down for 47 s | 1,800 / 1,800 accepted and stored, exactly one `processed` attempt each, 0 dead-lettered |
| Broker container force-recreated holding 4,000 accepted messages | 4,000 / 4,000 survived and were stored (local ElasticMQ with on-disk storage; see [ADR-0001](adr/0001-elasticmq-for-local-sqs.md)) |

**What the drills found.**

- The first database drill also stored every event, but processing resumed only about
  **110 s** after PostgreSQL came back. Messages already in flight when the circuit opened
  each reported a failure, and each failure doubled the pause (30 → 60 → 120 s within
  1 ms). The fix: failures reported while the circuit is open are ignored, and the cap is
  now 60 s. A regression test covers it.
- During load testing, about 28,000 accepted events were lost when Docker Compose
  recreated the local broker. The ElasticMQ build in use kept messages only in memory.
  The local broker now persists messages to disk, and the third drill above verifies the
  fix.

## Known limits

- **Recovery time depends on the breaker schedule.** In the worst case processing resumes
  up to 60 s after the database returns. That is a trade-off against probing a dead
  database too often.
- **SQS standard queues** can deliver duplicates and reorder messages. Both are handled,
  but they make queue depth approximate.
- **One region.** RDS Multi-AZ and per-AZ NAT gateways are off in the example variables (a Terraform `check` warns when production runs without them); turn them on for
  production.
- **Login rate limiting is in memory.** The dashboard's login rate limiter is per process.
  With several dashboard tasks, an attacker gets that many times the attempts. See
  [threat-model.md](threat-model.md).
