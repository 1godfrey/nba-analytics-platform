# CI/CD identity and account guardrails. Applied by a HUMAN (admin SSO profile)
# only; GitHub Actions never plans or applies this root and its roles cannot
# read its state. Order: bootstrap -> cicd -> environments/dev.

data "aws_caller_identity" "current" {}

data "aws_partition" "current" {}

module "naming" {
  source = "../modules/naming"

  project_name = var.project_name
  environment  = var.environment
  account_id   = data.aws_caller_identity.current.account_id
  aws_region   = var.aws_region
}

# Account-wide: no bucket in this account can be made public, even if a bucket
# policy or bucket-level setting is later changed. The CI roles cannot alter it.
resource "aws_s3_account_public_access_block" "this" {
  count = var.enable_account_s3_public_access_block ? 1 : 0

  block_public_acls       = true
  block_public_policy     = true
  ignore_public_acls      = true
  restrict_public_buckets = true
}

locals {
  runtime_boundary_policy_arn = "arn:${data.aws_partition.current.partition}:iam::${data.aws_caller_identity.current.account_id}:policy/${module.naming.runtime_boundary_policy_name}"
}

module "runtime_boundary" {
  source = "../modules/runtime_boundary"

  policy_name      = module.naming.runtime_boundary_policy_name
  project_name     = var.project_name
  environment      = var.environment
  account_id       = data.aws_caller_identity.current.account_id
  aws_region       = var.aws_region
  partition        = data.aws_partition.current.partition
  data_bucket_name = module.naming.data_bucket_name
}

module "github_oidc" {
  source = "../modules/github_oidc"

  name_prefix                = module.naming.name_prefix
  project_name               = var.project_name
  environment                = var.environment
  account_id                 = data.aws_caller_identity.current.account_id
  aws_region                 = var.aws_region
  partition                  = data.aws_partition.current.partition
  github_owner               = var.github_owner
  github_repository          = var.github_repository
  github_owner_id            = var.github_owner_id
  github_repository_id       = var.github_repository_id
  github_environment         = var.github_environment
  create_oidc_provider       = var.create_github_oidc_provider
  existing_oidc_provider_arn = var.existing_github_oidc_provider_arn
  state_bucket_name          = module.naming.state_bucket_name
  state_key                  = module.naming.state_key
  data_bucket_name           = module.naming.data_bucket_name
  budget_name                = module.naming.budget_name
  runtime_role_name          = module.naming.runtime_role_name
  alerts_topic_name          = module.naming.alerts_topic_name
  alarm_name_prefix          = module.naming.alarm_name_prefix
  scheduler_role_name        = module.naming.scheduler_role_name
  ingestion_schedule_name    = module.naming.ingestion_schedule_name
  schedule_group_name        = module.naming.schedule_group_name
  # Known at plan time (same name the runtime_boundary module creates), so the
  # CI policies can be reviewed and size-checked in the plan.
  runtime_boundary_policy_arn = local.runtime_boundary_policy_arn
}

# Schedule group + start-only role for the daily ingestion schedule (the schedule
# itself is in environments/dev, applied by CI). CI cannot create IAM roles, so
# they live here.
module "scheduler_role" {
  source = "../modules/scheduler_role"

  role_name           = module.naming.scheduler_role_name
  schedule_group_name = module.naming.schedule_group_name
  project_name        = var.project_name
  environment         = var.environment
  account_id          = data.aws_caller_identity.current.account_id
  aws_region          = var.aws_region
  partition           = data.aws_partition.current.partition
}

# Managed policies are capped at 6,144 non-whitespace characters.
check "policy_sizes" {
  assert {
    condition = alltrue([
      for k, doc in module.github_oidc.policy_documents : length(replace(doc, "/\\s/", "")) <= 6144
    ])
    error_message = "A GitHub Terraform policy exceeds the 6,144-character managed policy limit."
  }
}

# The precomputed boundary ARN given to the CI policies must be the policy that is created.
check "runtime_boundary_arn" {
  assert {
    condition     = module.runtime_boundary.policy_arn == local.runtime_boundary_policy_arn
    error_message = "runtime_boundary policy ARN differs from the ARN used in the CI policies."
  }
}
