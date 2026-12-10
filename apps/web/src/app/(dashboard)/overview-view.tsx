"use client";

import { AlertOctagon, Inbox, PhoneCall, Siren, Timer, Wallet, Workflow, Zap } from "lucide-react";
import Link from "next/link";
import { ChartCard, SERIES } from "@/components/charts";
import { SeverityBadge } from "@/components/status";
import { Card, EmptyState, ErrorState, Loading, PageHeader, StatTile, Table, Td, Th } from "@/components/ui";
import { withQuery } from "@/lib/api";
import { fmtBucket, fmtDateTime, fmtInt, fmtMs, fmtPct, fmtRelative, fmtUsd } from "@/lib/format";
import { useApi } from "@/lib/hooks";
import { useFilters } from "@/lib/range";
import type { AgentSummary, LatencyAnalytics, Overview, SloConfig } from "@/lib/types";

const OUTCOME_SERIES = [
  { key: "successful", label: "Successful", color: SERIES[0] },
  { key: "unsuccessful", label: "Unsuccessful", color: SERIES[1] },
  { key: "failed", label: "Failed", color: SERIES[2] },
  { key: "not_connected", label: "Not connected", color: SERIES[3] },
];

const LATENCY_SERIES = [
  { key: "p50", label: "p50", color: SERIES[0] },
  { key: "p95", label: "p95", color: SERIES[1] },
  { key: "p99", label: "p99", color: SERIES[2] },
];

export function OverviewView() {
  const { query } = useFilters();
  const overview = useApi<Overview>(withQuery("overview", query));
  const latency = useApi<LatencyAnalytics>(withQuery("analytics/latency", query));
  const agents = useApi<{ items: AgentSummary[] }>(withQuery("agents", query));
  const slos = useApi<{ items: SloConfig[] }>("slos", { refreshInterval: 120_000 });

  if (overview.error && !overview.data) return <ErrorState error={overview.error} retry={() => overview.mutate()} />;
  if (!overview.data) return <Loading />;
  const o = overview.data;
  const bucket = o.range.bucket;
  const latencySlo = slos.data?.items.find((s) => s.slo_type === "latency" && s.enabled && !s.agent_id);
  const successSlo = slos.data?.items.find((s) => s.slo_type === "call_success" && s.enabled && !s.agent_id);
  const dlq = o.queue.dlq?.visible ?? 0;
  const backlog = o.queue.events ? o.queue.events.visible + o.queue.events.delayed : null;

  return (
    <>
      <PageHeader
        title="Overview"
        description="Call outcomes, turn latency, cost and event-pipeline health for the selected range. Updates every 15 seconds."
      />

      <div className="grid grid-cols-1 gap-3 sm:grid-cols-2 xl:grid-cols-4">
        <StatTile
          label="Calls"
          icon={<PhoneCall className="size-4" aria-hidden />}
          value={fmtInt(o.calls.total)}
          detail={`${fmtInt(o.calls.active)} active now · ${fmtInt(o.calls.not_connected)} not connected`}
        />
        <StatTile
          label="Call success rate"
          icon={<Zap className="size-4" aria-hidden />}
          value={fmtPct(o.calls.success_rate)}
          tone={
            successSlo && o.calls.success_rate !== null && o.calls.success_rate < successSlo.target ? "critical" : undefined
          }
          detail={`${fmtInt(o.calls.successful)} of ${fmtInt(o.calls.terminal_connected)} connected calls${
            successSlo ? ` · target ${fmtPct(successSlo.target, 0)}` : ""
          }`}
        />
        <StatTile
          label="Turn latency p95"
          icon={<Timer className="size-4" aria-hidden />}
          value={fmtMs(o.latency_ms.p95)}
          tone={latencySlo?.threshold_ms && (o.latency_ms.p95 ?? 0) > latencySlo.threshold_ms ? "serious" : undefined}
          detail={`p50 ${fmtMs(o.latency_ms.p50)} · p99 ${fmtMs(o.latency_ms.p99)} · ${fmtInt(o.latency_ms.count)} turns`}
        />
        <StatTile
          label="Cost"
          icon={<Wallet className="size-4" aria-hidden />}
          value={fmtUsd(o.cost.total_cents)}
          detail={
            o.cost.estimated_share
              ? `${fmtPct(o.cost.estimated_share, 0)} estimated from pricing, not billed`
              : `${fmtInt(o.cost.calls_with_cost)} calls with cost`
          }
        />
        <StatTile
          label="Active incidents"
          icon={<Siren className="size-4" aria-hidden />}
          value={fmtInt(o.incidents.open)}
          tone={o.incidents.open > 0 ? "critical" : "good"}
          detail={
            Object.entries(o.incidents.by_severity)
              .map(([k, v]) => `${v} ${k}`)
              .join(" · ") || "None open"
          }
        />
        <StatTile
          label="Queue backlog"
          icon={<Workflow className="size-4" aria-hidden />}
          value={o.queue.available ? fmtInt(backlog) : "Unavailable"}
          tone={!o.queue.available ? "critical" : undefined}
          detail={o.queue.events ? `${fmtInt(o.queue.events.in_flight)} in flight` : "Queue not reachable"}
        />
        <StatTile
          label="Dead-letter queue"
          icon={<AlertOctagon className="size-4" aria-hidden />}
          value={o.queue.available ? fmtInt(dlq) : "Unavailable"}
          tone={dlq > 0 ? "critical" : "good"}
          detail={<Link href="/processing" className="underline-offset-2 hover:underline">Inspect and replay</Link>}
        />
        <StatTile
          label="Pipeline delivery ratio"
          icon={<Inbox className="size-4" aria-hidden />}
          value={fmtPct(o.processing.delivery_success_ratio, 2)}
          detail={`${fmtInt(o.processing.processed)} processed · ${fmtInt(o.processing.retries)} retries · ${fmtInt(
            o.processing.dead_lettered,
          )} dead-lettered`}
        />
      </div>

      <div className="mt-4 grid grid-cols-1 gap-4 xl:grid-cols-2">
        <ChartCard
          title="Calls by outcome"
          subtitle={`Per ${bucket}, by call end time`}
          kind="bar"
          stacked
          data={o.timeseries}
          xKey="bucket"
          series={OUTCOME_SERIES}
          formatX={(v) => fmtBucket(v, bucket)}
          formatTooltipX={(v) => fmtDateTime(v)}
          formatY={(v) => fmtInt(v)}
        />
        <ChartCard
          title="Turn latency percentiles"
          subtitle={`End-to-end response latency per agent turn, per ${bucket}`}
          kind="line"
          data={latency.data?.timeseries ?? []}
          xKey="bucket"
          series={LATENCY_SERIES}
          formatX={(v) => fmtBucket(v, bucket)}
          formatTooltipX={(v) => fmtDateTime(v)}
          formatY={(v) => (v >= 1000 ? `${(v / 1000).toFixed(1)} s` : `${v} ms`)}
          formatValue={fmtMs}
          reference={latencySlo?.threshold_ms ? [{ y: latencySlo.threshold_ms, label: "SLO threshold" }] : undefined}
          caveat="Percentiles are turn-weighted: every agent turn counts once, so long calls weigh more than short ones."
        />
      </div>

      <div className="mt-4 grid grid-cols-1 gap-4 xl:grid-cols-5">
        <Card title="Agents" subtitle="Calls in range, by agent" className="xl:col-span-3" bodyClassName="p-0 pb-2">
          {agents.data && agents.data.items.length ? (
            <Table>
              <thead>
                <tr>
                  <Th className="pl-4">Agent</Th>
                  <Th align="right">Calls</Th>
                  <Th align="right">Success</Th>
                  <Th align="right">p95 latency</Th>
                  <Th align="right">Cost</Th>
                </tr>
              </thead>
              <tbody>
                {agents.data.items
                  .slice()
                  .sort((a, b) => b.calls - a.calls)
                  .map((a) => (
                    <tr key={a.id}>
                      <Td className="pl-4">
                        <div className="font-medium">{a.name}</div>
                        <div className="text-xs text-ink-2">{a.provider}</div>
                      </Td>
                      <Td align="right">{fmtInt(a.calls)}</Td>
                      <Td align="right">{fmtPct(a.success_rate)}</Td>
                      <Td align="right">{fmtMs(a.latency_p95_ms)}</Td>
                      <Td align="right">{fmtUsd(a.cost_cents)}</Td>
                    </tr>
                  ))}
              </tbody>
            </Table>
          ) : (
            <EmptyState title="No agents yet">Agents appear when their first call event is processed.</EmptyState>
          )}
        </Card>
        <Card title="Recent activity" subtitle="Incidents, dead letters and replays" className="xl:col-span-2">
          {o.recent_activity.length ? (
            <ol className="space-y-3">
              {o.recent_activity.slice(0, 8).map((a, i) => (
                <li key={`${a.at}-${i}`} className="flex gap-3 text-sm">
                  <div className="w-16 shrink-0 pt-0.5 text-xs text-ink-2" title={fmtDateTime(a.at)}>
                    {fmtRelative(a.at)}
                  </div>
                  <div className="min-w-0">
                    <div className="flex flex-wrap items-center gap-2">
                      {a.severity ? <SeverityBadge severity={a.severity} /> : null}
                      <span className="text-xs text-ink-2">{a.type}</span>
                    </div>
                    {a.type.startsWith("incident") && a.ref ? (
                      <Link href={`/incidents/${a.ref}`} className="mt-0.5 block text-ink hover:underline">
                        {a.message}
                      </Link>
                    ) : (
                      <p className="mt-0.5 text-ink">{a.message}</p>
                    )}
                  </div>
                </li>
              ))}
            </ol>
          ) : (
            <EmptyState title="Nothing notable">No incidents, dead letters or replays recently.</EmptyState>
          )}
        </Card>
      </div>
    </>
  );
}
