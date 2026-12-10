# Application secrets in AWS Secrets Manager. Values are generated with ephemeral resources
# and written with write-only arguments: they never appear in Terraform state or plans.
# Increment var.secrets_version to regenerate all of them (then redeploy the services).

locals {
  generated_secrets = toset([
    "admin-api-token",
    "read-api-token",
    "generic-webhook-secret",
    "synthetic-webhook-secret",
    "dashboard-password",
    "dashboard-session-secret",
  ])
}

resource "aws_secretsmanager_secret" "app" {
  for_each                = setunion(local.generated_secrets, ["database-url"])
  name                    = "${local.name}/${each.key}"
  recovery_window_in_days = 7
}

ephemeral "random_password" "app" {
  for_each = local.generated_secrets
  length   = 48
  special  = false
}

resource "aws_secretsmanager_secret_version" "app" {
  for_each                 = local.generated_secrets
  secret_id                = aws_secretsmanager_secret.app[each.key].id
  secret_string_wo         = ephemeral.random_password.app[each.key].result
  secret_string_wo_version = var.secrets_version
}

resource "aws_secretsmanager_secret_version" "database_url" {
  secret_id                = aws_secretsmanager_secret.app["database-url"].id
  secret_string_wo         = "postgresql+psycopg://${aws_db_instance.this.username}:${ephemeral.random_password.db.result}@${aws_db_instance.this.address}:${aws_db_instance.this.port}/${aws_db_instance.this.db_name}?sslmode=require"
  secret_string_wo_version = var.secrets_version
}

# Optional: create the Slack webhook secret by hand, then reference it here.
# resource "aws_secretsmanager_secret" "slack" { name = "${local.name}/slack-webhook-url" }
