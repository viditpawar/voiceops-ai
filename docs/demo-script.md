# Demo script (about 8 minutes)

A walkthrough that shows the pipeline working, then breaking, then recovering. Every step
uses features that exist in this repository. All data is synthetic.

## Before the demo

```bash
make reset && make up       # clean stack (./scripts/dev.ps1 reset / up on Windows)
make seed                   # 14 days of history, about 4,200 calls
make stream &               # live traffic in the background for 10 minutes
```

Open http://localhost:3000 (Overview, Last 24 hours) and http://localhost:3001 (Grafana).

## 1. What it is (30 s)

> "Voice agents fail in ways normal APM doesn't see. A call can be 'up' while turn
> latency makes the agent unusable. VoiceOps ingests call lifecycle webhooks from any
> voice stack, turns them into SLOs, incidents and cost, and treats the event pipeline
> itself as something to make reliable."

Point at the "Synthetic data" badge: everything here comes from the built-in simulator.

## 2. Overview and calls (1 min)

- **Overview:** calls, success rate, p95 turn latency, cost, and pipeline health for the
  selected range. Change the range to 7 days. The filters live in the URL, so a view can
  be shared.
- **Calls:** search, filter by outcome and agent, sort. Open a call to see its timeline
  (`call_started` → `call_ended` → `call_analyzed`), per-turn latency, cost with its
  provenance (*reported*, *estimated* or *synthetic*), and the processing attempts for
  each event.

## 3. Reliability (1 min)

- Two SLOs, each with its definition written out: call success ≥ 90% and turn latency
  ≤ 2 s for 95% of turns, over a rolling 7 days.
- Error budget remaining and burn rates (1 h, 6 h, 24 h). "A burn rate of 10 empties a
  week's budget in 17 hours; that's the critical alert."
- Daily SLI chart with breached days marked. Use the table toggle to show the exact
  numbers.

## 4. Break it: error spike (2 min)

Go to **Simulation lab**, choose **Call failure spike** and run it. Each run lists the
outcomes it should produce.

- Within one evaluation tick (≤ 30 s) **Incidents** shows "Elevated call failure rate"
  (high) and per-agent incidents. Open one: trigger value versus threshold, timeline, and
  investigation steps.
- **Acknowledge** it. The timeline records `local-operator`, the dashboard identity.
- Back on **Reliability**, the 1 h burn rate has jumped.
- When the spike ends, the incident auto-resolves. Resolving manually requires a note.

## 5. Break the pipeline: poison messages and the DLQ (2 min)

Run **Permanent failures (poison messages)**.

- **Event processing:** attempts by outcome, the `dead_lettered` count rising, and a DLQ
  incident opening.
- Open the **Dead-letter queue** panel: each message shows its error type, attempt
  count and time.
- Select one and **Replay**. It fails again, because the fault is in the payload.
  "Replay is for fixing infrastructure, not data. Poison messages have to be fixed at
  the source, and the system tells you which ones they are."

Optionally run **Transient processing failures**. Retries show up with backoff, and
nothing reaches the DLQ.

## 6. Duplicates and ordering (1 min)

Run **Duplicate webhooks** (3× each), then **Out-of-order webhooks**.

- **Event processing:** `duplicate` attempts go up, but the call count matches the
  number of distinct calls, and cost is unchanged.
- "Providers retry, SQS can redeliver, a worker can crash after commit. Duplicates are a
  given, so the database enforces uniqueness per event, in the same transaction as the
  state change."

## 7. How it's built (1 min, optional)

- Architecture diagram ([architecture.md](architecture.md)): gateway → SQS → worker →
  PostgreSQL → API → dashboard. The gateway acknowledges only after a durable enqueue.
- Real drills ([reliability.md](reliability.md)): PostgreSQL stopped for 45 s under
  traffic, with 1,800 of 1,800 events stored. That drill found a circuit-breaker bug that
  delayed recovery by 110 s; it is now fixed and tested.
- Terraform for ECS Fargate, RDS, SQS and Secrets Manager, with no secrets in state.
  CI runs tests, audits and a secret scan on every push.

## Reset

```bash
make reset
```
