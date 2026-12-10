"use client";

import { ChevronLeft, ChevronRight } from "lucide-react";
import Link from "next/link";
import { IncidentStatusBadge, SeverityBadge } from "@/components/status";
import { Button, Card, EmptyState, ErrorState, Loading, PageHeader, Segmented, Select, Table, Td, Th } from "@/components/ui";
import { withQuery } from "@/lib/api";
import { fmtDateTime, fmtDuration, fmtInt, fmtMetric, fmtRelative } from "@/lib/format";
import { useApi } from "@/lib/hooks";
import { useFilters } from "@/lib/range";
import type { IncidentList } from "@/lib/types";

const STATUS = [
  { value: "active", label: "Active" },
  { value: "open", label: "Open" },
  { value: "acknowledged", label: "Acknowledged" },
  { value: "resolved", label: "Resolved" },
  { value: "all", label: "All" },
] as const;
type StatusFilter = (typeof STATUS)[number]["value"];

export function IncidentsView() {
  const { params, setParam } = useFilters();
  const raw = params.get("status");
  const status: StatusFilter = STATUS.some((s) => s.value === raw) ? (raw as StatusFilter) : "active";
  const severity = params.get("severity") ?? "";
  const page = Math.max(1, Number(params.get("page") ?? 1) || 1);
  const { data, error, mutate } = useApi<IncidentList>(
    withQuery("incidents", { status: status === "all" ? null : status, severity, page, page_size: 25 }),
  );
  const pages = data ? Math.max(1, Math.ceil(data.total / data.page_size)) : 1;

  return (
    <>
      <PageHeader
        title="Incidents"
        description="Opened automatically when an alert rule breaches its threshold for long enough; resolved automatically when the condition clears, or by an operator."
        actions={
          <>
            <Segmented label="Status" value={status} options={[...STATUS]} onChange={(v) => setParam("status", v === "active" ? null : v)} />
            <label htmlFor="severity" className="sr-only">
              Severity
            </label>
            <Select id="severity" value={severity} onChange={(e) => setParam("severity", e.target.value || null)}>
              <option value="">All severities</option>
              <option value="critical">Critical</option>
              <option value="high">High</option>
              <option value="medium">Medium</option>
              <option value="low">Low</option>
            </Select>
          </>
        }
      />
      <Card bodyClassName="p-0">
        {error && !data ? (
          <div className="p-4">
            <ErrorState error={error} retry={() => mutate()} />
          </div>
        ) : !data ? (
          <div className="px-4">
            <Loading />
          </div>
        ) : data.items.length === 0 ? (
          <EmptyState title={status === "active" ? "No active incidents" : "No incidents match"}>
            {status === "active" ? "All alert rules are within their thresholds." : "Try another filter."}
          </EmptyState>
        ) : (
          <Table>
            <thead>
              <tr>
                <Th className="pl-4">Severity</Th>
                <Th>Incident</Th>
                <Th>Status</Th>
                <Th align="right">Trigger</Th>
                <Th align="right">Peak</Th>
                <Th>Opened</Th>
                <Th align="right">Duration</Th>
              </tr>
            </thead>
            <tbody>
              {data.items.map((i) => (
                <tr key={i.id} className="hover:bg-surface-2">
                  <Td className="pl-4">
                    <SeverityBadge severity={i.severity} />
                  </Td>
                  <Td>
                    <Link href={`/incidents/${i.id}`} className="font-medium hover:underline">
                      {i.title}
                    </Link>
                    <div className="text-xs text-ink-2">
                      {i.agent_name ? `Agent: ${i.agent_name}` : "Global"} · threshold {fmtMetric(i.metric, i.threshold)}
                    </div>
                  </Td>
                  <Td>
                    <IncidentStatusBadge status={i.status} />
                  </Td>
                  <Td align="right">{fmtMetric(i.metric, i.trigger_value)}</Td>
                  <Td align="right">{fmtMetric(i.metric, i.peak_value)}</Td>
                  <Td className="whitespace-nowrap">
                    <span title={fmtDateTime(i.opened_at)}>{fmtRelative(i.opened_at)}</span>
                  </Td>
                  <Td align="right">{fmtDuration(i.duration_seconds * 1000)}</Td>
                </tr>
              ))}
            </tbody>
          </Table>
        )}
        {data && data.total > data.page_size ? (
          <div className="flex items-center justify-between px-4 py-3 text-xs text-ink-2">
            <span>{fmtInt(data.total)} incidents</span>
            <div className="flex items-center gap-1">
              <Button size="sm" disabled={page <= 1} onClick={() => setParam("page", String(page - 1))} aria-label="Previous page">
                <ChevronLeft className="size-4" aria-hidden />
              </Button>
              <span className="px-2 tabular">
                Page {page} of {pages}
              </span>
              <Button size="sm" disabled={page >= pages} onClick={() => setParam("page", String(page + 1))} aria-label="Next page">
                <ChevronRight className="size-4" aria-hidden />
              </Button>
            </div>
          </div>
        ) : null}
      </Card>
    </>
  );
}
