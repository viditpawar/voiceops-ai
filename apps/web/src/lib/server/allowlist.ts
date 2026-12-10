/**
 * The dashboard's backend proxy only forwards these method + path combinations.
 * The upstream URL is always `${BACKEND_URL}/api/v1/<matched path>`, so a caller can never
 * point the attached credential at another host or at an endpoint the UI does not use.
 */

export type Method = "GET" | "POST" | "PUT" | "PATCH";

export interface Route {
  method: Method;
  pattern: RegExp;
  /** Needs the admin token (mutations and DLQ inspection). */
  admin: boolean;
}

const ID = "[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}";

const r = (method: Method, path: string, admin = false): Route => ({
  method,
  pattern: new RegExp(`^${path}$`),
  admin,
});

export const ROUTES: readonly Route[] = [
  r("GET", "meta"),
  r("GET", "overview"),
  r("GET", "agents"),
  r("GET", "analytics/latency"),
  r("GET", "reliability"),
  r("GET", "costs"),
  r("GET", "processing/stats"),
  r("GET", "calls"),
  r("GET", `calls/${ID}`),
  r("GET", "incidents"),
  r("GET", `incidents/${ID}`),
  r("POST", `incidents/${ID}/acknowledge`, true),
  r("POST", `incidents/${ID}/resolve`, true),
  r("GET", "slos"),
  r("PUT", `slos/${ID}`, true),
  r("GET", "alert-rules"),
  r("PATCH", `alert-rules/${ID}`, true),
  r("GET", "settings/budget"),
  r("PUT", "settings/budget", true),
  r("GET", "dlq/messages", true),
  r("POST", "dlq/replay", true),
  r("GET", "simulations"),
  r("GET", "simulations/scenarios"),
  r("POST", "simulations", true),
  r("POST", "simulations/chaos/clear", true),
];

const SEGMENT = /^[A-Za-z0-9-]{1,64}$/;

/** Returns the matching route for already-decoded path segments, or null. */
export function matchRoute(method: string, segments: readonly string[]): Route | null {
  if (segments.length === 0 || segments.length > 4) return null;
  if (!segments.every((s) => SEGMENT.test(s))) return null;
  const path = segments.join("/");
  return ROUTES.find((route) => route.method === method && route.pattern.test(path)) ?? null;
}

/** True when the method is allowed for the path at all (to tell 405 from 404). */
export function pathKnown(segments: readonly string[]): boolean {
  if (!segments.every((s) => SEGMENT.test(s))) return false;
  const path = segments.join("/");
  return ROUTES.some((route) => route.pattern.test(path));
}

export function isSameOrigin(origin: string | null, host: string | null): boolean {
  if (!origin || !host) return false;
  try {
    return new URL(origin).host === host;
  } catch {
    return false;
  }
}
