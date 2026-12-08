variable "policy_name" {
  description = "Boundary policy name, e.g. nba-analytics-platform-dev-ec2-runtime-boundary."
  type        = string
}

variable "project_name" {
  description = "Project name (secret and log group ARN patterns)."
  type        = string
}

variable "environment" {
  description = "Environment name (secret and log group ARN patterns)."
  type        = string
}

variable "account_id" {
  description = "AWS account ID."
  type        = string
}

variable "aws_region" {
  description = "AWS region."
  type        = string
}

variable "partition" {
  description = "AWS partition."
  type        = string
  default     = "aws"
}

variable "data_bucket_name" {
  description = "Application data bucket name."
  type        = string
}
