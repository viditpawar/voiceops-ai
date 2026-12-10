/** Helpers that make time series honest: missing buckets are zeros, not interpolated gaps. */

const MINUTE = 60_000;

/**
 * Returns one row per minute from `start` to `end` (inclusive, floored to the minute), taking
 * rows from `rows` by their `key` timestamp and filling the rest with zeros for `fields`.
 */
export function fillMinutes<T extends Record<string, unknown>>(
  rows: readonly T[],
  key: keyof T & string,
  fields: readonly string[],
  start: number,
  end: number,
): T[] {
  const byMinute = new Map<number, T>();
  for (const r of rows) {
    const t = Date.parse(String(r[key]));
    if (!Number.isNaN(t)) byMinute.set(Math.floor(t / MINUTE) * MINUTE, r);
  }
  const out: T[] = [];
  const first = Math.floor(start / MINUTE) * MINUTE;
  const last = Math.floor(end / MINUTE) * MINUTE;
  for (let t = first; t <= last; t += MINUTE) {
    const hit = byMinute.get(t);
    if (hit) out.push(hit);
    else {
      const row: Record<string, unknown> = { [key]: new Date(t).toISOString() };
      for (const f of fields) row[f] = 0;
      out.push(row as T);
    }
  }
  return out;
}

/** Events in the most recent complete minute (0 when that minute had none). */
export function lastFullMinute(rows: readonly { minute: string; events: number }[], now = Date.now()): number {
  const target = Math.floor(now / MINUTE) * MINUTE - MINUTE;
  const hit = rows.find((r) => Math.floor(Date.parse(r.minute) / MINUTE) * MINUTE === target);
  return hit?.events ?? 0;
}

/** True when every value of every field is zero or missing. */
export function allZero(rows: readonly Record<string, unknown>[], fields: readonly string[]): boolean {
  return rows.every((r) => fields.every((f) => !r[f]));
}
