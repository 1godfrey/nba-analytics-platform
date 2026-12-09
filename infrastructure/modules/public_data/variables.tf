variable "bucket_name" {
  description = "Public export bucket (from the naming module). Private; readable only through CloudFront."
  type        = string
}

variable "name_prefix" {
  description = "Prefix for the CloudFront distribution, origin access control and policies (from the naming module)."
  type        = string
}

variable "export_role_name" {
  description = "IAM role the Snowflake publish integration assumes (from the naming module)."
  type        = string
}

variable "export_prefix" {
  description = "The only top-level prefix that is written and served, without slashes. Bump it (v2) for a breaking JSON change."
  type        = string
  default     = "v1"

  validation {
    condition     = can(regex("^[a-z0-9_]+$", var.export_prefix))
    error_message = "export_prefix must be a plain prefix name (no slashes or wildcards)."
  }
}

variable "snowflake_iam_user_arn" {
  description = "STORAGE_AWS_IAM_USER_ARN of the publish integration (DESC INTEGRATION; not a secret)."
  type        = string

  validation {
    condition     = can(regex("^arn:aws[a-z-]*:iam::[0-9]{12}:user/.+$", var.snowflake_iam_user_arn))
    error_message = "snowflake_iam_user_arn must be an IAM user ARN."
  }
}

variable "external_id" {
  description = "STORAGE_AWS_EXTERNAL_ID of the publish integration."
  type        = string

  validation {
    condition     = length(var.external_id) >= 8
    error_message = "external_id must be at least 8 characters."
  }
}

variable "latest_ttl_seconds" {
  description = "CloudFront cache time for the latest file (<prefix>/leaderboards.json and anything not archived)."
  type        = number
  default     = 300

  validation {
    condition     = var.latest_ttl_seconds >= 0 && var.latest_ttl_seconds <= 3600
    error_message = "latest_ttl_seconds must be between 0 and 3600."
  }
}

variable "archive_ttl_seconds" {
  description = "CloudFront cache time for dated archive files (<prefix>/archive/*). A same-day rerun rewrites that day's file, so keep this at a day or less."
  type        = number
  default     = 86400

  validation {
    condition     = var.archive_ttl_seconds >= 0 && var.archive_ttl_seconds <= 86400
    error_message = "archive_ttl_seconds must be between 0 and 86400."
  }
}

variable "cors_allowed_origins" {
  description = "Origins allowed to fetch the JSON from a browser. The data is public, so * by default."
  type        = list(string)
  default     = ["*"]

  validation {
    condition     = length(var.cors_allowed_origins) > 0
    error_message = "cors_allowed_origins must not be empty."
  }
}

variable "noncurrent_version_expiration_days" {
  description = "Days to keep overwritten versions of exported files (the latest file is overwritten daily)."
  type        = number
  default     = 30

  validation {
    condition     = var.noncurrent_version_expiration_days >= 1
    error_message = "noncurrent_version_expiration_days must be at least 1."
  }
}

variable "price_class" {
  description = "CloudFront price class (edge locations used)."
  type        = string
  default     = "PriceClass_100"

  validation {
    condition     = contains(["PriceClass_100", "PriceClass_200", "PriceClass_All"], var.price_class)
    error_message = "price_class must be PriceClass_100, PriceClass_200 or PriceClass_All."
  }
}

variable "partition" {
  description = "AWS partition."
  type        = string
  default     = "aws"
}
