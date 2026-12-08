variable "name_prefix" {
  description = "Prefix for IAM names, e.g. nba-analytics-platform-dev."
  type        = string
}

variable "project_name" {
  description = "Project name (tag value and ARN patterns)."
  type        = string
}

variable "environment" {
  description = "Environment name (ARN patterns)."
  type        = string
}

variable "account_id" {
  description = "AWS account ID."
  type        = string

  validation {
    condition     = can(regex("^[0-9]{12}$", var.account_id))
    error_message = "account_id must be 12 digits."
  }
}

variable "aws_region" {
  description = "AWS region the apply role may change resources in."
  type        = string
}

variable "partition" {
  description = "AWS partition."
  type        = string
  default     = "aws"
}

variable "github_owner" {
  description = "GitHub user or organization that owns the repository."
  type        = string

  validation {
    condition     = can(regex("^[A-Za-z0-9](?:[A-Za-z0-9-]{0,38})$", var.github_owner))
    error_message = "github_owner must be a valid GitHub user or organization name (no wildcards)."
  }
}

variable "github_repository" {
  description = "Repository name (without the owner)."
  type        = string

  validation {
    condition     = can(regex("^[A-Za-z0-9._-]{1,100}$", var.github_repository))
    error_message = "github_repository must be a repository name without wildcards or slashes."
  }
}

variable "github_environment" {
  description = "Protected GitHub environment whose jobs may assume the apply role."
  type        = string
  default     = "dev"

  validation {
    condition     = can(regex("^[A-Za-z0-9._-]{1,255}$", var.github_environment))
    error_message = "github_environment must not contain wildcards."
  }
}

variable "create_oidc_provider" {
  description = "Create the account-level GitHub OIDC provider. Set false if it already exists."
  type        = bool
  default     = true
}

variable "existing_oidc_provider_arn" {
  description = "ARN of an existing GitHub OIDC provider (required when create_oidc_provider = false)."
  type        = string
  default     = null

  validation {
    condition = var.create_oidc_provider ? var.existing_oidc_provider_arn == null : can(
      regex("^arn:aws[a-z-]*:iam::[0-9]{12}:oidc-provider/token\\.actions\\.githubusercontent\\.com$", var.existing_oidc_provider_arn)
    )
    error_message = "Set existing_oidc_provider_arn (the token.actions.githubusercontent.com provider) only when create_oidc_provider = false."
  }
}

variable "state_bucket_name" {
  description = "Terraform state bucket name."
  type        = string
}

variable "state_key" {
  description = "State object key of the stack CI manages, e.g. nba-analytics-platform/dev/terraform.tfstate."
  type        = string
}

variable "data_bucket_name" {
  description = "Application data bucket name."
  type        = string
}

variable "budget_name" {
  description = "Budget name managed by the stack."
  type        = string
}

variable "runtime_role_name" {
  description = "EC2 runtime role (and instance profile) name the apply role may manage."
  type        = string
}

variable "runtime_boundary_policy_arn" {
  description = "Permissions boundary the runtime role must carry."
  type        = string
}

variable "allowed_instance_type_patterns" {
  description = "Instance types the apply role may launch."
  type        = list(string)
  default     = ["t3.*", "t3a.*"]
}

variable "max_volume_size_gib" {
  description = "Largest EBS volume (GiB) the apply role may create."
  type        = number
  default     = 64
}
