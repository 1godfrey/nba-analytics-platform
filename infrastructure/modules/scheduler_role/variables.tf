variable "role_name" {
  description = "Role name, e.g. nba-analytics-platform-dev-scheduler."
  type        = string
}

variable "schedule_group_name" {
  description = "Schedule group to create; only its schedules may assume the role."
  type        = string

  validation {
    condition     = can(regex("^[0-9A-Za-z_.-]{1,64}$", var.schedule_group_name)) && var.schedule_group_name != "default"
    error_message = "schedule_group_name must be an exact, project-specific group name (no wildcards, not \"default\")."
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
