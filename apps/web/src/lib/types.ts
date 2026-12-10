/** Response shapes of the VoiceOps API (apps/backend/voiceops/api). */

export type Outcome = "in_progress" | "not_connected" | "failed" | "unsuccessful" | "successful";
export type CallStatus = "registered" | "ongoing" | "ended" | "not_connected" | "error";
export type Severity = "critical" | "high" | "medium" | "low";
export type IncidentStatus = "open" | "acknowledged" | "resolved";

export interface Percentiles {
  p50: number | null;
  p90: number | null;
  p95: number | null;
  p99: number | null;
  mean?: number | null;
  max?: number | null;
  count: number;
}

export interface QueueDepth {
  available: boolean;
  events?: { visible: number; in_flight: number; delayed: number };
  dlq?: { visible: number; in_flight: number };
}

export interface ProcessingTotals {
  processed: number;
  duplicates: number;
  retries: number;
  dead_lettered: number;
  delivery_success_ratio: number | null;
  definition: string;
}

export interface Meta {
  app_env: string;
  providers: string[];
  simulation_enabled: boolean;
  version: string;
  data: {
    calls: number;
    synthetic_calls: number;
    first_call_at: string | null;
    last_call_at: string | null;
    has_synthetic_data: boolean;
    all_synthetic: boolean;
  };
}

export interface OverviewBucket {
  bucket: string;
  successful: number;
  unsuccessful: number;
  failed: number;
  not_connected: number;
  in_progress: number;
}

export interface ActivityItem {
  at: string;
  type: string;
  severity: Severity | null;
  message: string;
  ref: string | null;
}

export interface Overview {
  range: { from: string; to: string; agent_id: string | null; bucket: "hour" | "day" };
  calls: {
    total: number;
    active: number;
    successful: number;
    unsuccessful: number;
    failed: number;
    not_connected: number;
    in_progress: number;
    success_rate: number | null;
    failure_rate: number | null;
    terminal_connected: number;
    avg_duration_ms: number | null;
  };
  latency_ms: Percentiles;
  cost: { total_cents: number; estimated_share: number | null; calls_with_cost: number };
  queue: QueueDepth;
  processing: ProcessingTotals;
  incidents: { open: number; by_severity: Partial<Record<Severity, number>> };
  timeseries: OverviewBucket[];
  recent_activity: ActivityItem[];
}

export interface AgentSummary {
  id: string;
  name: string;
  external_agent_id: string;
  provider: string;
  is_synthetic: boolean;
  calls: number;
  successful: number;
  failed: number;
  success_rate: number | null;
  failure_rate: number | null;
  avg_duration_ms: number | null;
  latency_p50_ms: number | null;
  latency_p95_ms: number | null;
  cost_cents: number;
}

export interface LatencyAnalytics {
  component: string;
  definition: string;
  percentiles: Record<"e2e" | "llm" | "tts", Percentiles>;
  histogram: { range_ms: string; lower_ms: number; upper_ms: number | null; count: number }[];
  timeseries: { bucket: string; p50: number | null; p95: number | null; p99: number | null; count: number }[];
}

export interface SloDay {
  day: string;
  good: number;
  valid: number;
  sli: number | null;
  breached: boolean;
}

export interface SloStatus {
  id: string;
  key: string;
  name: string;
  slo_type: "call_success" | "latency";
  target: number;
  threshold_ms: number | null;
  window_days: number;
  agent_id: string | null;
  enabled: boolean;
  window_start: string;
  window_end: string;
  good_events: number;
  valid_events: number;
  bad_events: number;
  sli: number | null;
  error_budget_events: number;
  error_budget_consumed: number | null;
  error_budget_remaining: number | null;
  burn_rate: Record<"1h" | "6h" | "24h", number | null>;
  daily: SloDay[];
  breaches: SloDay[];
  definition: string;
}

export interface Reliability {
  generated_at: string;
  slos: SloStatus[];
  call_failure_trend: { day: string; failed: number; terminal: number; failure_rate: number | null }[];
  pipeline: {
    window: ProcessingTotals;
    daily: { day: string; ok: number; dead_lettered: number; retries: number; delivery_success_ratio: number | null }[];
  };
  notes: string[];
}

export interface Costs {
  total_cents: number;
  reported_cents: number;
  estimated_cents: number;
  calls_with_cost: number;
  billable_minutes: number;
  cost_per_call_cents: number | null;
  cost_per_minute_cents: number | null;
  cost_per_successful_call_cents: number | null;
  successful_calls: number;
  pricing_labels: string[];
  daily: { day: string; cents: number; calls: number }[];
  by_agent: { agent_id: string; agent_name: string; cents: number; calls: number; cost_per_minute_cents: number | null }[];
  projection: {
    month: string;
    month_to_date_cents: number;
    trailing_7d_avg_daily_cents: number;
    projected_month_cents: number;
    budget_cents: number | null;
    projected_budget_ratio: number | null;
    method: string;
  };
}

export interface WorkerInfo {
  worker_id: string;
  status: string;
  last_seen_at: string;
  started_at: string;
  in_flight: number;
  processed_total: number;
  failed_total: number;
  healthy: boolean;
}

export interface ProcessingStats {
  generated_at: string;
  window_minutes: number;
  totals: ProcessingTotals;
  throughput_per_minute: { minute: string; events: number }[];
  attempts_per_minute: {
    minute: string;
    processed: number;
    duplicate: number;
    retry_scheduled: number;
    dead_lettered: number;
  }[];
  end_to_end_latency_ms: Percentiles;
  error_types: { error_type: string; outcome: string; count: number }[];
  recent_failures: {
    dedup_key: string;
    attempt: number;
    outcome: string;
    error_type: string | null;
    error_message: string | null;
    created_at: string;
    [k: string]: unknown;
  }[];
  workers: WorkerInfo[];
  replays: {
    id: string;
    requested_by: string;
    requested: number;
    replayed: number;
    failed: number;
    not_found: number;
    created_at: string;
  }[];
  queue: QueueDepth;
}

export interface CallRow {
  id: string;
  provider: string;
  external_call_id: string;
  agent_id: string | null;
  agent_name: string | null;
  status: CallStatus;
  outcome: Outcome;
  call_type: string | null;
  direction: string | null;
  call_time: string;
  started_at: string | null;
  ended_at: string | null;
  duration_ms: number | null;
  disconnection_reason: string | null;
  end_category: string | null;
  call_successful: boolean | null;
  user_sentiment: string | null;
  latency_p50_ms: number | null;
  latency_p95_ms: number | null;
  cost_cents: number | null;
  cost_source: string | null;
  correlation_id: string | null;
  is_synthetic: boolean;
}

export interface Paged<T> {
  items: T[];
  page: number;
  page_size: number;
  total: number;
  pages?: number;
}

export interface CallDetail extends CallRow {
  analyzed: boolean;
  in_voicemail: boolean | null;
  first_event_at: string | null;
  last_event_at: string | null;
  provenance: Record<string, string>;
  pricing_label: string | null;
  latency: Partial<Record<"e2e" | "llm" | "tts", Omit<Percentiles, "count"> & { turns: number }>>;
  turn_latency_ms: number[];
  events: {
    event_type: string;
    occurred_at: string;
    received_at: string;
    processed_at: string | null;
    correlation_id: string | null;
    is_replay: boolean;
    dedup_key: string;
    processing_lag_ms: number | null;
  }[];
  attempts: {
    dedup_key: string;
    attempt: number;
    outcome: string;
    error_type: string | null;
    error_message: string | null;
    is_replay: boolean;
    created_at: string;
  }[];
}

export interface Incident {
  id: string;
  title: string;
  severity: Severity;
  status: IncidentStatus;
  rule_key: string | null;
  rule_name: string | null;
  scope_key: string;
  agent_id: string | null;
  agent_name: string | null;
  metric: string;
  threshold: number;
  trigger_value: number;
  peak_value: number;
  last_value: number;
  context: Record<string, unknown>;
  investigation_steps: string[];
  opened_at: string;
  acknowledged_at: string | null;
  acknowledged_by: string | null;
  resolved_at: string | null;
  resolved_by: string | null;
  resolution_note: string | null;
  duration_seconds: number;
}

export interface IncidentDetail extends Incident {
  timeline: { kind: string; message: string | null; actor: string | null; data: Record<string, unknown>; created_at: string }[];
  notifications: {
    channel: string;
    kind: string;
    status: string;
    attempts: number;
    error: string | null;
    sent_at: string | null;
  }[];
}

export interface IncidentList extends Paged<Incident> {
  counts: Partial<Record<IncidentStatus, number>>;
}

export interface SloConfig {
  id: string;
  key: string;
  name: string;
  slo_type: "call_success" | "latency";
  target: number;
  threshold_ms: number | null;
  window_days: number;
  agent_id: string | null;
  enabled: boolean;
  definition: string;
}

export interface AlertRule {
  id: string;
  key: string;
  name: string;
  metric: string;
  comparator: "gt" | "gte" | "lt" | "lte";
  threshold: number;
  window_minutes: number;
  min_samples: number;
  severity: Severity;
  scope: "global" | "per_agent";
  cooldown_minutes: number;
  auto_resolve: boolean;
  enabled: boolean;
  investigation_steps: string[];
}

export interface DlqMessage {
  message_id: string;
  sent_at: number | null;
  receive_count: number | null;
  error_type: string;
  error_message: string | null;
  attempts: number | null;
  failed_at: string | null;
  correlation_id: string | null;
  event: {
    provider?: string;
    event_type?: string;
    external_call_id?: string;
    dedup_key?: string;
    received_at?: string;
    undecodable?: boolean;
  };
}

export interface ScenarioParam {
  name: string;
  type: "int" | "float";
  default: number;
  min: number;
  max: number;
  description: string;
}

export interface Scenario {
  key: string;
  title: string;
  description: string;
  category: string;
  params: ScenarioParam[];
}

export interface SimulationRun {
  id: string;
  scenario: string;
  title: string;
  params: Record<string, number>;
  status: "pending" | "running" | "completed" | "failed" | string;
  requested_by: string;
  result: Record<string, unknown> | null;
  error: string | null;
  created_at: string;
  finished_at: string | null;
}

export interface Session {
  mode: "local" | "password";
  authenticated: boolean;
  operator: string | null;
  grafana_url: string | null;
}
