variable "name_prefix" {
  description = "Prefix for resource names, e.g. nba-analytics-platform-dev."
  type        = string
}

variable "aws_region" {
  description = "Region (used for the S3 gateway endpoint service name)."
  type        = string
}

variable "vpc_cidr" {
  description = "VPC CIDR block."
  type        = string

  validation {
    condition     = can(cidrhost(var.vpc_cidr, 0))
    error_message = "vpc_cidr must be a valid IPv4 CIDR block."
  }
}

variable "public_subnet_cidr" {
  description = "Public subnet CIDR block (must be inside vpc_cidr)."
  type        = string

  validation {
    condition     = can(cidrhost(var.public_subnet_cidr, 0))
    error_message = "public_subnet_cidr must be a valid IPv4 CIDR block."
  }
}

variable "availability_zone" {
  description = "Availability zone for the subnet (the EC2 instance and data volume must share it)."
  type        = string
}

variable "egress_tcp_ports" {
  description = "Outbound TCP ports allowed to 0.0.0.0/0. Default is HTTPS only."
  type        = list(number)
  default     = [443]

  validation {
    condition     = alltrue([for p in var.egress_tcp_ports : p >= 1 && p <= 65535])
    error_message = "Ports must be between 1 and 65535."
  }
}

variable "enable_s3_gateway_endpoint" {
  description = "Create a (free) S3 gateway VPC endpoint."
  type        = bool
  default     = true
}
