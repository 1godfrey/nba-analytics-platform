# Offline test: mock provider, no AWS calls, no credentials.
mock_provider "aws" {
  override_during = plan
}

variables {
  name_prefix              = "nba-analytics-platform-dev"
  environment              = "dev"
  topic_name               = "nba-analytics-platform-dev-alerts"
  alarm_name_prefix        = "nba-analytics-platform-dev"
  notification_emails      = ["alerts@example.com"]
  ingestion_log_group_name = "/nba-analytics-platform/dev/ingestion"
}

run "patterns_match_the_tested_forms" {
  command = plan

  assert {
    condition     = aws_cloudwatch_log_metric_filter.runs_completed.pattern == "\"run_completed\""
    error_message = "Completed runs are counted from the run_completed line."
  }

  assert {
    condition     = aws_cloudwatch_log_metric_filter.runs_failed.pattern == "\"run_completed\" -\"exit_code=0 \" -\"exit_code=1 \""
    error_message = "Only exit codes other than 0 (SUCCESS) and 1 (PARTIAL) count as failed runs."
  }

  assert {
    condition     = aws_cloudwatch_log_metric_filter.games_failed_above_threshold.pattern == "\"run_completed\" -\"games_failed=0 \" -\"games_failed=1 \" -\"games_failed=2 \" -\"games_failed=3 \" -\"games_failed=4 \""
    error_message = "Default threshold excludes 0-4 failed games."
  }
}

run "alarms_notify_the_topic_and_are_project_named" {
  command = plan

  assert {
    condition = alltrue([
      for a in [aws_cloudwatch_metric_alarm.run_failed, aws_cloudwatch_metric_alarm.games_failed_above_threshold, aws_cloudwatch_metric_alarm.run_missing[0]] :
      startswith(a.alarm_name, "nba-analytics-platform-dev-") && length(a.alarm_actions) == 1
    ])
    error_message = "Every alarm is project-named (CI may manage only those) and notifies the topic."
  }

  assert {
    condition     = aws_cloudwatch_metric_alarm.run_missing[0].treat_missing_data == "breaching" && aws_cloudwatch_metric_alarm.run_missing[0].evaluation_periods == 26 && aws_cloudwatch_metric_alarm.run_missing[0].datapoints_to_alarm == 26
    error_message = "Run-missing alarms only after 26 hours with no completed run."
  }

  assert {
    condition     = aws_cloudwatch_metric_alarm.run_failed.treat_missing_data == "notBreaching"
    error_message = "No run means no failed run."
  }

  assert {
    condition     = length(aws_sns_topic_subscription.email) == 1 && aws_sns_topic_subscription.email[0].protocol == "email"
    error_message = "One email subscription per address."
  }
}

run "run_missing_alarm_can_be_disabled" {
  command = plan

  variables {
    run_missing_alarm_enabled = false
  }

  assert {
    condition     = length(aws_cloudwatch_metric_alarm.run_missing) == 0
    error_message = "No run-missing alarm while the schedule is off."
  }
}

run "threshold_changes_pattern" {
  command = plan

  variables {
    failed_games_threshold = 1
  }

  assert {
    condition     = aws_cloudwatch_log_metric_filter.games_failed_above_threshold.pattern == "\"run_completed\" -\"games_failed=0 \" -\"games_failed=1 \""
    error_message = "Threshold 1 excludes 0-1."
  }
}

run "bad_email_rejected" {
  command = plan

  variables {
    notification_emails = ["not-an-email"]
  }

  expect_failures = [var.notification_emails]
}
