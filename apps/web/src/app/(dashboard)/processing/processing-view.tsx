"use client";

import { AlertOctagon, Gauge, Layers, Server, Timer } from "lucide-react";
import { ChartCard, SERIES } from "@/components/charts";
import { HealthBadge } from "@/components/status";
import { Card, EmptyState, ErrorState, Loading, Mono, PageHeader, Segmented, StatTile, Table, Td, Th } from "@/components/ui";
import { fmtBucket, fmtDateTime, fmtInt, fmtMs, fmtPct, fmtRelative, humanize } from "@/lib/format";
import { useApi, useSession } from "@/lib/hooks";
import { useFilters } from "@/lib/range";
import { fillMinutes, lastFullMinute } from "@/lib/series";
import type { ProcessingStats } from "@/lib/types";
import { DlqPanel } from "./dlq-panel";

const WINDOWS = [
  { value: "15", label: "15 min" },
  { value: "60", label: "1 hour" },
  { value: "360", label: "6 hours" },
  { value: "1440", label: "24 hours" },
] as const;
type Win = (typeof WINDOWS)[number]["value"];

export function ProcessingView() {
  const { params, setParam } = useFilters();
  const raw = params.get("window");
  const win: Win = WINDOWS.some((w) => w.value === raw) ? (raw as Win) : "60";
  const { data: s, error, mutate } = useApi<ProcessingStats>(`processing/stats?window_minutes=${win}`, {
    refreshInterval: 5_000,
  });
  const { data: session } = useSession();

  if (error && !s) return <ErrorState error={error} retry={() => mutate()} />;
  if (!s) return <Loading />;

  const healthy = s.workers.filter((w) => w.healthy).length;
  const now = Date.parse(s.generated_at);
  const windowStart = now - Number(win) * 60_000;
  const lastMinute = lastFullMinute(s.throughput_per_minute, now);
  const perMinuteAvg = s.totals.processed / Number(win);
  const throughput = fillMinutes(s.throughput_per_minute, "minute", ["events"], windowStart, now);
  const attempts = fillMinutes(
    s.attempts_per_minute,
    "minute",
    ["processed", "duplicate", "retry_scheduled", "dead_lettered"],
    windowStart,
    now,
  );
  const hasActivity = s.throughput_per_minute.length > 0 || s.attempts_per_minute.length > 0;
  const dlq = s.queue.dlq?.visible ?? 0;
  const failedTypes = s.error_types.filter((e) => e.count > 0);

  return (
    <>
      <PageHeader
        title="Event processing"
        description="The ingestion pipeline: webhook gateway → queue → workers → database. Delivery is at-least-once; workers deduplicate, retry transient failures with backoff and jitter, and dead-letter what cannot succeed."
        actions={
          <Segmented label="Window" value={win} options={[...WINDOWS]} onChange={(v) => setParam("window", v === "60" ? null : v)} />
        }
      />

      <div className="grid grid-cols-1 gap-3 sm:grid-cols-2 xl:grid-cols-5">
        <StatTile
          label="Queue backlog"
          icon={<Layers className="size-4" aria-hidden />}
          value={s.queue.available ? fmtInt((s.queue.events?.visible ?? 0) + (s.queue.events?.delayed ?? 0)) : "Unavailable"}
          tone={s.queue.available ? undefined : "critical"}
          detail={
            s.queue.events
              ? `${fmtInt(s.queue.events.in_flight)} in flight · ${fmtInt(s.queue.events.delayed)} delayed (retry backoff)`
              : "Queue not reachable"
          }
        />
        <StatTile
          label="Dead-lettered"
          icon={<AlertOctagon className="size-4" aria-hidden />}
          value={fmtInt(dlq)}
          tone={dlq > 0 ? "critical" : "good"}
          detail={`${fmtInt(s.totals.dead_lettered)} dead-lettered in window`}
        />
        <StatTile
          label="Throughput, last minute"
          icon={<Gauge className="size-4" aria-hidden />}
          value={`${fmtInt(lastMinute)}/min`}
          detail={`Window average ${fmtInt(perMinuteAvg)}/min · ${fmtInt(s.totals.processed)} processed · ${fmtInt(s.totals.duplicates)} duplicates`}
        />
        <StatTile
          label="Receipt to commit p95"
          icon={<Timer className="size-4" aria-hidden />}
          value={fmtMs(s.end_to_end_latency_ms.p95)}
          detail={`p50 ${fmtMs(s.end_to_end_latency_ms.p50)} · includes queue wait and retries`}
        />
        <StatTile
          label="Workers"
          icon={<Server className="size-4" aria-hidden />}
          value={`${healthy} / ${s.workers.length}`}
          tone={s.workers.length === 0 || healthy === 0 ? "critical" : healthy < s.workers.length ? "warning" : "good"}
          detail={`Delivery ratio ${fmtPct(s.totals.delivery_success_ratio, 2)} · ${fmtInt(s.totals.retries)} retries`}
        />
      </div>

      <div className="mt-4 grid grid-cols-1 gap-4 xl:grid-cols-2">
        <ChartCard
          title="Events processed per minute"
          kind="area"
          data={hasActivity ? throughput : []}
          xKey="minute"
          series={[{ key: "events", label: "Events", color: SERIES[0] }]}
          formatX={(v) => fmtBucket(v, "minute")}
          formatTooltipX={fmtDateTime}
          formatY={(v) => fmtInt(v)}
          empty={<EmptyState title="No events processed in this window" />}
        />
        <ChartCard
          title="Attempt outcomes per minute"
          subtitle="Every processing attempt, including retries and dead-letters"
          kind="bar"
          stacked
          data={hasActivity ? attempts : []}
          xKey="minute"
          series={[
            { key: "processed", label: "Processed", color: SERIES[0] },
            { key: "duplicate", label: "Duplicate", color: SERIES[1] },
            { key: "retry_scheduled", label: "Retry scheduled", color: SERIES[2] },
            { key: "dead_lettered", label: "Dead-lettered", color: SERIES[3] },
          ]}
          formatX={(v) => fmtBucket(v, "minute")}
          formatTooltipX={fmtDateTime}
          formatY={(v) => fmtInt(v)}
          empty={<EmptyState title="No attempts in this window" />}
        />
      </div>

      <div className="mt-4">
        {session?.authenticated ? <DlqPanel onReplayed={() => mutate()} /> : null}
      </div>

      <div className="mt-4 grid grid-cols-1 gap-4 xl:grid-cols-2">
        <Card title="Workers" subtitle="From database heartbeats (every 10 s)" bodyClassName="p-0 pb-2">
          {s.workers.length ? (
            <Table>
              <thead>
                <tr>
                  <Th className="pl-4">Worker</Th>
                  <Th>Health</Th>
                  <Th align="right">In flight</Th>
                  <Th align="right">Processed</Th>
                  <Th align="right">Failed</Th>
                  <Th>Last seen</Th>
                </tr>
              </thead>
              <tbody>
                {s.workers.map((w) => (
                  <tr key={w.worker_id}>
                    <Td className="pl-4">
                      <Mono>{w.worker_id}</Mono>
                      <div className="text-xs text-ink-2">{humanize(w.status)}</div>
                    </Td>
                    <Td>
                      <HealthBadge ok={w.healthy} badLabel={w.status === "stopping" ? "Stopping" : "Stale"} />
                    </Td>
                    <Td align="right">{fmtInt(w.in_flight)}</Td>
                    <Td align="right">{fmtInt(w.processed_total)}</Td>
                    <Td align="right">{fmtInt(w.failed_total)}</Td>
                    <Td className="whitespace-nowrap">{fmtRelative(w.last_seen_at)}</Td>
                  </tr>
                ))}
              </tbody>
            </Table>
          ) : (
            <EmptyState title="No workers reporting">Start a worker: docker compose up -d worker</EmptyState>
          )}
        </Card>
        <Card title="Failures by type" subtitle="Retries and dead-letters in window" bodyClassName="p-0 pb-2">
          {failedTypes.length ? (
            <Table>
              <thead>
                <tr>
                  <Th className="pl-4">Error type</Th>
                  <Th>Result</Th>
                  <Th align="right">Count</Th>
                </tr>
              </thead>
              <tbody>
                {failedTypes.map((e) => (
                  <tr key={`${e.error_type}-${e.outcome}`}>
                    <Td className="pl-4">{e.error_type}</Td>
                    <Td>{humanize(e.outcome)}</Td>
                    <Td align="right">{fmtInt(e.count)}</Td>
                  </tr>
                ))}
              </tbody>
            </Table>
          ) : (
            <EmptyState title="No failures in this window" />
          )}
        </Card>
      </div>

      <div className="mt-4 grid grid-cols-1 gap-4 xl:grid-cols-2">
        <Card title="Recent failed attempts" bodyClassName="p-0 pb-2">
          {s.recent_failures.length ? (
            <Table className="max-h-80 overflow-y-auto">
              <thead>
                <tr>
                  <Th className="pl-4">When</Th>
                  <Th align="right">Attempt</Th>
                  <Th>Result</Th>
                  <Th>Error</Th>
                </tr>
              </thead>
              <tbody>
                {s.recent_failures.map((f, i) => (
                  <tr key={`${f.dedup_key}-${f.attempt}-${i}`}>
                    <Td className="pl-4 whitespace-nowrap">{fmtDateTime(f.created_at)}</Td>
                    <Td align="right">{f.attempt}</Td>
                    <Td className="whitespace-nowrap">{humanize(f.outcome)}</Td>
                    <Td className="text-ink-2">
                      {f.error_type}
                      {f.error_message ? `: ${f.error_message}` : ""}
                    </Td>
                  </tr>
                ))}
              </tbody>
            </Table>
          ) : (
            <EmptyState title="No failed attempts recorded" />
          )}
        </Card>
        <Card title="Replay history" bodyClassName="p-0 pb-2">
          {s.replays.length ? (
            <Table>
              <thead>
                <tr>
                  <Th className="pl-4">When</Th>
                  <Th>By</Th>
                  <Th align="right">Requested</Th>
                  <Th align="right">Replayed</Th>
                  <Th align="right">Failed</Th>
                </tr>
              </thead>
              <tbody>
                {s.replays.map((r) => (
                  <tr key={r.id}>
                    <Td className="pl-4 whitespace-nowrap">{fmtDateTime(r.created_at)}</Td>
                    <Td>{r.requested_by}</Td>
                    <Td align="right">{fmtInt(r.requested)}</Td>
                    <Td align="right">{fmtInt(r.replayed)}</Td>
                    <Td align="right">{fmtInt(r.failed)}</Td>
                  </tr>
                ))}
              </tbody>
            </Table>
          ) : (
            <EmptyState title="No replays yet" />
          )}
        </Card>
      </div>
    </>
  );
}
