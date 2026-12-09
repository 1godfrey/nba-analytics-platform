variable "role_name" {
  description = "IAM role name (from the naming module)."
  type        = string
}

variable "topic_arn" {
  description = "The alerts SNS topic (created in the dev root)."
  type        = string

  validation {
    condition     = can(regex("^arn:aws[a-z-]*:sns:[a-z0-9-]+:[0-9]{12}:[A-Za-z0-9_-]+$", var.topic_arn))
    error_message = "topic_arn must be one SNS topic ARN (no wildcards)."
  }
}

variable "snowflake_iam_user_arn" {
  description = "SF_AWS_IAM_USER_ARN from DESC NOTIFICATION INTEGRATION (not a secret)."
  type        = string

  validation {
    condition     = can(regex("^arn:aws[a-z-]*:iam::[0-9]{12}:user/.+$", var.snowflake_iam_user_arn))
    error_message = "snowflake_iam_user_arn must be an IAM user ARN."
  }
}

variable "external_id" {
  description = "SF_AWS_EXTERNAL_ID of the integration."
  type        = string

  validation {
    condition     = length(var.external_id) >= 8
    error_message = "external_id must be at least 8 characters."
  }
}
