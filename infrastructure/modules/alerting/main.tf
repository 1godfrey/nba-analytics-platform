# Operational alerts by email: an SNS topic, metric filters on the ingestion log
# group and three alarms. The Snowflake task error integration (snowflake root)
# publishes to the same topic.
#
# The container logs to CloudWatch in the console TEXT format:
#   <ts> INFO    run_completed run_id=.. status=PARTIAL exit_code=1 ... games_failed=4 api_requests=..
# so the filters use quoted-term patterns (tested with `aws logs test-metric-filter`).
# A PARTIAL run is the normal daily outcome and does not alert.
#
# The topic is unencrypted on purpose: CloudWatch alarms cannot publish to a
# topic encrypted with the AWS-managed SNS key, and alerts carry no secrets.

locals {
  namespace = "NbaAnalyticsPlatform/${var.environment}"

  run_completed = "\"run_completed\""

  # Exit codes 2 (fatal), 3 (API budget exhausted), 4 (another run held the lock).
  run_failed_pattern = "${local.run_completed} -\"exit_code=0 \" -\"exit_code=1 \""

  # games_failed above the threshold: exclude 0..threshold (the trailing space
  # stops "games_failed=4 " matching "games_failed=40").
  games_failed_pattern = join(" ", concat(
    [local.run_completed],
    [for n in range(0, var.failed_games_threshold + 1) : "-\"games_failed=${n} \""],
  ))
}

resource "aws_sns_topic" "alerts" {
  name = var.topic_name

  tags = {
    Name = var.topic_name
  }
}

# Email subscriptions stay "pending confirmation" until the link in AWS's email
# is clicked; nothing is delivered before that.
resource "aws_sns_topic_subscription" "email" {
  count = nonsensitive(length(var.notification_emails))

  topic_arn = aws_sns_topic.alerts.arn
  protocol  = "email"
  endpoint  = var.notification_emails[count.index]
}

# ---------------------------------------------------------------- metric filters

resource "aws_cloudwatch_log_metric_filter" "runs_completed" {
  name           = "${var.name_prefix}-ingestion-runs-completed"
  log_group_name = var.ingestion_log_group_name
  pattern        = local.run_completed

  metric_transformation {
    name      = "IngestionRunsCompleted"
    namespace = local.namespace
    value     = "1"
    unit      = "Count"
  }
}

resource "aws_cloudwatch_log_metric_filter" "runs_failed" {
  name           = "${var.name_prefix}-ingestion-runs-failed"
  log_group_name = var.ingestion_log_group_name
  pattern        = local.run_failed_pattern

  metric_transformation {
    name      = "IngestionRunsFailed"
    namespace = local.namespace
    value     = "1"
    unit      = "Count"
  }
}

resource "aws_cloudwatch_log_metric_filter" "games_failed_above_threshold" {
  name           = "${var.name_prefix}-ingestion-games-failed-above-threshold"
  log_group_name = var.ingestion_log_group_name
  pattern        = local.games_failed_pattern

  metric_transformation {
    name      = "IngestionRunsWithFailedGamesAboveThreshold"
    namespace = local.namespace
    value     = "1"
    unit      = "Count"
  }
}

# ---------------------------------------------------------------- alarms

resource "aws_cloudwatch_metric_alarm" "run_failed" {
  alarm_name          = "${var.alarm_name_prefix}-ingestion-run-failed"
  alarm_description   = "A daily ingestion run ended FATAL, BUDGET_EXHAUSTED or LOCKED (exit code 2-4). PARTIAL does not alarm. See the daily-* streams in ${var.ingestion_log_group_name}."
  namespace           = local.namespace
  metric_name         = aws_cloudwatch_log_metric_filter.runs_failed.metric_transformation[0].name
  statistic           = "Sum"
  period              = 3600
  evaluation_periods  = 1
  threshold           = 1
  comparison_operator = "GreaterThanOrEqualToThreshold"
  treat_missing_data  = "notBreaching"
  alarm_actions       = [aws_sns_topic.alerts.arn]

  tags = {
    Name = "${var.alarm_name_prefix}-ingestion-run-failed"
  }
}

resource "aws_cloudwatch_metric_alarm" "games_failed_above_threshold" {
  alarm_name          = "${var.alarm_name_prefix}-ingestion-failed-games-above-${var.failed_games_threshold}"
  alarm_description   = "A daily ingestion run had more than ${var.failed_games_threshold} failed games (known baseline: 4 points-mismatch games). Check the run's daily-* stream and the integrity report."
  namespace           = local.namespace
  metric_name         = aws_cloudwatch_log_metric_filter.games_failed_above_threshold.metric_transformation[0].name
  statistic           = "Sum"
  period              = 3600
  evaluation_periods  = 1
  threshold           = 1
  comparison_operator = "GreaterThanOrEqualToThreshold"
  treat_missing_data  = "notBreaching"
  alarm_actions       = [aws_sns_topic.alerts.arn]

  tags = {
    Name = "${var.alarm_name_prefix}-ingestion-failed-games"
  }
}

# Fires when no run has completed for run_missing_hours: the instance did not
# start, Docker or the timer failed, or the run timed out (none of which log
# run_completed). Missing data = breaching. Created only while the schedule is
# enabled, so pausing ingestion does not page.
resource "aws_cloudwatch_metric_alarm" "run_missing" {
  count = var.run_missing_alarm_enabled ? 1 : 0

  alarm_name          = "${var.alarm_name_prefix}-ingestion-run-missing"
  alarm_description   = "No daily ingestion run has completed in ${var.run_missing_hours} hours. Check the schedule, the instance and journalctl -u nba-ingestion-daily."
  namespace           = local.namespace
  metric_name         = aws_cloudwatch_log_metric_filter.runs_completed.metric_transformation[0].name
  statistic           = "Sum"
  period              = 3600
  evaluation_periods  = var.run_missing_hours
  datapoints_to_alarm = var.run_missing_hours
  threshold           = 1
  comparison_operator = "LessThanThreshold"
  treat_missing_data  = "breaching"
  alarm_actions       = [aws_sns_topic.alerts.arn]
  ok_actions          = [aws_sns_topic.alerts.arn]

  tags = {
    Name = "${var.alarm_name_prefix}-ingestion-run-missing"
  }
}
