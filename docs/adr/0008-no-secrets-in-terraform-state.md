# 0008. Generate secrets in Terraform without storing them in state

**Status:** Accepted

## Context

The deployment needs an admin token, a read token, webhook secrets, a dashboard password
and session secret, and a database password. The common pattern, a `random_password`
resource whose value is passed to Secrets Manager and RDS, writes every secret into the
Terraform state in plain text.

## Decision

Use **ephemeral** `random_password` resources and **write-only** arguments
(`aws_db_instance.password_wo`, `aws_secretsmanager_secret_version.secret_string_wo`),
which Terraform 1.11+ and AWS provider 6 support. Values exist only during the apply.
Rotation is driven by bumping `var.secrets_version`, which feeds the `*_wo_version`
arguments. ECS reads the secrets from Secrets Manager at task start, and the task
execution role can read only this deployment's secrets.

## Consequences

- A leaked state file doesn't leak credentials.
- Operators read generated values from Secrets Manager (for example, the dashboard
  password) rather than from `terraform output`.
- Rotation regenerates all secrets together. A finer-grained scheme would need one version
  variable per secret.
