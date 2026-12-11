# ECS on Fargate: api (webhook gateway + REST API), worker (queue consumer + incident
# evaluator), web (dashboard), and a one-off migration task. Containers run as non-root
# with a read-only root filesystem; /tmp is an ephemeral task volume.

resource "aws_ecs_cluster" "this" {
  name = local.name

  setting {
    name  = "containerInsights"
    value = "enhanced"
  }

  service_connect_defaults {
    namespace = aws_service_discovery_http_namespace.this.arn
  }
}

resource "aws_service_discovery_http_namespace" "this" {
  name        = "${local.name}.internal"
  description = "Service Connect namespace for ${local.name}"
}

locals {
  log_config = { for s in ["api", "worker", "web", "migrate"] : s => {
    logDriver = "awslogs"
    options = {
      awslogs-group         = aws_cloudwatch_log_group.service[s].name
      awslogs-region        = var.aws_region
      awslogs-stream-prefix = s
    }
  } }

  backend_env = [
    { name = "APP_ENV", value = "production" },
    { name = "LOG_LEVEL", value = "INFO" },
    { name = "AWS_REGION", value = var.aws_region },
    { name = "SQS_EVENTS_QUEUE_URL", value = aws_sqs_queue.events.url },
    { name = "SQS_DLQ_URL", value = aws_sqs_queue.dlq.url },
    { name = "ENABLED_PROVIDERS", value = var.enabled_providers },
    { name = "CORS_ALLOW_ORIGINS", value = local.public_url },
    { name = "TRUST_FORWARDED_FOR", value = "true" },
    { name = "SIMULATION_ENABLED", value = "false" },
    { name = "DATABASE_URL", value = local.database_url },
    { name = "DATABASE_PASSWORD_SECRET_ARN", value = local.db_secret_arn },
  ]

  # ECS "secrets" blocks built from the per-service map in iam.tf.
  container_secrets = { for svc, m in local.service_secrets : svc => [for k, arn in m : { name = k, valueFrom = arn }] }


  tmp_volume = [{ sourceVolume = "tmp", containerPath = "/tmp", readOnly = false }]

  hardening = {
    readonlyRootFilesystem = true
    user                   = "10001:10001"
    linuxParameters        = { initProcessEnabled = true }
  }
}

# --- API -------------------------------------------------------------------------------

resource "aws_ecs_task_definition" "api" {
  family                   = "${local.name}-api"
  requires_compatibilities = ["FARGATE"]
  network_mode             = "awsvpc"
  cpu                      = var.api.cpu
  memory                   = var.api.memory
  execution_role_arn       = aws_iam_role.execution["api"].arn
  task_role_arn            = aws_iam_role.api.arn

  runtime_platform {
    operating_system_family = "LINUX"
    cpu_architecture        = "X86_64"
  }

  volume {
    name = "tmp"
  }

  container_definitions = jsonencode([merge(local.hardening, {
    name         = "api"
    image        = local.backend_image
    command      = ["voiceops-api"]
    essential    = true
    portMappings = [{ name = "api", containerPort = 8000, protocol = "tcp", appProtocol = "http" }]
    environment  = local.backend_env
    secrets      = local.container_secrets["api"]
    mountPoints  = local.tmp_volume
    healthCheck = {
      command     = ["CMD", "python", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/healthz', timeout=2)"]
      interval    = 15
      timeout     = 5
      retries     = 3
      startPeriod = 20
    }
    stopTimeout      = 25
    logConfiguration = local.log_config["api"]
  })])
}

resource "aws_ecs_service" "api" {
  name                   = "api"
  cluster                = aws_ecs_cluster.this.id
  task_definition        = aws_ecs_task_definition.api.arn
  desired_count          = var.deploy_services ? var.api.desired_count : 0
  launch_type            = "FARGATE"
  propagate_tags         = "SERVICE"
  enable_execute_command = false

  network_configuration {
    subnets          = aws_subnet.private[*].id
    security_groups  = [aws_security_group.api.id]
    assign_public_ip = false
  }

  load_balancer {
    target_group_arn = aws_lb_target_group.api.arn
    container_name   = "api"
    container_port   = 8000
  }

  service_connect_configuration {
    enabled   = true
    namespace = aws_service_discovery_http_namespace.this.arn
    service {
      port_name      = "api"
      discovery_name = "api"
      client_alias {
        port     = 8000
        dns_name = "api"
      }
    }
  }

  deployment_circuit_breaker {
    enable   = true
    rollback = true
  }

  lifecycle {
    ignore_changes = [desired_count] # owned by autoscaling
  }

  # The target group must be attached to the load balancer (through the listener rule)
  # before the service is created, and tasks need their permissions and secrets.
  depends_on = [aws_lb_listener.http, aws_lb_listener_rule.api, aws_iam_role_policy.execution, aws_iam_role_policy.db_secret, aws_iam_role_policy.api, aws_iam_role_policy.worker, aws_secretsmanager_secret_version.app]
}

# --- Worker ------------------------------------------------------------------------

resource "aws_ecs_task_definition" "worker" {
  family                   = "${local.name}-worker"
  requires_compatibilities = ["FARGATE"]
  network_mode             = "awsvpc"
  cpu                      = var.worker.cpu
  memory                   = var.worker.memory
  execution_role_arn       = aws_iam_role.execution["worker"].arn
  task_role_arn            = aws_iam_role.worker.arn

  runtime_platform {
    operating_system_family = "LINUX"
    cpu_architecture        = "X86_64"
  }

  volume {
    name = "tmp"
  }

  container_definitions = jsonencode([merge(local.hardening, {
    name        = "worker"
    image       = local.backend_image
    command     = ["voiceops-worker"]
    essential   = true
    environment = concat(local.backend_env, [{ name = "WORKER_CONCURRENCY", value = tostring(var.worker.concurrency) }])
    secrets     = local.container_secrets["worker"]
    mountPoints = local.tmp_volume
    healthCheck = {
      command     = ["CMD", "python", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:9101/healthz', timeout=2)"]
      interval    = 15
      timeout     = 5
      retries     = 3
      startPeriod = 30
    }
    # Graceful shutdown: stop receiving, finish in-flight messages (WORKER_SHUTDOWN_GRACE_SECONDS=25).
    stopTimeout      = 30
    logConfiguration = local.log_config["worker"]
  })])
}

resource "aws_ecs_service" "worker" {
  name                   = "worker"
  cluster                = aws_ecs_cluster.this.id
  task_definition        = aws_ecs_task_definition.worker.arn
  desired_count          = var.deploy_services ? var.worker.min_count : 0
  launch_type            = "FARGATE"
  propagate_tags         = "SERVICE"
  enable_execute_command = false

  network_configuration {
    subnets          = aws_subnet.private[*].id
    security_groups  = [aws_security_group.worker.id]
    assign_public_ip = false
  }

  deployment_circuit_breaker {
    enable   = true
    rollback = true
  }

  lifecycle {
    ignore_changes = [desired_count]
  }

  depends_on = [aws_iam_role_policy.execution, aws_iam_role_policy.db_secret, aws_iam_role_policy.api, aws_iam_role_policy.worker, aws_secretsmanager_secret_version.app]
}

# --- Dashboard -------------------------------------------------------------------------

resource "aws_ecs_task_definition" "web" {
  family                   = "${local.name}-web"
  requires_compatibilities = ["FARGATE"]
  network_mode             = "awsvpc"
  cpu                      = var.web.cpu
  memory                   = var.web.memory
  execution_role_arn       = aws_iam_role.execution["web"].arn
  task_role_arn            = aws_iam_role.no_access.arn

  runtime_platform {
    operating_system_family = "LINUX"
    cpu_architecture        = "X86_64"
  }

  volume {
    name = "tmp"
  }

  volume {
    name = "next-cache"
  }

  container_definitions = jsonencode([merge(local.hardening, {
    name         = "web"
    image        = local.web_image
    essential    = true
    portMappings = [{ name = "web", containerPort = 3000, protocol = "tcp", appProtocol = "http" }]
    environment = [
      { name = "BACKEND_URL", value = local.api_internal },
      { name = "DASHBOARD_AUTH_MODE", value = "password" },
      { name = "DASHBOARD_USERNAME", value = var.dashboard_username },
      { name = "DASHBOARD_SECURE_COOKIES", value = local.https ? "true" : "false" },
    ]
    secrets     = local.container_secrets["web"]
    mountPoints = concat(local.tmp_volume, [{ sourceVolume = "next-cache", containerPath = "/app/.next/cache", readOnly = false }])
    healthCheck = {
      command     = ["CMD-SHELL", "wget -qO- http://127.0.0.1:3000/api/healthz >/dev/null || exit 1"]
      interval    = 15
      timeout     = 5
      retries     = 3
      startPeriod = 15
    }
    logConfiguration = local.log_config["web"]
  })])
}

resource "aws_ecs_service" "web" {
  name                   = "web"
  cluster                = aws_ecs_cluster.this.id
  task_definition        = aws_ecs_task_definition.web.arn
  desired_count          = var.deploy_services ? var.web.desired_count : 0
  launch_type            = "FARGATE"
  propagate_tags         = "SERVICE"
  enable_execute_command = false

  network_configuration {
    subnets          = aws_subnet.private[*].id
    security_groups  = [aws_security_group.web.id]
    assign_public_ip = false
  }

  load_balancer {
    target_group_arn = aws_lb_target_group.web.arn
    container_name   = "web"
    container_port   = 3000
  }

  # Client-only Service Connect: resolves http://api:8000 to the API service.
  service_connect_configuration {
    enabled   = true
    namespace = aws_service_discovery_http_namespace.this.arn
  }

  deployment_circuit_breaker {
    enable   = true
    rollback = true
  }

  # The web target group is attached through the HTTPS listener when TLS is on. The API's
  # Service Connect endpoint must exist before dashboard tasks start, or they can't resolve it.
  depends_on = [aws_lb_listener.http, aws_lb_listener.https, aws_ecs_service.api, aws_iam_role_policy.execution, aws_iam_role_policy.db_secret, aws_iam_role_policy.api, aws_iam_role_policy.worker, aws_secretsmanager_secret_version.app]
}

# --- Migrations (one-off task; see outputs.migrate_command) -----------------------------

resource "aws_ecs_task_definition" "migrate" {
  family                   = "${local.name}-migrate"
  requires_compatibilities = ["FARGATE"]
  network_mode             = "awsvpc"
  cpu                      = 256
  memory                   = 512
  execution_role_arn       = aws_iam_role.execution["migrate"].arn
  task_role_arn            = aws_iam_role.migrate.arn

  volume {
    name = "tmp"
  }

  container_definitions = jsonencode([merge(local.hardening, {
    name      = "migrate"
    image     = local.backend_image
    command   = ["alembic", "upgrade", "head"]
    essential = true
    environment = [
      { name = "AWS_REGION", value = var.aws_region },
      { name = "DATABASE_URL", value = local.database_url },
      { name = "DATABASE_PASSWORD_SECRET_ARN", value = local.db_secret_arn },
    ]
    mountPoints      = local.tmp_volume
    logConfiguration = local.log_config["migrate"]
  })])
}

# --- Autoscaling -----------------------------------------------------------------------

resource "aws_appautoscaling_target" "api" {
  service_namespace  = "ecs"
  resource_id        = "service/${aws_ecs_cluster.this.name}/${aws_ecs_service.api.name}"
  scalable_dimension = "ecs:service:DesiredCount"
  min_capacity       = var.deploy_services ? var.api.desired_count : 0
  max_capacity       = var.deploy_services ? var.api.max_count : 0
}

resource "aws_appautoscaling_policy" "api_cpu" {
  name               = "${local.name}-api-cpu"
  policy_type        = "TargetTrackingScaling"
  service_namespace  = aws_appautoscaling_target.api.service_namespace
  resource_id        = aws_appautoscaling_target.api.resource_id
  scalable_dimension = aws_appautoscaling_target.api.scalable_dimension

  target_tracking_scaling_policy_configuration {
    target_value       = 60
    scale_in_cooldown  = 120
    scale_out_cooldown = 30
    predefined_metric_specification {
      predefined_metric_type = "ECSServiceAverageCPUUtilization"
    }
  }
}

resource "aws_appautoscaling_target" "worker" {
  service_namespace  = "ecs"
  resource_id        = "service/${aws_ecs_cluster.this.name}/${aws_ecs_service.worker.name}"
  scalable_dimension = "ecs:service:DesiredCount"
  min_capacity       = var.deploy_services ? var.worker.min_count : 0
  max_capacity       = var.deploy_services ? var.worker.max_count : 0
}

# Workers scale on backlog, not CPU: a stalled database keeps CPU low while the queue grows.
resource "aws_appautoscaling_policy" "worker_out" {
  name               = "${local.name}-worker-backlog-out"
  policy_type        = "StepScaling"
  service_namespace  = aws_appautoscaling_target.worker.service_namespace
  resource_id        = aws_appautoscaling_target.worker.resource_id
  scalable_dimension = aws_appautoscaling_target.worker.scalable_dimension

  step_scaling_policy_configuration {
    adjustment_type         = "ChangeInCapacity"
    cooldown                = 60
    metric_aggregation_type = "Maximum"

    step_adjustment {
      metric_interval_lower_bound = 0
      metric_interval_upper_bound = var.worker_scale_out_backlog * 4
      scaling_adjustment          = 1
    }
    step_adjustment {
      metric_interval_lower_bound = var.worker_scale_out_backlog * 4
      scaling_adjustment          = 2
    }
  }
}

resource "aws_appautoscaling_policy" "worker_in" {
  name               = "${local.name}-worker-backlog-in"
  policy_type        = "StepScaling"
  service_namespace  = aws_appautoscaling_target.worker.service_namespace
  resource_id        = aws_appautoscaling_target.worker.resource_id
  scalable_dimension = aws_appautoscaling_target.worker.scalable_dimension

  step_scaling_policy_configuration {
    adjustment_type         = "ChangeInCapacity"
    cooldown                = 300
    metric_aggregation_type = "Maximum"

    step_adjustment {
      metric_interval_upper_bound = 0
      scaling_adjustment          = -1
    }
  }
}
