variable "secret_name" {
  description = "Secrets Manager secret name, e.g. nba-analytics-platform/dev/bbs-api."
  type        = string
}

variable "recovery_window_in_days" {
  description = "Days a deleted secret can still be restored (7-30)."
  type        = number
  default     = 30

  validation {
    condition     = var.recovery_window_in_days >= 7 && var.recovery_window_in_days <= 30
    error_message = "recovery_window_in_days must be between 7 and 30 (0 = immediate deletion is not allowed here)."
  }
}
