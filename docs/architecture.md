# VoiceOps AI — Architecture

> Status: implemented for local Docker Compose. AWS Terraform is validated but **not deployed** (see [deployment.md](deployment.md)).

## 1. Goals and non-goals

**Goals**

- Ingest call lifecycle webhooks from any Voice AI stack through provider adapters (an open generic format, a synthetic simulator, optional platform adapters) with authenticated, validated, durable acknowledgement.
- Process events asynchronously with at-least-once delivery and idempotent consumers.
- Turn raw lifecycle events into operational analytics: call outcomes, turn latency percentiles, SLOs/error budgets, cost, pipeline health.
- Detect incidents from configurable rules, deduplicate alerts, and notify through pluggable adapters.
- Make failure modes observable and reproducible (failure simulation lab).

**Non-goals**

- Exactly-once processing. We give at-least-once delivery plus idempotent, monotonic state transitions.
- Storing transcripts, recordings, phone numbers, or other PII. They are dropped at the provider adapter boundary.
- Multi-tenant SaaS. A deployment serves one team/workspace.
- Kafka, Kubernetes, or a separate time-series DB. PostgreSQL + SQS cover the event rates of a single Voice AI workspace with large headroom (see [performance.md](performance.md)).

## 2. System context

```mermaid
flowchart LR
    subgraph Providers
        G0[Any voice stack<br/>generic voiceops.event/v1]
        R[Optional platform adapters<br/>e.g. Retell AI]
        S[Synthetic simulator<br/>CLI / Lab]
    end
    subgraph VoiceOps
        GW[FastAPI webhook gateway<br/>verify → validate → normalize → enqueue]
        Q[(SQS events queue)]
        DLQ[(SQS dead-letter queue)]
        W[Worker pool<br/>idempotent processor]
        EV[Incident evaluator<br/>leader via advisory lock]
        DB[(PostgreSQL)]
        API[Analytics & admin API]
        WEB[Next.js dashboard]
    end
    subgraph Observability
        P[Prometheus]
        G[Grafana]
        J[Jaeger / OTLP<br/>optional]
    end
    N[Notification adapters<br/>console · Slack]

    G0 -- HTTPS + HMAC signature --> GW
    R -- HTTPS + provider signature --> GW
    S -- HTTPS + HMAC signature --> GW
    GW -- SendMessage (202 only after success) --> Q
    Q --> W
    W -- retry: ChangeMessageVisibility backoff+jitter --> Q
    W -- terminal failure --> DLQ
    Q -. redrive maxReceiveCount .-> DLQ
    W --> DB
    EV --> DB
    EV --> N
    API --> DB
    API -- depth / replay --> Q
    API -- inspect / replay --> DLQ
    WEB -- server-side proxy --> API
    GW & W & API -- /metrics --> P --> G
    GW & W -. traces .-> J
```

## 3. Components

| Component | Code | Responsibility |
|---|---|---|
| Webhook gateway | `apps/backend/voiceops/api/routes/webhooks.py` | Size limit → signature verification → schema validation → normalization → `SendMessage`. Returns `202` only after SQS confirms durable enqueue; `503` otherwise so the provider retries. |
| Provider adapters | `apps/backend/voiceops/providers/` | `BaseVoiceProvider` interface; `GenericWebhookProvider` (open `voiceops.event/v1` format), `SyntheticProvider`, optional `RetellProvider`. Verify signatures, parse provider payloads, emit `NormalizedEvent`, strip PII. Nothing after the gateway is provider-aware. See [integrations/](integrations/README.md). |
| Worker | `apps/backend/voiceops/worker/` | Long-polls SQS, processes with a bounded thread pool, records attempts, retries with exponential backoff + full jitter, dead-letters terminal failures, graceful SIGTERM shutdown. |
| Incident evaluator | `apps/backend/voiceops/incidents/` | Runs inside the worker on an interval; a PostgreSQL advisory lock ensures one active evaluator across replicas. Opens/updates/auto-resolves incidents, enforces cooldowns, dispatches notifications once. |
| Analytics API | `apps/backend/voiceops/api/routes/` | SQL aggregation endpoints for the dashboard, admin endpoints (incidents, SLOs, rules, DLQ replay, simulations). |
| Simulator | `apps/backend/voiceops/simulator/` | Deterministic seeded generator of fictional agents/calls/events; posts signed webhooks to the gateway (history backfill, live stream, failure scenarios). |
| Dashboard | `apps/web/` | Next.js App Router. All data comes from the API through a server-side proxy (`/api/backend/*`) so the admin token never reaches the browser. |

### Why API, worker, and simulator share one Python package

They share the normalized event model, ORM models, settings, and provider adapters. Splitting them into separately versioned packages would add release coordination without isolating anything: they're deployed as **one image with different entrypoints** (`voiceops-api`, `voiceops-worker`, `voiceops-sim`), which is the same isolation boundary at runtime. See [ADR-0004](adr/0004-single-backend-package.md). The `packages/shared` directory proposed in the original brief was not created because there is no code shared between TypeScript and Python; the contract is the OpenAPI document.

## 4. Event processing flow

```mermaid
sequenceDiagram
    autonumber
    participant P as Provider / Simulator
    participant G as Gateway
    participant Q as SQS events
    participant W as Worker
    participant DB as PostgreSQL
    participant D as SQS DLQ

    P->>G: POST /webhooks/{provider} (signed)
    G->>G: size limit, verify signature, validate, normalize, redact
    alt invalid signature
        G-->>P: 401 (no enqueue)
    else invalid payload
        G-->>P: 422 structured error (no enqueue)
    else queue unavailable
        G-->>P: 503 → provider retries
    else
        G->>Q: SendMessage(normalized event, correlation_id, traceparent)
        G-->>P: 202 Accepted
    end
    W->>Q: ReceiveMessage (long poll)
    W->>DB: BEGIN
    W->>DB: INSERT provider_event ON CONFLICT (provider, dedup_key) DO NOTHING
    alt duplicate
        W->>DB: ROLLBACK, record attempt=duplicate
        W->>Q: DeleteMessage
    else new event
        W->>DB: upsert agent, SELECT call FOR UPDATE, monotonic merge
        W->>DB: insert latency samples / cost record (unique keys)
        W->>DB: COMMIT
        W->>Q: DeleteMessage
    end
    alt transient error (DB down, timeout)
        W->>Q: ChangeMessageVisibility(backoff + jitter)
        Note over W,Q: re-delivered; ApproximateReceiveCount increments
    else permanent error, or attempts exhausted
        W->>D: SendMessage(original body + error attributes)
        W->>Q: DeleteMessage
    end
```

### Delivery semantics

- **At-least-once.** SQS standard queues can deliver a message more than once; the worker can crash between `COMMIT` and `DeleteMessage`; providers retry webhooks when they don't get a timely 2xx. Every one of these produces a duplicate.
- **Idempotency is enforced by the database**, not by in-memory caches: `provider_events (provider, dedup_key)` is unique, and the event insert is in the same transaction as all state changes it causes. A duplicate either loses the unique race (and its transaction rolls back) or finds the row already committed.
- **Dedup keys.** Each adapter derives a stable key per logical event: the generic and synthetic formats carry an `event_id`; platforms without an event id get a key hashed from the fields that identify the event (for Retell, `event` + `call_id`, as its documentation recommends). See [integrations/](integrations/README.md).

### Out-of-order events and stale writes

Providers generally don't guarantee ordered delivery (a failed `call_started` need not block `call_ended`, and some platforms skip `call_started` for calls that never connect), and retries reorder things further. Call state is therefore a **monotonic merge**:

- `status` only moves forward on a rank: `registered(0) < ongoing(1) < ended/not_connected/error(2)`; `analyzed` is tracked as a separate flag. An older event can never regress status.
- Each field has an owning event type (e.g. `started_at` from `call_started`, `disconnection_reason`/latency/cost from `call_ended`, analysis fields from `call_analyzed`). A late `call_started` fills `started_at` only if it is still null.
- The call row is locked with `SELECT … FOR UPDATE` (or created with `INSERT … ON CONFLICT DO NOTHING` then locked), so concurrent events for the same call serialize.
- `last_event_at` keeps the newest provider timestamp seen.

### Retries, DLQ, replay

| Failure class | Examples | Behaviour |
|---|---|---|
| Transient | DB connection error, lock timeout, simulated worker crash | Message left on queue; visibility extended to `min(cap, base·2^(n-1))` with full jitter. After `WORKER_MAX_ATTEMPTS` the worker dead-letters it explicitly. |
| Permanent | Event fails domain validation, unknown event version, simulated poison message | Dead-lettered on first attempt — retrying cannot help. |
| Worker crash / OOM | Process killed mid-message | Visibility timeout expires → redelivery. SQS `maxReceiveCount` redrive is the safety net if the worker never gets to dead-letter explicitly. |

Dead-lettered messages carry `error_type`, `error_message`, `attempts`, `failed_at` as message attributes. The SQS DLQ is the source of truth (it keeps working while PostgreSQL is down). **Replay** (`POST /api/v1/dlq/replay`, admin-only) moves messages back to the main queue tagged `replay=true`; because the dedup key is part of the message, replaying an event that was in fact already processed is recorded as a duplicate and creates no extra calls, cost records, or incidents.

## 5. Data model

```mermaid
erDiagram
    agents ||--o{ calls : handles
    calls ||--o{ provider_events : "lifecycle"
    calls ||--o{ call_latency_samples : "turn latency"
    calls ||--o| cost_records : "cost"
    alert_rules ||--o{ incidents : triggers
    incidents ||--o{ incident_events : timeline
    incidents ||--o{ notifications : "sent"
    agents ||--o{ slo_configs : "optional scope"
```

| Table | Key constraints | Indexes (query they serve) |
|---|---|---|
| `agents` | `UNIQUE(provider, external_agent_id)` | — |
| `calls` | `UNIQUE(provider, external_call_id)`; FK agent | `(call_time)`, `(agent_id, call_time)`, `(outcome, call_time)`, partial `(started_at) WHERE status = 'ongoing'` — time-window analytics, explorer filters, live calls |
| `provider_events` | `UNIQUE(provider, dedup_key)` — **the idempotency guard** | `(call_id, occurred_at)` timeline, `(received_at)` throughput |
| `event_processing_attempts` | — (append-only audit) | `(created_at)`, `(outcome, created_at)`, `(dedup_key)` pipeline dashboard and per-event history |
| `call_latency_samples` | `UNIQUE(call_id, component, seq)` | `(component, observed_at)` percentile queries |
| `cost_records` | `UNIQUE(call_id)` — cost can never be double counted | `(incurred_at)` |
| `incidents` | partial `UNIQUE(rule_id, scope_key) WHERE status <> 'resolved'` — **alert dedup** | `(status, opened_at)` |
| `incident_events` | FK incident | `(incident_id, created_at)` |
| `notifications` | `UNIQUE(incident_id, channel, kind)` — a notification is sent at most once | — |
| `slo_configs`, `alert_rules`, `app_settings` | natural keys unique | — |
| `simulation_runs`, `replay_runs` | — | `(created_at)` |

All timestamps are `timestamptz` in UTC. Money is `NUMERIC(14,4)` cents. Retention (`voiceops.maintenance.run_retention`, hourly in the worker): stored payloads of `provider_events` older than `EVENT_RETENTION_DAYS` are cleared, while the rows and their dedup keys stay so a very late duplicate is still recognised; `event_processing_attempts` older than `ATTEMPT_RETENTION_DAYS` are deleted. Both default to 30 days. Calls and their latency and cost rows are kept.

## 6. API surface

OpenAPI is served at `/docs` and `/openapi.json`. All errors use one envelope:

```json
{"error": {"code": "invalid_signature", "message": "...", "details": null, "correlation_id": "..."}}
```

| Area | Endpoints | Auth |
|---|---|---|
| Ingestion | `POST /webhooks/{provider}` for each enabled adapter (`generic`, `synthetic`, `retell`) | provider signature |
| Health | `GET /healthz` (liveness), `GET /readyz` (DB + queue), `GET /metrics` | none |
| Analytics | `GET /api/v1/overview`, `/calls`, `/calls/{id}`, `/agents`, `/analytics/latency`, `/reliability`, `/costs`, `/processing/stats`, `/incidents`, `/incidents/{id}`, `/slos`, `/alert-rules`, `/settings/budget`, `/simulations`, `/meta` | optional read token |
| Admin | `PUT /slos/{id}`, `PATCH /alert-rules/{id}`, `PUT /settings/budget`, `POST /incidents/{id}/acknowledge`, `POST /incidents/{id}/resolve`, `GET /dlq/messages`, `POST /dlq/replay` | admin bearer token |
| Simulation | `POST /api/v1/simulations`, `POST /api/v1/simulations/chaos/clear` | admin token **and** `SIMULATION_ENABLED=true` (forced off in production unless explicitly enabled) |

## 7. Observability

- **Metrics** (Prometheus): `voiceops_webhooks_total{provider,result}`, `voiceops_enqueue_seconds`, `voiceops_events_processed_total{outcome}`, `voiceops_event_processing_seconds`, `voiceops_event_end_to_end_seconds` (received → committed), `voiceops_queue_messages{queue,state}`, `voiceops_incidents_open`, plus HTTP RED metrics. Grafana dashboard provisioned from `observability/grafana/`.
- **Logs**: JSON to stdout, one object per line, with `correlation_id`, `trace_id`, `dedup_key`, `call_id`. A redaction filter masks phone numbers, emails, and secret-looking keys.
- **Tracing**: OpenTelemetry for FastAPI and SQLAlchemy; W3C `traceparent` is propagated through SQS message attributes so a webhook and its async processing appear in one trace. Exporting is off unless `OTEL_EXPORTER_OTLP_ENDPOINT` is set (Compose profile `tracing` starts Jaeger).
- **Correlation IDs**: accepted from `X-Correlation-ID` (validated) or generated; returned in the response, stored on `provider_events`, and propagated to the worker.

## 8. Security summary

See [threat-model.md](threat-model.md). Highlights: constant-time HMAC verification with replay window; 256 KiB body cap; Pydantic validation; ORM/parameterized SQL only; restricted CORS; admin bearer token required for mutations (startup refuses default tokens when `APP_ENV=production`); simulation disabled in production; non-root containers; PII stripped before enqueue.

## 9. Scaling notes

- Gateway is stateless; scale horizontally behind the ALB.
- Workers scale horizontally; correctness doesn't depend on a single consumer (DB constraints + row locks). The evaluator elects itself via `pg_try_advisory_lock`.
- Hot paths are indexed time-range scans. At much larger volume the next steps would be daily rollup tables (materialized) and partitioning `provider_events`/`call_latency_samples` by month — deliberately not done now.
