# Task error notifications -> the alerts SNS topic (created in the dev root, so
# apply dev first). Same one-apply wiring as the S3 read role: the integration
# stores the role ARN (known up front); the role trusts the Snowflake IAM user
# and external ID the integration reports.

locals {
  alerts_topic_arn = "arn:${data.aws_partition.current.partition}:sns:${var.aws_region}:${data.aws_caller_identity.current.account_id}:${module.naming.alerts_topic_name}"
  alerts_role_arn  = "arn:${data.aws_partition.current.partition}:iam::${data.aws_caller_identity.current.account_id}:role/${module.naming.snowflake_alerts_role_name}"
}

resource "snowflake_notification_integration" "task_errors" {
  name                  = "NBA_TASK_ERRORS"
  enabled               = true
  notification_provider = "AWS_SNS"
  aws_sns_topic_arn     = local.alerts_topic_arn
  aws_sns_role_arn      = local.alerts_role_arn
  comment               = "Load task error notifications to ${module.naming.alerts_topic_name}. Managed by Terraform."
}

module "sns_publish_role" {
  source = "../modules/snowflake_sns_publish"

  role_name              = module.naming.snowflake_alerts_role_name
  topic_arn              = local.alerts_topic_arn
  snowflake_iam_user_arn = snowflake_notification_integration.task_errors.aws_sns_iam_user_arn
  external_id            = snowflake_notification_integration.task_errors.aws_sns_external_id
}
