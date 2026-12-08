# EventBridge Scheduler: START the instance once a day for the ingestion run.
# Only a start: a systemd timer on the host runs the job shortly after, then
# powers the host off (-> "stopped") when the schedule started it.
# The schedule group and the start-only role (whose trust is pinned to that
# group) are created in the human-applied cicd root.

resource "aws_scheduler_schedule" "start" {
  name        = var.schedule_name
  group_name  = var.schedule_group_name
  description = "Start the ${var.name_prefix} instance for the daily ingestion run (stop is done by the host)"
  state       = var.enabled ? "ENABLED" : "DISABLED"

  schedule_expression          = var.schedule_expression
  schedule_expression_timezone = var.schedule_timezone

  flexible_time_window {
    mode = "OFF"
  }

  target {
    # Universal target: calls EC2 StartInstances with the role below.
    arn      = "arn:aws:scheduler:::aws-sdk:ec2:startInstances"
    role_arn = var.scheduler_role_arn
    input    = jsonencode({ InstanceIds = [var.instance_id] })

    retry_policy {
      maximum_event_age_in_seconds = 3600
      maximum_retry_attempts       = 2
    }
  }
}
