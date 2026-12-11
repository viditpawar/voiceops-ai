output "dashboard_url" {
  description = "Dashboard URL (point a DNS name with a matching certificate at the load balancer)."
  value       = local.public_url
}

output "webhook_base_url" {
  description = "Configure voice platforms to send webhooks to <this>/<provider>, e.g. /webhooks/generic."
  value       = "${local.public_url}/webhooks"
}

output "load_balancer_dns_name" {
  value = aws_lb.this.dns_name
}

output "ecr_repositories" {
  description = "Push images here, tagged with var.image_tag."
  value       = { for k, r in aws_ecr_repository.this : k => r.repository_url }
}

output "queue_urls" {
  value = { events = aws_sqs_queue.events.url, dead_letter = aws_sqs_queue.dlq.url }
}

output "secret_arns" {
  description = "Secrets Manager entries (values are generated; read them with the AWS CLI when needed)."
  value       = { for k, s in aws_secretsmanager_secret.app : k => s.arn }
}

output "database_secret_arn" {
  description = "RDS-managed master credential (rotated by RDS; the services read it at connection time)."
  value       = local.db_secret_arn
}

output "next_steps" {
  description = "Rollout order for a new environment."
  value = var.deploy_services ? "Services are running. Release by pushing new image tags, running migrate_command, then applying a new image_tag." : join(" ", [
    "1) Push both images tagged ${var.image_tag} to the ecr_repositories.",
    "2) Run migrate_command and check it exits 0.",
    "3) Set deploy_services = true and apply again.",
  ])
}

output "cluster_name" {
  value = aws_ecs_cluster.this.name
}

output "migrate_command" {
  description = "Run database migrations (before the first deploy and after each schema change)."
  value = join(" ", [
    "aws ecs run-task",
    "--region ${var.aws_region}",
    "--cluster ${aws_ecs_cluster.this.name}",
    "--task-definition ${aws_ecs_task_definition.migrate.family}",
    "--launch-type FARGATE",
    "--network-configuration 'awsvpcConfiguration={subnets=[${join(",", aws_subnet.private[*].id)}],securityGroups=[${aws_security_group.worker.id}],assignPublicIp=DISABLED}'",
  ])
}

output "alarm_topic_arn" {
  value = aws_sns_topic.alarms.arn
}
