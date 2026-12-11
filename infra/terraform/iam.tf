# Least privilege. Each service has its own execution role (pull its own image, write its
# own log group, read only the secrets injected into it) and its own task role with exactly
# the AWS actions its code performs.

data "aws_iam_policy_document" "ecs_tasks_assume" {
  statement {
    actions = ["sts:AssumeRole"]
    principals {
      type        = "Service"
      identifiers = ["ecs-tasks.amazonaws.com"]
    }
    condition {
      test     = "ArnLike"
      variable = "aws:SourceArn"
      values   = ["arn:${data.aws_partition.current.partition}:ecs:${var.aws_region}:${data.aws_caller_identity.current.account_id}:*"]
    }
  }
}

# --- Execution roles (one per service) --------------------------------------------

locals {
  # Secrets injected into each container by ECS (see ecs.tf).
  service_secrets = {
    api = merge(
      {
        ADMIN_API_TOKEN          = aws_secretsmanager_secret.app["admin-api-token"].arn
        READ_API_TOKEN           = aws_secretsmanager_secret.app["read-api-token"].arn
        GENERIC_WEBHOOK_SECRET   = aws_secretsmanager_secret.app["generic-webhook-secret"].arn
        SYNTHETIC_WEBHOOK_SECRET = aws_secretsmanager_secret.app["synthetic-webhook-secret"].arn
      },
      local.retell ? { RETELL_API_KEY = var.retell_api_key_secret_arn } : {},
    )
    worker = {
      ADMIN_API_TOKEN = aws_secretsmanager_secret.app["admin-api-token"].arn
      READ_API_TOKEN  = aws_secretsmanager_secret.app["read-api-token"].arn
    }
    web = {
      ADMIN_API_TOKEN          = aws_secretsmanager_secret.app["admin-api-token"].arn
      READ_API_TOKEN           = aws_secretsmanager_secret.app["read-api-token"].arn
      DASHBOARD_PASSWORD       = aws_secretsmanager_secret.app["dashboard-password"].arn
      DASHBOARD_SESSION_SECRET = aws_secretsmanager_secret.app["dashboard-session-secret"].arn
    }
    migrate = {}
  }
  service_repository = { api = "backend", worker = "backend", migrate = "backend", web = "web" }
}

resource "aws_iam_role" "execution" {
  for_each           = local.service_repository
  name               = "${local.name}-${each.key}-execution"
  assume_role_policy = data.aws_iam_policy_document.ecs_tasks_assume.json
}

data "aws_iam_policy_document" "execution" {
  for_each = local.service_repository

  statement {
    sid       = "EcrAuth"
    actions   = ["ecr:GetAuthorizationToken"]
    resources = ["*"] # this action has no resource-level permissions
  }
  statement {
    sid       = "PullOwnImage"
    actions   = ["ecr:BatchGetImage", "ecr:GetDownloadUrlForLayer", "ecr:BatchCheckLayerAvailability"]
    resources = [aws_ecr_repository.this[each.value].arn]
  }
  statement {
    sid       = "WriteOwnLogs"
    actions   = ["logs:CreateLogStream", "logs:PutLogEvents"]
    resources = ["${aws_cloudwatch_log_group.service[each.key].arn}:*"]
  }
  dynamic "statement" {
    for_each = length(local.service_secrets[each.key]) > 0 ? [1] : []
    content {
      sid       = "ReadInjectedSecrets"
      actions   = ["secretsmanager:GetSecretValue"]
      resources = distinct(values(local.service_secrets[each.key]))
    }
  }
}

resource "aws_iam_role_policy" "execution" {
  for_each = local.service_repository
  name     = "pull-log-secrets"
  role     = aws_iam_role.execution[each.key].id
  policy   = data.aws_iam_policy_document.execution[each.key].json
}

# --- Database credential (read at connection time by api, worker and migrate) ------

data "aws_iam_policy_document" "db_secret" {
  statement {
    sid       = "ReadDatabasePassword"
    actions   = ["secretsmanager:GetSecretValue"]
    resources = [local.db_secret_arn]
  }
}

resource "aws_iam_role_policy" "db_secret" {
  for_each = { api = aws_iam_role.api.id, worker = aws_iam_role.worker.id, migrate = aws_iam_role.migrate.id }
  name     = "read-database-password"
  role     = each.value
  policy   = data.aws_iam_policy_document.db_secret.json
}

# --- API task role: enqueue webhooks; inspect and replay the DLQ ----------------

resource "aws_iam_role" "api" {
  name               = "${local.name}-api-task"
  assume_role_policy = data.aws_iam_policy_document.ecs_tasks_assume.json
}

data "aws_iam_policy_document" "api" {
  statement {
    sid       = "EnqueueEvents"
    actions   = ["sqs:SendMessage", "sqs:GetQueueAttributes", "sqs:GetQueueUrl"]
    resources = [aws_sqs_queue.events.arn]
  }
  statement {
    sid = "InspectAndReplayDeadLetters"
    actions = [
      "sqs:ReceiveMessage",
      "sqs:DeleteMessage",
      "sqs:ChangeMessageVisibility",
      "sqs:GetQueueAttributes",
      "sqs:GetQueueUrl",
    ]
    resources = [aws_sqs_queue.dlq.arn]
  }
}

resource "aws_iam_role_policy" "api" {
  name   = "queues"
  role   = aws_iam_role.api.id
  policy = data.aws_iam_policy_document.api.json
}

# --- Worker task role: consume events; dead-letter failures ----------------------

resource "aws_iam_role" "worker" {
  name               = "${local.name}-worker-task"
  assume_role_policy = data.aws_iam_policy_document.ecs_tasks_assume.json
}

data "aws_iam_policy_document" "worker" {
  statement {
    sid = "ConsumeEvents"
    actions = [
      "sqs:ReceiveMessage",
      "sqs:DeleteMessage",
      "sqs:ChangeMessageVisibility",
      "sqs:GetQueueAttributes",
      "sqs:GetQueueUrl",
    ]
    resources = [aws_sqs_queue.events.arn]
  }
  statement {
    sid       = "DeadLetter"
    actions   = ["sqs:SendMessage", "sqs:GetQueueAttributes", "sqs:GetQueueUrl"]
    resources = [aws_sqs_queue.dlq.arn]
  }
}

resource "aws_iam_role_policy" "worker" {
  name   = "queues"
  role   = aws_iam_role.worker.id
  policy = data.aws_iam_policy_document.worker.json
}

# --- Migration task role: database password only ---------------------------------

resource "aws_iam_role" "migrate" {
  name               = "${local.name}-migrate-task"
  assume_role_policy = data.aws_iam_policy_document.ecs_tasks_assume.json
}

# --- Dashboard task role: no AWS API access ----------------------------------------

resource "aws_iam_role" "no_access" {
  name               = "${local.name}-no-aws-access"
  assume_role_policy = data.aws_iam_policy_document.ecs_tasks_assume.json
}

# --- VPC flow logs ---------------------------------------------------------------

data "aws_iam_policy_document" "flow_logs_assume" {
  statement {
    actions = ["sts:AssumeRole"]
    principals {
      type        = "Service"
      identifiers = ["vpc-flow-logs.amazonaws.com"]
    }
  }
}

resource "aws_iam_role" "flow_logs" {
  name               = "${local.name}-flow-logs"
  assume_role_policy = data.aws_iam_policy_document.flow_logs_assume.json
}

data "aws_iam_policy_document" "flow_logs" {
  statement {
    actions   = ["logs:CreateLogStream", "logs:PutLogEvents", "logs:DescribeLogStreams"]
    resources = ["${aws_cloudwatch_log_group.flow_logs.arn}:*"]
  }
}

resource "aws_iam_role_policy" "flow_logs" {
  name   = "write-flow-logs"
  role   = aws_iam_role.flow_logs.id
  policy = data.aws_iam_policy_document.flow_logs.json
}
