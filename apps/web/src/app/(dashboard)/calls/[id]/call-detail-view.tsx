"use client";

import { ArrowLeft, RotateCcw } from "lucide-react";
import Link from "next/link";
import { useParams } from "next/navigation";
import { ChartCard, SERIES } from "@/components/charts";
import { Badge, OutcomeBadge } from "@/components/status";
import { Card, ErrorState, KeyValue, Loading, Mono, PageHeader, Table, Td, Th } from "@/components/ui";
import { ApiError } from "@/lib/api";
import { fmtDateTime, fmtDuration, fmtInt, fmtMs, fmtUsd, humanize } from "@/lib/format";
import { useApi } from "@/lib/hooks";
import type { CallDetail, SloConfig } from "@/lib/types";

export function CallDetailView() {
  const { id } = useParams<{ id: string }>();
  const { data: c, error, mutate } = useApi<CallDetail>(`calls/${id}`, { refreshInterval: 30_000 });
  const slos = useApi<{ items: SloConfig[] }>("slos", { refreshInterval: 120_000 });
  const threshold = slos.data?.items.find((s) => s.slo_type === "latency" && s.enabled && !s.agent_id)?.threshold_ms;

  const back = (
    <Link href="/calls" className="mb-3 inline-flex items-center gap-1 text-sm text-ink-2 hover:text-ink">
      <ArrowLeft className="size-4" aria-hidden /> Calls
    </Link>
  );
  if (error && !c) {
    return (
      <>
        {back}
        {error instanceof ApiError && error.status === 404 ? (
          <PageHeader title="Call not found" description="It may have been removed by the retention policy." />
        ) : (
          <ErrorState error={error} retry={() => mutate()} />
        )}
      </>
    );
  }
  if (!c) return <Loading />;

  const turns = c.turn_latency_ms.map((ms, i) => ({ turn: String(i + 1), ms }));
  const components = (["e2e", "llm", "tts"] as const).filter((k) => c.latency[k]);

  return (
    <>
      {back}
      <PageHeader
        title={`${c.agent_name ?? "Unknown agent"} · ${fmtDateTime(c.call_time)}`}
        description={
          <span className="flex flex-wrap items-center gap-2">
            <OutcomeBadge outcome={c.outcome} />
            <span>{humanize(c.status)}</span>
            {c.is_synthetic ? <Badge tone="warning" icon={null}>Synthetic</Badge> : null}
          </span>
        }
      />

      <div className="grid grid-cols-1 gap-4 xl:grid-cols-3">
        <Card title="Call" className="xl:col-span-1">
          <KeyValue
            items={[
              ["Provider", c.provider],
              ["Call ID", <Mono key="cid">{c.external_call_id}</Mono>],
              ["Direction", humanize(c.direction)],
              ["Type", humanize(c.call_type)],
              ["Started", fmtDateTime(c.started_at)],
              ["Ended", fmtDateTime(c.ended_at)],
              ["Duration", fmtDuration(c.duration_ms)],
              ["End reason", humanize(c.disconnection_reason)],
              ["End category", humanize(c.end_category)],
              ["Analysis", c.analyzed ? (c.call_successful === null ? "Analyzed, no verdict" : c.call_successful ? "Successful" : "Unsuccessful") : "Not analyzed yet"],
              ["Sentiment", c.user_sentiment ?? "—"],
              [
                "Cost",
                <span key="cost">
                  {fmtUsd(c.cost_cents, { precise: true })}{" "}
                  <span className="text-ink-2">
                    {c.cost_source ? `(${c.cost_source}${c.pricing_label ? `, ${c.pricing_label}` : ""})` : ""}
                  </span>
                </span>,
              ],
              ["Correlation ID", <Mono key="corr">{c.correlation_id ?? "—"}</Mono>],
            ]}
          />
        </Card>

        <div className="space-y-4 xl:col-span-2">
          <ChartCard
            title="Response latency by turn"
            subtitle={`End-to-end latency of each agent turn (${fmtInt(turns.length)} turns)`}
            kind="bar"
            data={turns}
            xKey="turn"
            series={[{ key: "ms", label: "Latency", color: SERIES[0] }]}
            formatX={(v) => v}
            formatTooltipX={(v) => `Turn ${v}`}
            formatY={(v) => (v >= 1000 ? `${(v / 1000).toFixed(1)} s` : `${v} ms`)}
            formatValue={fmtMs}
            reference={threshold ? [{ y: threshold, label: "SLO threshold" }] : undefined}
            height={200}
            empty={<p className="py-8 text-center text-sm text-ink-2">No latency samples were reported for this call.</p>}
          />
          {components.length ? (
            <Card title="Latency summary" subtitle="As reported by the voice platform" bodyClassName="p-0 pb-2">
              <Table>
                <thead>
                  <tr>
                    <Th className="pl-4">Component</Th>
                    <Th align="right">p50</Th>
                    <Th align="right">p90</Th>
                    <Th align="right">p95</Th>
                    <Th align="right">p99</Th>
                    <Th align="right">Turns</Th>
                  </tr>
                </thead>
                <tbody>
                  {components.map((k) => {
                    const l = c.latency[k]!;
                    return (
                      <tr key={k}>
                        <Td className="pl-4">{k === "e2e" ? "End-to-end" : k.toUpperCase()}</Td>
                        <Td align="right">{fmtMs(l.p50)}</Td>
                        <Td align="right">{fmtMs(l.p90)}</Td>
                        <Td align="right">{fmtMs(l.p95)}</Td>
                        <Td align="right">{fmtMs(l.p99)}</Td>
                        <Td align="right">{fmtInt(l.turns)}</Td>
                      </tr>
                    );
                  })}
                </tbody>
              </Table>
            </Card>
          ) : null}
        </div>
      </div>

      <Card
        title="Lifecycle events"
        subtitle="Each webhook as received, queued and processed. Processing lag is the time from receipt to the committed write."
        className="mt-4"
        bodyClassName="p-0 pb-2"
      >
        <Table>
          <thead>
            <tr>
              <Th className="pl-4">Event</Th>
              <Th>Occurred</Th>
              <Th>Received</Th>
              <Th>Processed</Th>
              <Th align="right">Lag</Th>
              <Th>Dedup key</Th>
            </tr>
          </thead>
          <tbody>
            {c.events.map((e) => (
              <tr key={e.dedup_key}>
                <Td className="pl-4 whitespace-nowrap">
                  <span className="font-medium">{e.event_type}</span>
                  {e.is_replay ? (
                    <span className="ml-2">
                      <Badge tone="neutral" icon={<RotateCcw className="size-3" />}>Replayed</Badge>
                    </span>
                  ) : null}
                </Td>
                <Td className="whitespace-nowrap">{fmtDateTime(e.occurred_at)}</Td>
                <Td className="whitespace-nowrap">{fmtDateTime(e.received_at)}</Td>
                <Td className="whitespace-nowrap">{fmtDateTime(e.processed_at)}</Td>
                <Td align="right">{fmtMs(e.processing_lag_ms)}</Td>
                <Td>
                  <Mono className="text-ink-2">{e.dedup_key.slice(0, 16)}…</Mono>
                </Td>
              </tr>
            ))}
          </tbody>
        </Table>
      </Card>

      <div className="mt-4 grid grid-cols-1 gap-4 xl:grid-cols-3">
        <Card title="Processing attempts" subtitle="Worker attempts per event, including retries" className="xl:col-span-2" bodyClassName="p-0 pb-2">
          <Table>
            <thead>
              <tr>
                <Th className="pl-4">When</Th>
                <Th>Event</Th>
                <Th align="right">Attempt</Th>
                <Th>Outcome</Th>
                <Th>Error</Th>
              </tr>
            </thead>
            <tbody>
              {c.attempts.map((a, i) => {
                const ev = c.events.find((e) => e.dedup_key === a.dedup_key);
                return (
                  <tr key={`${a.dedup_key}-${a.attempt}-${i}`}>
                    <Td className="pl-4 whitespace-nowrap">{fmtDateTime(a.created_at)}</Td>
                    <Td>{ev?.event_type ?? <Mono>{a.dedup_key.slice(0, 12)}…</Mono>}</Td>
                    <Td align="right">{a.attempt}</Td>
                    <Td>{humanize(a.outcome)}</Td>
                    <Td className="text-ink-2">
                      {a.error_type ? `${a.error_type}${a.error_message ? `: ${a.error_message}` : ""}` : "—"}
                    </Td>
                  </tr>
                );
              })}
            </tbody>
          </Table>
        </Card>
        <Card title="Data provenance" subtitle="Where each derived field came from">
          <KeyValue items={Object.entries(c.provenance).map(([k, v]) => [humanize(k), humanize(v)])} />
        </Card>
      </div>
    </>
  );
}
