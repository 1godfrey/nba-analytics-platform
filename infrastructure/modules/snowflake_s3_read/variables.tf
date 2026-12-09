variable "role_name" {
  description = "IAM role name (from the naming module)."
  type        = string
}

variable "bucket_name" {
  description = "Application data bucket."
  type        = string
}

variable "read_prefixes" {
  description = "Top-level prefixes Snowflake may list and read, without slashes."
  type        = list(string)
  default     = ["normalized", "manifests"]

  validation {
    condition     = length(var.read_prefixes) > 0 && alltrue([for p in var.read_prefixes : can(regex("^[a-z0-9_]+$", p))])
    error_message = "read_prefixes must be non-empty plain prefix names (no slashes or wildcards)."
  }

  validation {
    condition     = length(setintersection(toset(var.read_prefixes), toset(["raw", "quarantine", "metadata_backups"]))) == 0
    error_message = "Snowflake must not read raw/, quarantine/ or metadata_backups/."
  }
}

variable "snowflake_iam_user_arn" {
  description = "STORAGE_AWS_IAM_USER_ARN from DESC INTEGRATION (not a secret)."
  type        = string

  validation {
    condition     = can(regex("^arn:aws[a-z-]*:iam::[0-9]{12}:user/.+$", var.snowflake_iam_user_arn))
    error_message = "snowflake_iam_user_arn must be an IAM user ARN."
  }
}

variable "external_id" {
  description = "STORAGE_AWS_EXTERNAL_ID of the integration."
  type        = string

  validation {
    condition     = length(var.external_id) >= 8
    error_message = "external_id must be at least 8 characters."
  }
}

variable "partition" {
  description = "AWS partition."
  type        = string
  default     = "aws"
}
