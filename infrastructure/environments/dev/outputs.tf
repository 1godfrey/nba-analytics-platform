# Non-secret outputs only. Consumers:
#   [S3Storage]  Phase 3 storage adapter   [Snowflake]  Phase 4 integration
#   [GHA]        GitHub Actions workflows  [Ops]        operators / smoke tests
# GitHub OIDC role ARNs are outputs of infrastructure/cicd.

output "aws_account_id" {
  description = "[Ops] AWS account ID."
  value       = local.account_id
}

output "aws_region" {
  description = "[S3Storage][Snowflake][GHA] AWS region."
  value       = var.aws_region
}

output "vpc_id" {
  description = "[Ops] VPC ID."
  value       = module.networking.vpc_id
}

output "subnet_id" {
  description = "[Ops] Public subnet ID."
  value       = module.networking.public_subnet_id
}

output "security_group_id" {
  description = "[Ops] Application security group (no inbound rules)."
  value       = module.networking.security_group_id
}

output "ec2_instance_id" {
  description = "[Ops][GHA] EC2 instance ID (SSM target)."
  value       = module.ec2.instance_id
}

output "ec2_private_ip" {
  description = "[Ops] EC2 private IPv4."
  value       = module.ec2.private_ip
}

output "ec2_public_ip" {
  description = "[Ops] EC2 public IPv4 (egress only; changes on stop/start)."
  value       = module.ec2.public_ip
}

output "ec2_ami_id" {
  description = "[Ops] AMI the instance runs."
  value       = module.ec2.ami_id
}

output "ec2_runtime_role_arn" {
  description = "[S3Storage] Role whose credentials the ingestion container receives via IMDSv2."
  value       = module.iam.ec2_runtime_role_arn
}

output "ec2_instance_profile_name" {
  description = "[Ops] Instance profile name."
  value       = module.iam.ec2_instance_profile_name
}

output "app_data_volume_id" {
  description = "[Ops] Persistent application data EBS volume ID."
  value       = module.ec2.data_volume_id
}

output "app_data_mount_point" {
  description = "[S3Storage] Host path of the persistent data volume (SQLite metadata lives under it)."
  value       = module.ec2.data_mount_point
}

output "app_data_bucket_name" {
  description = "[S3Storage][Snowflake] Application data bucket name (S3_BUCKET_NAME)."
  value       = module.s3.bucket_name
}

output "app_data_bucket_arn" {
  description = "[Snowflake] Application data bucket ARN (for the future read-only role)."
  value       = module.s3.bucket_arn
}

output "terraform_state_bucket_name" {
  description = "[GHA] Terraform state bucket."
  value       = module.naming.state_bucket_name
}

output "bbs_api_secret_arn" {
  description = "[S3Storage] ARN of the BBS API secret (the value is never output)."
  value       = module.secrets.bbs_api_secret_arn
}

output "bbs_api_secret_name" {
  description = "[Ops] Name of the BBS API secret."
  value       = module.secrets.bbs_api_secret_name
}

output "log_group_names" {
  description = "[S3Storage][Ops] CloudWatch log groups by component."
  value       = module.monitoring.log_group_names
}

output "budget_name" {
  description = "[Ops] AWS Budgets budget name."
  value       = module.budget.budget_name
}

output "runtime_boundary_policy_arn" {
  description = "[Ops] Permissions boundary on the runtime role (managed in infrastructure/cicd)."
  value       = data.aws_iam_policy.runtime_boundary.arn
}

output "ingestion_schedule_name" {
  description = "[Ops] EventBridge Scheduler schedule that starts the instance for the daily ingestion run."
  value       = module.ingestion_schedule.schedule_name
}

output "ssm_connect_command" {
  description = "[Ops] Open a shell on the host via Session Manager."
  value       = "aws ssm start-session --target ${module.ec2.instance_id} --region ${var.aws_region}"
}

output "alerts_topic_arn" {
  description = "SNS topic for operational alerts (email; the Snowflake task error integration publishes here too)."
  value       = module.alerting.topic_arn
}

output "alarm_names" {
  description = "CloudWatch alarms that email the alerts topic."
  value       = module.alerting.alarm_names
}
