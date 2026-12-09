provider "aws" {
  region              = var.aws_region
  profile             = var.aws_profile
  allowed_account_ids = [var.expected_account_id]

  default_tags {
    tags = {
      Project     = var.project_name
      Environment = var.environment
      ManagedBy   = "Terraform"
      Owner       = var.owner
      Component   = "snowflake"
    }
  }
}

# Key-pair (JWT) login as the service user created by setup/account_setup.sql.
# The private key is read from a file outside the repo at plan/apply time. Provider
# configuration is not written to state or to saved plans.
provider "snowflake" {
  organization_name = var.snowflake_organization_name
  account_name      = var.snowflake_account_name
  user              = var.snowflake_user
  role              = var.snowflake_role
  warehouse         = var.snowflake_warehouse
  authenticator     = "SNOWFLAKE_JWT"
  private_key       = file(pathexpand(var.snowflake_private_key_path))

  # Still preview resources in provider 2.x.
  preview_features_enabled = ["snowflake_table_resource", "snowflake_notification_integration_resource"]
}
