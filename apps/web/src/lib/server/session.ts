import { createHash, createHmac, timingSafeEqual } from "node:crypto";

/**
 * Stateless operator session: base64url(JSON payload) + "." + base64url(HMAC-SHA256).
 * Stored in an HttpOnly, SameSite=Strict cookie; never readable by page scripts.
 */

export const SESSION_COOKIE = "voiceops_session";

export interface SessionPayload {
  u: string; // operator name, used as the audit actor
  exp: number; // unix seconds
}

function b64url(buf: Buffer): string {
  return buf.toString("base64url");
}

function sign(data: string, secret: string): string {
  return b64url(createHmac("sha256", secret).update(data).digest());
}

export function createSessionToken(user: string, secret: string, ttlSeconds: number, now = Date.now()): string {
  const payload: SessionPayload = { u: user, exp: Math.floor(now / 1000) + ttlSeconds };
  const data = b64url(Buffer.from(JSON.stringify(payload)));
  return `${data}.${sign(data, secret)}`;
}

export function verifySessionToken(
  token: string | undefined | null,
  secret: string,
  now = Date.now(),
): SessionPayload | null {
  if (!token || token.length > 1024) return null;
  const dot = token.indexOf(".");
  if (dot <= 0 || dot !== token.lastIndexOf(".")) return null;
  const data = token.slice(0, dot);
  const mac = Buffer.from(token.slice(dot + 1), "base64url");
  const expected = Buffer.from(sign(data, secret), "base64url");
  if (mac.length !== expected.length || !timingSafeEqual(mac, expected)) return null;
  try {
    const payload = JSON.parse(Buffer.from(data, "base64url").toString("utf8")) as SessionPayload;
    if (typeof payload.u !== "string" || typeof payload.exp !== "number") return null;
    if (payload.exp <= Math.floor(now / 1000)) return null;
    return payload;
  } catch {
    return null;
  }
}

/** Constant-time comparison of two secrets of any length (hashing equalizes length). */
export function safeEqual(a: string, b: string): boolean {
  const ha = createHash("sha256").update(a).digest();
  const hb = createHash("sha256").update(b).digest();
  return timingSafeEqual(ha, hb);
}

/**
 * Login attempt limiter. In-memory, so per instance and reset on restart; front it with the
 * load balancer's rate limiting in a multi-instance deployment (see docs/threat-model.md).
 */
export class LoginLimiter {
  private attempts = new Map<string, number[]>();
  constructor(
    private readonly max = 5,
    private readonly windowMs = 5 * 60_000,
  ) {}

  allow(key: string, now = Date.now()): boolean {
    const recent = (this.attempts.get(key) ?? []).filter((t) => now - t < this.windowMs);
    if (recent.length >= this.max) {
      this.attempts.set(key, recent);
      return false;
    }
    recent.push(now);
    this.attempts.set(key, recent);
    if (this.attempts.size > 10_000) this.attempts.clear();
    return true;
  }

  reset(key: string): void {
    this.attempts.delete(key);
  }
}
