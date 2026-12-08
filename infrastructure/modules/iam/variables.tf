variable "name_prefix" {
  description = "Prefix for IAM names, e.g. nba-analytics-platform-dev."
  type        = string
}

variable "data_bucket_arn" {
  description = "ARN of the application data bucket."
  type        = string
}

variable "data_prefixes" {
  description = "Prefixes the runtime role may read and write (no delete)."
  type        = list(string)
  default     = ["raw/", "normalized/", "quarantine/", "manifests/", "metadata_backups/", "smoke_tests/"]

  validation {
    condition     = length(var.data_prefixes) > 0 && alltrue([for p in var.data_prefixes : endswith(p, "/") && !startswith(p, "/") && !strcontains(p, "*")])
    error_message = "Each prefix must be non-empty, end with '/', not start with '/', and contain no wildcards."
  }
}

variable "secret_arn" {
  description = "ARN of the single Secrets Manager secret the runtime role may read."
  type        = string
}

variable "permissions_boundary_arn" {
  description = "Managed policy ARN used as the runtime role's permissions boundary (null = none)."
  type        = string
  default     = null
}

variable "log_group_arns" {
  description = "Map of component => CloudWatch log group ARN the runtime role may write to."
  type        = map(string)
}
