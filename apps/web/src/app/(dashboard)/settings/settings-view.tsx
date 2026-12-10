"use client";

import { ExternalLink } from "lucide-react";
import { useState } from "react";
import { SeverityBadge } from "@/components/status";
import { Button, Card, ErrorState, Input, Loading, PageHeader, Select, Table, Td, Th } from "@/components/ui";
import { send } from "@/lib/api";
import { fmtMetric, fmtPct, humanize } from "@/lib/format";
import { useApi, useMeta, useSession } from "@/lib/hooks";
import type { AlertRule, Severity, SloConfig } from "@/lib/types";

const COMPARATOR: Record<AlertRule["comparator"], string> = { gt: ">", gte: "≥", lt: "<", lte: "≤" };

/** Thresholds for ratio metrics are edited as percentages. */
const isRatio = (metric: string) => metric.endsWith("_rate") && metric !== "error_budget_burn_rate";

function SloRow({ slo, onSaved }: { slo: SloConfig; onSaved: () => void }) {
  const [target, setTarget] = useState(String(+(slo.target * 100).toFixed(3)));
  const [threshold, setThreshold] = useState(slo.threshold_ms === null ? "" : String(slo.threshold_ms));
  const [windowDays, setWindowDays] = useState(String(slo.window_days));
  const [state, setState] = useState<{ busy: boolean; error: string | null }>({ busy: false, error: null });

  const save = async (patch: Record<string, unknown>) => {
    setState({ busy: true, error: null });
    try {
      await send("PUT", `slos/${slo.id}`, patch);
      setState({ busy: false, error: null });
      onSaved();
    } catch (err) {
      setState({ busy: false, error: err instanceof Error ? err.message : "Save failed" });
    }
  };
  const dirty =
    Number(target) / 100 !== slo.target ||
    Number(windowDays) !== slo.window_days ||
    (slo.threshold_ms !== null && Number(threshold) !== slo.threshold_ms);

  return (
    <tr>
      <Td className="pl-4 align-top">
        <div className="font-medium">{slo.name}</div>
        <div className="max-w-md text-xs text-ink-2">{slo.definition}</div>
        {state.error ? (
          <p role="alert" className="mt-1 text-xs text-critical">
            {state.error}
          </p>
        ) : null}
      </Td>
      <Td className="align-top">
        <label className="sr-only" htmlFor={`t-${slo.id}`}>
          Target percent
        </label>
        <Input id={`t-${slo.id}`} type="number" step="0.1" min={50.1} max={99.999} value={target} onChange={(e) => setTarget(e.target.value)} className="h-8 w-24" />
        <span className="ml-1 text-xs text-ink-2">%</span>
      </Td>
      <Td className="align-top">
        {slo.threshold_ms !== null ? (
          <>
            <label className="sr-only" htmlFor={`th-${slo.id}`}>
              Latency threshold in milliseconds
            </label>
            <Input id={`th-${slo.id}`} type="number" min={1} max={60000} value={threshold} onChange={(e) => setThreshold(e.target.value)} className="h-8 w-24" />
            <span className="ml-1 text-xs text-ink-2">ms</span>
          </>
        ) : (
          <span className="text-ink-3">—</span>
        )}
      </Td>
      <Td className="align-top">
        <label className="sr-only" htmlFor={`w-${slo.id}`}>
          Window in days
        </label>
        <Input id={`w-${slo.id}`} type="number" min={1} max={90} value={windowDays} onChange={(e) => setWindowDays(e.target.value)} className="h-8 w-20" />
        <span className="ml-1 text-xs text-ink-2">days</span>
      </Td>
      <Td className="align-top">
        <div className="flex gap-2">
          <Button
            size="sm"
            variant="primary"
            disabled={!dirty || state.busy}
            onClick={() =>
              save({
                target: Number(target) / 100,
                window_days: Number(windowDays),
                ...(slo.threshold_ms !== null ? { threshold_ms: Number(threshold) } : {}),
              })
            }
          >
            Save
          </Button>
          <Button size="sm" disabled={state.busy} onClick={() => save({ enabled: !slo.enabled })}>
            {slo.enabled ? "Disable" : "Enable"}
          </Button>
        </div>
      </Td>
    </tr>
  );
}

function RuleRow({ rule, onSaved }: { rule: AlertRule; onSaved: () => void }) {
  const ratio = isRatio(rule.metric);
  const [threshold, setThreshold] = useState(String(ratio ? +(rule.threshold * 100).toFixed(3) : rule.threshold));
  const [windowMin, setWindowMin] = useState(String(rule.window_minutes));
  const [severity, setSeverity] = useState<Severity>(rule.severity);
  const [state, setState] = useState<{ busy: boolean; error: string | null }>({ busy: false, error: null });
  const parsed = ratio ? Number(threshold) / 100 : Number(threshold);
  const dirty = parsed !== rule.threshold || Number(windowMin) !== rule.window_minutes || severity !== rule.severity;

  const save = async (patch: Record<string, unknown>) => {
    setState({ busy: true, error: null });
    try {
      await send("PATCH", `alert-rules/${rule.id}`, patch);
      setState({ busy: false, error: null });
      onSaved();
    } catch (err) {
      setState({ busy: false, error: err instanceof Error ? err.message : "Save failed" });
    }
  };

  return (
    <tr className={rule.enabled ? undefined : "opacity-60"}>
      <Td className="pl-4 align-top">
        <div className="font-medium">{rule.name}</div>
        <div className="text-xs text-ink-2">
          {humanize(rule.metric)} {COMPARATOR[rule.comparator]} {fmtMetric(rule.metric, rule.threshold)} ·{" "}
          {rule.scope === "per_agent" ? "per agent" : "global"} · min {rule.min_samples} samples · cooldown{" "}
          {rule.cooldown_minutes} min{rule.auto_resolve ? " · auto-resolves" : ""}
        </div>
        {state.error ? (
          <p role="alert" className="mt-1 text-xs text-critical">
            {state.error}
          </p>
        ) : null}
      </Td>
      <Td className="align-top">
        <label className="sr-only" htmlFor={`rt-${rule.id}`}>
          Threshold
        </label>
        <Input id={`rt-${rule.id}`} type="number" step="any" min={0} value={threshold} onChange={(e) => setThreshold(e.target.value)} className="h-8 w-24" />
        <span className="ml-1 text-xs text-ink-2">{ratio ? "%" : rule.metric.endsWith("_ms") ? "ms" : ""}</span>
      </Td>
      <Td className="align-top">
        <label className="sr-only" htmlFor={`rw-${rule.id}`}>
          Window in minutes
        </label>
        <Input id={`rw-${rule.id}`} type="number" min={1} max={1440} value={windowMin} onChange={(e) => setWindowMin(e.target.value)} className="h-8 w-20" />
        <span className="ml-1 text-xs text-ink-2">min</span>
      </Td>
      <Td className="align-top">
        <div className="flex items-center gap-2">
          <label className="sr-only" htmlFor={`rs-${rule.id}`}>
            Severity
          </label>
          <Select id={`rs-${rule.id}`} value={severity} onChange={(e) => setSeverity(e.target.value as Severity)} className="h-8">
            <option value="critical">Critical</option>
            <option value="high">High</option>
            <option value="medium">Medium</option>
            <option value="low">Low</option>
          </Select>
          <span className="hidden 2xl:inline">
            <SeverityBadge severity={rule.severity} />
          </span>
        </div>
      </Td>
      <Td className="align-top">
        <div className="flex gap-2">
          <Button
            size="sm"
            variant="primary"
            disabled={!dirty || state.busy || !Number.isFinite(parsed)}
            onClick={() => save({ threshold: parsed, window_minutes: Number(windowMin), severity })}
          >
            Save
          </Button>
          <Button size="sm" disabled={state.busy} onClick={() => save({ enabled: !rule.enabled })}>
            {rule.enabled ? "Disable" : "Enable"}
          </Button>
        </div>
      </Td>
    </tr>
  );
}

export function SettingsView() {
  const slos = useApi<{ items: SloConfig[] }>("slos", { refreshInterval: 0 });
  const rules = useApi<{ items: AlertRule[] }>("alert-rules", { refreshInterval: 0 });
  const { data: meta } = useMeta();
  const { data: session } = useSession();

  return (
    <>
      <PageHeader
        title="Settings"
        description="Service level objectives and alert rules. Changes are audited under your operator name and apply on the next evaluation cycle."
        actions={
          session?.grafana_url ? (
            <a href={session.grafana_url} target="_blank" rel="noreferrer" className="inline-flex items-center gap-1 text-sm text-accent hover:underline">
              Grafana <ExternalLink className="size-3.5" aria-hidden />
            </a>
          ) : null
        }
      />

      <Card title="Service level objectives" bodyClassName="p-0 pb-2">
        {slos.error ? (
          <div className="p-4">
            <ErrorState error={slos.error} retry={() => slos.mutate()} />
          </div>
        ) : !slos.data ? (
          <div className="px-4">
            <Loading />
          </div>
        ) : (
          <Table>
            <thead>
              <tr>
                <Th className="pl-4">Objective</Th>
                <Th>Target</Th>
                <Th>Threshold</Th>
                <Th>Window</Th>
                <Th />
              </tr>
            </thead>
            <tbody>
              {slos.data.items.map((s) => (
                <SloRow key={`${s.id}-${s.target}-${s.threshold_ms}-${s.window_days}-${s.enabled}`} slo={s} onSaved={() => slos.mutate()} />
              ))}
            </tbody>
          </Table>
        )}
      </Card>

      <Card title="Alert rules" subtitle="Evaluated every 30 seconds by the worker" className="mt-4" bodyClassName="p-0 pb-2">
        {rules.error ? (
          <div className="p-4">
            <ErrorState error={rules.error} retry={() => rules.mutate()} />
          </div>
        ) : !rules.data ? (
          <div className="px-4">
            <Loading />
          </div>
        ) : (
          <Table>
            <thead>
              <tr>
                <Th className="pl-4">Rule</Th>
                <Th>Threshold</Th>
                <Th>Window</Th>
                <Th>Severity</Th>
                <Th />
              </tr>
            </thead>
            <tbody>
              {rules.data.items.map((r) => (
                <RuleRow
                  key={`${r.id}-${r.threshold}-${r.window_minutes}-${r.severity}-${r.enabled}`}
                  rule={r}
                  onSaved={() => rules.mutate()}
                />
              ))}
            </tbody>
          </Table>
        )}
      </Card>

      <Card title="Environment" className="mt-4">
        <dl className="grid grid-cols-1 gap-3 text-sm sm:grid-cols-4">
          <div>
            <dt className="text-xs text-ink-2">Environment</dt>
            <dd className="text-ink">{meta?.app_env ?? "—"}</dd>
          </div>
          <div>
            <dt className="text-xs text-ink-2">Enabled providers</dt>
            <dd className="text-ink">{meta?.providers.join(", ") ?? "—"}</dd>
          </div>
          <div>
            <dt className="text-xs text-ink-2">Synthetic share of calls</dt>
            <dd className="text-ink">{meta && meta.data.calls ? fmtPct(meta.data.synthetic_calls / meta.data.calls, 0) : "—"}</dd>
          </div>
          <div>
            <dt className="text-xs text-ink-2">Dashboard access</dt>
            <dd className="text-ink">{session ? (session.mode === "local" ? "Local mode (no login)" : `Signed in as ${session.operator}`) : "—"}</dd>
          </div>
        </dl>
      </Card>
    </>
  );
}
