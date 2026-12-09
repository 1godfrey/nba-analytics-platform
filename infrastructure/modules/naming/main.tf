# Single source of truth for resource names shared by the cicd and dev roots.
# No resources, no provider.

terraform {
  required_version = ">= 1.11.0, < 2.0.0"
}

variable "project_name" {
  description = "Project name."
  type        = string
}

variable "environment" {
  description = "Environment name."
  type        = string
}

variable "account_id" {
  description = "AWS account ID."
  type        = string
}

variable "aws_region" {
  description = "AWS region."
  type        = string
}

locals {
  prefix = "${var.project_name}-${var.environment}"
}

output "name_prefix" {
  description = "Prefix for most resource names."
  value       = local.prefix
}

output "data_bucket_name" {
  description = "Application data bucket."
  value       = "nba-analytics-data-${var.account_id}-${var.environment}"
}

output "state_bucket_name" {
  description = "Terraform state bucket (created by infrastructure/bootstrap)."
  value       = "${var.project_name}-tfstate-${var.account_id}-${var.aws_region}"
}

output "state_key" {
  description = "State key of the environment stack."
  value       = "${var.project_name}/${var.environment}/terraform.tfstate"
}

output "secret_name" {
  description = "BBS API secret name."
  value       = "${var.project_name}/${var.environment}/bbs-api"
}

output "budget_name" {
  description = "Monthly cost budget name."
  value       = "${local.prefix}-monthly-cost"
}

output "runtime_role_name" {
  description = "EC2 runtime role and instance profile name."
  value       = "${local.prefix}-ec2-runtime"
}

output "scheduler_role_name" {
  description = "Role EventBridge Scheduler assumes to start the instance (created in the cicd root)."
  value       = "${local.prefix}-scheduler"
}

output "schedule_group_name" {
  description = "EventBridge Scheduler schedule group for this environment (created in the cicd root)."
  value       = local.prefix
}

output "ingestion_schedule_name" {
  description = "EventBridge Scheduler schedule that starts the instance for the daily ingestion run."
  value       = "${local.prefix}-ingestion-start"
}

output "runtime_boundary_policy_name" {
  description = "Permissions boundary policy for the runtime role."
  value       = "${local.prefix}-ec2-runtime-boundary"
}

output "snowflake_s3_read_role_name" {
  description = "Role the Snowflake storage integration assumes to read published data (created in the snowflake root)."
  value       = "${local.prefix}-snowflake-read"
}

output "alerts_topic_name" {
  description = "SNS topic for operational alerts (created in the dev root)."
  value       = "${local.prefix}-alerts"
}

output "alarm_name_prefix" {
  description = "Every CloudWatch alarm of this environment is named <prefix>-<alarm>."
  value       = local.prefix
}

output "snowflake_alerts_role_name" {
  description = "Role the Snowflake notification integration assumes to publish task errors to the alerts topic (created in the snowflake root)."
  value       = "${local.prefix}-snowflake-alerts"
}

output "public_data_bucket_name" {
  description = "Bucket for the public static JSON export, served only through CloudFront (created in the snowflake root)."
  value       = "nba-analytics-public-${var.account_id}-${var.environment}"
}

output "snowflake_export_role_name" {
  description = "Role the Snowflake publish integration assumes to write the static JSON export (created in the snowflake root)."
  value       = "${local.prefix}-snowflake-export"
}

output "public_cdn_name" {
  description = "Prefix for the CloudFront distribution, OAC and policies of the public export."
  value       = "${local.prefix}-public"
}
