# 0008. Generate secrets in Terraform without storing them in state

**Status:** Accepted. Amended in December 2026: the database password is now RDS-managed.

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

**Amendment: database password.** The first version also generated the RDS master
password ephemerally, and wrote it to both RDS (`password_wo`) and a connection-string
secret. The infrastructure review found that a partially failed apply could leave the two
out of step: a retry generates a new value, but the resource that already succeeded doesn't
change. The database now uses `manage_master_user_password`, so RDS owns, stores and
rotates the password. The API, worker and migration task read it from Secrets Manager when
they open a connection, with a 60-second cache that is refreshed early on an authentication
failure. Rotation therefore needs no restart, and Terraform never handles the value.

## Consequences

- A leaked state file doesn't leak credentials.
- Operators read generated values from Secrets Manager (for example, the dashboard
  password) rather than from `terraform output`.
- Rotation of the generated secrets regenerates them all together; a finer-grained scheme
  would need one version variable per secret. The database password rotates on RDS's
  schedule instead.
- Running tasks keep injected secrets (tokens, webhook secrets) until they restart, so roll
  the services after bumping `secrets_version`.
- Still open: the services use the master login. A restricted application role, with DDL
  kept for migrations only, and `sslmode=verify-full` with the RDS CA bundle are next
  steps.
