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
  for_each                = local.generated_secrets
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

locals {
  # The RDS-managed master secret (JSON with username and password), read by the
  # application at connection time.
  db_secret_arn = aws_db_instance.this.master_user_secret[0].secret_arn
  # No password in the URL: it comes from db_secret_arn.
  database_url = "postgresql+psycopg://${aws_db_instance.this.username}@${aws_db_instance.this.address}:${aws_db_instance.this.port}/${aws_db_instance.this.db_name}?sslmode=require"
}

# Optional: create the Slack webhook secret by hand, then reference it here.
# resource "aws_secretsmanager_secret" "slack" { name = "${local.name}/slack-webhook-url" }
