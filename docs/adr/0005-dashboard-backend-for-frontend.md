# 0005. Dashboard talks to the API only through a server-side proxy

**Status:** Accepted

## Context

The dashboard needs read access and some admin actions: acknowledging and resolving
incidents, editing SLOs and rules, replaying the DLQ, running simulations. Calling the
API from the browser would put a bearer token in JavaScript, need CORS, and expose the
API publicly.

## Decision

- A Next.js route handler (`/api/backend/[...path]`) is the only path to the API. It
  forwards a fixed **allowlist** of method + path pairs, adds the read or admin token
  server-side, and sets `X-Actor` to the logged-in operator.
- It also requires a valid session, same-origin JSON for mutations, size limits, and
  refuses upstream redirects.
- Login is a username and password from the environment, with an HMAC-signed
  `HttpOnly; SameSite=Strict` session cookie. `local` mode (no login) exists for the
  one-command Compose demo and is shown as a badge.
- In AWS the API is reached privately over ECS Service Connect. Only `/webhooks/*` is
  routed publicly.

## Consequences

- No token ever reaches the browser. The CSP can restrict `connect-src` to `'self'`, and
  the API needs no public route or permissive CORS.
- A new API endpoint must also be added to the allowlist. That is deliberate friction.
- There is a single shared operator credential: no per-user accounts, MFA or SSO.
  Production should put the dashboard behind an identity-aware proxy. The login rate
  limiter is per process.
