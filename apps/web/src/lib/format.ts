/** Display formatting. Every function accepts null/undefined and returns an em dash for "no data". */

export const NONE = "—";

type N = number | null | undefined;

const isNum = (v: N): v is number => typeof v === "number" && Number.isFinite(v);

export function fmtInt(v: N): string {
  return isNum(v) ? Math.round(v).toLocaleString("en-US") : NONE;
}

export function fmtCompact(v: N): string {
  if (!isNum(v)) return NONE;
  return new Intl.NumberFormat("en-US", { notation: "compact", maximumFractionDigits: 1 }).format(v);
}

/** 0.9182 -> "91.8%" */
export function fmtPct(v: N, digits = 1): string {
  return isNum(v) ? `${(v * 100).toFixed(digits)}%` : NONE;
}

/** Milliseconds as a latency: "840 ms", "1.52 s". */
export function fmtMs(v: N): string {
  if (!isNum(v)) return NONE;
  if (Math.abs(v) < 1000) return `${Math.round(v)} ms`;
  return `${(v / 1000).toFixed(2)} s`;
}

/** Milliseconds as a duration: "45 s", "3m 27s", "2h 05m". */
export function fmtDuration(ms: N): string {
  if (!isNum(ms)) return NONE;
  const s = Math.round(ms / 1000);
  if (s < 60) return `${s} s`;
  const m = Math.floor(s / 60);
  if (m < 60) return `${m}m ${String(s % 60).padStart(2, "0")}s`;
  const h = Math.floor(m / 60);
  if (h < 48) return `${h}h ${String(m % 60).padStart(2, "0")}m`;
  return `${Math.floor(h / 24)}d ${h % 24}h`;
}

/** Cents as USD: "$72.15"; sub-dollar amounts keep cent precision ("$0.245"). */
export function fmtUsd(cents: N, opts: { precise?: boolean } = {}): string {
  if (!isNum(cents)) return NONE;
  const dollars = cents / 100;
  const digits = opts.precise && Math.abs(dollars) < 1 ? 3 : 2;
  return dollars.toLocaleString("en-US", {
    style: "currency",
    currency: "USD",
    minimumFractionDigits: digits,
    maximumFractionDigits: digits,
  });
}

/** Axis tick for a ratio: whole percents, one decimal only where the value needs it. */
export function fmtPctTick(v: N): string {
  if (!isNum(v)) return NONE;
  const pct = v * 100;
  return `${Number.isInteger(Math.round(pct * 10) / 10) ? pct.toFixed(0) : pct.toFixed(1)}%`;
}

export function fmtRate(v: N, digits = 2): string {
  return isNum(v) ? `${v.toFixed(digits)}×` : NONE;
}

export function fmtDateTime(iso: string | null | undefined): string {
  if (!iso) return NONE;
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return NONE;
  return d.toLocaleString("en-US", {
    month: "short",
    day: "numeric",
    hour: "2-digit",
    minute: "2-digit",
    second: "2-digit",
    hour12: false,
  });
}

export function fmtDay(iso: string | null | undefined): string {
  if (!iso) return NONE;
  const d = new Date(iso);
  return Number.isNaN(d.getTime()) ? NONE : d.toLocaleDateString("en-US", { month: "short", day: "numeric", timeZone: "UTC" });
}

/** Axis tick for a time bucket: hours for hourly buckets, dates for daily. */
export function fmtBucket(iso: string, bucket: "hour" | "day" | "minute"): string {
  const d = new Date(iso);
  if (bucket === "day") return d.toLocaleDateString("en-US", { month: "short", day: "numeric", timeZone: "UTC" });
  return d.toLocaleTimeString("en-US", { hour: "2-digit", minute: "2-digit", hour12: false });
}

/** "3 min ago", "2 h ago", "in 5 s". */
export function fmtRelative(iso: string | null | undefined, now = Date.now()): string {
  if (!iso) return NONE;
  const t = new Date(iso).getTime();
  if (Number.isNaN(t)) return NONE;
  const diff = Math.round((t - now) / 1000);
  const abs = Math.abs(diff);
  const [value, unit] =
    abs < 60 ? [abs, "s"] : abs < 3600 ? [Math.floor(abs / 60), "min"] : abs < 86400 ? [Math.floor(abs / 3600), "h"] : [Math.floor(abs / 86400), "d"];
  return diff <= 0 ? `${value} ${unit} ago` : `in ${value} ${unit}`;
}

/** "agent_hangup" -> "Agent hangup" */
export function humanize(v: string | null | undefined): string {
  if (!v) return NONE;
  const s = v.replace(/[_.-]+/g, " ").trim();
  return s.charAt(0).toUpperCase() + s.slice(1);
}

/** Formats a metric value by the alert-rule metric it belongs to. */
export function fmtMetric(metric: string, v: N): string {
  if (!isNum(v)) return NONE;
  if (metric.endsWith("_rate") && metric !== "error_budget_burn_rate") return fmtPct(v);
  if (metric === "error_budget_burn_rate") return fmtRate(v);
  if (metric.endsWith("_ratio")) return fmtPct(v, 0);
  if (metric.endsWith("_ms")) return fmtMs(v);
  return fmtInt(v);
}
