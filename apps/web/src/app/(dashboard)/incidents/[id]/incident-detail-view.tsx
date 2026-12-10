"use client";

import { ArrowLeft, CheckCircle2, Eye } from "lucide-react";
import Link from "next/link";
import { useParams } from "next/navigation";
import { type FormEvent, useState } from "react";
import { IncidentStatusBadge, SeverityBadge } from "@/components/status";
import { Button, Card, ErrorState, KeyValue, Loading, PageHeader, Table, Td, Th } from "@/components/ui";
import { ApiError, send } from "@/lib/api";
import { fmtDateTime, fmtDuration, fmtMetric, humanize } from "@/lib/format";
import { useApi } from "@/lib/hooks";
import type { IncidentDetail } from "@/lib/types";

function relatedCallsHref(i: IncidentDetail): string | null {
  if (!["call_failure_rate", "latency_p95_ms"].includes(i.metric)) return null;
  const q = new URLSearchParams({ range: "24h" });
  if (i.agent_id) q.set("agent", i.agent_id);
  if (i.metric === "call_failure_rate") q.set("outcome", "failed");
  else q.set("sort", "latency");
  return `/calls?${q}`;
}

export function IncidentDetailView() {
  const { id } = useParams<{ id: string }>();
  const { data: inc, error, mutate } = useApi<IncidentDetail>(`incidents/${id}`);
  const [note, setNote] = useState("");
  const [busy, setBusy] = useState<"ack" | "resolve" | null>(null);
  const [actionError, setActionError] = useState<string | null>(null);

  const back = (
    <Link href="/incidents" className="mb-3 inline-flex items-center gap-1 text-sm text-ink-2 hover:text-ink">
      <ArrowLeft className="size-4" aria-hidden /> Incidents
    </Link>
  );
  if (error && !inc) {
    return (
      <>
        {back}
        {error instanceof ApiError && error.status === 404 ? (
          <PageHeader title="Incident not found" />
        ) : (
          <ErrorState error={error} retry={() => mutate()} />
        )}
      </>
    );
  }
  if (!inc) return <Loading />;

  const act = async (kind: "ack" | "resolve", e?: FormEvent) => {
    e?.preventDefault();
    setBusy(kind);
    setActionError(null);
    try {
      if (kind === "ack") await send("POST", `incidents/${inc.id}/acknowledge`, note.trim() ? { note: note.trim() } : {});
      else await send("POST", `incidents/${inc.id}/resolve`, { note: note.trim() });
      setNote("");
      await mutate();
    } catch (err) {
      setActionError(err instanceof Error ? err.message : "Action failed");
    } finally {
      setBusy(null);
    }
  };

  const related = relatedCallsHref(inc);

  return (
    <>
      {back}
      <PageHeader
        title={inc.title}
        description={
          <span className="flex flex-wrap items-center gap-2">
            <SeverityBadge severity={inc.severity} />
            <IncidentStatusBadge status={inc.status} />
            <span>
              {inc.agent_name ? `Agent: ${inc.agent_name}` : "Global"} · opened {fmtDateTime(inc.opened_at)} · {fmtDuration(inc.duration_seconds * 1000)}
            </span>
          </span>
        }
      />

      <div className="grid grid-cols-1 gap-4 xl:grid-cols-3">
        <div className="space-y-4 xl:col-span-2">
          <Card title="What happened">
            <KeyValue
              items={[
                ["Rule", inc.rule_name ?? inc.rule_key ?? "—"],
                ["Metric", humanize(inc.metric)],
                ["Threshold", fmtMetric(inc.metric, inc.threshold)],
                ["Value when opened", fmtMetric(inc.metric, inc.trigger_value)],
                ["Peak value", fmtMetric(inc.metric, inc.peak_value)],
                ["Latest value", fmtMetric(inc.metric, inc.last_value)],
                ["Acknowledged", inc.acknowledged_at ? `${fmtDateTime(inc.acknowledged_at)} by ${inc.acknowledged_by}` : "—"],
                ["Resolved", inc.resolved_at ? `${fmtDateTime(inc.resolved_at)} by ${inc.resolved_by}` : "—"],
                ["Resolution note", inc.resolution_note ?? "—"],
              ]}
            />
            {related ? (
              <Link href={related} className="mt-4 inline-block text-sm text-accent hover:underline">
                View affected calls →
              </Link>
            ) : null}
          </Card>

          <Card title="Timeline" bodyClassName="p-0 pb-2">
            <Table>
              <thead>
                <tr>
                  <Th className="pl-4">When</Th>
                  <Th>Event</Th>
                  <Th>Actor</Th>
                  <Th>Details</Th>
                </tr>
              </thead>
              <tbody>
                {inc.timeline.map((t, i) => (
                  <tr key={`${t.created_at}-${i}`}>
                    <Td className="pl-4 whitespace-nowrap">{fmtDateTime(t.created_at)}</Td>
                    <Td className="whitespace-nowrap">{humanize(t.kind)}</Td>
                    <Td className="whitespace-nowrap text-ink-2">{t.actor ?? "—"}</Td>
                    <Td className="text-ink-2">{t.message ?? "—"}</Td>
                  </tr>
                ))}
              </tbody>
            </Table>
          </Card>
        </div>

        <div className="space-y-4">
          {inc.status !== "resolved" ? (
            <Card title="Respond">
              <form onSubmit={(e) => act("resolve", e)} className="space-y-3">
                <label htmlFor="note" className="block text-xs text-ink-2">
                  Note (required to resolve)
                </label>
                <textarea
                  id="note"
                  value={note}
                  onChange={(e) => setNote(e.target.value)}
                  maxLength={2000}
                  rows={3}
                  className="w-full rounded-md border border-border bg-surface p-2 text-sm text-ink"
                  placeholder="What did you find? What did you change?"
                />
                <div className="flex flex-wrap gap-2">
                  {inc.status === "open" ? (
                    <Button onClick={() => act("ack")} disabled={busy !== null}>
                      <Eye className="size-4" aria-hidden /> {busy === "ack" ? "Acknowledging…" : "Acknowledge"}
                    </Button>
                  ) : null}
                  <Button type="submit" variant="primary" disabled={busy !== null || !note.trim()}>
                    <CheckCircle2 className="size-4" aria-hidden /> {busy === "resolve" ? "Resolving…" : "Resolve"}
                  </Button>
                </div>
                {actionError ? (
                  <p role="alert" className="text-sm text-critical">
                    {actionError}
                  </p>
                ) : null}
                <p className="text-xs text-ink-2">
                  Actions are recorded in the timeline under your operator name. If the condition is still breaching
                  after you resolve, the evaluator opens a new incident after the rule&apos;s cooldown.
                </p>
              </form>
            </Card>
          ) : null}

          <Card title="Investigation steps">
            {inc.investigation_steps.length ? (
              <ol className="list-decimal space-y-2 pl-5 text-sm text-ink">
                {inc.investigation_steps.map((s) => (
                  <li key={s}>{s}</li>
                ))}
              </ol>
            ) : (
              <p className="text-sm text-ink-2">No runbook steps configured for this rule.</p>
            )}
          </Card>

          <Card title="Notifications" bodyClassName="p-0 pb-2">
            {inc.notifications.length ? (
              <Table>
                <thead>
                  <tr>
                    <Th className="pl-4">Channel</Th>
                    <Th>Kind</Th>
                    <Th>Status</Th>
                    <Th align="right">Tries</Th>
                  </tr>
                </thead>
                <tbody>
                  {inc.notifications.map((n) => (
                    <tr key={`${n.channel}-${n.kind}`}>
                      <Td className="pl-4">{n.channel}</Td>
                      <Td>{n.kind}</Td>
                      <Td><span title={n.error ?? undefined}>{humanize(n.status)}</span></Td>
                      <Td align="right">{n.attempts}</Td>
                    </tr>
                  ))}
                </tbody>
              </Table>
            ) : (
              <p className="p-4 text-sm text-ink-2">No notifications sent.</p>
            )}
          </Card>
        </div>
      </div>
    </>
  );
}
