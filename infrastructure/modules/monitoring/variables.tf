variable "project_name" {
  description = "Project name used in log group names."
  type        = string
}

variable "environment" {
  description = "Environment name used in log group names."
  type        = string
}

variable "components" {
  description = "One log group is created per component."
  type        = list(string)
  default     = ["ingestion", "airflow", "bootstrap"]
}

variable "retention_in_days" {
  description = "Log retention in days. Must be a value CloudWatch Logs supports."
  type        = number
  default     = 7

  validation {
    condition     = contains([1, 3, 5, 7, 14, 30, 60, 90, 120, 150, 180, 365], var.retention_in_days)
    error_message = "retention_in_days must be one of 1, 3, 5, 7, 14, 30, 60, 90, 120, 150, 180, 365 (indefinite retention is not allowed)."
  }
}
