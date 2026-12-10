import { type NextRequest, NextResponse } from "next/server";
import { readBodyLimited } from "@/lib/server/body";
import { isSameOrigin } from "@/lib/server/allowlist";
import { currentOperator } from "@/lib/server/auth";
import { ConfigError, serverConfig } from "@/lib/server/config";
import { createSessionToken, LoginLimiter, SESSION_COOKIE, safeEqual } from "@/lib/server/session";

const limiter = new LoginLimiter();
const MAX_LOGIN_BYTES = 4 * 1024;

function json(body: unknown, status = 200): NextResponse {
  return NextResponse.json(body, { status, headers: { "Cache-Control": "no-store" } });
}

function config() {
  try {
    return { cfg: serverConfig(), problem: null };
  } catch (e) {
    return { cfg: null, problem: e instanceof ConfigError ? e.message : "Dashboard misconfigured" };
  }
}

/** Who am I, and how is this dashboard configured (non-secret fields only). */
export async function GET(request: NextRequest) {
  const { cfg, problem } = config();
  if (!cfg) return json({ error: { code: "dashboard_misconfigured", message: problem } }, 500);
  const op = currentOperator(request, cfg);
  return json({
    mode: cfg.authMode,
    authenticated: op !== null,
    operator: op?.name ?? null,
    grafana_url: op ? cfg.grafanaUrl : null,
  });
}

/** Log in (password mode only). */
export async function POST(request: NextRequest) {
  const { cfg, problem } = config();
  if (!cfg) return json({ error: { code: "dashboard_misconfigured", message: problem } }, 500);
  if (!isSameOrigin(request.headers.get("origin"), request.headers.get("host"))) {
    return json({ error: { code: "cross_origin", message: "Cross-origin requests are not allowed" } }, 403);
  }
  if (cfg.authMode !== "password") {
    return json({ error: { code: "not_applicable", message: "This dashboard runs in local mode" } }, 400);
  }
  // The load balancer appends the client address, so the last entry is the one it vouches for.
  const ip = request.headers.get("x-forwarded-for")?.split(",").at(-1)?.trim() || "unknown";
  if (!limiter.allow(ip)) {
    return json({ error: { code: "rate_limited", message: "Too many attempts; try again in a few minutes" } }, 429);
  }
  const raw = await readBodyLimited(request, MAX_LOGIN_BYTES);
  if (raw === null) return json({ error: { code: "payload_too_large", message: "Request body too large" } }, 413);
  let body: { username?: unknown; password?: unknown };
  try {
    body = JSON.parse(raw);
  } catch {
    return json({ error: { code: "invalid_body", message: "Expected JSON" } }, 400);
  }
  const username = typeof body.username === "string" ? body.username : "";
  const password = typeof body.password === "string" ? body.password : "";
  // Both comparisons always run, so response time doesn't reveal whether the username was right.
  const userOk = safeEqual(username, cfg.username);
  const passwordOk = safeEqual(password, cfg.password ?? "");
  const ok = userOk && passwordOk;
  if (!ok) return json({ error: { code: "invalid_credentials", message: "Invalid username or password" } }, 401);

  limiter.reset(ip);
  const res = json({ authenticated: true, operator: `dashboard:${cfg.username}` });
  res.cookies.set(SESSION_COOKIE, createSessionToken(cfg.username, cfg.sessionSecret ?? "", cfg.sessionTtlSeconds), {
    httpOnly: true,
    sameSite: "strict",
    secure: cfg.secureCookies,
    path: "/",
    maxAge: cfg.sessionTtlSeconds,
  });
  return res;
}

/** Log out. */
export async function DELETE(request: NextRequest) {
  if (!isSameOrigin(request.headers.get("origin"), request.headers.get("host"))) {
    return json({ error: { code: "cross_origin", message: "Cross-origin requests are not allowed" } }, 403);
  }
  const res = json({ authenticated: false });
  res.cookies.set(SESSION_COOKIE, "", { httpOnly: true, sameSite: "strict", path: "/", maxAge: 0 });
  return res;
}
