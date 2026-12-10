# 0006. Keep synchronous commit and per-event transactions

**Status:** Accepted

## Context

Profiling showed about 21 ms per event in the worker, of which about 7.8 ms is
PostgreSQL, much of it the WAL flush at commit. Two obvious speed-ups:
`synchronous_commit = off`, or batching many events into one transaction.

## Decision

Neither, for now. Each event is one transaction with synchronous commit, and the message
is deleted from the queue only after the commit returns.

## Consequences

- An event deleted from the queue is durably in the database, so a crash after the delete
  cannot lose it. With asynchronous commit, a database crash could lose up to roughly
  three WAL-writer intervals of commits whose messages were already deleted. That breaks
  the at-least-once guarantee.
- Batching would amplify failures: one poison event aborts the batch and forces
  bisecting retries. It would also complicate per-event attempt records.
- Throughput comes from horizontal scaling on queue depth instead. If one day it doesn't
  suffice, the first step is batching *deletes* (`DeleteMessageBatch`), which is safe,
  before touching commit semantics.
