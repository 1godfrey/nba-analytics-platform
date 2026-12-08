variable "name_prefix" {
  description = "Prefix for resource names."
  type        = string
}

variable "aws_region" {
  description = "AWS region (passed to the bootstrap script)."
  type        = string
}

variable "availability_zone" {
  description = "AZ of the subnet; the data volume is created in the same AZ."
  type        = string
}

variable "subnet_id" {
  description = "Subnet for the instance."
  type        = string
}

variable "security_group_id" {
  description = "Security group for the instance."
  type        = string
}

variable "instance_profile_name" {
  description = "IAM instance profile name."
  type        = string
}

variable "instance_type" {
  description = "EC2 instance type (x86_64, T3 family recommended)."
  type        = string
  default     = "t3.medium"

  validation {
    condition     = can(regex("^t3a?\\.(micro|small|medium|large|xlarge)$", var.instance_type))
    error_message = "Use a t3/t3a micro..xlarge instance type (x86_64, burstable, standard credits)."
  }
}

variable "ami_ssm_parameter" {
  description = "AWS public SSM parameter that resolves the latest Amazon Linux 2023 x86_64 AMI."
  type        = string
  default     = "/aws/service/ami-amazon-linux-latest/al2023-ami-kernel-default-x86_64"
}

variable "ami_id_override" {
  description = "Optional explicit AMI ID (for reproducible rebuilds). null uses the SSM parameter."
  type        = string
  default     = null
}

variable "root_volume_size_gib" {
  description = "Root gp3 volume size (GiB)."
  type        = number
  default     = 15

  validation {
    condition     = var.root_volume_size_gib >= 10 && var.root_volume_size_gib <= 100
    error_message = "root_volume_size_gib must be between 10 and 100."
  }
}

variable "data_volume_size_gib" {
  description = "Persistent application data gp3 volume size (GiB). Can be grown later, never shrunk."
  type        = number
  default     = 15

  validation {
    condition     = var.data_volume_size_gib >= 5 && var.data_volume_size_gib <= 200
    error_message = "data_volume_size_gib must be between 5 and 200."
  }
}

variable "termination_protection" {
  description = "Enable EC2 API termination protection."
  type        = bool
  default     = false
}

variable "platform_root" {
  description = "Root directory for the platform on the host."
  type        = string
  default     = "/opt/nba-platform"
}

variable "app_uid" {
  description = "UID/GID of the host service account; matches the ingestion container user (10001)."
  type        = number
  default     = 10001
}

variable "docker_compose_version" {
  description = "Docker Compose v2 plugin release tag."
  type        = string
  default     = "v5.8.1"
}

variable "docker_compose_sha256" {
  description = "SHA-256 of docker-compose-linux-x86_64 for docker_compose_version (from the release's .sha256 file)."
  type        = string
  default     = "cf2713394ca63900da5d00e0be12045634cea93a504e1ab2f2ae24eed7f2d359"

  validation {
    condition     = can(regex("^[0-9a-f]{64}$", var.docker_compose_sha256))
    error_message = "docker_compose_sha256 must be a 64-character lowercase hex SHA-256."
  }
}

variable "bootstrap_log_group_name" {
  description = "CloudWatch log group that receives the bootstrap log."
  type        = string
}
