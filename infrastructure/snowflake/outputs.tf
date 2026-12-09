# Non-secret outputs only.

output "storage_integration_name" {
  description = "Snowflake storage integration."
  value       = snowflake_storage_integration_aws.s3_read.name
}

output "snowflake_s3_read_role_arn" {
  description = "AWS role the integration assumes (read-only: normalized/ and manifests/)."
  value       = module.s3_read_role.role_arn
}

output "storage_allowed_locations" {
  description = "The only S3 locations any stage on this integration may use."
  value       = sort(tolist(snowflake_storage_integration_aws.s3_read.storage_allowed_locations))
}

output "stages" {
  description = "External stages."
  value = [
    "${snowflake_database.nba.name}.${snowflake_stage_external_s3.normalized.schema}.${snowflake_stage_external_s3.normalized.name}",
    "${snowflake_database.nba.name}.${snowflake_stage_external_s3.manifests.schema}.${snowflake_stage_external_s3.manifests.name}",
  ]
}

output "load_tasks" {
  description = "Load task DAG (root first) and whether it is started."
  value = {
    tasks   = ["${snowflake_database.nba.name}.${snowflake_task.load_daily.schema}.${snowflake_task.load_daily.name}", "${snowflake_database.nba.name}.${snowflake_task.load_manifests.schema}.${snowflake_task.load_manifests.name}"]
    started = var.load_task_enabled
    cron    = var.load_task_cron
  }
}

output "views" {
  description = "Views for consumers (role NBA_READER)."
  value = [
    "${snowflake_database.nba.name}.${snowflake_view.current_manifest.schema}.${snowflake_view.current_manifest.name}",
    "${snowflake_database.nba.name}.${snowflake_view.player_game_stats_current.schema}.${snowflake_view.player_game_stats_current.name}",
  ]
}

output "task_error_integration" {
  description = "Notification integration the load tasks send errors to (the alerts SNS topic)."
  value = {
    name     = snowflake_notification_integration.task_errors.name
    topic    = local.alerts_topic_arn
    role_arn = module.sns_publish_role.role_arn
  }
}

output "dbt" {
  description = "dbt identity and target schemas (transform/)."
  value = {
    user    = var.dbt_user
    role    = snowflake_account_role.transformer.name
    schemas = ["${local.db}.${snowflake_schema.staging.name}", "${local.db}.${snowflake_schema.marts.name}"]
  }
}

output "public_export" {
  description = "Public static JSON export (non-secret)."
  value = {
    latest_url        = "${module.public_data.base_url}leaderboards.json"
    archive_url       = "${module.public_data.base_url}archive/leaderboards_<YYYY-MM-DD>.json"
    bucket            = module.public_data.bucket_name
    distribution_id   = module.public_data.distribution_id
    export_role_arn   = module.public_data.export_role_arn
    integration       = snowflake_storage_integration_aws.s3_publish.name
    allowed_locations = sort(tolist(snowflake_storage_integration_aws.s3_publish.storage_allowed_locations))
    stage             = "${local.db}.${snowflake_stage_external_s3.public.schema}.${snowflake_stage_external_s3.public.name}"
    task              = "${local.db}.${snowflake_task.export_leaderboards.schema}.${snowflake_task.export_leaderboards.name}"
    task_started      = var.export_task_enabled
  }
}
