"""Idempotent defaults for SLOs, alert rules, and settings (inserted only if missing, so
operator edits are never overwritten)."""

from __future__ import annotations

from typing import Any

from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from voiceops.db.models import AlertRule, AppSetting, SloConfig

DEFAULT_SLOS: list[dict[str, Any]] = [
    {
        "key": "call-success",
        "name": "Call success rate",
        "slo_type": "call_success",
        "target": 0.90,
        "window_days": 7,
    },
    {
        "key": "turn-latency",
        "name": "Turn response latency under 1.5 s",
        "slo_type": "latency",
        "target": 0.95,
        "threshold_ms": 1500.0,
        "window_days": 7,
    },
]

DEFAULT_RULES: list[dict[str, Any]] = [
    {
        "key": "call-failure-rate",
        "name": "Elevated call failure rate",
        "metric": "call_failure_rate",
        "comparator": "gt",
        "threshold": 0.10,
        "window_minutes": 15,
        "min_samples": 20,
        "severity": "high",
        "scope": "global",
        "investigation_steps": [
            "Break failures down by end reason on the Calls page (filter outcome = failed).",
            "Check whether failures concentrate on one agent (per-agent failure incidents).",
            "Check LLM / TTS provider status pages and the Event processing page for backlog.",
            "Compare against recent deploys or prompt/agent version changes.",
        ],
    },
    {
        "key": "agent-failure-rate",
        "name": "Agent failure rate",
        "metric": "call_failure_rate",
        "comparator": "gt",
        "threshold": 0.25,
        "window_minutes": 15,
        "min_samples": 10,
        "severity": "medium",
        "scope": "per_agent",
        "investigation_steps": [
            "Open the affected agent's recent failed calls and inspect end reasons.",
            "Check the agent's latest configuration / version change.",
            "Verify downstream dependencies used only by this agent (tools, knowledge base).",
        ],
    },
    {
        "key": "turn-latency-p95",
        "name": "High turn latency (p95)",
        "metric": "latency_p95_ms",
        "comparator": "gt",
        "threshold": 2000.0,
        "window_minutes": 10,
        "min_samples": 50,
        "severity": "high",
        "scope": "global",
        "investigation_steps": [
            "Compare e2e vs LLM vs TTS percentiles on the Reliability page to find the slow component.",
            "Check LLM provider latency and token usage; look for prompt size growth.",
            "Check region / network path between the voice platform and the LLM endpoint.",
        ],
    },
    {
        "key": "agent-latency-p95",
        "name": "Agent turn latency (p95)",
        "metric": "latency_p95_ms",
        "comparator": "gt",
        "threshold": 2500.0,
        "window_minutes": 10,
        "min_samples": 30,
        "severity": "medium",
        "scope": "per_agent",
        "investigation_steps": [
            "Inspect the agent's slowest calls in the call explorer (sort by p95 latency).",
            "Check tool calls / knowledge-base retrievals used by this agent.",
        ],
    },
    {
        "key": "dlq-not-empty",
        "name": "Events in dead-letter queue",
        "metric": "dlq_depth",
        "comparator": "gte",
        "threshold": 1,
        "window_minutes": 1,
        "min_samples": 0,
        "severity": "medium",
        "scope": "global",
        "cooldown_minutes": 5,
        "investigation_steps": [
            "Inspect dead-lettered messages and their error_type on the Event processing page.",
            "Fix the root cause (bad payload, schema change, bug), then replay from the DLQ.",
            "Replay is idempotent: already-processed events are acknowledged as duplicates.",
        ],
    },
    {
        "key": "queue-backlog",
        "name": "Event queue backlog",
        "metric": "queue_backlog",
        "comparator": "gt",
        "threshold": 500,
        "window_minutes": 1,
        "min_samples": 0,
        "severity": "high",
        "scope": "global",
        "cooldown_minutes": 5,
        "investigation_steps": [
            "Check worker health and the circuit-breaker state on the Event processing page.",
            "Check database health (connections, locks, CPU).",
            "Scale out workers if throughput is the bottleneck.",
        ],
    },
    {
        "key": "processing-failure-rate",
        "name": "Event processing failures",
        "metric": "processing_failure_rate",
        "comparator": "gt",
        "threshold": 0.20,
        "window_minutes": 10,
        "min_samples": 20,
        "severity": "medium",
        "scope": "global",
        "investigation_steps": [
            "Group recent failed attempts by error type on the Event processing page.",
            "Transient DB errors: check database availability; the worker circuit breaker pauses polling.",
            "Permanent errors: inspect the DLQ for poison messages.",
        ],
    },
    {
        "key": "success-slo-fast-burn",
        "name": "Call success SLO fast burn",
        "metric": "error_budget_burn_rate",
        "comparator": "gt",
        "threshold": 10.0,
        "window_minutes": 60,
        "min_samples": 30,
        "severity": "critical",
        "scope": "global",
        "investigation_steps": [
            "At this burn rate the weekly error budget is exhausted in well under a day.",
            "Correlate with failure-rate and latency incidents opened in the same window.",
            "Consider rolling back the most recent agent or infrastructure change.",
        ],
    },
    {
        "key": "cost-projection",
        "name": "Projected monthly cost over budget",
        "metric": "projected_cost_budget_ratio",
        "comparator": "gt",
        "threshold": 1.0,
        "window_minutes": 60,
        "min_samples": 0,
        "severity": "low",
        "scope": "global",
        "cooldown_minutes": 360,
        "investigation_steps": [
            "Review cost by agent and cost per minute trends on the FinOps page.",
            "Look for unusually long calls (max duration reached) or retry storms.",
            "Projection is a linear estimate, not a bill.",
        ],
    },
]

DEFAULT_SETTINGS: dict[str, dict[str, Any]] = {
    "budget": {"monthly_budget_cents": 300_000, "currency": "USD"},
    "chaos": {},
}


def ensure_defaults(session: Session) -> None:
    for slo in DEFAULT_SLOS:
        session.execute(insert(SloConfig).values(**slo).on_conflict_do_nothing(index_elements=["key"]))
    for rule in DEFAULT_RULES:
        values = {"cooldown_minutes": 15, **rule}
        session.execute(insert(AlertRule).values(**values).on_conflict_do_nothing(index_elements=["key"]))
    for key, value in DEFAULT_SETTINGS.items():
        session.execute(insert(AppSetting).values(key=key, value=value).on_conflict_do_nothing())
