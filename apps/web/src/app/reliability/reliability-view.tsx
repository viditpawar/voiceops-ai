"use client";

import { Flame } from "lucide-react";
import { ChartCard, Meter, SERIES } from "@/components/charts";
import { Badge, SloBadge } from "@/components/status";
import { Card, EmptyState, ErrorState, Loading, PageHeader, Segmented, Table, Td, Th } from "@/components/ui";
import { fmtDay, fmtInt, fmtPct, fmtPctTick, fmtRate } from "@/lib/format";
import { allZero } from "@/lib/series";
import { useApi } from "@/lib/hooks";
import { useFilters } from "@/lib/range";
import type { Reliability, SloStatus } from "@/lib/types";

const HISTORY = [
  { value: "14", label: "14 days" },
  { value: "30", label: "30 days" },
  { value: "90", label: "90 days" },
] as const;

function budgetTone(remaining: number | null): "good" | "warning" | "serious" | "critical" {
  if (remaining === null || remaining > 0.5) return "good";
  if (remaining > 0.25) return "warning";
  if (remaining > 0) return "serious";
  return "critical";
}

function SloCard({ slo }: { slo: SloStatus }) {
  const consumed = slo.error_budget_consumed;
  const remaining = slo.error_budget_remaining;
  return (
    <Card
      title={slo.name}
      subtitle={`Target ${fmtPct(slo.target, slo.target >= 0.99 ? 1 : 0)} over a rolling ${slo.window_days} days`}
      actions={<SloBadge sli={slo.sli} target={slo.target} />}
    >
      <div className="grid grid-cols-2 gap-4 sm:grid-cols-4">
        <div>
          <div className="text-xs text-ink-2">Compliance (SLI)</div>
          <div className="mt-1 text-2xl font-semibold text-ink">{fmtPct(slo.sli, 2)}</div>
          <div className="text-xs text-ink-2">
            {fmtInt(slo.good_events)} good of {fmtInt(slo.valid_events)}
          </div>
        </div>
        <div className="col-span-1 sm:col-span-2">
          <div className="text-xs text-ink-2">Error budget remaining</div>
          <div className="mt-1 text-2xl font-semibold text-ink">
            {remaining === null ? "—" : remaining <= 0 ? "Exhausted" : fmtPct(remaining, 0)}
          </div>
          <div className="mt-2">
            <Meter value={consumed === null ? null : Math.min(consumed, 1)} label={`${slo.name} error budget consumed`} tone={budgetTone(remaining)} />
          </div>
          <div className="mt-1 text-xs text-ink-2">
            {consumed === null
              ? "No events in window"
              : `${fmtPct(consumed, 0)} consumed · budget ${fmtInt(slo.error_budget_events)} bad events, ${fmtInt(slo.bad_events)} used`}
          </div>
        </div>
        <div>
          <div className="text-xs text-ink-2">Burn rate</div>
          <ul className="mt-1 space-y-0.5 text-sm">
            {(["1h", "6h", "24h"] as const).map((w) => {
              const v = slo.burn_rate[w];
              const hot = v !== null && v > 1;
              return (
                <li key={w} className="flex items-center justify-between gap-2">
                  <span className="text-ink-2">{w}</span>
                  <span className="flex items-center gap-1 tabular font-medium text-ink">
                    {hot ? <Flame className="size-3.5 text-serious" aria-label="Burning faster than budget" /> : null}
                    {fmtRate(v)}
                  </span>
                </li>
              );
            })}
          </ul>
        </div>
      </div>
      <p className="mt-4 text-xs leading-relaxed text-ink-2">{slo.definition}</p>
    </Card>
  );
}

export function ReliabilityView() {
  const { params, setParam } = useFilters();
  const history = (HISTORY.some((h) => h.value === params.get("history")) ? params.get("history") : "30") as (typeof HISTORY)[number]["value"];
  const { data, error, mutate } = useApi<Reliability>(`reliability?history_days=${history}`, { refreshInterval: 60_000 });

  if (error && !data) return <ErrorState error={error} retry={() => mutate()} />;
  if (!data) return <Loading />;

  const breaches = data.slos
    .flatMap((s) => s.breaches.map((b) => ({ ...b, slo: s })))
    .sort((a, b) => b.day.localeCompare(a.day));

  return (
    <>
      <PageHeader
        title="Reliability"
        description="Service level objectives, error budgets and burn rates. A burn rate above 1× spends the error budget faster than the window allows."
        actions={
          <Segmented
            label="History"
            value={history}
            options={HISTORY.map((h) => ({ value: h.value, label: h.label }))}
            onChange={(v) => setParam("history", v === "30" ? null : v)}
          />
        }
      />

      <div className="grid grid-cols-1 gap-4 xl:grid-cols-2">
        {data.slos.filter((s) => s.enabled).map((s) => (
          <SloCard key={s.id} slo={s} />
        ))}
      </div>

      <div className="mt-4 grid grid-cols-1 gap-4 xl:grid-cols-2">
        {data.slos
          .filter((s) => s.enabled)
          .map((s) => (
            <ChartCard
              key={s.id}
              title={`${s.name}: daily compliance`}
              subtitle="Share of good events per UTC day"
              kind="line"
              data={s.daily}
              xKey="day"
              series={[{ key: "sli", label: "Daily SLI", color: SERIES[0] }]}
              formatX={fmtDay}
              formatY={fmtPctTick}
              formatValue={(v) => fmtPct(v, 2)}
              yDomain={["auto", 1]}
              reference={[{ y: s.target, label: `Target ${fmtPct(s.target, 0)}` }]}
            />
          ))}
      </div>

      <div className="mt-4 grid grid-cols-1 gap-4 xl:grid-cols-2">
        <Card title="Breach history" subtitle="Days whose compliance fell below target" bodyClassName="p-0 pb-2">
          {breaches.length ? (
            <Table className="max-h-80 overflow-y-auto">
              <thead>
                <tr>
                  <Th className="pl-4">Day (UTC)</Th>
                  <Th>Objective</Th>
                  <Th align="right">Compliance</Th>
                  <Th align="right">Target</Th>
                  <Th align="right">Events</Th>
                </tr>
              </thead>
              <tbody>
                {breaches.map((b) => (
                  <tr key={`${b.slo.id}-${b.day}`}>
                    <Td className="pl-4 whitespace-nowrap">{fmtDay(b.day)}</Td>
                    <Td>{b.slo.name}</Td>
                    <Td align="right">{fmtPct(b.sli, 2)}</Td>
                    <Td align="right">{fmtPct(b.slo.target, 0)}</Td>
                    <Td align="right">{fmtInt(b.valid)}</Td>
                  </tr>
                ))}
              </tbody>
            </Table>
          ) : (
            <EmptyState title="No breaches">Every day in this period met its objectives.</EmptyState>
          )}
        </Card>
        <ChartCard
          title="Call failure rate"
          subtitle="Platform-failed calls as a share of connected calls, per UTC day"
          kind="line"
          data={data.call_failure_trend}
          xKey="day"
          series={[{ key: "failure_rate", label: "Failure rate", color: SERIES[1] }]}
          formatX={fmtDay}
          formatY={fmtPctTick}
          formatValue={(v) => fmtPct(v, 2)}
        />
      </div>

      <div className="mt-4 grid grid-cols-1 gap-4 xl:grid-cols-3">
        <ChartCard
          className="xl:col-span-2"
          title="Event pipeline: retries and dead letters"
          subtitle="VoiceOps' own processing, per UTC day. Separate from call outcomes."
          kind="bar"
          data={allZero(data.pipeline.daily, ["retries", "dead_lettered"]) ? [] : data.pipeline.daily}
          empty={<p className="py-10 text-center text-sm text-ink-2">No retries or dead letters in this period.</p>}
          xKey="day"
          series={[
            { key: "retries", label: "Retries", color: SERIES[0] },
            { key: "dead_lettered", label: "Dead-lettered", color: SERIES[1] },
          ]}
          formatX={fmtDay}
          formatY={(v) => fmtInt(v)}
        />
        <Card title="Pipeline delivery">
          <div className="text-3xl font-semibold text-ink">{fmtPct(data.pipeline.window.delivery_success_ratio, 3)}</div>
          <div className="mt-1 text-xs text-ink-2">
            {fmtInt(data.pipeline.window.processed)} processed · {fmtInt(data.pipeline.window.duplicates)} duplicates ·{" "}
            {fmtInt(data.pipeline.window.dead_lettered)} dead-lettered
          </div>
          <p className="mt-3 text-xs leading-relaxed text-ink-2">{data.pipeline.window.definition}</p>
          <ul className="mt-3 space-y-2">
            {data.notes.map((n) => (
              <li key={n} className="text-xs leading-relaxed text-ink-2">
                <Badge tone="neutral" icon={null}>Note</Badge> {n}
              </li>
            ))}
          </ul>
        </Card>
      </div>
    </>
  );
}
