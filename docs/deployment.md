# Deployment

Two supported targets:

- **Docker Compose** for local development, demos and testing. This is fully exercised.
- **AWS with Terraform** as a reference deployment. It is validated, but this project has
  never applied it to a real account.

Nothing deploys automatically: CI builds and tests, but it has no deploy job and no cloud
credentials.

## Local (Docker Compose)

Requirements: Docker with Compose v2. For running tests outside containers you also need
[uv](https://docs.astral.sh/uv/) (Python 3.12) and Node 24.

```bash
cp .env.example .env        # optional: every variable has a local default
make up                     # build and start; dashboard on http://localhost:3000
make seed                   # 14 days of deterministic synthetic history
make stream                 # live synthetic calls for 10 minutes
make scenario NAME=error_spike
```

Without `make` (for example on Windows), use the PowerShell script, which has the same
targets:

```powershell
./scripts/dev.ps1 up
./scripts/dev.ps1 seed
```

| Service | URL | Notes |
|---|---|---|
| Dashboard | http://localhost:3000 | `local` auth mode by default (no login) |
| API + OpenAPI | http://localhost:8000/docs | |
| Prometheus | http://localhost:9090 | |
| Grafana | http://localhost:3001 | Provisioned "VoiceOps" dashboard |
| Jaeger | http://localhost:16686 | Only with `docker compose --profile tracing up -d` |

Every port is published on `127.0.0.1` only. Data lives in named volumes: `make down`
keeps it, `make reset` deletes it.

### Configuration

All settings are environment variables, read by `voiceops/config.py` (backend) and
`apps/web/src/lib/server/config.ts` (dashboard). `.env.example` documents each one, using
placeholders only. The important ones:

| Variable | Default | Purpose |
|---|---|---|
| `APP_ENV` | `local` | `production` enforces a strong admin token, a changed synthetic secret and no wildcard CORS, and disables simulation |
| `ENABLED_PROVIDERS` | `synthetic,generic` | Adapters served at `/webhooks/{name}` |
| `GENERIC_WEBHOOK_SECRET`, `SYNTHETIC_WEBHOOK_SECRET` | dev values | HMAC secrets |
| `ADMIN_API_TOKEN`, `READ_API_TOKEN` | dev admin token / unset | API authentication. Reads are open when no read token is set; production requires one |
| `DATABASE_URL`, `DATABASE_PASSWORD`, `DATABASE_PASSWORD_SECRET_ARN` | local database | Connection URL, plus an optional password supplied separately, either directly or read from Secrets Manager at connect time |
| `WORKER_CONCURRENCY`, `WORKER_MAX_ATTEMPTS` | 8, 5 | Worker parallelism and retry budget |
| `WORKER_CIRCUIT_BREAKER_PAUSE_SECONDS`, `…_MAX_PAUSE_SECONDS` | 15, 60 | Pause applied after repeated database failures |
| `EVENT_RETENTION_DAYS`, `ATTEMPT_RETENTION_DAYS` | 30, 30 | Retention |
| `DASHBOARD_AUTH_MODE` | `password` (Compose sets `local`) | `local` is for localhost only |
| `TRUST_FORWARDED_FOR` | `false` | Set only behind exactly one proxy (for example an ALB) |
| `OTEL_EXPORTER_OTLP_ENDPOINT` | unset | Enables trace export |
| `SLACK_WEBHOOK_URL` | unset | Incident notifications |

## AWS (Terraform)

The infrastructure is in [infra/terraform](../infra/terraform) and is described in its
[README](../infra/terraform/README.md): network, ALB, ECS Fargate services, RDS, SQS with a
DLQ, ECR, Secrets Manager, IAM, alarms. CI checks it with `terraform fmt -check` and
`terraform validate`.

> **Applying it creates billable resources.** It has not been applied by this project;
> review it, run `terraform plan`, and read the plan before applying.

### First deployment

A new environment takes two applies, so that no service starts before its image and its
database schema exist.

```bash
cd infra/terraform
cp terraform.tfvars.example terraform.tfvars        # region, environment, domain, certificate, sizes
# Configure the S3 backend in versions.tf (encrypted bucket with state locking).
terraform init
terraform plan -out tfplan                         # deploy_services = false; review the plan
terraform apply tfplan
```

Then:

1. **Push images.** Log in to ECR and build `apps/backend` and `apps/web`, then push both
   with the tag you set as `image_tag` (for example the git SHA). ECR tags are immutable,
   so every release needs a new tag. Alternatively, copy a published release image
   (`ghcr.io/viditpawar/voiceops-backend:<version>`, `...-web:<version>`) into ECR after
   checking its provenance with `gh attestation verify`.

   ```bash
   aws ecr get-login-password | docker login --username AWS --password-stdin <account>.dkr.ecr.<region>.amazonaws.com
   docker build -t <backend_repo>:<tag> apps/backend && docker push <backend_repo>:<tag>
   docker build -t <web_repo>:<tag> apps/web && docker push <web_repo>:<tag>
   ```

2. **Run migrations** with the command in `terraform output migrate_command`. It's a
   one-off Fargate task running `alembic upgrade head`. Check that it exits 0.
3. **Start the services.** Set `deploy_services = true`, then plan and apply again.
4. **DNS and TLS.** Point `domain_name` at `load_balancer_dns_name`, using the ACM
   certificate in `certificate_arn`. Production refuses to plan without both. Staging
   without a certificate serves plain HTTP, which is acceptable only for a short test.
5. **Sign in.** Read the dashboard password from Secrets Manager
   (`<project>-<environment>/dashboard-password`).
6. **Connect senders.** Configure them to post to `<webhook_base_url>/generic` (or another
   enabled adapter), using the secret from `<project>-<environment>/generic-webhook-secret`.

### Releasing a new version

1. Build and push both images with a new tag.
2. If the release includes a schema change, run the migration task first. Write migrations
   to be backward-compatible with the running version (add, then backfill, then
   remove in a later release).
3. Set `image_tag` and apply. ECS rolls each service, and the deployment circuit breaker
   rolls back automatically if new tasks fail health checks.

A CD pipeline can automate these steps through GitHub OIDC federation to a narrowly
scoped deploy role, with no long-lived keys. It is not included, because the project
creates no cloud resources or deployments without explicit approval.

### Operations

- **Secrets rotation.** Bump `secrets_version` and apply. Every generated token and
  webhook secret rotates; force a new deployment of each service so the tasks pick them
  up. The database password is rotated by RDS, and the services read it at connection
  time, so no restart is needed. ([ADR-0008](adr/0008-no-secrets-in-terraform-state.md))
- **Scaling.** The API scales on CPU (target 60%, from 2 up to `api.max_count`).
  Workers scale on queue backlog (`worker_scale_out_backlog`, from 1 up to
  `worker.max_count`). The dashboard has a fixed task count.
- **Backups.** RDS automated backups (`db.backup_retention_days`), deletion protection,
  and a final snapshot on destroy. Turn on `db.multi_az` for production.
- **Alarms.** These go to the SNS topic `<name>-alarms`; set `alarm_email` to subscribe.
  For what each alarm means and how to respond, see [reliability.md](reliability.md).
- **DLQ.** Inspect and replay from the dashboard (Event processing → Dead-letter queue).
  The "dead-letters" alarm fires on the first message.

### Cost drivers

There are no dollar figures here, because they depend on region, usage and current
pricing. Use the AWS Pricing Calculator with your own values. The fixed monthly costs
come mainly from:

1. **NAT gateways.** One shared gateway by default (`single_nat_gateway = true`); one per
   AZ (recommended for production) multiplies this cost by `az_count`. Data
   processed through NAT is billed per GB, which is why the VPC has SQS and S3 endpoints.
2. **RDS.** Instance class, storage, Multi-AZ (which doubles the instance cost) and
   Performance Insights retention.
3. **Fargate tasks.** At the defaults: API × 2 (0.5 vCPU, 1 GB), worker × 1 to 8
   (0.5 vCPU, 1 GB), web × 2 (0.25 vCPU, 0.5 GB), running continuously.
4. **ALB.** An hourly charge plus load-balancer capacity units.
5. **Interface VPC endpoint (SQS).** Charged per AZ-hour.

Costs that grow with usage: SQS requests (about 3–4 per event: send, receive, delete,
plus an occasional visibility change), CloudWatch Logs ingestion and retention
(`log_retention_days`), Container Insights metrics, Secrets Manager secrets and API
calls, and ECR storage (lifecycle rules keep the last 30 images).

For a small staging environment: `single_nat_gateway = true`, `az_count = 2`, one task
per service, `db.t4g.micro` or `small` without Multi-AZ, and short log retention. Destroy
it when idle (`deletion_protection` must be turned off first).
