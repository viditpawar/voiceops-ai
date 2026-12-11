# Project status

Last updated: December 2026.

## Summary

The full local system is implemented, tested and documented:

- gateway, queue, worker, database, API and dashboard
- incidents, SLOs and FinOps
- the simulation lab
- observability
- CI

The AWS deployment exists as validated Terraform, but has not been applied.

## Done

| Area | State | Evidence |
|---|---|---|
| Webhook gateway (generic, synthetic, optional Retell AI adapters) | Done | Unit and integration tests, e2e smoke test, k6 load test |
| Queue processing: idempotency, monotonic merge, retries, circuit breaker, DLQ, replay | Done | Integration tests; PostgreSQL-outage, worker-kill and broker-recreation drills |
| Analytics API: overview, calls, latency, reliability, costs, processing | Done | Integration tests |
| SLOs, error budgets, burn rates | Done | Integration tests (SLO math) |
| Incident evaluator: rules, dedup, cooldown, auto-resolve, outbox notifications (console, Slack) | Done | Integration tests (lifecycle, concurrency lock) |
| Simulation lab (12 scenarios) and deterministic simulator CLI | Done | Unit tests (determinism), used for every screenshot |
| Dashboard: 8 pages plus call and incident detail, light and dark | Done | Vitest, production build, real screenshots |
| Dashboard auth: password mode, sessions, allowlisted proxy, CSP | Done | Vitest, manual verification against the production image |
| Observability: Prometheus metrics and alerts, Grafana dashboard, OpenTelemetry tracing, JSON logs with redaction | Done | Running stack |
| Docker Compose stack, Makefile, PowerShell runner | Done | Used throughout |
| CI: lint, types, tests against real services, builds, audits, secret scan, Terraform validate | Done | Green on `main` |
| Terraform for AWS | Validated, not applied | `terraform validate` in CI |
| Documentation and ADRs | Done | `docs/` |
| Independent review (3 rounds: architecture, code and security, infrastructure and CI) | All findings fixed or documented | [docs/engineering-review.md](docs/engineering-review.md) |

## Test results (latest run)

- Backend: **146 passed** (95 unit, 51 integration against PostgreSQL 17 and ElasticMQ).
  82% line coverage in CI. One warning comes from a third-party library (Starlette
  deprecating `httpx` in its test client), not from project code.
- Dashboard: **31 passed** (Vitest). ESLint, `tsc` and `next build` are clean.
- Static checks: ruff, ruff format and mypy `--strict` are clean (56 source files).
- End-to-end smoke test: all checks pass against the running stack.
- `pip-audit`, `npm audit --omit=dev` and gitleaks over the full history find no issues.

## Known limitations

1. **Terraform not applied.** IAM, Service Connect, alarms and autoscaling are
   reviewed and validated, but not exercised in a real account. Expect to fix small
   issues on the first apply.
2. **Single operator credential** for the dashboard. There are no per-user accounts,
   roles, SSO or MFA. The login rate limiter is in memory, per process.
3. **Exact percentiles over raw samples.** Heavy endpoints take about 250–320 ms with
   466k latency samples, and the cost grows linearly. There are no rollups or
   partitioning yet.
4. **Single gateway process per container.** Prometheus multiprocess mode is not
   configured, so the service scales by adding containers, not uvicorn workers.
5. **Retell AI adapter.** It follows Retell's public documentation and is tested with
   signed fixtures, but not against a live account. Transfer events and chat agents are
   not supported.
6. **No per-sender rate limiting** on webhooks, and no WAF configuration.
7. **Notifications** go to the console and Slack only, with no paging integration.
8. **Local queue differs from production.** ElasticMQ stands in for SQS locally (see
   ADR-0001). IAM and KMS behaviour is not emulated, and ElasticMQ does not enforce some
   SQS limits (the 10-attribute limit is now enforced in code). There is no test suite
   against real SQS yet.
9. **Database access uses the master user** with `sslmode=require`. A restricted
   application role and `verify-full` are not set up yet.
10. **Webhook acceptance depends on the sender retrying.** If the queue is down the
    gateway returns `503`; there is no reconciliation against provider APIs after a
    long outage.
11. **Notifications are at-least-once.** A crash between sending and recording a
    notification sends it again.

## Next steps

In priority order:

1. Apply the Terraform in a sandbox account, fix what the first apply reveals, and add an
   OIDC-based deploy workflow that runs only with manual approval.
2. A restricted database role for the application, `sslmode=verify-full` with the RDS CA
   bundle, and an integration suite against real SQS in the sandbox account.
3. Per-minute and per-day rollup tables for latency, outcomes and cost. Monthly
   partitioning of `call_latency_samples` and `provider_events`.
4. Put the dashboard behind identity-aware access (ALB OIDC or an SSO proxy), with
   per-user roles (viewer and operator).
5. Batch SQS deletes (`DeleteMessageBatch`) in the worker, the safe throughput win from
   ADR-0006.
6. A PagerDuty or Opsgenie notifier and alert routing by severity.
7. More platform adapters, each documented with exactly what was verified.
8. Follow Starlette's test-client deprecation and update the tests when FastAPI's test
   client changes.
