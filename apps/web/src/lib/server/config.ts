/**
 * Server-only dashboard configuration. Never import this from a Client Component:
 * it reads secrets (API tokens, session secret, operator password) from the environment.
 */

export type AuthMode = "local" | "password";

export interface ServerConfig {
  backendUrl: URL;
  authMode: AuthMode;
  adminToken: string | null;
  readToken: string | null;
  username: string;
  password: string | null;
  sessionSecret: string | null;
  sessionTtlSeconds: number;
  secureCookies: boolean;
  grafanaUrl: string | null;
}

export class ConfigError extends Error {}

const DEV_ADMIN_TOKEN = "local-dev-admin-token-change-me";

export function loadServerConfig(env: Record<string, string | undefined> = process.env): ServerConfig {
  const backend = env.BACKEND_URL ?? "http://127.0.0.1:8000";
  let backendUrl: URL;
  try {
    backendUrl = new URL(backend);
  } catch {
    throw new ConfigError("BACKEND_URL must be an absolute http(s) URL");
  }
  if (backendUrl.protocol !== "http:" && backendUrl.protocol !== "https:") {
    throw new ConfigError("BACKEND_URL must use http or https");
  }

  // Safe default: an operator must log in unless local mode is chosen explicitly.
  const rawMode = (env.DASHBOARD_AUTH_MODE ?? "password").toLowerCase();
  if (rawMode !== "local" && rawMode !== "password") {
    throw new ConfigError("DASHBOARD_AUTH_MODE must be 'local' or 'password'");
  }
  const authMode = rawMode as AuthMode;

  const adminToken = env.ADMIN_API_TOKEN?.trim() || null;
  const readToken = env.READ_API_TOKEN?.trim() || null;
  const password = env.DASHBOARD_PASSWORD ?? null;
  const sessionSecret = env.DASHBOARD_SESSION_SECRET ?? null;

  if (authMode === "password") {
    if (!password || password.length < 12) {
      throw new ConfigError("DASHBOARD_PASSWORD (at least 12 characters) is required in password mode");
    }
    if (!sessionSecret || sessionSecret.length < 32) {
      throw new ConfigError("DASHBOARD_SESSION_SECRET (at least 32 characters) is required in password mode");
    }
    if (adminToken === DEV_ADMIN_TOKEN) {
      throw new ConfigError("ADMIN_API_TOKEN still has the local development value");
    }
  }

  const ttl = Number(env.DASHBOARD_SESSION_TTL_SECONDS ?? 8 * 3600);
  return {
    backendUrl,
    authMode,
    adminToken,
    readToken,
    username: env.DASHBOARD_USERNAME?.trim() || "operator",
    password,
    sessionSecret,
    sessionTtlSeconds: Number.isFinite(ttl) && ttl >= 300 ? Math.floor(ttl) : 8 * 3600,
    secureCookies: (env.DASHBOARD_SECURE_COOKIES ?? (env.NODE_ENV === "production" ? "true" : "false")) === "true",
    grafanaUrl: env.GRAFANA_URL?.trim() || null,
  };
}

let cached: ServerConfig | null = null;

export function serverConfig(): ServerConfig {
  cached ??= loadServerConfig();
  return cached;
}
