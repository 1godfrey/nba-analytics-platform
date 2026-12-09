# NBA Analytics Platform - dev environment.
# Applied by GitHub Actions on merge to main (or by a human); see .github/workflows.
# No Airflow, Snowflake, dbt or application deployment happens here (the host
# side of the daily ingestion run is in deploy/ec2).

module "networking" {
  source = "../../modules/networking"

  name_prefix                = local.name_prefix
  aws_region                 = var.aws_region
  vpc_cidr                   = var.vpc_cidr
  public_subnet_cidr         = var.public_subnet_cidr
  availability_zone          = var.availability_zone
  egress_tcp_ports           = var.egress_tcp_ports
  enable_s3_gateway_endpoint = var.enable_s3_gateway_endpoint
}

module "s3" {
  source = "../../modules/s3"

  bucket_name                        = local.data_bucket_name
  noncurrent_version_expiration_days = var.noncurrent_version_expiration_days
  smoke_test_expiration_days         = var.smoke_test_expiration_days
}

module "secrets" {
  source = "../../modules/secrets"

  secret_name             = local.secret_name
  recovery_window_in_days = var.secret_recovery_window_days
}

module "monitoring" {
  source = "../../modules/monitoring"

  project_name      = var.project_name
  environment       = var.environment
  retention_in_days = var.log_retention_days
}

module "iam" {
  source = "../../modules/iam"

  name_prefix     = local.name_prefix
  data_bucket_arn = module.s3.bucket_arn
  secret_arn      = module.secrets.bbs_api_secret_arn
  log_group_arns  = module.monitoring.log_group_arns

  permissions_boundary_arn = data.aws_iam_policy.runtime_boundary.arn
}

module "ec2" {
  source = "../../modules/ec2"

  name_prefix              = local.name_prefix
  aws_region               = var.aws_region
  availability_zone        = module.networking.availability_zone
  subnet_id                = module.networking.public_subnet_id
  security_group_id        = module.networking.security_group_id
  instance_profile_name    = module.iam.ec2_instance_profile_name
  instance_type            = var.instance_type
  root_volume_size_gib     = var.root_volume_size_gib
  data_volume_size_gib     = var.data_volume_size_gib
  termination_protection   = var.termination_protection
  bootstrap_log_group_name = module.monitoring.log_group_names["bootstrap"]

  # The instance profile's permissions must exist before first boot, or the
  # bootstrap log upload and SSM registration can race the role policy.
  depends_on = [module.iam]
}

# Daily start for the ingestion run. The schedule group and start-only role are
# created in the human-applied cicd root; the role trusts only that group.
module "ingestion_schedule" {
  source = "../../modules/ingestion_schedule"

  name_prefix         = local.name_prefix
  schedule_name       = module.naming.ingestion_schedule_name
  schedule_group_name = module.naming.schedule_group_name
  enabled             = var.ingestion_schedule_enabled
  schedule_expression = var.ingestion_schedule_expression
  schedule_timezone   = var.ingestion_schedule_timezone
  scheduler_role_arn  = "arn:${data.aws_partition.current.partition}:iam::${local.account_id}:role/${module.naming.scheduler_role_name}"
  instance_id         = module.ec2.instance_id
}

module "alerting" {
  source = "../../modules/alerting"

  name_prefix               = local.name_prefix
  environment               = var.environment
  topic_name                = module.naming.alerts_topic_name
  alarm_name_prefix         = module.naming.alarm_name_prefix
  notification_emails       = var.budget_notification_emails
  ingestion_log_group_name  = module.monitoring.log_group_names["ingestion"]
  failed_games_threshold    = var.alert_failed_games_threshold
  run_missing_alarm_enabled = var.ingestion_schedule_enabled
}

module "budget" {
  source = "../../modules/budget"

  budget_name            = local.budget_name
  monthly_limit_usd      = var.budget_amount_usd
  actual_thresholds_usd  = var.budget_actual_thresholds_usd
  forecast_threshold_usd = var.budget_forecast_threshold_usd
  notification_emails    = var.budget_notification_emails
  cost_filter_tag        = var.budget_cost_filter_tag
}

# GitHub OIDC roles and the runtime permissions boundary live in infrastructure/cicd
# (applied by a human), so CI can never modify its own permissions.
