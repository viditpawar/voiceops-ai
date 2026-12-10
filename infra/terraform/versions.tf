terraform {
  # 1.11+ for write-only arguments and ephemeral resources (secrets never enter state).
  required_version = ">= 1.11.0"

  required_providers {
    aws = {
      source  = "hashicorp/aws"
      version = "~> 6.0"
    }
    random = {
      source  = "hashicorp/random"
      version = "~> 3.7"
    }
  }

  # Configure a remote backend before the first real apply, for example:
  #
  # backend "s3" {
  #   bucket       = "my-terraform-state"
  #   key          = "voiceops/production.tfstate"
  #   region       = "us-east-1"
  #   encrypt      = true
  #   use_lockfile = true
  # }
}

provider "aws" {
  region = var.aws_region

  default_tags {
    tags = local.tags
  }
}
