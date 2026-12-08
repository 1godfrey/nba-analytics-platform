terraform {
  required_version = ">= 1.11.0, < 2.0.0"

  required_providers {
    aws = {
      source  = "hashicorp/aws"
      version = "~> 6.0"
    }
  }

  # Partial config: terraform init -backend-config=backend.hcl
  # key = nba-analytics-platform/cicd/terraform.tfstate (NOT readable by the CI roles)
  backend "s3" {}
}
