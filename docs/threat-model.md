# Threat model

Scope: the gateway, worker, API and dashboard as built in this repository, deployed either
with Docker Compose (local) or with the reference Terraform on AWS. This is an engineering
threat model for a portfolio project. It is not a compliance assessment, and VoiceOps AI
claims no certification (SOC 2, HIPAA or any other).

## Assets

| Asset | Why it matters |
|---|---|
| Webhook signing secrets, provider API keys | Anyone holding them can forge call events and poison analytics, SLOs and incidents. |
| Admin API token | Can change SLOs and alert rules, acknowledge and resolve incidents, replay the DLQ, and start simulations. |
| Dashboard password and session secret | Grant operator access through the dashboard. |
| Call metadata (ids, timings, outcomes, latency, cost) | Operational data. Not personal data by design, but it still reveals business volume. |
| Personal data in provider payloads (transcripts, recordings, phone numbers) | Must **never** be stored. See below. |
| Availability of ingestion | Lost events mean wrong SLOs and missed incidents. |

## Trust boundaries

```mermaid
flowchart LR
    I((Internet))
    subgraph Public
      ALB[Load balancer / TLS]
    end
    subgraph Private subnets
      GW[API: /webhooks/*]
      WEB[Dashboard + BFF proxy]
      API[API: /api/v1/*]
      W[Worker]
      DB[(PostgreSQL)]
      Q[(SQS + DLQ)]
    end
    I -- signed webhooks --> ALB --> GW
    I -- operator browser --> ALB --> WEB
    WEB -- bearer token, Service Connect --> API
    GW --> Q --> W --> DB
    API --> DB
    API --> Q
```

1. **Internet → gateway.** The caller is untrusted until its signature verifies.
2. **Internet → dashboard.** The caller is untrusted until it logs in. The browser never
   receives an API token.
3. **Dashboard → API.** Trusted, inside the VPC. The dashboard holds the tokens and
   forwards only allow-listed routes.
4. **Services → AWS.** Each task role has least privilege. Secrets come from Secrets
   Manager at task start.

## Threats and mitigations

### Spoofing

| Threat | Mitigation | Code |
|---|---|---|
| Forged webhooks | HMAC-SHA256 over the raw body with a timestamp. Constant-time compare (`hmac.compare_digest`). Requests outside a 5-minute window are rejected (`stale_signature`). Unknown or disabled providers get `404`. | `providers/generic.py`, `providers/retell.py` |
| Replay of a captured webhook | Within the 5-minute window a replay is accepted, but the dedup key makes it a no-op (`duplicate`). Outside the window it is rejected. | `UNIQUE(provider, dedup_key)` |
| Spoofed source IP to pass the optional provider IP allowlist | Behind a load balancer only the **last** `X-Forwarded-For` entry is used, because that is the one the load balancer appends. *Found during the documentation review and fixed: the code originally used the first entry, which the client controls.* | `api/routes/webhooks.py:client_ip` + tests |
| Calling admin endpoints | Bearer admin token compared in constant time. Production startup refuses the development token or any token under 32 characters. | `api/deps.py`, `config.py` |
| Dashboard login brute force | Password of at least 12 characters (Terraform generates 48). 5 attempts per 5 minutes per client address. Constant-time compare via SHA-256 digests. | `apps/web/src/lib/server/session.ts` |
| Session forgery | HMAC-signed cookie `{user, exp}` with a secret of at least 32 characters, verified in constant time. `HttpOnly`, `SameSite=Strict`, `Secure` when served over HTTPS, 8-hour lifetime. | `session.ts`, `api/session/route.ts` |

### Tampering

| Threat | Mitigation |
|---|---|
| Malformed or hostile payloads | 256 KiB body cap, enforced on the declared length and while streaming. JSON only (`415` otherwise). Strict Pydantic schemas: the generic format forbids unknown fields. Validation errors never echo input values. |
| SQL injection | SQLAlchemy ORM and bound parameters only. No string-built SQL from request data. |
| Cross-site request forgery against the dashboard | Mutations through the BFF require an `Origin` header matching the dashboard host, `application/json` and a `SameSite=Strict` session. |
| Path or route smuggling through the BFF | The proxy forwards only routes on a method + path allowlist. Segments must match `[A-Za-z0-9-]{1,64}`, encoded separators are rejected (`..%2F` gives 404), upstream redirects are refused, and the query string is capped at 2 KiB. |
| Forged fault injection | Simulation directives are honoured only from the synthetic provider and only when simulation is enabled. Simulation is off by default in production. |
| Tampering with infrastructure state | Terraform state contains no secret values (ephemeral resources and write-only arguments). Use a remote backend with encryption and locking. |

### Repudiation

- Every admin action records an actor. The dashboard sends `X-Actor: dashboard:<user>`
  (or `local-operator` in local mode). Incident timelines, SLO and rule changes, and DLQ
  replays (`replay_runs.requested_by`) store it.
- *Residual risk:* `X-Actor` is asserted by whoever holds the admin token. It is reliable
  only when the dashboard is the only admin client, so keep the token out of scripts or
  give scripts a distinct actor name.
- Correlation IDs link a webhook, its queue message, the worker's processing and the
  stored event.

### Information disclosure

| Threat | Mitigation |
|---|---|
| Storing personal data from providers | Adapters read allow-listed fields only. Transcripts, recordings, phone numbers, metadata and dynamic variables are dropped before enqueue. The generic format has no field for them. |
| Personal data in logs | JSON logs pass through a redaction filter for phone numbers, email addresses and secret-looking keys. *The phone pattern was tightened after it was found masking parts of hex dedup keys, UUIDs and dates*; tests now pin both behaviours. |
| Tokens reaching the browser | The browser talks only to the dashboard's own origin. The BFF attaches tokens server-side. The CSP limits `connect-src` to `'self'`. |
| Read endpoints exposed | The API is not routed publicly unless `expose_public_api = true`. Terraform always sets a read token, so reads need a bearer token even then. *Added during this review: the deployment originally left reads open.* |
| Secrets in the repository | `.env.example` holds placeholders only. CI runs gitleaks over the full history; the three reviewed false positives are pinned by fingerprint in `.gitleaksignore`. |
| Credentials in stored errors | A failed Slack delivery is recorded as `slack: HTTP <status>` or the exception class only, because the webhook URL is itself a credential and notification errors are readable by any read-token holder. *Found by the independent review.* |
| Plain-HTTP login in production | Terraform refuses to plan `environment = "production"` without a certificate and a domain name; HTTP then redirects to HTTPS and session cookies are `Secure`. *Found by the independent review: production previously defaulted to HTTP.* |
| Database password in state or images | RDS manages the master password in Secrets Manager. The application reads it at connect time (60 s cache, refreshed on an authentication failure), so rotation needs no restart and no password is in Terraform state, task definitions or images. |
| Verbose errors | One error envelope (`code`, `message`, `correlation_id`). No stack traces in responses. `/docs` and `/metrics` are not routed by the load balancer. |
| Clickjacking, MIME sniffing, referrer leaks | Dashboard: CSP `frame-ancestors 'none'`, `X-Frame-Options: DENY`, `nosniff`, `Referrer-Policy: no-referrer`. API: same baseline headers plus `Cache-Control: no-store`. |

### Denial of service

| Threat | Mitigation | Residual |
|---|---|---|
| Webhook floods | Signature verification happens before any queue or database work. Body cap. Gateway is stateless and scales on CPU. | No per-sender rate limit in the application. Use AWS WAF rate rules on the ALB if needed. The gateway was measured saturating at about 300 req/s per process ([performance.md](performance.md)). |
| Database outage turning into retry storms | Circuit breaker pauses consumption. Retries use jittered backoff. | — |
| Poison messages blocking the queue | Permanent errors are dead-lettered on the first attempt. | — |
| Expensive dashboard queries | Time-range-bounded, indexed queries; call list page size capped at 200. | Very large ranges over a large history will be slow. Rollup tables are the next step. |

### Elevation of privilege

| Threat | Mitigation |
|---|---|
| Container escape impact | Images run as uid 10001 with a read-only root filesystem (Terraform), `/tmp` as an ephemeral volume, no ECS Exec, and init process enabled. |
| Over-broad cloud permissions | Task roles: the API can send to the events queue and inspect or replay the DLQ; the worker can consume events and send to the DLQ; the API, worker and migration tasks can read the RDS-managed database secret and nothing else; the dashboard has **no** AWS permissions. Execution roles are per service too: each pulls only its own image, writes only its own log group, and reads only the secrets injected into it. |
| Network reach | Security groups allow only ALB → API:8000 and web:3000, web → API:8000, and API/worker → DB:5432. The database is not publicly accessible and requires TLS (`rds.force_ssl`). |
| Supply chain | Lockfiles (`uv.lock`, `package-lock.json`). CI runs `pip-audit` and `npm audit`. GitHub Actions are pinned by commit SHA. ECR scans on push and uses immutable tags. |

## Local mode

`DASHBOARD_AUTH_MODE=local` turns off dashboard login so the Compose stack works with
one command. The UI shows a "Local mode" badge and records actions as `local-operator`.
It must never be exposed to a network: Compose publishes every port on 127.0.0.1 only, and the
Terraform deployment hard-codes password mode.

## Known residual risks

1. **Login rate limiting is per process and in memory.** Several dashboard tasks
   multiply the attempt budget, and a restart resets it. The 48-character generated
   password makes online guessing impractical; use a shared store or WAF rules if that
   isn't enough.
2. **Single shared operator credential.** There are no per-user accounts, MFA or SSO.
   Production use should put the dashboard behind an identity-aware proxy (for example,
   ALB OIDC authentication).
3. **CSP allows inline scripts.** Pages are prerendered, so nonces are not available. All
   other sources are same-origin, and no user-generated HTML is rendered.
4. **No WAF or per-sender webhook rate limit by default.**
5. **The `X-Actor` audit name is trusted from admin-token holders** (see Repudiation).
6. **Retell IP allowlisting depends on Retell's published address.** The signature
   remains the primary control.
7. **The Terraform has been validated but not applied.** Review it before using it in a
   real account (see [deployment.md](deployment.md)).
8. **Runtime tasks connect as the database master user**, over TLS that is required but
   whose hostname is not verified (`sslmode=require`). A restricted application role
   and `sslmode=verify-full` with the RDS CA bundle are the next steps.
9. **Free-form identifiers are stored as sent.** A sender that uses a phone number as a
   call or agent ID will have it stored. The generic spec requires opaque identifiers,
   and correlation IDs without a letter are refused so a phone number is never logged.
   The adapter cannot reliably tell an ID from personal data without rejecting legitimate
   IDs.

Findings from the independent review, and how each was resolved, are in
[engineering-review.md](engineering-review.md).
