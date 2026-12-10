"""Prometheus metric definitions shared by the API and the worker.

Label cardinality is bounded: provider, result/outcome enums, queue name, route template.
"""

from prometheus_client import Counter, Gauge, Histogram

WEBHOOKS = Counter(
    "voiceops_webhooks_total",
    "Webhook requests by provider and result",
    ["provider", "result"],
)
ENQUEUE_SECONDS = Histogram(
    "voiceops_enqueue_seconds",
    "Time to durably enqueue an accepted webhook event",
    buckets=(0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1, 2.5, 5),
)
EVENTS_PROCESSED = Counter(
    "voiceops_events_processed_total",
    "Worker message outcomes",
    ["outcome"],  # processed | duplicate | ignored | retry_scheduled | dead_lettered
)
PROCESSING_SECONDS = Histogram(
    "voiceops_event_processing_seconds",
    "Worker processing time per message attempt",
    buckets=(0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1, 2.5, 5, 10),
)
END_TO_END_SECONDS = Histogram(
    "voiceops_event_end_to_end_seconds",
    "Time from webhook receipt to committed processing",
    buckets=(0.05, 0.1, 0.25, 0.5, 1, 2.5, 5, 10, 30, 60, 300),
)
QUEUE_MESSAGES = Gauge(
    "voiceops_queue_messages",
    "Approximate SQS message counts",
    ["queue", "state"],  # state: visible | in_flight | delayed
)
WORKER_IN_FLIGHT = Gauge("voiceops_worker_in_flight", "Messages currently being processed")
WORKER_CIRCUIT_OPEN = Gauge("voiceops_worker_circuit_open", "1 when the worker paused polling after systemic failures")
INCIDENTS_OPEN = Gauge("voiceops_incidents_open", "Open (unresolved) incidents", ["severity"])
INCIDENT_TRANSITIONS = Counter("voiceops_incident_transitions_total", "Incident lifecycle transitions", ["transition"])
NOTIFICATIONS = Counter("voiceops_notifications_total", "Notification deliveries", ["channel", "status"])
HTTP_REQUESTS = Counter("voiceops_http_requests_total", "HTTP requests", ["method", "route", "status"])
HTTP_SECONDS = Histogram(
    "voiceops_http_request_seconds",
    "HTTP request latency",
    ["method", "route"],
    buckets=(0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1, 2.5, 5),
)
