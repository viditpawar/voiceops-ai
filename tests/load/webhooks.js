// k6 load test for the webhook gateway (POST /webhooks/synthetic).
//
// Measures what the gateway can accept: signature verification, validation and the
// enqueue to SQS. Worker drain throughput is measured separately (see docs/performance.md),
// because the gateway deliberately decouples acceptance from processing.
//
//   docker compose --profile load run --rm k6                      # default ramp
//   docker compose --profile load run --rm -e PEAK_RPS=600 k6     # custom peak
//   docker compose --profile load run --rm -e RATE=200 -e DURATION=30s k6   # fixed rate
//
// Each iteration posts one complete, signed call_ended event for a new call, so every
// request does real work downstream (no dedup short-circuit).

import crypto from "k6/crypto";
import http from "k6/http";
import { check } from "k6";
import exec from "k6/execution";

const API = __ENV.API_URL || "http://api:8000";
const SECRET = __ENV.SYNTHETIC_WEBHOOK_SECRET || "local-dev-synthetic-webhook-secret";
const PEAK = Number(__ENV.PEAK_RPS || 400);
const RATE = __ENV.RATE ? Number(__ENV.RATE) : null;
const STEP = Number(__ENV.STEP_SECONDS || 30);
const AGENTS = [
  ["agt_sched_01", "Appointment Scheduler"],
  ["agt_billing_02", "Billing Support"],
  ["agt_orders_03", "Order Status"],
  ["agt_leads_04", "Lead Qualifier"],
  ["agt_triage_05", "After-hours Triage"],
];

export const options = {
  discardResponseBodies: true,
  scenarios: RATE
    ? {
        fixed: {
          executor: "constant-arrival-rate",
          rate: RATE,
          timeUnit: "1s",
          duration: __ENV.DURATION || "30s",
          preAllocatedVUs: 100,
          maxVUs: 400,
        },
      }
    : {
        ramp: {
          executor: "ramping-arrival-rate",
          startRate: Math.round(PEAK / 4),
          timeUnit: "1s",
          preAllocatedVUs: 100,
          maxVUs: 400,
          stages: [
            { target: Math.round(PEAK / 4), duration: `${STEP}s` },
            { target: Math.round(PEAK / 2), duration: `${STEP}s` },
            { target: PEAK, duration: `${STEP}s` },
            { target: PEAK, duration: `${STEP}s` },
          ],
        },
      },
  thresholds: {
    http_req_failed: ["rate<0.01"],
    "http_req_duration{expected_response:true}": ["p(95)<250", "p(99)<500"],
  },
  summaryTrendStats: ["avg", "min", "med", "p(90)", "p(95)", "p(99)", "max"],
};

function payload(i) {
  const [agentId, agentName] = AGENTS[i % AGENTS.length];
  const ended = new Date();
  const started = new Date(ended.getTime() - 60_000 - (i % 240) * 1000);
  const callId = `load_${exec.vu.idInTest}_${exec.scenario.iterationInTest}_${ended.getTime()}`;
  const values = [620 + (i % 300), 780 + (i % 250), 910 + (i % 400), 1150 + (i % 500)];
  return JSON.stringify({
    schema: "voiceops.event/v1",
    event_id: `${callId}:call_ended`,
    event_type: "call_ended",
    occurred_at: ended.toISOString(),
    agent: { id: agentId, name: agentName },
    call: {
      call_id: callId,
      status: "ended",
      call_type: "web_call",
      direction: "inbound",
      started_at: started.toISOString(),
      ended_at: ended.toISOString(),
      duration_ms: ended.getTime() - started.getTime(),
      end_reason: "caller_hangup",
      end_category: "normal",
      latency_ms: { e2e: { p50: values[1], values } },
      cost: { amount_cents: 9.5, source: "estimated", pricing: "load-test" },
    },
  });
}

export default function () {
  const body = payload(exec.scenario.iterationInTest);
  const t = Date.now();
  const sig = crypto.hmac("sha256", SECRET, `${t}.${body}`, "hex");
  const res = http.post(`${API}/webhooks/synthetic`, body, {
    headers: { "Content-Type": "application/json", "X-VoiceOps-Signature": `t=${t},v1=${sig}` },
    tags: { name: "POST /webhooks/synthetic" },
  });
  check(res, { "accepted (202)": (r) => r.status === 202 });
}
