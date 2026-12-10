"use client";

import { ArrowDown, ArrowUp, ChevronLeft, ChevronRight, Search } from "lucide-react";
import Link from "next/link";
import { type FormEvent, useState } from "react";
import { OutcomeBadge } from "@/components/status";
import { Button, Card, EmptyState, ErrorState, Input, Loading, Mono, PageHeader, Select, Table, Td, Th } from "@/components/ui";
import { withQuery } from "@/lib/api";
import { fmtDateTime, fmtDuration, fmtInt, fmtMs, fmtUsd, humanize } from "@/lib/format";
import { useApi } from "@/lib/hooks";
import { useFilters } from "@/lib/range";
import type { CallRow, Paged } from "@/lib/types";

const OUTCOMES = ["successful", "unsuccessful", "failed", "not_connected", "in_progress"] as const;
const STATUSES = ["registered", "ongoing", "ended", "not_connected", "error"] as const;
type SortKey = "call_time" | "duration" | "latency";

function SortHeader({
  k,
  sort,
  order,
  onSort,
  children,
}: {
  k: SortKey;
  sort: SortKey;
  order: "asc" | "desc";
  onSort: (k: SortKey) => void;
  children: string;
}) {
  return (
    <button
      type="button"
      onClick={() => onSort(k)}
      className="inline-flex items-center gap-1 hover:text-ink"
      aria-label={`Sort by ${children}`}
    >
      {children}
      {sort === k ? (
        order === "desc" ? (
          <ArrowDown className="size-3" aria-hidden />
        ) : (
          <ArrowUp className="size-3" aria-hidden />
        )
      ) : null}
    </button>
  );
}

export function CallsView() {
  const { query, params, setParam, setParams } = useFilters();
  const outcome = params.get("outcome") ?? "";
  const status = params.get("status") ?? "";
  const search = params.get("q") ?? "";
  const sort = (["call_time", "duration", "latency"].includes(params.get("sort") ?? "") ? params.get("sort") : "call_time") as SortKey;
  const order = params.get("order") === "asc" ? "asc" : "desc";
  const page = Math.max(1, Number(params.get("page") ?? 1) || 1);
  const [draft, setDraft] = useState(search);

  const { data, error, mutate, isValidating } = useApi<Paged<CallRow>>(
    withQuery("calls", { ...query, outcome, status, search, sort, order, page, page_size: 25 }),
  );

  const submit = (e: FormEvent) => {
    e.preventDefault();
    setParam("q", draft.trim() || null);
  };

  const sortBy = (key: SortKey) =>
    setParams(sort === key ? { order: order === "desc" ? "asc" : "desc" } : { sort: key, order: "desc" });

  return (
    <>
      <PageHeader
        title="Calls"
        description="Search call history by call ID, correlation ID or end reason. Call contents (transcripts, recordings, phone numbers) are never stored."
      />
      <Card bodyClassName="p-0">
        <div className="flex flex-wrap items-center gap-2 border-b border-border p-3">
          <form onSubmit={submit} className="flex flex-1 items-center gap-2" role="search">
            <label htmlFor="call-search" className="sr-only">
              Search calls
            </label>
            <div className="relative min-w-56 flex-1">
              <Search className="pointer-events-none absolute top-2.5 left-2.5 size-4 text-ink-3" aria-hidden />
              <Input
                id="call-search"
                value={draft}
                onChange={(e) => setDraft(e.target.value)}
                placeholder="Call ID, correlation ID or end reason"
                className="w-full pl-8"
                maxLength={128}
              />
            </div>
            <Button type="submit">Search</Button>
          </form>
          <label htmlFor="outcome" className="sr-only">
            Outcome
          </label>
          <Select id="outcome" value={outcome} onChange={(e) => setParam("outcome", e.target.value || null)}>
            <option value="">All outcomes</option>
            {OUTCOMES.map((o) => (
              <option key={o} value={o}>
                {humanize(o)}
              </option>
            ))}
          </Select>
          <label htmlFor="status" className="sr-only">
            Status
          </label>
          <Select id="status" value={status} onChange={(e) => setParam("status", e.target.value || null)}>
            <option value="">All statuses</option>
            {STATUSES.map((s) => (
              <option key={s} value={s}>
                {humanize(s)}
              </option>
            ))}
          </Select>
        </div>

        {error && !data ? (
          <div className="p-4">
            <ErrorState error={error} retry={() => mutate()} />
          </div>
        ) : !data ? (
          <div className="px-4">
            <Loading />
          </div>
        ) : data.items.length === 0 ? (
          <EmptyState title="No calls match">Try a wider time range or clear the filters.</EmptyState>
        ) : (
          <Table className={isValidating ? "opacity-90" : undefined}>
            <thead>
              <tr>
                <Th className="pl-4">
                  <SortHeader k="call_time" sort={sort} order={order} onSort={sortBy}>Time</SortHeader>
                </Th>
                <Th>Agent</Th>
                <Th>Outcome</Th>
                <Th>End reason</Th>
                <Th align="right">
                  <SortHeader k="duration" sort={sort} order={order} onSort={sortBy}>Duration</SortHeader>
                </Th>
                <Th align="right">
                  <SortHeader k="latency" sort={sort} order={order} onSort={sortBy}>p95 latency</SortHeader>
                </Th>
                <Th align="right">Cost</Th>
                <Th>Call ID</Th>
              </tr>
            </thead>
            <tbody>
              {data.items.map((c) => (
                <tr key={c.id} className="hover:bg-surface-2">
                  <Td className="pl-4 whitespace-nowrap">
                    <Link href={`/calls/${c.id}`} className="font-medium hover:underline">
                      {fmtDateTime(c.call_time)}
                    </Link>
                  </Td>
                  <Td className="whitespace-nowrap">{c.agent_name ?? "—"}</Td>
                  <Td>
                    <OutcomeBadge outcome={c.outcome} />
                  </Td>
                  <Td className="whitespace-nowrap text-ink-2">{humanize(c.disconnection_reason)}</Td>
                  <Td align="right">{fmtDuration(c.duration_ms)}</Td>
                  <Td align="right">{fmtMs(c.latency_p95_ms)}</Td>
                  <Td align="right">
                    {fmtUsd(c.cost_cents, { precise: true })}
                    {c.cost_source === "estimated" ? <span className="text-ink-3" title="Estimated from pricing">*</span> : null}
                  </Td>
                  <Td>
                    <Mono className="text-ink-2">{c.external_call_id.length > 22 ? `${c.external_call_id.slice(0, 22)}…` : c.external_call_id}</Mono>
                  </Td>
                </tr>
              ))}
            </tbody>
          </Table>
        )}

        {data && data.total > 0 ? (
          <div className="flex flex-wrap items-center justify-between gap-2 px-4 py-3 text-xs text-ink-2">
            <span>
              {fmtInt((data.page - 1) * data.page_size + 1)}–{fmtInt(Math.min(data.total, data.page * data.page_size))} of{" "}
              {fmtInt(data.total)} calls · * estimated cost
            </span>
            <div className="flex items-center gap-1">
              <Button size="sm" disabled={page <= 1} onClick={() => setParam("page", String(page - 1))} aria-label="Previous page">
                <ChevronLeft className="size-4" aria-hidden />
              </Button>
              <span className="px-2 tabular">
                Page {page} of {data.pages ?? 1}
              </span>
              <Button
                size="sm"
                disabled={page >= (data.pages ?? 1)}
                onClick={() => setParam("page", String(page + 1))}
                aria-label="Next page"
              >
                <ChevronRight className="size-4" aria-hidden />
              </Button>
            </div>
          </div>
        ) : null}
      </Card>
    </>
  );
}
