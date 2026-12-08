variable "aws_region" {
  description = "Region for the Terraform state bucket."
  type        = string
  default     = "us-east-2"
}

variable "aws_profile" {
  description = "Named AWS CLI profile (IAM Identity Center recommended). null uses the default credential chain."
  type        = string
  default     = null
}

variable "expected_account_id" {
  description = "12-digit AWS account ID this configuration may run against. Strongly recommended: Terraform refuses to run in any other account."
  type        = string
  default     = null

  validation {
    condition     = var.expected_account_id == null || can(regex("^[0-9]{12}$", var.expected_account_id))
    error_message = "expected_account_id must be a 12-digit AWS account ID."
  }
}

variable "project_name" {
  description = "Project name used in resource names and tags."
  type        = string
  default     = "nba-analytics-platform"

  validation {
    condition     = can(regex("^[a-z0-9][a-z0-9-]{2,30}$", var.project_name))
    error_message = "project_name must be 3-31 lowercase letters, digits or hyphens."
  }
}

variable "owner" {
  description = "Owner tag value (a name or team, not an email address)."
  type        = string
  default     = "unassigned"
}

variable "noncurrent_state_version_retention_days" {
  description = "Days to keep superseded state versions (the recovery window for corrupted or overwritten state)."
  type        = number
  default     = 90

  validation {
    condition     = var.noncurrent_state_version_retention_days >= 30
    error_message = "Keep superseded state versions for at least 30 days."
  }
}
