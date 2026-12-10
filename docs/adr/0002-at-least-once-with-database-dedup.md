# 0002. At-least-once delivery, with deduplication enforced by the database

**Status:** Accepted

## Context

Duplicates are unavoidable:

- Providers retry webhooks.
- SQS standard queues can deliver a message twice.
- A worker can crash after committing and before deleting the message.
- An operator can replay a DLQ message that was in fact processed.

Order is not guaranteed either. Exactly-once delivery across HTTP, a queue and a database
would need distributed transactions that none of these components offers.

## Decision

- The gateway acknowledges only after a durable enqueue. Everything after that is
  at-least-once.
- Each adapter derives a stable `dedup_key` per logical event. `provider_events` has
  `UNIQUE(provider, dedup_key)`, and the event row is inserted **in the same transaction**
  as every state change it causes. A duplicate either loses the unique race and rolls
  back, or finds the row committed. Either way it is recorded as a `duplicate` attempt and
  deleted from the queue.
- Call state is a monotonic merge under a row lock, so order doesn't matter.
- Derived records have their own natural keys (`cost_records.call_id`, latency
  `(call_id, component, seq)`), so a bug that replays the side effects still cannot
  double-count them.

## Consequences

- Correctness doesn't depend on in-memory caches, sticky routing or a single consumer, so
  workers scale horizontally.
- Every event costs an extra unique-index insert. Payloads of old `provider_events` are
  purged by retention, but the rows are kept: a key must outlive any plausible
  redelivery.
- An adapter that derives keys badly breaks this. Too coarse a key drops real events;
  too fine a key double-applies them. Adapter tests must cover it.
