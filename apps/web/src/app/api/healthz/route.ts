/** Liveness for the container healthcheck: the Next.js server is serving requests. */
export function GET() {
  return Response.json({ status: "ok" }, { headers: { "Cache-Control": "no-store" } });
}
