variable "aws_region" {
  description = "AWS region."
  type        = string
  default     = "us-east-2"
}

variable "aws_profile" {
  description = "Named AWS CLI profile (IAM Identity Center). This root is applied by a human only."
  type        = string
  default     = null
}

variable "expected_account_id" {
  description = "12-digit AWS account ID; Terraform refuses any other account."
  type        = string

  validation {
    condition     = can(regex("^[0-9]{12}$", var.expected_account_id))
    error_message = "expected_account_id must be a 12-digit AWS account ID."
  }
}

variable "project_name" {
  description = "Project name."
  type        = string
  default     = "nba-analytics-platform"
}

variable "environment" {
  description = "Environment whose data bucket Snowflake reads."
  type        = string
  default     = "dev"
}

variable "owner" {
  description = "Owner tag value."
  type        = string
}

# ---------------------------------------------------------------- Snowflake login

variable "snowflake_organization_name" {
  description = "Organization part of the account identifier <org>-<account> (not a secret)."
  type        = string

  validation {
    condition     = can(regex("^[A-Za-z0-9_]+$", var.snowflake_organization_name))
    error_message = "snowflake_organization_name must be the organization name only, e.g. ABCDEFG."
  }
}

variable "snowflake_account_name" {
  description = "Account part of the account identifier <org>-<account> (not a secret)."
  type        = string

  validation {
    condition     = can(regex("^[A-Za-z0-9_]+$", var.snowflake_account_name))
    error_message = "snowflake_account_name must be the account name only, e.g. AB12345."
  }
}

variable "snowflake_user" {
  description = "Service user created by setup/account_setup.sql."
  type        = string
  default     = "NBA_TERRAFORM_SVC"
}

variable "snowflake_role" {
  description = "Role Terraform uses; it owns every object this root creates."
  type        = string
  default     = "NBA_TERRAFORM"
}

variable "snowflake_warehouse" {
  description = "Warehouse created by setup/account_setup.sql (capped by its resource monitor)."
  type        = string
  default     = "NBA_WH"
}

variable "snowflake_private_key_path" {
  description = "Path to the unencrypted PKCS#8 private key, outside the repo. Only the path is configured here."
  type        = string
  default     = "~/.snowflake/nba_terraform_rsa_key.p8"
}

# ---------------------------------------------------------------- objects

variable "database_name" {
  description = "Database for the project."
  type        = string
  default     = "NBA"
}

variable "load_task_enabled" {
  description = "Start (true) or suspend (false) the daily load tasks. Created suspended; enabled after verification."
  type        = bool
  default     = false
}

variable "load_task_cron" {
  description = "CRON schedule of the root load task (Snowflake USING CRON syntax, with time zone). 30 min after the 09:15 ingestion run."
  type        = string
  default     = "45 9 * * * America/Chicago"

  validation {
    condition     = can(regex("^\\S+ \\S+ \\S+ \\S+ \\S+ [A-Za-z_]+/[A-Za-z_]+$", var.load_task_cron))
    error_message = "load_task_cron must be '<min> <hour> <dom> <month> <dow> <Area/City>'."
  }
}

variable "dbt_user" {
  description = "dbt service user created by setup/dbt_user.sql (granted NBA_TRANSFORMER here)."
  type        = string
  default     = "NBA_DBT_SVC"
}

variable "export_task_enabled" {
  description = "Start (true) or suspend (false) the public JSON export task. Created suspended; enable after the dbt model LEADERBOARDS_EXPORT exists and a manual export is verified."
  type        = bool
  default     = false
}
