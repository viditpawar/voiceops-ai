# 0007. PostgreSQL for analytics, with no separate time-series store

**Status:** Accepted

## Context

The dashboard needs time-bucketed counts, rates, exact latency percentiles, SLO windows
and cost totals. Options: PostgreSQL alone, PostgreSQL plus a time-series database or
column store, or Prometheus as the analytics source.

## Decision

PostgreSQL is the system of record and the analytics engine. Queries are bounded by time
range and served by indexes on `(call_time)`, `(agent_id, call_time)`,
`(outcome, call_time)` and `(component, observed_at)`. Prometheus is used for
*operational* metrics (gateway, worker, queue) and alerting, not for business analytics.

## Consequences

- One datastore to run, back up and secure. Every number on the dashboard can be traced
  to rows.
- Exact percentiles scan raw samples. With 466k samples, the heaviest endpoints take
  about 250–320 ms ([performance.md](../performance.md)). That grows linearly. The next
  steps, in order, are per-minute and per-day rollup tables, then monthly partitioning of
  `call_latency_samples` and `provider_events`. Neither is needed at current volumes.
- Prometheus and the API can disagree slightly at the edges of a window. Each page says
  which source it uses.
