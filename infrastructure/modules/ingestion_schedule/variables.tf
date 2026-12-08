variable "name_prefix" {
  description = "Name prefix (description text)."
  type        = string
}

variable "schedule_name" {
  description = "Schedule name; must equal the name the scheduler role trusts."
  type        = string
}

variable "schedule_group_name" {
  description = "Project schedule group (created in the cicd root); the scheduler role trusts only this group."
  type        = string

  validation {
    condition     = var.schedule_group_name != "default"
    error_message = "Use the project schedule group, not \"default\" (the scheduler role does not trust it)."
  }
}

variable "enabled" {
  description = "ENABLED or DISABLED schedule."
  type        = bool
  default     = true
}

variable "schedule_expression" {
  description = "Scheduler expression, e.g. cron(0 9 * * ? *)."
  type        = string

  validation {
    condition     = can(regex("^(cron|rate)\\(.+\\)$", var.schedule_expression))
    error_message = "schedule_expression must be a cron(...) or rate(...) expression."
  }
}

variable "schedule_timezone" {
  description = "IANA time zone for the expression, e.g. America/Chicago."
  type        = string
}

variable "scheduler_role_arn" {
  description = "Start-only role assumed by EventBridge Scheduler (infrastructure/cicd output scheduler_role_arn)."
  type        = string

  validation {
    condition     = can(regex("^arn:aws[a-z-]*:iam::[0-9]{12}:role/[A-Za-z0-9+=,.@_-]+$", var.scheduler_role_arn))
    error_message = "scheduler_role_arn must be an IAM role ARN."
  }
}

variable "instance_id" {
  description = "Instance to start."
  type        = string
}
