"""Generates observability/grafana/dashboards/voiceops.json (run: python scripts/gen_grafana_dashboard.py)."""

import json
from pathlib import Path

DS = {"type": "prometheus", "uid": "prometheus"}
panels = []
pid = 0


def panel(title, exprs, x, y, w=12, h=8, kind="timeseries", unit="short", desc=""):
    global pid
    pid += 1
    p = {
        "id": pid, "type": kind, "title": title, "description": desc, "datasource": DS,
        "gridPos": {"x": x, "y": y, "w": w, "h": h},
        "fieldConfig": {"defaults": {"unit": unit}, "overrides": []},
        "targets": [{"refId": chr(65 + i), "datasource": DS, "expr": e, "legendFormat": lf}
                    for i, (e, lf) in enumerate(exprs)],
        "options": {"legend": {"displayMode": "list", "placement": "bottom"}},
    }
    if kind == "stat":
        p["options"] = {"reduceOptions": {"calcs": ["lastNotNull"]}, "colorMode": "value", "graphMode": "area"}
    panels.append(p)


panel("Webhooks accepted / s", [('sum(rate(voiceops_webhooks_total{result="accepted"}[1m]))', "accepted")],
      0, 0, 6, 4, "stat", "reqps")
panel("Webhooks rejected / s", [('sum(rate(voiceops_webhooks_total{result!="accepted"}[1m]))', "rejected")],
      6, 0, 6, 4, "stat", "reqps")
panel("Queue backlog", [('max(voiceops_queue_messages{queue="events",state="visible"})', "visible")],
      12, 0, 6, 4, "stat")
panel("DLQ depth", [('max(voiceops_queue_messages{queue="dlq",state="visible"})', "dlq")], 18, 0, 6, 4, "stat")
panel("Webhook results", [("sum by (result) (rate(voiceops_webhooks_total[1m]))", "{{result}}")], 0, 4,
      unit="reqps")
panel("Worker outcomes", [("sum by (outcome) (rate(voiceops_events_processed_total[1m]))", "{{outcome}}")], 12, 4,
      unit="ops")
panel("Event end-to-end latency (receipt -> committed)", [
    ("histogram_quantile(0.5, sum by (le) (rate(voiceops_event_end_to_end_seconds_bucket[5m])))", "p50"),
    ("histogram_quantile(0.95, sum by (le) (rate(voiceops_event_end_to_end_seconds_bucket[5m])))", "p95"),
    ("histogram_quantile(0.99, sum by (le) (rate(voiceops_event_end_to_end_seconds_bucket[5m])))", "p99"),
], 0, 12, unit="s")
panel("Enqueue latency (gateway -> SQS)", [
    ("histogram_quantile(0.5, sum by (le) (rate(voiceops_enqueue_seconds_bucket[5m])))", "p50"),
    ("histogram_quantile(0.99, sum by (le) (rate(voiceops_enqueue_seconds_bucket[5m])))", "p99"),
], 12, 12, unit="s")
panel("Queue depth", [("max by (queue, state) (voiceops_queue_messages)", "{{queue}} {{state}}")], 0, 20)
panel("Worker in-flight / circuit breaker", [("sum(voiceops_worker_in_flight)", "in flight"),
                                             ("max(voiceops_worker_circuit_open)", "circuit open")], 12, 20)
panel("API latency p95 by route", [
    ("histogram_quantile(0.95, sum by (le, route) (rate(voiceops_http_request_seconds_bucket[5m])))", "{{route}}"),
], 0, 28, unit="s")
panel("Open incidents by severity", [("sum by (severity) (voiceops_incidents_open)", "{{severity}}")], 12, 28)

dashboard = {
    "uid": "voiceops-pipeline", "title": "VoiceOps - Event pipeline", "tags": ["voiceops"], "timezone": "utc",
    "schemaVersion": 39, "version": 1, "refresh": "10s", "time": {"from": "now-1h", "to": "now"},
    "panels": panels,
}
out = Path(__file__).resolve().parent.parent / "observability" / "grafana" / "dashboards" / "voiceops.json"
out.write_text(json.dumps(dashboard, indent=2) + "\n", encoding="utf-8", newline="\n")
print(f"wrote {out}")
