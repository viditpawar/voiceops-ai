# AWS infrastructure (Terraform)

A reference deployment of VoiceOps AI on AWS. It has been checked with `terraform fmt` and
`terraform validate` only. It has **not** been applied to a real account by this project,
so treat it as a starting point and review it before use. Applying it creates billable
resources (NAT gateway, RDS, Fargate tasks, ALB, CloudWatch).

## What it creates

| Area | Resources |
|---|---|
| Network | VPC across `az_count` AZs, public and private subnets, NAT (one shared or one per AZ), SQS interface endpoint, S3 gateway endpoint, REJECT flow logs |
| Ingress | Internet-facing ALB. `/webhooks/*` goes to the API; everything else goes to the dashboard. `/api/v1/*` is public only when `expose_public_api = true` |
| Compute | ECS Fargate cluster with `api`, `worker` and `web` services in private subnets, plus a one-off `migrate` task. The dashboard reaches the API privately through ECS Service Connect (`http://api:8000`) |
| Queueing | SQS events queue and dead-letter queue (SSE, TLS-only policy, redrive after 8 receives) |
| Database | RDS PostgreSQL 17, encrypted, private, `rds.force_ssl`, Performance Insights, deletion protection |
| Images | ECR repositories `backend` and `web` (immutable tags, scan on push, lifecycle cleanup) |
| Secrets | Secrets Manager entries for the admin and read API tokens, webhook secrets, and dashboard password and session secret. The database master password is managed and rotated by RDS |
| Scaling | API: target tracking on CPU. Worker: step scaling on queue backlog |
| Alarms | DLQ not empty, oldest event older than 5 min, API 5xx, no healthy targets, DB CPU, DB free storage. All go to an SNS topic encrypted with a customer-managed KMS key that CloudWatch may use, with an optional email subscription |

## Security choices

- **No secrets in state.** Tokens come from ephemeral `random_password` values and are
  written with the write-only `secret_string_wo` argument; to rotate them, bump
  `secrets_version`. The database password is RDS-managed (`manage_master_user_password`).
  The API, worker and migration task read it from Secrets Manager when they open a
  connection, so RDS can rotate it without a restart.
- **Least-privilege roles, per service.** Each service has its own execution role. It can
  pull only its own image, write only its own log group, and read only the secrets injected
  into that container. Task roles:
  - API: send to the events queue, and inspect or replay the DLQ.
  - Worker: consume events and send to the DLQ.
  - API, worker and migration task: read the database secret.
  - Dashboard: no AWS permissions.
- **Containers** run as uid 10001 with a read-only root filesystem, and ECS Exec is
  disabled.
- **Production settings** are fixed in the task definitions: `APP_ENV=production`,
  simulation disabled, CORS limited to the public URL, and the dashboard in password
  mode with secure cookies when HTTPS is configured.

## Usage

A new environment is rolled out in two applies, so that no service starts before its image
and its database schema exist:

```bash
cp terraform.tfvars.example terraform.tfvars   # edit; holds no secrets
terraform init                                  # configure the S3 backend in versions.tf first
terraform plan -out tfplan && terraform apply tfplan   # deploy_services = false
```

1. Build and push both images to the ECR repositories in the `ecr_repositories` output,
   tagged with `image_tag`.
2. Run the command in the `migrate_command` output, and check that the task exits 0.
3. Set `deploy_services = true`, then plan and apply again. The API service is created
   before the dashboard, so its Service Connect endpoint exists before any dashboard task
   resolves `http://api:8000`.
4. Read the generated dashboard password with
   `aws secretsmanager get-secret-value --secret-id <project>-<env>/dashboard-password`.
5. Point your voice platform at `<webhook_base_url>/<provider>`. Read the provider's
   secret the same way.

`terraform output next_steps` prints where you are in this sequence.

**Production** (`environment = "production"`) refuses to plan without both `domain_name`
and `certificate_arn`, so the dashboard login is never served over plain HTTP. It also
warns unless there is one NAT gateway per AZ and RDS is Multi-AZ. Point the DNS record for
`domain_name` at `load_balancer_dns_name`.

## Cost drivers

There are no dollar figures here because they depend on region, usage and pricing at the
time. The main always-on costs are the NAT gateway(s), the RDS instance (plus Multi-AZ if
enabled), the ALB, and Fargate tasks: api × 2, worker × 1 or more, and web × 2 at the
defaults. SQS, CloudWatch Logs and Secrets Manager scale with usage. To keep a staging
environment small, set `single_nat_gateway = true`, use one task per service and a small
`db.t4g` instance.
