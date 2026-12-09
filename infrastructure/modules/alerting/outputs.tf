output "topic_arn" {
  description = "Alerts SNS topic ARN."
  value       = aws_sns_topic.alerts.arn
}

output "alarm_names" {
  description = "CloudWatch alarms that email the topic."
  value = concat(
    [aws_cloudwatch_metric_alarm.run_failed.alarm_name, aws_cloudwatch_metric_alarm.games_failed_above_threshold.alarm_name],
    aws_cloudwatch_metric_alarm.run_missing[*].alarm_name,
  )
}

output "filter_patterns" {
  description = "Metric filter patterns, for `aws logs test-metric-filter`."
  value = {
    runs_completed               = aws_cloudwatch_log_metric_filter.runs_completed.pattern
    runs_failed                  = aws_cloudwatch_log_metric_filter.runs_failed.pattern
    games_failed_above_threshold = aws_cloudwatch_log_metric_filter.games_failed_above_threshold.pattern
  }
}
