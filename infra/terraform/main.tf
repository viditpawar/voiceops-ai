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
  public_host  = coalesce(var.domain_name, aws_lb.this.dns_name)
  public_url   = "${local.https ? "https" : "http"}://${local.public_host}"
  production   = var.environment == "production"
  retell       = contains([for p in split(",", var.enabled_providers) : trimspace(p)], "retell")
  api_internal = "http://api:8000" # Service Connect client alias (see ecs.tf)
}

data "aws_availability_zones" "available" {
  state = "available"
}

data "aws_caller_identity" "current" {}

data "aws_partition" "current" {}

# Configuration rules that span several variables. They fail the plan, before anything is created.
resource "terraform_data" "guards" {
  lifecycle {
    precondition {
      condition     = !local.production || (var.certificate_arn != null && var.domain_name != null)
      error_message = "Production requires certificate_arn and domain_name: the dashboard login must never be served over plain HTTP."
    }
    precondition {
      condition     = !local.retell || var.retell_api_key_secret_arn != null
      error_message = "enabled_providers includes retell, so retell_api_key_secret_arn is required."
    }
  }
}

# Recommendations: these warn but don't block, since staging may trade resilience for cost.
check "production_resilience" {
  assert {
    condition     = !local.production || (!var.single_nat_gateway && var.db.multi_az)
    error_message = "Production should use one NAT gateway per AZ (single_nat_gateway = false) and Multi-AZ RDS (db.multi_az = true)."
  }
}
