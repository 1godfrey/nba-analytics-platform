variable "bucket_name" {
  description = "Globally unique bucket name, e.g. nba-analytics-data-<account-id>-dev."
  type        = string

  validation {
    condition     = can(regex("^[a-z0-9][a-z0-9.-]{1,61}[a-z0-9]$", var.bucket_name))
    error_message = "bucket_name must be a valid S3 bucket name (3-63 lowercase characters)."
  }
}

variable "noncurrent_version_expiration_days" {
  description = "Days after which NONCURRENT S3 object versions expire under noncurrent_expiration_prefixes. null disables expiry."
  type        = number
  default     = 90

  validation {
    condition     = var.noncurrent_version_expiration_days == null ? true : var.noncurrent_version_expiration_days >= 30
    error_message = "Keep noncurrent versions at least 30 days (or null to keep them forever)."
  }
}

variable "noncurrent_expiration_prefixes" {
  description = "Prefixes whose noncurrent versions may expire. manifests/ is intentionally excluded."
  type        = list(string)
  default     = ["raw/", "normalized/", "quarantine/", "metadata_backups/"]

  validation {
    condition     = alltrue([for p in var.noncurrent_expiration_prefixes : endswith(p, "/") && !startswith(p, "manifests")])
    error_message = "Prefixes must end with '/' and must not include manifests/."
  }
}

variable "smoke_test_expiration_days" {
  description = "Days after which synthetic objects under smoke_tests/ expire."
  type        = number
  default     = 7

  validation {
    condition     = var.smoke_test_expiration_days >= 1
    error_message = "smoke_test_expiration_days must be at least 1."
  }
}
