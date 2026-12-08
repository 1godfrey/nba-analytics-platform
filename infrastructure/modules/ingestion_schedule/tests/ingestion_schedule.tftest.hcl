# Offline test: mock provider, no AWS calls, no credentials.
mock_provider "aws" {
  override_during = plan
}

variables {
  name_prefix         = "nba-analytics-platform-dev"
  schedule_name       = "nba-analytics-platform-dev-ingestion-start"
  schedule_group_name = "nba-analytics-platform-dev"
  schedule_expression = "cron(0 9 * * ? *)"
  schedule_timezone   = "America/Chicago"
  scheduler_role_arn  = "arn:aws:iam::111111111111:role/nba-analytics-platform-dev-scheduler"
  instance_id         = "i-0123456789abcdef0"
}

run "starts_only_the_instance" {
  command = plan

  assert {
    condition     = aws_scheduler_schedule.start.target[0].arn == "arn:aws:scheduler:::aws-sdk:ec2:startInstances"
    error_message = "The schedule may only call EC2 StartInstances."
  }

  assert {
    condition     = jsondecode(aws_scheduler_schedule.start.target[0].input).InstanceIds == ["i-0123456789abcdef0"]
    error_message = "The schedule must start exactly the given instance."
  }

  assert {
    condition     = aws_scheduler_schedule.start.state == "ENABLED" && aws_scheduler_schedule.start.schedule_expression_timezone == "America/Chicago" && aws_scheduler_schedule.start.group_name == "nba-analytics-platform-dev"
    error_message = "Enabled by default, in the configured time zone."
  }
}

run "can_be_disabled" {
  command = plan

  variables {
    enabled = false
  }

  assert {
    condition     = aws_scheduler_schedule.start.state == "DISABLED"
    error_message = "enabled = false must disable the schedule."
  }
}

run "bad_expression_rejected" {
  command = plan

  variables {
    schedule_expression = "0 9 * * *"
  }

  expect_failures = [var.schedule_expression]
}
