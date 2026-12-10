import { type NextRequest, NextResponse } from "next/server";
import { readBodyLimited } from "@/lib/server/body";
import { isSameOrigin, matchRoute, pathKnown } from "@/lib/server/allowlist";
import { currentOperator } from "@/lib/server/auth";
import { ConfigError, serverConfig } from "@/lib/server/config";

/**
 * Backend-for-frontend proxy. The browser never sees an API token: this handler checks the
 * operator session, allows only the endpoints the dashboard uses, requires same-origin for
 * mutations, attaches the server-side token, and forwards to a fixed upstream origin.
 */

const MAX_BODY_BYTES = 64 * 1024;
const MAX_QUERY_LENGTH = 2048;
const UPSTREAM_TIMEOUT_MS = 15_000;

function error(status: number, code: string, message: string): NextResponse {
  return NextResponse.json({ error: { code, message } }, { status, headers: { "Cache-Control": "no-store" } });
}

async function handle(request: NextRequest, ctx: RouteContext<"/api/backend/[...path]">): Promise<Response> {
  let cfg;
  try {
    cfg = serverConfig();
  } catch (e) {
    const message = e instanceof ConfigError ? e.message : "Dashboard misconfigured";
    return error(500, "dashboard_misconfigured", message);
  }

  const operator = currentOperator(request, cfg);
  if (!operator) return error(401, "unauthenticated", "Sign in to the dashboard");

  const { path } = await ctx.params;
  const route = matchRoute(request.method, path);
  if (!route) {
    return pathKnown(path)
      ? error(405, "method_not_allowed", "Method not allowed for this endpoint")
      : error(404, "not_found", "Unknown dashboard endpoint");
  }

  const mutating = request.method !== "GET";
  if (mutating && !isSameOrigin(request.headers.get("origin"), request.headers.get("host"))) {
    return error(403, "cross_origin", "Cross-origin requests are not allowed");
  }

  const token = route.admin || mutating ? cfg.adminToken : (cfg.readToken ?? cfg.adminToken);
  if (route.admin && !token) {
    return error(503, "admin_unavailable", "This dashboard has no admin credential configured");
  }

  const search = request.nextUrl.search;
  if (search.length > MAX_QUERY_LENGTH) return error(414, "query_too_long", "Query string too long");

  const headers = new Headers({ Accept: "application/json" });
  if (token) headers.set("Authorization", `Bearer ${token}`);
  headers.set("X-Actor", operator.name);
  const correlation = request.headers.get("x-correlation-id");
  if (correlation && /^[A-Za-z0-9._-]{1,64}$/.test(correlation)) headers.set("X-Correlation-ID", correlation);

  let body: string | undefined;
  if (mutating) {
    const type = request.headers.get("content-type") ?? "";
    if (!type.startsWith("application/json")) {
      return error(415, "unsupported_media_type", "Expected application/json");
    }
    const text = await readBodyLimited(request, MAX_BODY_BYTES);
    if (text === null) return error(413, "payload_too_large", "Request body too large");
    body = text;
    headers.set("Content-Type", "application/json");
  }

  const upstreamUrl = new URL(`/api/v1/${path.join("/")}${search}`, cfg.backendUrl);
  if (upstreamUrl.origin !== cfg.backendUrl.origin) return error(400, "bad_path", "Invalid path");

  let upstream: Response;
  try {
    upstream = await fetch(upstreamUrl, {
      method: request.method,
      headers,
      body,
      redirect: "error",
      cache: "no-store",
      signal: AbortSignal.timeout(UPSTREAM_TIMEOUT_MS),
    });
  } catch {
    return error(502, "backend_unreachable", "The VoiceOps API is unreachable");
  }

  const text = await upstream.text();
  const out = new Headers({
    "Content-Type": upstream.headers.get("content-type") ?? "application/json",
    "Cache-Control": "no-store",
  });
  const cid = upstream.headers.get("x-correlation-id");
  if (cid) out.set("X-Correlation-ID", cid);
  return new Response(text, { status: upstream.status, headers: out });
}

export const GET = handle;
export const POST = handle;
export const PUT = handle;
export const PATCH = handle;
