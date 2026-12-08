variable "budget_name" {
  description = "Budget name (unique within the account)."
  type        = string
}

variable "monthly_limit_usd" {
  description = "Monthly budget amount in USD."
  type        = number

  validation {
    condition     = var.monthly_limit_usd > 0
    error_message = "monthly_limit_usd must be positive."
  }
}

variable "actual_thresholds_usd" {
  description = "Absolute USD amounts of ACTUAL spend that trigger an email."
  type        = list(number)
  default     = [25, 40, 50]
}

variable "forecast_threshold_usd" {
  description = "Absolute USD amount of FORECASTED spend that triggers an email. null disables it."
  type        = number
  default     = 50
}

variable "notification_emails" {
  description = "Email addresses that receive budget alerts (1-10)."
  type        = list(string)

  validation {
    condition     = length(var.notification_emails) >= 1 && length(var.notification_emails) <= 10 && alltrue([for e in var.notification_emails : can(regex("^[^@\\s]+@[^@\\s]+\\.[^@\\s]+$", e))])
    error_message = "Provide 1-10 valid email addresses."
  }
}

variable "cost_filter_tag" {
  description = "Optional {key, value} cost allocation tag to scope the budget. null = whole account."
  type = object({
    key   = string
    value = string
  })
  default = null
}
