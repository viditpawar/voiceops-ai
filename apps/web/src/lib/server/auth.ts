import type { NextRequest } from "next/server";
import type { ServerConfig } from "./config";
import { SESSION_COOKIE, verifySessionToken } from "./session";

export interface Operator {
  /** Audit name sent to the backend as X-Actor. */
  name: string;
  mode: ServerConfig["authMode"];
}

export const LOCAL_OPERATOR = "local-operator";

/** Resolves the operator for a request, or null if the request is not authenticated. */
export function currentOperator(request: NextRequest, cfg: ServerConfig): Operator | null {
  if (cfg.authMode === "local") return { name: LOCAL_OPERATOR, mode: "local" };
  const session = verifySessionToken(request.cookies.get(SESSION_COOKIE)?.value, cfg.sessionSecret ?? "");
  return session ? { name: `dashboard:${session.u}`, mode: "password" } : null;
}
