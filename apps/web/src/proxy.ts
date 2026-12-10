import { type NextRequest, NextResponse } from "next/server";
import { SESSION_COOKIE, verifySessionToken } from "@/lib/server/session";

/**
 * Optimistic page guard for password mode: send signed-out visitors to /login.
 * The real authorization check is in the /api/backend route handler.
 */
export function proxy(request: NextRequest) {
  if ((process.env.DASHBOARD_AUTH_MODE ?? "password").toLowerCase() !== "password") return NextResponse.next();
  const secret = process.env.DASHBOARD_SESSION_SECRET ?? "";
  if (secret && verifySessionToken(request.cookies.get(SESSION_COOKIE)?.value, secret)) return NextResponse.next();
  const url = request.nextUrl.clone();
  const next = request.nextUrl.pathname + request.nextUrl.search;
  url.pathname = "/login";
  url.search = next && next !== "/" ? `?next=${encodeURIComponent(next)}` : "";
  return NextResponse.redirect(url);
}

export const config = {
  // Pages only: API routes do their own checks, and static assets and the login page stay public.
  matcher: ["/((?!api/|_next/|login|favicon.ico|robots.txt).*)"],
};
