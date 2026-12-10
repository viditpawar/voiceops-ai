"use client";

import { usePathname, useRouter, useSearchParams } from "next/navigation";

/** Global dashboard filters live in the URL so views are shareable: ?range=7d&agent=<uuid>. */

export const RANGES = [
  { key: "1h", label: "Last hour", ms: 3_600_000 },
  { key: "24h", label: "Last 24 hours", ms: 86_400_000 },
  { key: "7d", label: "Last 7 days", ms: 7 * 86_400_000 },
  { key: "14d", label: "Last 14 days", ms: 14 * 86_400_000 },
  { key: "30d", label: "Last 30 days", ms: 30 * 86_400_000 },
] as const;

export type RangeKey = (typeof RANGES)[number]["key"];
export const DEFAULT_RANGE: RangeKey = "24h";

export function parseRange(v: string | null): RangeKey {
  return RANGES.some((r) => r.key === v) ? (v as RangeKey) : DEFAULT_RANGE;
}

/** Start of the window, floored to the minute so SWR keys stay stable within a minute. */
export function rangeStart(key: RangeKey, now = Date.now()): string {
  const ms = RANGES.find((r) => r.key === key)!.ms;
  const floored = Math.floor(now / 60_000) * 60_000;
  return new Date(floored - ms).toISOString();
}

const UUID = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;

export function useFilters() {
  const params = useSearchParams();
  const router = useRouter();
  const pathname = usePathname();
  const range = parseRange(params.get("range"));
  const agentParam = params.get("agent");
  const agent = agentParam && UUID.test(agentParam) ? agentParam : null;

  /** Applies several URL param changes at once; any change other than `page` resets paging. */
  const setParams = (updates: Record<string, string | null>) => {
    const next = new URLSearchParams(params.toString());
    for (const [key, value] of Object.entries(updates)) {
      if (value) next.set(key, value);
      else next.delete(key);
    }
    if (!("page" in updates)) next.delete("page");
    const s = next.toString();
    router.replace(s ? `${pathname}?${s}` : pathname, { scroll: false });
  };
  const setParam = (key: string, value: string | null) => setParams({ [key]: value });

  // Floored to the minute, so SWR keys (strings) change at most once a minute.
  const query = { from: rangeStart(range), agent_id: agent };
  return { range, agent, query, params, setParam, setParams };
}
