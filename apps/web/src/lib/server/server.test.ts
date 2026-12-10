// @vitest-environment node
import { describe, expect, it } from "vitest";
import { isSameOrigin, matchRoute, pathKnown } from "./allowlist";
import { ConfigError, loadServerConfig } from "./config";
import { createSessionToken, LoginLimiter, safeEqual, verifySessionToken } from "./session";

const ID = "0242876c-5308-4964-b2cf-0dda9eace865";
const SECRET = "x".repeat(40);

describe("allowlist", () => {
  it("allows the dashboard's read endpoints", () => {
    expect(matchRoute("GET", ["overview"])).toMatchObject({ admin: false });
    expect(matchRoute("GET", ["calls", ID])).not.toBeNull();
    expect(matchRoute("GET", ["analytics", "latency"])).not.toBeNull();
  });

  it("marks mutations and DLQ inspection as admin", () => {
    expect(matchRoute("POST", ["incidents", ID, "resolve"])?.admin).toBe(true);
    expect(matchRoute("POST", ["dlq", "replay"])?.admin).toBe(true);
    expect(matchRoute("GET", ["dlq", "messages"])?.admin).toBe(true);
  });

  it("rejects unknown paths, wrong methods and traversal", () => {
    expect(matchRoute("GET", ["healthz"])).toBeNull();
    expect(matchRoute("GET", ["metrics"])).toBeNull();
    expect(matchRoute("DELETE", ["incidents", ID])).toBeNull();
    expect(matchRoute("POST", ["overview"])).toBeNull();
    expect(matchRoute("GET", ["..", "healthz"])).toBeNull();
    expect(matchRoute("GET", ["calls", "not-a-uuid"])).toBeNull();
    expect(matchRoute("GET", ["calls", `${ID}?x=1`])).toBeNull();
    expect(matchRoute("GET", [])).toBeNull();
    expect(matchRoute("GET", ["a", "b", "c", "d", "e"])).toBeNull();
  });

  it("distinguishes method-not-allowed from not-found", () => {
    expect(pathKnown(["overview"])).toBe(true);
    expect(pathKnown(["webhooks", "generic"])).toBe(false);
  });

  it("checks same-origin by host", () => {
    expect(isSameOrigin("http://localhost:3000", "localhost:3000")).toBe(true);
    expect(isSameOrigin("http://evil.example", "localhost:3000")).toBe(false);
    expect(isSameOrigin(null, "localhost:3000")).toBe(false);
    expect(isSameOrigin("not a url", "localhost:3000")).toBe(false);
  });
});

describe("session tokens", () => {
  it("round-trips and expires", () => {
    const now = 1_700_000_000_000;
    const token = createSessionToken("alice", SECRET, 3600, now);
    expect(verifySessionToken(token, SECRET, now)).toMatchObject({ u: "alice" });
    expect(verifySessionToken(token, SECRET, now + 3601_000)).toBeNull();
  });

  it("rejects tampering and the wrong secret", () => {
    const token = createSessionToken("alice", SECRET, 3600);
    const [data, mac] = token.split(".");
    const forged = Buffer.from(JSON.stringify({ u: "admin", exp: 9_999_999_999 })).toString("base64url");
    expect(verifySessionToken(`${forged}.${mac}`, SECRET)).toBeNull();
    expect(verifySessionToken(`${data}.${mac}x`, SECRET)).toBeNull();
    expect(verifySessionToken(token, "y".repeat(40))).toBeNull();
    expect(verifySessionToken("garbage", SECRET)).toBeNull();
    expect(verifySessionToken(undefined, SECRET)).toBeNull();
  });

  it("compares secrets of different lengths safely", () => {
    expect(safeEqual("abc", "abc")).toBe(true);
    expect(safeEqual("abc", "abcd")).toBe(false);
  });

  it("limits login attempts per key", () => {
    const limiter = new LoginLimiter(2, 1000);
    expect(limiter.allow("ip", 0)).toBe(true);
    expect(limiter.allow("ip", 1)).toBe(true);
    expect(limiter.allow("ip", 2)).toBe(false);
    expect(limiter.allow("other", 2)).toBe(true);
    expect(limiter.allow("ip", 1500)).toBe(true);
  });
});

describe("server config", () => {
  const password = {
    DASHBOARD_AUTH_MODE: "password",
    DASHBOARD_PASSWORD: "correct horse battery",
    DASHBOARD_SESSION_SECRET: SECRET,
    ADMIN_API_TOKEN: "a".repeat(40),
  };

  it("defaults to password mode and requires its secrets", () => {
    expect(() => loadServerConfig({})).toThrow(ConfigError);
    expect(loadServerConfig(password).authMode).toBe("password");
  });

  it("refuses the development admin token in password mode", () => {
    expect(() => loadServerConfig({ ...password, ADMIN_API_TOKEN: "local-dev-admin-token-change-me" })).toThrow(/development/);
  });

  it("accepts explicit local mode", () => {
    const cfg = loadServerConfig({ DASHBOARD_AUTH_MODE: "local", ADMIN_API_TOKEN: "t" });
    expect(cfg.authMode).toBe("local");
    expect(cfg.backendUrl.origin).toBe("http://127.0.0.1:8000");
  });

  it("validates the backend URL and mode", () => {
    expect(() => loadServerConfig({ DASHBOARD_AUTH_MODE: "local", BACKEND_URL: "ftp://x" })).toThrow(ConfigError);
    expect(() => loadServerConfig({ DASHBOARD_AUTH_MODE: "none" })).toThrow(ConfigError);
  });

  it("uses secure cookies in production by default", () => {
    expect(loadServerConfig({ ...password, NODE_ENV: "production" }).secureCookies).toBe(true);
    expect(loadServerConfig({ ...password, NODE_ENV: "development" }).secureCookies).toBe(false);
  });
});

describe("readBodyLimited", () => {
  const req = (body: string, headers: Record<string, string> = {}) =>
    new Request("http://x/", { method: "POST", body, headers });

  it("returns the body when within the limit", async () => {
    const { readBodyLimited } = await import("./body");
    expect(await readBodyLimited(req('{"a":1}'), 64)).toBe('{"a":1}');
  });

  it("rejects by declared length before reading", async () => {
    const { readBodyLimited } = await import("./body");
    expect(await readBodyLimited(req("x", { "content-length": "100000" }), 64)).toBeNull();
  });

  it("rejects while streaming when the declared length is absent or wrong", async () => {
    const { readBodyLimited } = await import("./body");
    expect(await readBodyLimited(req("y".repeat(200)), 64)).toBeNull();
  });
});
