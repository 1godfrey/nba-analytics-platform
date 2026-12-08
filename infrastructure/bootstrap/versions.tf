terraform {
  # 1.11+ is required for native S3 state locking (use_lockfile) used by the dev
  # environment; the bootstrap itself uses local state.
  required_version = ">= 1.11.0, < 2.0.0"

  required_providers {
    aws = {
      source  = "hashicorp/aws"
      version = "~> 6.0"
    }
  }
}

provider "aws" {
  region  = var.aws_region
  profile = var.aws_profile

  # Refuses to run against any account other than the one you intend.
  allowed_account_ids = var.expected_account_id == null ? null : [var.expected_account_id]

  default_tags {
    tags = {
      Project     = var.project_name
      Environment = "shared"
      ManagedBy   = "Terraform"
      Owner       = var.owner
      Component   = "terraform-state"
    }
  }
}
