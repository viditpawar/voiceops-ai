"use client";

import { FlaskConical, Play, ShieldOff, Zap } from "lucide-react";
import { useState } from "react";
import { Badge } from "@/components/status";
import { Button, Card, EmptyState, ErrorState, Input, Loading, PageHeader, Table, Td, Th } from "@/components/ui";
import { send } from "@/lib/api";
import { fmtDateTime, fmtDuration, humanize } from "@/lib/format";
import { useApi, useMeta } from "@/lib/hooks";
import type { Scenario, SimulationRun } from "@/lib/types";

const CATEGORY_LABEL: Record<string, string> = {
  traffic: "Traffic",
  delivery: "Webhook delivery",
  quality: "Call quality",
  processing: "Processing faults",
  infrastructure: "Infrastructure",
};

function RunStatus({ status }: { status: string }) {
  if (status === "completed") return <Badge tone="good" icon={null}>Completed</Badge>;
  if (status === "failed") return <Badge tone="critical" icon={null}>Failed</Badge>;
  if (status === "running") return <Badge tone="warning" icon={null}>Running</Badge>;
  return <Badge tone="neutral" icon={null}>{humanize(status)}</Badge>;
}

function summarize(result: Record<string, unknown> | null): string {
  if (!result) return "—";
  const parts: string[] = [];
  for (const [k, v] of Object.entries(result)) {
    if (typeof v === "number" || typeof v === "string" || typeof v === "boolean") parts.push(`${humanize(k)}: ${v}`);
    if (parts.length >= 4) break;
  }
  return parts.join(" · ") || "—";
}

function ScenarioCard({ s, disabled, onRun }: { s: Scenario; disabled: boolean; onRun: (s: Scenario, params: Record<string, number>) => Promise<void> }) {
  const [values, setValues] = useState<Record<string, string>>(() =>
    Object.fromEntries(s.params.map((p) => [p.name, String(p.default)])),
  );
  const [busy, setBusy] = useState(false);
  const invalid = s.params.some((p) => {
    const v = Number(values[p.name]);
    return !Number.isFinite(v) || v < p.min || v > p.max || (p.type === "int" && !Number.isInteger(v));
  });
  const run = async () => {
    setBusy(true);
    try {
      await onRun(s, Object.fromEntries(s.params.map((p) => [p.name, Number(values[p.name])])));
    } finally {
      setBusy(false);
    }
  };
  return (
    <div className="flex flex-col rounded-md border border-border p-3">
      <div className="text-sm font-medium text-ink">{s.title}</div>
      <p className="mt-0.5 text-xs text-ink-2">{s.description}</p>
      <div className="mt-3 grid grid-cols-2 gap-2">
        {s.params.map((p) => (
          <div key={p.name}>
            <label htmlFor={`${s.key}-${p.name}`} className="block text-xs text-ink-2">
              {humanize(p.name)}
            </label>
            <Input
              id={`${s.key}-${p.name}`}
              type="number"
              min={p.min}
              max={p.max}
              step={p.type === "int" ? 1 : "any"}
              value={values[p.name]}
              onChange={(e) => setValues((v) => ({ ...v, [p.name]: e.target.value }))}
              className="mt-0.5 h-8 w-full"
              title={`${p.min}–${p.max}`}
            />
          </div>
        ))}
      </div>
      <div className="mt-3 flex justify-end">
        <Button size="sm" variant="primary" onClick={run} disabled={disabled || busy || invalid}>
          <Play className="size-3.5" aria-hidden /> {busy ? "Starting…" : "Run"}
        </Button>
      </div>
    </div>
  );
}

export function SimulationsView() {
  const { data: meta } = useMeta();
  const enabled = meta?.simulation_enabled ?? true;
  const scenarios = useApi<{ items: Scenario[] }>(enabled ? "simulations/scenarios" : null, { refreshInterval: 0 });
  const runs = useApi<{ items: SimulationRun[]; chaos: Record<string, string | number> }>(enabled ? "simulations" : null, {
    refreshInterval: (latest) => (latest?.items.some((r) => r.status === "running" || r.status === "pending") ? 2_000 : 10_000),
  });
  const [message, setMessage] = useState<{ tone: "ok" | "error"; text: string } | null>(null);

  if (meta && !meta.simulation_enabled) {
    return (
      <>
        <PageHeader title="Simulation lab" />
        <Card>
          <EmptyState title="Simulation is disabled in this environment">
            The lab is off by default in production so synthetic traffic and fault injection cannot affect real
            data. Enable it only in local, test or staging environments with SIMULATION_ENABLED=true.
          </EmptyState>
        </Card>
      </>
    );
  }

  const running = runs.data?.items.some((r) => r.status === "running" || r.status === "pending") ?? false;
  const chaos = runs.data?.chaos ?? {};
  const chaosActive = Object.keys(chaos).length > 0;

  const start = async (s: Scenario, params: Record<string, number>) => {
    setMessage(null);
    try {
      await send("POST", "simulations", { scenario: s.key, params });
      setMessage({ tone: "ok", text: `Started “${s.title}”. Watch the Overview and Event processing pages.` });
      await runs.mutate();
    } catch (err) {
      setMessage({ tone: "error", text: err instanceof Error ? err.message : "Could not start the scenario" });
    }
  };

  const clearChaos = async () => {
    try {
      await send("POST", "simulations/chaos/clear", {});
      await runs.mutate();
      setMessage({ tone: "ok", text: "All fault-injection windows ended." });
    } catch (err) {
      setMessage({ tone: "error", text: err instanceof Error ? err.message : "Could not clear chaos" });
    }
  };

  const grouped = new Map<string, Scenario[]>();
  for (const s of scenarios.data?.items ?? []) grouped.set(s.category, [...(grouped.get(s.category) ?? []), s]);

  return (
    <>
      <PageHeader
        title="Simulation lab"
        description="Generate synthetic traffic and inject failures to watch detection and recovery end to end. Synthetic calls go through the real webhook gateway, queue and workers, and are labelled as synthetic everywhere."
      />

      {chaosActive ? (
        <div role="status" className="mb-4 flex flex-wrap items-center justify-between gap-3 rounded-lg border border-serious bg-serious-bg p-3 text-sm">
          <div className="flex items-center gap-2 text-ink">
            <Zap className="size-4 text-serious" aria-hidden />
            <span>
              Fault injection active:{" "}
              {Object.entries(chaos)
                .map(([k, v]) => `${humanize(k)} ${k.endsWith("until") ? fmtDateTime(String(v)) : v}`)
                .join(" · ")}
            </span>
          </div>
          <Button size="sm" variant="danger" onClick={clearChaos}>
            <ShieldOff className="size-3.5" aria-hidden /> End now
          </Button>
        </div>
      ) : null}

      {message ? (
        <p role={message.tone === "error" ? "alert" : "status"} className={message.tone === "error" ? "mb-4 text-sm text-critical" : "mb-4 text-sm text-ink-2"}>
          {message.text}
        </p>
      ) : null}

      {scenarios.error ? (
        <ErrorState error={scenarios.error} retry={() => scenarios.mutate()} />
      ) : !scenarios.data ? (
        <Loading />
      ) : (
        <div className="space-y-4">
          {[...grouped.entries()].map(([category, items]) => (
            <Card key={category} title={CATEGORY_LABEL[category] ?? humanize(category)}>
              <div className="grid grid-cols-1 gap-3 md:grid-cols-2 2xl:grid-cols-4">
                {items.map((s) => (
                  <ScenarioCard key={s.key} s={s} disabled={running} onRun={start} />
                ))}
              </div>
            </Card>
          ))}
        </div>
      )}

      <Card
        title="Runs"
        subtitle={running ? "One scenario runs at a time; wait for the current run to finish." : "Most recent first"}
        className="mt-4"
        bodyClassName="p-0 pb-2"
      >
        {runs.data?.items.length ? (
          <Table>
            <thead>
              <tr>
                <Th className="pl-4">Started</Th>
                <Th>Scenario</Th>
                <Th>Status</Th>
                <Th>Parameters</Th>
                <Th>Result</Th>
                <Th align="right">Took</Th>
                <Th>By</Th>
              </tr>
            </thead>
            <tbody>
              {runs.data.items.map((r) => (
                <tr key={r.id}>
                  <Td className="pl-4 whitespace-nowrap">{fmtDateTime(r.created_at)}</Td>
                  <Td className="whitespace-nowrap">
                    <span className="inline-flex items-center gap-1.5">
                      <FlaskConical className="size-3.5 text-ink-3" aria-hidden />
                      {r.title}
                    </span>
                  </Td>
                  <Td>
                    <RunStatus status={r.status} />
                  </Td>
                  <Td className="text-xs text-ink-2">
                    {Object.entries(r.params)
                      .map(([k, v]) => `${humanize(k)} ${v}`)
                      .join(" · ")}
                  </Td>
                  <Td className="text-xs text-ink-2">{r.error ?? summarize(r.result)}</Td>
                  <Td align="right">
                    {r.finished_at ? fmtDuration(new Date(r.finished_at).getTime() - new Date(r.created_at).getTime()) : "—"}
                  </Td>
                  <Td className="text-ink-2">{r.requested_by}</Td>
                </tr>
              ))}
            </tbody>
          </Table>
        ) : (
          <EmptyState title="No runs yet">Pick a scenario above to start one.</EmptyState>
        )}
      </Card>
    </>
  );
}
