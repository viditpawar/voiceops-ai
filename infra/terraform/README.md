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
| Secrets | Secrets Manager entries for the admin and read API tokens, webhook secrets, dashboard password and session secret, and the database URL |
| Scaling | API: target tracking on CPU. Worker: step scaling on queue backlog |
| Alarms | DLQ not empty, oldest event older than 5 min, API 5xx, no healthy targets, DB CPU, DB free storage. All go to an SNS topic, with an optional email subscription |

## Security choices

- **No secrets in state.** Passwords and tokens come from ephemeral `random_password`
  values and are written with write-only arguments (`password_wo`, `secret_string_wo`).
  To rotate them, bump `secrets_version`.
- **Least-privilege task roles.** The API can send to the events queue and inspect or
  replay the DLQ. The worker can consume events and send to the DLQ. The dashboard and
  migration tasks have no AWS permissions. The execution role can read only this
  deployment's secrets.
- **Containers** run as uid 10001 with a read-only root filesystem, and ECS Exec is
  disabled.
- **Production settings** are fixed in the task definitions: `APP_ENV=production`,
  simulation disabled, CORS limited to the public URL, and the dashboard in password
  mode with secure cookies when HTTPS is configured.

## Usage

```bash
cp terraform.tfvars.example terraform.tfvars   # edit; holds no secrets
terraform init                                  # configure the S3 backend in versions.tf first
terraform plan
```

Then:

1. Build and push both images to the ECR repositories in the `ecr_repositories` output,
   tagged with `image_tag`.
2. Run the command in the `migrate_command` output.
3. Read the generated dashboard password with
   `aws secretsmanager get-secret-value --secret-id <project>-<env>/dashboard-password`.
4. Point your voice platform at `<webhook_base_url>/<provider>`. Read the provider's
   secret the same way.

Production needs `certificate_arn` (an ACM certificate for your domain) and a DNS record
pointing at `load_balancer_dns_name`. Without a certificate the ALB serves plain HTTP,
which is acceptable only for a short-lived staging test.

## Cost drivers

There are no dollar figures here because they depend on region, usage and pricing at the
time. The main always-on costs are the NAT gateway(s), the RDS instance (plus Multi-AZ if
enabled), the ALB, and Fargate tasks: api × 2, worker × 1 or more, and web × 2 at the
defaults. SQS, CloudWatch Logs and Secrets Manager scale with usage. To keep a staging
environment small, set `single_nat_gateway = true`, use one task per service and a small
`db.t4g` instance.
