terraform {
  required_version = ">= 1.11.0, < 2.0.0"

  required_providers {
    aws = {
      source  = "hashicorp/aws"
      version = "~> 6.0"
    }
    snowflake = {
      source  = "snowflakedb/snowflake"
      version = "~> 2.24"
    }
  }

  # Partial config: terraform init -backend-config=backend.hcl
  # key = nba-analytics-platform/snowflake/terraform.tfstate (NOT readable by the CI roles)
  backend "s3" {}
}
