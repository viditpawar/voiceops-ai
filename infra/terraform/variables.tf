variable "project" {
  description = "Name prefix for every resource."
  type        = string
  default     = "voiceops"

  validation {
    condition     = can(regex("^[a-z][a-z0-9-]{1,20}$", var.project))
    error_message = "project must be 2-21 lowercase letters, digits or hyphens."
  }
}

variable "environment" {
  description = "Deployment environment (used in names and tags)."
  type        = string
  default     = "production"

  validation {
    condition     = contains(["staging", "production"], var.environment)
    error_message = "environment must be staging or production."
  }
}

variable "aws_region" {
  description = "AWS region."
  type        = string
  default     = "us-east-1"
}

variable "tags" {
  description = "Extra tags applied to every resource."
  type        = map(string)
  default     = {}
}

# --- Network -----------------------------------------------------------------

variable "vpc_cidr" {
  description = "CIDR block for the VPC."
  type        = string
  default     = "10.40.0.0/16"
}

variable "az_count" {
  description = "Availability zones to span (2 or 3)."
  type        = number
  default     = 2

  validation {
    condition     = var.az_count >= 2 && var.az_count <= 3
    error_message = "az_count must be 2 or 3."
  }
}

variable "single_nat_gateway" {
  description = "One shared NAT gateway (cheaper) instead of one per AZ (zone-resilient egress)."
  type        = bool
  default     = true
}

variable "allowed_ingress_cidrs" {
  description = "CIDRs allowed to reach the load balancer. Voice platforms must be able to reach /webhooks/*."
  type        = list(string)
  default     = ["0.0.0.0/0"]
}

variable "certificate_arn" {
  description = "ACM certificate for the HTTPS listener. Without one, only HTTP is served (not for production)."
  type        = string
  default     = null
}

variable "expose_public_api" {
  description = "Also route /api/v1/* on the load balancer to the API (bearer-token protected). The dashboard does not need it."
  type        = bool
  default     = false
}

# --- Images ------------------------------------------------------------------

variable "image_tag" {
  description = "Tag of the backend and web images in ECR (immutable tags; use a git SHA)."
  type        = string
  default     = "latest-build"
}

# --- Application ---------------------------------------------------------------

variable "enabled_providers" {
  description = "Webhook adapters to enable (comma-separated): generic, synthetic, retell."
  type        = string
  default     = "generic"
}

variable "dashboard_username" {
  description = "Operator username for the dashboard (password is generated into Secrets Manager)."
  type        = string
  default     = "operator"
}

variable "secrets_version" {
  description = "Increment to regenerate every generated secret (database password, tokens, webhook secrets)."
  type        = number
  default     = 1
}

variable "log_retention_days" {
  description = "CloudWatch Logs retention."
  type        = number
  default     = 30
}

variable "alarm_email" {
  description = "Optional email subscribed to alarm notifications (confirmation required)."
  type        = string
  default     = null
}

# --- Compute -------------------------------------------------------------------

variable "api" {
  description = "API service sizing."
  type = object({
    cpu           = number
    memory        = number
    desired_count = number
    max_count     = number
  })
  default = { cpu = 512, memory = 1024, desired_count = 2, max_count = 6 }
}

variable "worker" {
  description = "Worker service sizing. Scales on queue backlog between min_count and max_count."
  type = object({
    cpu         = number
    memory      = number
    min_count   = number
    max_count   = number
    concurrency = number
  })
  default = { cpu = 512, memory = 1024, min_count = 1, max_count = 8, concurrency = 8 }
}

variable "web" {
  description = "Dashboard service sizing."
  type = object({
    cpu           = number
    memory        = number
    desired_count = number
  })
  default = { cpu = 256, memory = 512, desired_count = 2 }
}

variable "worker_scale_out_backlog" {
  description = "Visible messages above which another worker task is added."
  type        = number
  default     = 500
}

# --- Database ------------------------------------------------------------------

variable "db" {
  description = "RDS PostgreSQL settings."
  type = object({
    instance_class        = string
    allocated_storage     = number
    max_allocated_storage = number
    multi_az              = bool
    backup_retention_days = number
    deletion_protection   = bool
    engine_version        = string
  })
  default = {
    instance_class        = "db.t4g.small"
    allocated_storage     = 20
    max_allocated_storage = 100
    multi_az              = false
    backup_retention_days = 7
    deletion_protection   = true
    engine_version        = "17"
  }
}
