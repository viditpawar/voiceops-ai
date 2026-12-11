# Engineering review

VoiceOps AI was reviewed three times by an independent model, OpenAI Codex (GPT), run
read-only against the repository. It was given no credentials, environment files or
personal data. Each finding below was checked against the code before anything changed.
The tables record what was found, what was done, and where. Findings that were declined,
or are still open, say so.

| Review | Scope | When |
|---|---|---|
| 1. Architecture | `docs/architecture.md`, before implementation | Before the pipeline was built |
| 2. Code and security | Backend gateway, adapters, worker, queue, DLQ, incidents, auth, logging; dashboard proxy and login | After all features, before release |
| 3. Infrastructure and CI | Terraform, GitHub Actions, Compose, Dockerfiles | Same |

Findings from our own testing (load tests and outage drills) are listed at the end. They
were the most valuable of all.

## Review 1: architecture (design stage)

| Severity | Finding | Resolution |
|---|---|---|
| Critical | A proxy that adds the admin token without authenticating the user grants admin to anyone who can reach it. | **Fixed by design.** The dashboard's proxy requires a session (password mode), forwards only an allowlist of method + path pairs, accepts same-origin JSON mutations only, uses a read token for reads, and records the operator as `X-Actor` ([ADR-0005](adr/0005-dashboard-backend-for-frontend.md)). |
| High | Provider retries can run out before a durable enqueue. | **Fixed.** `202` only after `SendMessage`, and `503` otherwise. Enqueue failures are counted and alarmed. Sends got their own deadline after review 2 (below). Reconciling against provider APIs after an outage is **open** (see [PROJECT_STATUS.md](../PROJECT_STATUS.md)). |
| High | Transfer-event dedup keys collide across attempts. | **Fixed by scope.** Transfer events are acknowledged and ignored until a verified per-attempt identifier exists ([integrations/retell.md](integrations/retell.md)). Dedup keys hash a JSON array, so they are unambiguous. |
| High | A monotonic rank alone is still order-dependent; late `call_started` drops failures from start-time queries. | **Fixed.** Snapshots are totally ordered by (lifecycle precedence, provider timestamp), each field is owned by one event type, and reporting uses `call_time`, which falls back to the end time. One cost row per call is replaced only by a better snapshot. An integration test sends every arrival order. |
| High | Visibility jitter alone turns saturation or a DB outage into a DLQ flood. | **Fixed.** Receives are bounded by free executor slots, there is a circuit breaker, the worker attempt limit (5) sits below the redrive `maxReceiveCount` (8), the DLQ keeps messages for 14 days, and there are queue-age and DLQ alarms. |
| High | DLQ moves and replay have crash windows. | **Fixed.** Send-then-delete everywhere, so a crash leaves a duplicate, never a loss, and dedup absorbs it. Dedup keys are kept after payload purge. Replay is admin-only and audited. |
| Medium | Incident uniqueness and locking details; a session advisory lock can leak through pooling. | **Fixed.** Partial unique index with non-null keys, cooldown checked in the same transaction, and `pg_try_advisory_xact_lock` per tick. Tested with concurrent evaluators. |
| Medium | Notification delivery has its own crash window. | **Fixed, with a documented limit.** An outbox row is written in the incident transaction and delivered after commit. Delivery is at-least-once (see review 2). |
| Medium | Inserting the event before the call would break a foreign key. | **Fixed.** The call row is created or locked first, in the same transaction. |
| Low | Add indexes only with evidence. | **Fixed.** The standalone status index was replaced with a partial index for live calls. |
| Low | Persist the local queue, and test against real SQS before deploying. | **Persistence fixed, but only after it caused data loss** (see "Findings from our own testing"). A real-SQS test suite is **open**. |
| — | "Over-engineered for a portfolio project": dual DLQ paths, replay UI, evaluator election, full observability stack. | **Declined, deliberately.** Each one is part of what the project demonstrates, and each is covered by tests and the demo. Worker-driven DLQ plus native redrive is the safety net that review 2 relied on. |

## Review 2: code and security

| Severity | Finding | Verified | Resolution |
|---|---|---|---|
| High | Production could serve the dashboard login over plain HTTP: the environment defaulted to production, the certificate was optional, and cookies were sent without `Secure`. | Yes | **Fixed** in `498b1b2`. Default environment is `staging`, and production refuses to plan without `certificate_arn` and `domain_name`. |
| Medium | A Slack delivery error contained the webhook URL (itself a credential), which was stored and returned to readers. | Yes | **Fixed** in `8195635`. Errors are re-raised as `slack: HTTP <status>` or the exception class only. Regression test. |
| Medium | Production reads were anonymous when `READ_API_TOKEN` was unset. | Yes | **Fixed** in `8195635` (production startup requires a read token of at least 32 characters) and `508fb7b` (Terraform generates one). |
| Medium | Dead-letter and replay copies could carry 11–12 message attributes; SQS allows 10. ElasticMQ doesn't enforce the limit, so tests never caught it. | Yes | **Fixed** in `bdf0a2c`. Only an allowlisted set is carried, failure details are packed into one JSON attribute, and sending more than 10 raises immediately. Worst-case unit test. |
| Medium | Gateway sends could outlast a provider's webhook deadline (15 s read timeout × 3 attempts). | Yes | **Fixed** in `bdf0a2c`. Sends use a separate client (1 s connect, 2 s read, 2 attempts), so the worst case is about 7 s. |
| Medium | A failed `DeleteMessage` after a successful commit counted as a processing failure, and could dead-letter an applied event. | Yes | **Fixed** in `bdf0a2c`. A post-commit ack failure is logged and counted; the redelivery is absorbed as a duplicate. Integration test. |
| Medium | Half-open circuit breaker could dispatch several probes, and a stale success could close it. | Yes | **Fixed** in `8195635`. One probe per half-open cycle, released on any outcome; successes while open are ignored. Unit test. |
| Medium | DLQ replay could report a message as `not_found` when a concurrent peek held it invisible. | Yes | **Documented, not changed.** The response field means "not seen during this scan", and the message stays in the DLQ, so nothing is lost. A retry finds it. |
| Medium | A summary-only first snapshot blocked turn samples from later snapshots, so percentiles depended on delivery order. | Yes | **Fixed** in `bdf0a2c`. Samples are written per component from whichever snapshot first carries them. Integration test. |
| Medium | A `call_ended` without `ended_at` was stored, but never counted by failure-rate rules or the error budget. | Yes | **Fixed** in `bdf0a2c`. A terminal event without an end time derives it (provenance `derived`), and a later provider value replaces it. Integration test. |
| Medium | Free-form identifiers (for example a phone number used as a call ID) would be stored. | Partly | **Documented.** The generic spec requires opaque identifiers. The adapter cannot reliably distinguish an identifier from personal data without rejecting legitimate IDs. Listed as a residual risk in the [threat model](threat-model.md). |
| Medium | Login and proxy read the whole body before checking its size. | Yes | **Fixed** in `7d2ab5e`. Bodies are read as a stream and cut off at 4 KiB (login) or 64 KiB (proxy). Tests. |
| Low | The backend rejected the dashboard's actor format (`dashboard:<user>`), so actions were attributed to `admin`. | Yes | **Fixed** in `8195635`. |
| Low | `safeNext` could be bypassed with control characters (`/\t/evil.example`). | Yes | **Fixed** in `7d2ab5e`. The value is resolved against the dashboard origin. Tests. |
| Low | Login skipped the password compare when the username was wrong, which leaks timing. | Yes | **Fixed** in `7d2ab5e`. Both comparisons always run. |
| Low | A digit-only correlation ID (a phone number) would be logged verbatim. | Yes | **Fixed** in `8195635`. A correlation ID must contain a letter. Tests. |
| Low | A replay could move messages without an audit record if the database failed afterwards. | Yes | **Fixed** in `bdf0a2c`. The audit row is committed before any message moves. |
| Low | Notifications can be sent twice after a crash between send and commit. | Yes | **Accepted and documented** as at-least-once ([reliability.md](reliability.md)). |

Review 2 found **no** SSRF, path traversal, SQL injection, CSRF bypass or HMAC comparison
issue in the reviewed paths.

## Review 3: infrastructure and CI

| Severity | Finding | Resolution |
|---|---|---|
| High | ECS services could be created before their target groups were attached to the load balancer. | **Fixed** in `498b1b2`. The API depends on its listener rule; the dashboard depends on both listeners. |
| High | A fresh apply starts services before images exist and before migrations run. | **Fixed** in `498b1b2`. `deploy_services = false` for the first apply, then push images, run the migration, and enable. `next_steps` output. |
| High | The dashboard could start before the API's Service Connect endpoint existed. | **Fixed** in `498b1b2`. The dashboard service depends on the API service. |
| High | Plain-HTTP production login. | **Fixed** (same as review 2). |
| High | A partial apply could leave RDS and the connection-string secret with different passwords. | **Fixed** in `3ff14f7` and `498b1b2`. RDS-managed master password, read by the app at connect time with a 60 s cache, so RDS rotation needs no restart ([ADR-0008](adr/0008-no-secrets-in-terraform-state.md)). |
| High | CloudWatch can't publish to an SNS topic encrypted with `alias/aws/sns`. | **Fixed** in `498b1b2`. Customer-managed KMS key granting CloudWatch, plus a topic policy. |
| Medium | Services could start before secrets and IAM policies existed. | **Fixed** in `498b1b2` (explicit `depends_on`). |
| Medium | One shared execution role with access to every secret, plus a wildcard managed policy. | **Fixed** in `498b1b2`. One execution role per service: its own repository, its own log group, its own secrets. |
| Medium | Runtime tasks use the master database login; `sslmode=require` doesn't verify the hostname. | **Open.** A restricted application role and `verify-full` with the RDS CA bundle are next steps ([PROJECT_STATUS.md](../PROJECT_STATUS.md)). |
| Medium | URLs and CORS used the ALB hostname, not the certificate's. | **Fixed** in `498b1b2` (`domain_name`). |
| Medium | Production defaults were single-AZ (one NAT, no Multi-AZ). | **Fixed as a warning** in `498b1b2`. A `check` block warns for production; staging keeps the cheaper defaults. |
| Medium | `worker.min_count = 0` could strand a small backlog. | **Fixed** in `498b1b2` (validation requires at least 1). |
| Medium | A count-based ECR rule could expire a deployed tag. | **Fixed** in `498b1b2`. Untagged images expire after 7 days; tagged images are kept unless there are more than 200. |
| Medium | Enabling Retell had no way to inject its key. | **Fixed** in `498b1b2`. `retell_api_key_secret_arn`, required when `retell` is enabled. |
| Medium | Tag-only images, an unpinned `pip-audit`, and a writable gitleaks mount in CI. | **Fixed** in `498b1b2`. Base, service and scanner images are pinned by digest, `pip-audit==2.10.1`, and the checkout is mounted read-only. |
| Low | Writable ECS volumes would be root-owned. | **Fixed** in `498b1b2`. Directories are created with the right owner in the images and declared as `VOLUME`. |
| Low | A password containing `@` or `/` would break the Compose database URL. | **Fixed** in `3ff14f7` (`DATABASE_PASSWORD` is passed separately). |
| Low | Long project names would exceed the 32-character target group name limit. | **Fixed** in `498b1b2` (project limited to 16 characters). |

## Findings from our own testing

Load tests and deliberate outage drills found problems no review had predicted:

| Found by | Problem | Resolution |
|---|---|---|
| Load test | **About 28,000 acknowledged events lost.** Compose recreated the local broker (a drive-letter case change altered its configuration hash), and the native ElasticMQ build kept messages only in memory. | JVM build with on-disk storage. Verified by recreating the broker while it held 4,000 messages: all were stored (`aa23fe5`, [ADR-0001](adr/0001-elasticmq-for-local-sqs.md)). |
| PostgreSQL outage drill | Processing resumed **about 110 s** after the database returned. In-flight failures each doubled the breaker pause (30 → 60 → 120 s within 1 ms). | Failures while open are ignored, and the cap is 60 s. Recovery dropped to about 7 s (`95a9ec9`). |
| Log review during load | The phone-number redaction pattern masked parts of hex dedup keys, UUIDs and dates. | Tighter pattern, with tests pinning both behaviours (`778bff2`). |
| Writing the threat model | The optional IP allowlist used the client-controlled first `X-Forwarded-For` entry. | Uses the entry the load balancer appends (`4d53027`). |
| Writing the threat model | Terraform left read endpoints unauthenticated; the dashboard sent no security headers. | Read token generated (`508fb7b`); CSP and headers added (`bb6032e`). |

## What this changed in how the project is built

- **Silent limits need explicit guards.** ElasticMQ accepted 12 attributes where SQS
  allows 10, and kept messages in memory where SQS keeps them durably. The code now
  enforces the SQS attribute limit itself, and the local broker persists messages.
- **Drills beat reasoning.** The circuit breaker had unit tests and had been reviewed,
  and still recovered 100 seconds late. Only stopping the real database under traffic
  showed it.
- **Every fix landed with a regression test**, or, for infrastructure, with `terraform
  validate` in CI and a documented manual check.
