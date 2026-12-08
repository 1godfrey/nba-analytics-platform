variable "role_name" {
  description = "Role name, e.g. nba-analytics-platform-dev-scheduler."
  type        = string
}

variable "schedule_name" {
  description = "The only schedule (in the default group) allowed to assume the role."
  type        = string

  validation {
    condition     = can(regex("^[0-9A-Za-z_.-]{1,64}$", var.schedule_name))
    error_message = "schedule_name must be an exact schedule name (no wildcards)."
  }
}

variable "project_name" {
  description = "Project tag value of the instance the role may start."
  type        = string
}

variable "environment" {
  description = "Environment tag value of the instance the role may start."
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
  description = "AWS region of the schedule and instance."
  type        = string
}

variable "partition" {
  description = "AWS partition."
  type        = string
  default     = "aws"
}
