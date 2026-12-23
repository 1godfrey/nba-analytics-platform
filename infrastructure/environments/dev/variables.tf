# ---- account / provider ------------------------------------------------------
variable "aws_region" {
  description = "AWS region."
  type        = string
  default     = "us-east-2"
}

variable "aws_profile" {
  description = "Named AWS CLI profile (IAM Identity Center recommended). null uses the default credential chain."
  type        = string
  default     = null
}

variable "expected_account_id" {
  description = "12-digit AWS account ID. Terraform refuses to run in any other account."
  type        = string

  validation {
    condition     = can(regex("^[0-9]{12}$", var.expected_account_id))
    error_message = "expected_account_id must be a 12-digit AWS account ID."
  }
}

# ---- naming / tags -----------------------------------------------------------
variable "project_name" {
  description = "Project name used in names and tags."
  type        = string
  default     = "nba-analytics-platform"

  validation {
    condition     = can(regex("^[a-z0-9][a-z0-9-]{2,30}$", var.project_name))
    error_message = "project_name must be 3-31 lowercase letters, digits or hyphens."
  }
}

variable "environment" {
  description = "Environment name."
  type        = string
  default     = "dev"

  validation {
    condition     = contains(["dev", "staging", "prod"], var.environment)
    error_message = "environment must be dev, staging or prod."
  }
}

variable "owner" {
  description = "Owner tag value (a name or team; avoid email addresses in tags)."
  type        = string
}

# ---- networking --------------------------------------------------------------
variable "vpc_cidr" {
  description = "VPC CIDR."
  type        = string
  default     = "10.20.0.0/16"
}

variable "public_subnet_cidr" {
  description = "Public subnet CIDR (inside vpc_cidr)."
  type        = string
  default     = "10.20.1.0/24"
}

variable "availability_zone" {
  description = "Availability zone for the subnet, instance and data volume."
  type        = string
  default     = "us-east-2a"

  validation {
    condition     = can(regex("^[a-z]{2}-[a-z]+-[0-9][a-z]$", var.availability_zone))
    error_message = "availability_zone must look like us-east-2a."
  }
}

variable "egress_tcp_ports" {
  description = "Outbound TCP ports allowed to the internet. HTTPS covers BBS, Snowflake, Docker Hub, GitHub, dnf, SSM and AWS APIs."
  type        = list(number)
  default     = [443]
}

variable "enable_s3_gateway_endpoint" {
  description = "Create a free S3 gateway VPC endpoint."
  type        = bool
  default     = true
}

# ---- compute -----------------------------------------------------------------
variable "instance_type" {
  description = "EC2 instance type."
  type        = string
  default     = "t3.medium"
}

variable "root_volume_size_gib" {
  description = "Root gp3 volume size (GiB)."
  type        = number
  default     = 15
}

variable "data_volume_size_gib" {
  description = "Persistent data gp3 volume size (GiB)."
  type        = number
  default     = 15
}

variable "termination_protection" {
  description = "Enable EC2 termination protection."
  type        = bool
  default     = false
}

# ---- daily ingestion schedule ------------------------------------------------
# The host's systemd timer (deploy/ec2) runs the job 15 minutes after this start.
variable "ingestion_schedule_enabled" {
  description = "Start the instance daily for the ingestion run. Also controls the run-missing alarm."
  type        = bool
  # Paused 2026-12-23 at the owner's request; set back to true to resume.
  default = false
}

variable "ingestion_schedule_expression" {
  description = "When the instance is started (EventBridge Scheduler expression)."
  type        = string
  default     = "cron(0 9 * * ? *)"
}

variable "ingestion_schedule_timezone" {
  description = "Time zone of ingestion_schedule_expression (America/Chicago follows CST/CDT)."
  type        = string
  default     = "America/Chicago"
}

# ---- storage -----------------------------------------------------------------
variable "noncurrent_version_expiration_days" {
  description = "Days before NONCURRENT S3 object versions expire (raw/, normalized/, quarantine/, metadata_backups/). null keeps them forever."
  type        = number
  default     = 90
}

variable "smoke_test_expiration_days" {
  description = "Days before synthetic smoke_tests/ objects expire."
  type        = number
  default     = 7
}

# ---- secrets / logs ----------------------------------------------------------
variable "secret_recovery_window_days" {
  description = "Recovery window for the BBS API secret (7-30 days)."
  type        = number
  default     = 30
}

variable "log_retention_days" {
  description = "CloudWatch log retention (days)."
  type        = number
  default     = 7
}

# ---- budget ------------------------------------------------------------------
variable "budget_amount_usd" {
  description = "Monthly AWS cost budget (USD)."
  type        = number
  default     = 50
}

variable "budget_actual_thresholds_usd" {
  description = "ACTUAL spend alert thresholds (USD)."
  type        = list(number)
  default     = [25, 40, 50]
}

variable "budget_forecast_threshold_usd" {
  description = "FORECASTED spend alert threshold (USD). null disables."
  type        = number
  default     = 50
}

variable "budget_notification_emails" {
  description = "Email addresses for budget alerts. No default: terraform.tfvars locally, BUDGET_ALERT_EMAIL secret in CI."
  type        = list(string)
  sensitive   = true # keeps the address out of plan output and public PR comments
}

variable "budget_cost_filter_tag" {
  description = "Optional {key, value} cost allocation tag that scopes the budget to this project. null = whole account."
  type = object({
    key   = string
    value = string
  })
  default = null
}

variable "alert_failed_games_threshold" {
  description = "Email when a daily run has MORE failed games than this (known baseline on 2026-12-08: 4 points-mismatch games)."
  type        = number
  default     = 4
}
