# Architecture decision records

Short records of decisions that shaped the system, and why. Format: context, decision,
consequences. A superseded record is kept and marked, not deleted.

| # | Decision | Status |
|---|---|---|
| [0001](0001-elasticmq-for-local-sqs.md) | ElasticMQ (JVM build, persistent) as the local SQS | Accepted |
| [0002](0002-at-least-once-with-database-dedup.md) | At-least-once delivery, with deduplication enforced by the database | Accepted |
| [0003](0003-provider-agnostic-adapters.md) | Provider-agnostic core with adapters at the edge | Accepted |
| [0004](0004-single-backend-package.md) | One backend package, several entrypoints | Accepted |
| [0005](0005-dashboard-backend-for-frontend.md) | Dashboard talks to the API only through a server-side proxy | Accepted |
| [0006](0006-durability-over-throughput.md) | Keep synchronous commit and per-event transactions | Accepted |
| [0007](0007-postgres-for-analytics.md) | PostgreSQL for analytics, with no separate time-series store | Accepted |
| [0008](0008-no-secrets-in-terraform-state.md) | Generate secrets in Terraform without storing them in state | Accepted |
