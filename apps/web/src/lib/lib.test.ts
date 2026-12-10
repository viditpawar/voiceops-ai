import { describe, expect, it } from "vitest";
import { safeNext } from "@/app/login/login-form";
import { withQuery } from "./api";
import { fmtDuration, fmtMetric, fmtMs, fmtPct, fmtPctTick, fmtRelative, fmtUsd, humanize, NONE } from "./format";
import { parseRange, rangeStart } from "./range";
import { allZero, fillMinutes, lastFullMinute } from "./series";

describe("format", () => {
  it("renders missing values as an em dash", () => {
    expect(fmtPct(null)).toBe(NONE);
    expect(fmtMs(undefined)).toBe(NONE);
    expect(fmtUsd(Number.NaN)).toBe(NONE);
  });

  it("formats latency, duration and money", () => {
    expect(fmtMs(839.6)).toBe("840 ms");
    expect(fmtMs(1523.7)).toBe("1.52 s");
    expect(fmtDuration(207_151)).toBe("3m 27s");
    expect(fmtDuration(45_000)).toBe("45 s");
    expect(fmtUsd(7215.35)).toBe("$72.15");
    expect(fmtUsd(24.53, { precise: true })).toBe("$0.245");
  });

  it("formats percentages and axis ticks", () => {
    expect(fmtPct(0.9182)).toBe("91.8%");
    expect(fmtPctTick(0.95)).toBe("95%");
    expect(fmtPctTick(0.025)).toBe("2.5%");
  });

  it("formats metric values by metric kind", () => {
    expect(fmtMetric("call_failure_rate", 0.25)).toBe("25.0%");
    expect(fmtMetric("latency_p95_ms", 2000)).toBe("2.00 s");
    expect(fmtMetric("error_budget_burn_rate", 14.4)).toBe("14.40×");
    expect(fmtMetric("queue_backlog", 5577)).toBe("5,577");
  });

  it("formats relative time and identifiers", () => {
    const now = Date.parse("2026-12-10T12:00:00Z");
    expect(fmtRelative("2026-12-10T11:57:00Z", now)).toBe("3 min ago");
    expect(fmtRelative("2026-12-10T12:00:05Z", now)).toBe("in 5 s");
    expect(humanize("agent_hangup")).toBe("Agent hangup");
  });
});

describe("range", () => {
  it("falls back to 24h for unknown values", () => {
    expect(parseRange("7d")).toBe("7d");
    expect(parseRange("1y")).toBe("24h");
    expect(parseRange(null)).toBe("24h");
  });

  it("floors the start to the minute so cache keys are stable", () => {
    const a = rangeStart("1h", Date.parse("2026-12-10T12:00:10Z"));
    const b = rangeStart("1h", Date.parse("2026-12-10T12:00:50Z"));
    expect(a).toBe(b);
    expect(a).toBe("2026-12-10T11:00:00.000Z");
  });
});

describe("series", () => {
  const start = Date.parse("2026-12-10T12:00:00Z");
  const end = Date.parse("2026-12-10T12:03:30Z");

  it("fills missing minutes with zeros", () => {
    const rows = fillMinutes([{ minute: "2026-12-10T12:01:00Z", events: 7 }], "minute", ["events"], start, end);
    expect(rows.map((r) => r.events)).toEqual([0, 7, 0, 0]);
  });

  it("reads the last complete minute, not the last non-empty one", () => {
    const rows = [{ minute: "2026-12-10T11:40:00Z", events: 481 }];
    expect(lastFullMinute(rows, end)).toBe(0);
    expect(lastFullMinute([{ minute: "2026-12-10T12:02:00Z", events: 9 }], end)).toBe(9);
  });

  it("detects all-zero series", () => {
    expect(allZero([{ a: 0, b: 0 }], ["a", "b"])).toBe(true);
    expect(allZero([{ a: 0, b: 1 }], ["a", "b"])).toBe(false);
  });
});

describe("misc", () => {
  it("builds query strings without empty values", () => {
    expect(withQuery("calls", { page: 2, outcome: "", agent_id: null })).toBe("calls?page=2");
  });

  it("only redirects to same-site paths after login", () => {
    expect(safeNext("/incidents?status=open")).toBe("/incidents?status=open");
    expect(safeNext("//evil.example")).toBe("/");
    // Regression (engineering review): control characters are stripped by URL parsing,
    // which turned these into protocol-relative off-site URLs.
    expect(safeNext("/\t/evil.example")).toBe("/");
    expect(safeNext("/\n/evil.example/x")).toBe("/");
    expect(safeNext("/\\evil.example")).toBe("/");
    expect(safeNext("/calls/abc#timeline")).toBe("/calls/abc#timeline");
    expect(safeNext("/\\evil.example")).toBe("/");
    expect(safeNext("https://evil.example")).toBe("/");
    expect(safeNext(null)).toBe("/");
  });
});
