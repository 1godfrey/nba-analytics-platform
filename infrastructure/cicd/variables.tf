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
  description = "Environment whose stack the CI roles manage."
  type        = string
  default     = "dev"
}

variable "owner" {
  description = "Owner tag value."
  type        = string
}

variable "github_owner" {
  description = "GitHub repository owner."
  type        = string
}

variable "github_repository" {
  description = "GitHub repository name."
  type        = string
  default     = "nba-analytics-platform"
}

variable "github_owner_id" {
  description = "Numeric GitHub owner ID, for immutable-ID OIDC subjects (set with github_repository_id)."
  type        = string
  default     = null
}

variable "github_repository_id" {
  description = "Numeric GitHub repository ID, for immutable-ID OIDC subjects (set with github_owner_id)."
  type        = string
  default     = null
}

variable "github_environment" {
  description = "Protected GitHub environment for applies."
  type        = string
  default     = "dev"
}

variable "create_github_oidc_provider" {
  description = "Create the account-level GitHub OIDC provider (none existed on 2026-12-07)."
  type        = bool
  default     = true
}

variable "existing_github_oidc_provider_arn" {
  description = "Existing provider ARN when create_github_oidc_provider = false."
  type        = string
  default     = null
}

variable "enable_account_s3_public_access_block" {
  description = "Block public S3 access for the whole account (the account holds only this project)."
  type        = bool
  default     = true
}
