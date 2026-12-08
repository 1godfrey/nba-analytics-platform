data "aws_caller_identity" "current" {}

data "aws_partition" "current" {}

module "naming" {
  source = "../../modules/naming"

  project_name = var.project_name
  environment  = var.environment
  account_id   = data.aws_caller_identity.current.account_id
  aws_region   = var.aws_region
}

locals {
  account_id  = data.aws_caller_identity.current.account_id
  name_prefix = module.naming.name_prefix

  common_tags = {
    Project     = var.project_name
    Environment = var.environment
    ManagedBy   = "Terraform"
    Owner       = var.owner
  }

  data_bucket_name = module.naming.data_bucket_name
  secret_name      = module.naming.secret_name
  budget_name      = module.naming.budget_name
}

# Created by the human-applied infrastructure/cicd root. Looked up by ARN so a
# missing boundary fails the plan early ("apply cicd first").
data "aws_iam_policy" "runtime_boundary" {
  arn = "arn:${data.aws_partition.current.partition}:iam::${local.account_id}:policy/${module.naming.runtime_boundary_policy_name}"
}
