variable "name_prefix" {
  description = "Prefix for metric filter names."
  type        = string
}

variable "environment" {
  description = "Environment (metric namespace suffix)."
  type        = string
}

variable "topic_name" {
  description = "SNS alerts topic name (from the naming module)."
  type        = string
}

variable "alarm_name_prefix" {
  description = "Alarm names are <prefix>-<alarm>; the CI apply role may manage only these."
  type        = string
}

variable "notification_emails" {
  description = "Email addresses subscribed to the alerts topic."
  type        = list(string)
  sensitive   = true

  validation {
    condition     = length(var.notification_emails) >= 1 && length(var.notification_emails) <= 5 && alltrue([for e in var.notification_emails : can(regex("^[^@\\s]+@[^@\\s]+\\.[^@\\s]+$", e))])
    error_message = "Provide 1-5 valid email addresses."
  }
}

variable "ingestion_log_group_name" {
  description = "CloudWatch log group the ingestion container logs to."
  type        = string
}

variable "failed_games_threshold" {
  description = "Alarm when a run has MORE failed games than this (known baseline: 4)."
  type        = number
  default     = 4

  validation {
    condition     = var.failed_games_threshold >= 0 && var.failed_games_threshold <= 30 && floor(var.failed_games_threshold) == var.failed_games_threshold
    error_message = "failed_games_threshold must be a whole number from 0 to 30."
  }
}

variable "run_missing_alarm_enabled" {
  description = "Create the run-missing alarm (tie it to the ingestion schedule being enabled)."
  type        = bool
  default     = true
}

variable "run_missing_hours" {
  description = "Alarm when no run has completed for this many hours (daily run + slack)."
  type        = number
  default     = 26

  validation {
    condition     = var.run_missing_hours >= 25 && var.run_missing_hours <= 168
    error_message = "run_missing_hours must be 25-168 (more than one day; at most CloudWatch's 7-day evaluation range)."
  }
}
