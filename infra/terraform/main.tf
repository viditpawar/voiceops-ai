locals {
  name = "${var.project}-${var.environment}"

  tags = merge(
    {
      Project     = var.project
      Environment = var.environment
      ManagedBy   = "terraform"
      Repository  = "voiceops-ai"
    },
    var.tags,
  )

  azs = slice(data.aws_availability_zones.available.names, 0, var.az_count)

  backend_image = "${aws_ecr_repository.this["backend"].repository_url}:${var.image_tag}"
  web_image     = "${aws_ecr_repository.this["web"].repository_url}:${var.image_tag}"

  https        = var.certificate_arn != null
  public_url   = "${local.https ? "https" : "http"}://${aws_lb.this.dns_name}"
  api_internal = "http://api:8000" # Service Connect client alias (see ecs.tf)
}

data "aws_availability_zones" "available" {
  state = "available"
}

data "aws_caller_identity" "current" {}

data "aws_partition" "current" {}
