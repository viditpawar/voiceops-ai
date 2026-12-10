"use client";

import { Clock, PhoneCall, Receipt, Wallet } from "lucide-react";
import { type FormEvent, useState } from "react";
import { ChartCard, Meter, SERIES } from "@/components/charts";
import { Button, Card, ErrorState, Input, KeyValue, Loading, PageHeader, StatTile, Table, Td, Th } from "@/components/ui";
import { send, withQuery } from "@/lib/api";
import { fmtDay, fmtInt, fmtPct, fmtUsd } from "@/lib/format";
import { useApi } from "@/lib/hooks";
import { useFilters } from "@/lib/range";
import type { Costs } from "@/lib/types";

function BudgetEditor({ current, onSaved }: { current: number | null; onSaved: () => void }) {
  const [value, setValue] = useState(current === null ? "" : String(current / 100));
  const [state, setState] = useState<{ busy: boolean; error: string | null; saved: boolean }>({
    busy: false,
    error: null,
    saved: false,
  });
  const submit = async (e: FormEvent) => {
    e.preventDefault();
    const dollars = Number(value);
    if (!Number.isFinite(dollars) || dollars < 0) {
      setState({ busy: false, error: "Enter a non-negative amount", saved: false });
      return;
    }
    setState({ busy: true, error: null, saved: false });
    try {
      await send("PUT", "settings/budget", { monthly_budget_cents: Math.round(dollars * 100) });
      setState({ busy: false, error: null, saved: true });
      onSaved();
    } catch (err) {
      setState({ busy: false, error: err instanceof Error ? err.message : "Save failed", saved: false });
    }
  };
  return (
    <form onSubmit={submit} className="mt-4 flex flex-wrap items-end gap-2 border-t border-border pt-4">
      <div>
        <label htmlFor="budget" className="mb-1 block text-xs text-ink-2">
          Monthly budget (USD)
        </label>
        <Input id="budget" type="number" min={0} step="1" value={value} onChange={(e) => setValue(e.target.value)} className="w-36" />
      </div>
      <Button type="submit" disabled={state.busy}>
        {state.busy ? "Saving…" : "Save budget"}
      </Button>
      {state.error ? (
        <p role="alert" className="w-full text-xs text-critical">
          {state.error}
        </p>
      ) : state.saved ? (
        <p role="status" className="w-full text-xs text-ink-2">
          Saved. The projected-cost alert rule uses the new budget on its next evaluation.
        </p>
      ) : null}
    </form>
  );
}

export function FinOpsView() {
  const { query } = useFilters();
  const { data: c, error, mutate } = useApi<Costs>(withQuery("costs", query));

  if (error && !c) return <ErrorState error={error} retry={() => mutate()} />;
  if (!c) return <Loading />;
  const p = c.projection;
  const ratio = p.projected_budget_ratio;
  const tone = ratio === null ? "good" : ratio >= 1 ? "critical" : ratio >= 0.9 ? "serious" : ratio >= 0.75 ? "warning" : "good";
  const estimatedShare = c.total_cents > 0 ? c.estimated_cents / c.total_cents : null;
  const byAgent = c.by_agent.slice().sort((a, b) => b.cents - a.cents);

  return (
    <>
      <PageHeader
        title="FinOps"
        description="Call cost, unit economics and a month-end projection. Costs reported by the voice platform are used when available; otherwise they are estimated from a configured price list."
      />

      <div className="grid grid-cols-1 gap-3 sm:grid-cols-2 xl:grid-cols-4">
        <StatTile
          label="Cost in range"
          icon={<Wallet className="size-4" aria-hidden />}
          value={fmtUsd(c.total_cents)}
          detail={
            estimatedShare === null
              ? "No costed calls"
              : `${fmtPct(estimatedShare, 0)} estimated · ${fmtUsd(c.reported_cents)} reported`
          }
        />
        <StatTile
          label="Cost per call"
          icon={<PhoneCall className="size-4" aria-hidden />}
          value={fmtUsd(c.cost_per_call_cents, { precise: true })}
          detail={`${fmtInt(c.calls_with_cost)} calls with a cost`}
        />
        <StatTile
          label="Cost per minute"
          icon={<Clock className="size-4" aria-hidden />}
          value={fmtUsd(c.cost_per_minute_cents, { precise: true })}
          detail={`${fmtInt(c.billable_minutes)} billable minutes`}
        />
        <StatTile
          label="Cost per successful call"
          icon={<Receipt className="size-4" aria-hidden />}
          value={fmtUsd(c.cost_per_successful_call_cents, { precise: true })}
          detail={`${fmtInt(c.successful_calls)} successful calls carry the cost of all calls`}
        />
      </div>

      <div className="mt-4 grid grid-cols-1 gap-4 xl:grid-cols-3">
        <ChartCard
          className="xl:col-span-2"
          title="Daily cost"
          subtitle="By UTC day of call end"
          kind="bar"
          data={c.daily}
          xKey="day"
          series={[{ key: "cents", label: "Cost", color: SERIES[0] }]}
          formatX={fmtDay}
          formatY={(v) => fmtUsd(v).replace(/\.00$/, "")}
          formatValue={(v) => fmtUsd(v)}
          caveat={
            c.pricing_labels.length
              ? `Estimates use price list ${c.pricing_labels.join(", ")}. Estimates are not invoices.`
              : undefined
          }
        />
        <Card title={`Projection for ${p.month}`} subtitle="Linear estimate; not a bill">
          <div className="text-3xl font-semibold text-ink">{fmtUsd(p.projected_month_cents)}</div>
          <div className="mt-1 text-xs text-ink-2">
            {p.budget_cents ? `${fmtPct(ratio, 0)} of the ${fmtUsd(p.budget_cents)} monthly budget` : "No budget set"}
          </div>
          {p.budget_cents ? (
            <div className="mt-3">
              <Meter value={ratio} label="Projected spend as a share of budget" tone={tone} />
            </div>
          ) : null}
          <div className="mt-4">
            <KeyValue
              items={[
                ["Month to date", fmtUsd(p.month_to_date_cents)],
                ["Trailing 7-day average", `${fmtUsd(p.trailing_7d_avg_daily_cents)} / day`],
              ]}
            />
          </div>
          <p className="mt-3 text-xs leading-relaxed text-ink-2">{p.method}</p>
          <BudgetEditor key={p.budget_cents ?? "none"} current={p.budget_cents} onSaved={() => mutate()} />
        </Card>
      </div>

      <div className="mt-4 grid grid-cols-1 gap-4 xl:grid-cols-2">
        <ChartCard
          title="Cost by agent"
          subtitle="Total in range"
          kind="bar"
          layout="vertical"
          data={byAgent}
          xKey="agent_name"
          series={[{ key: "cents", label: "Cost", color: SERIES[0] }]}
          formatX={(v) => v}
          formatY={(v) => fmtUsd(v).replace(/\.00$/, "")}
          formatValue={(v) => fmtUsd(v)}
          height={Math.max(160, byAgent.length * 40)}
        />
        <Card title="Unit economics by agent" bodyClassName="p-0 pb-2">
          <Table>
            <thead>
              <tr>
                <Th className="pl-4">Agent</Th>
                <Th align="right">Calls</Th>
                <Th align="right">Cost</Th>
                <Th align="right">Per call</Th>
                <Th align="right">Per minute</Th>
              </tr>
            </thead>
            <tbody>
              {byAgent.map((a) => (
                <tr key={a.agent_id}>
                  <Td className="pl-4">{a.agent_name}</Td>
                  <Td align="right">{fmtInt(a.calls)}</Td>
                  <Td align="right">{fmtUsd(a.cents)}</Td>
                  <Td align="right">{fmtUsd(a.calls ? a.cents / a.calls : null, { precise: true })}</Td>
                  <Td align="right">{fmtUsd(a.cost_per_minute_cents, { precise: true })}</Td>
                </tr>
              ))}
            </tbody>
          </Table>
        </Card>
      </div>
    </>
  );
}
