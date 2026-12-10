# Performance

Everything on this page was measured, and the commands to reproduce it are included.
None of it is a benchmark of production hardware. All services (gateway, worker,
PostgreSQL, the queue, the dashboard and the load generator) shared **one laptop**, so the
numbers show where the bottlenecks are and how the system behaves under overload. They do
not show what an AWS deployment would reach.

**Environment.** Intel i5-12500H (16 threads), 15.7 GB RAM, Windows 11, Docker Desktop
29.10 with 8 GB, Docker Compose. Images were built from this repository. The gateway ran as
one uvicorn process (one container). The worker ran with `WORKER_CONCURRENCY=8`, against
PostgreSQL 17 and ElasticMQ 1.6.16 (JVM build, messages persisted to disk). Measured
December 2026.

## Webhook gateway

The load test is [tests/load/webhooks.js](../tests/load/webhooks.js) (k6 2.4.0). Each
request is a new, validly signed `call_ended` event for a new call, so every request does
the full work: verify the HMAC, validate the schema, normalize, and `SendMessage`. The
worker ran at the same time. Each run used a 30 s constant arrival rate.

```bash
docker compose --profile load run --rm -e RATE=200 -e DURATION=30s k6
```

| Offered | Achieved | Requests | Failed | Dropped by k6 | p50 | p95 | p99 |
|---|---|---|---|---|---|---|---|
| 100/s | 100/s | 3,000 | 0 | 0 | 4.8 ms | 7.7 ms | 14.4 ms |
| 200/s | 200/s | 6,000 | 0 | 0 | 4.4 ms | 22.9 ms | 81.5 ms |
| 300/s | 298/s | 9,001 | 0 | 0 | 23.0 ms | 169.7 ms | 276.3 ms |
| 400/s | 304/s | 9,455 | 0 | 2,545 | 1,180 ms | 1,439 ms | 6,968 ms |

- **A single gateway process saturates at about 300 requests/s.** Beyond that, requests
  queue up and latency climbs, but nothing failed: every response was `202`, and every
  accepted event was later stored. "Dropped" means k6 could not start the iteration on
  time; those requests were never sent.
- Below saturation, almost all the time goes to the `SendMessage` round trip. Per-request
  CPU (HMAC, Pydantic, JSON) is small.
- The gateway is stateless. The Terraform scales it on CPU, so capacity grows with task
  count. That has **not** been measured on AWS.
- A ramp from 100 to 400/s over 2 minutes (earlier run, in-memory queue) gave 21,586
  requests with 0 failures, an average of 178/s and p95 of 2.43 s. The tail comes from the
  minutes spent above saturation.
- Seeding 14 days of history through the gateway (10,937 events, 16 concurrent senders)
  ran at 330 req/s with p50 45 ms and p95 71 ms.

## Worker throughput

Measured by draining a pre-filled backlog with no new traffic:

| Workers | Events/s |
|---|---|
| 1 | 60–68 |
| 2 | 102 |
| 4 | ≥ 118 (the backlog ran out during the measurement; an earlier run reached about 150) |

A single-threaded profile put the cost at about **21 ms per event**:

- 7.8 ms in PostgreSQL, including the synchronous WAL flush at commit
- 3.5 ms for the SQS `DeleteMessage`
- about 9.5 ms of ORM and Python CPU

Scaling is sublinear because the workers, PostgreSQL and the queue all compete for the
same laptop. Each event commits on its own: synchronous commit is kept deliberately, so an
acknowledged event can never be lost to a database crash
([ADR-0006](adr/0006-durability-over-throughput.md)).

**What this means.** In steady state the gateway (about 300/s per process) is faster than
one worker (about 65/s), so a burst becomes a backlog on the queue, not an error. The
backlog alarm and the queue-depth autoscaling in Terraform exist for this. A single voice
workspace sends 2 to 4 lifecycle events per call, so one worker on this laptop keeps up
with about 15–30 call completions per second.

## Dashboard and API queries

30 sequential requests per endpoint against the API container. Data set: 66.6k calls, 74k
provider events, 466k latency samples, 74k processing attempts; 318 MB database. Most of it
was created in the last 24 hours by load tests, so the 24-hour and 30-day ranges scan
similar amounts.

| Endpoint | p50 | p95 |
|---|---|---|
| `GET /api/v1/calls` (7 days, page 1) | 60 ms | 68 ms |
| `GET /api/v1/costs` (30 days) | 92 ms | 101 ms |
| `GET /api/v1/processing/stats` | 107 ms | 114 ms |
| `GET /api/v1/overview` (24 hours) | 196 ms | 219 ms |
| `GET /api/v1/overview` (30 days) | 244 ms | 263 ms |
| `GET /api/v1/reliability` | 259 ms | 278 ms |
| `GET /api/v1/analytics/latency` (7 days) | 319 ms | 339 ms |

The slowest queries compute **exact** percentiles (`percentile_cont`) over raw latency
samples. For example, the overview's latency percentiles take 83 ms of its 198 ms. That is
fine at this size and grows linearly with sample count. The planned next step is
pre-aggregated rollups (per minute and per day, with t-digest or histogram buckets), not
caching. It is listed in [PROJECT_STATUS.md](../PROJECT_STATUS.md).

## Durability under failure

See [reliability.md](reliability.md#drills-breaking-the-real-thing) for details:

- PostgreSQL stopped for 45 s at 20 events/s: 1,800 / 1,800 stored, 0 dead-lettered.
  Processing resumed about 7 s after the database returned.
- Worker killed with SIGKILL for 47 s: 1,800 / 1,800 stored, exactly one processing
  attempt each.
- Queue broker force-recreated holding 4,000 accepted messages: 4,000 / 4,000 stored.

## A data-loss bug found by load testing

During the first load tests, about **28,000 accepted events disappeared**. The cause had
nothing to do with load. Docker Compose hashes bind-mount paths case-sensitively, so
running a command from `d:\…` instead of `D:\…` changed the configuration hash. Compose
then recreated the queue container, and the ElasticMQ build in use (native image) kept
messages only in memory. Every acknowledged message was lost at once, and so were 5
dead-lettered messages.

The local stack now uses the JVM ElasticMQ image with on-disk message storage on a named
volume. A test that force-recreated the broker while it held 4,000 messages lost none.
Production uses SQS, which is durable, but the lesson carries over: an acknowledgement is
only as good as the durability of whatever stores it, and that includes test environments.
([ADR-0001](adr/0001-elasticmq-for-local-sqs.md))

## Reproducing

```bash
make up && make seed                                     # stack plus 14 days of history
docker compose --profile load run --rm k6                # ramp test (PEAK_RPS=400 by default)
docker compose --profile load run --rm -e RATE=300 -e DURATION=30s k6
docker compose up -d --scale worker=4                    # worker scaling
cd apps/backend && uv run python ../../tests/e2e/smoke.py   # end-to-end correctness
```

k6 writes its summary to `tests/load/results/summary.json`. The Event processing page and
Grafana show throughput, backlog and end-to-end latency while a test runs.
