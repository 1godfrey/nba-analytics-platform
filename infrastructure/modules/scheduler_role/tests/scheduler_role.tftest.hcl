# Offline test: mock provider, no AWS calls, no credentials.
mock_provider "aws" {
  override_during = plan

  mock_data "aws_iam_policy_document" {
    defaults = {
      json = "{\"Version\":\"2012-10-17\",\"Statement\":[]}"
    }
  }
}

variables {
  role_name     = "nba-analytics-platform-dev-scheduler"
  schedule_name = "nba-analytics-platform-dev-ingestion-start"
  project_name  = "nba-analytics-platform"
  environment   = "dev"
  account_id    = "111111111111"
  aws_region    = "us-east-2"
}

run "trust_is_scheduler_and_one_schedule" {
  command = plan

  assert {
    condition     = toset(flatten([for p in data.aws_iam_policy_document.trust.statement[0].principals : tolist(p.identifiers)])) == toset(["scheduler.amazonaws.com"])
    error_message = "Only EventBridge Scheduler may assume the role."
  }

  assert {
    condition = join(",", flatten([
      for c in data.aws_iam_policy_document.trust.statement[0].condition : tolist(c.values) if c.variable == "aws:SourceArn"
    ])) == "arn:aws:scheduler:us-east-2:111111111111:schedule/default/nba-analytics-platform-dev-ingestion-start"
    error_message = "The trust must pin the exact schedule ARN."
  }

  assert {
    condition = join(",", flatten([
      for c in data.aws_iam_policy_document.trust.statement[0].condition : tolist(c.values) if c.variable == "aws:SourceAccount"
    ])) == "111111111111"
    error_message = "The trust must pin the source account."
  }
}

run "permissions_are_start_only_and_tag_scoped" {
  command = plan

  assert {
    condition     = join(",", sort(flatten([for s in data.aws_iam_policy_document.start_instance.statement : tolist(s.actions)]))) == "ec2:StartInstances"
    error_message = "The role may only start instances."
  }

  assert {
    condition = toset(flatten([
      for c in data.aws_iam_policy_document.start_instance.statement[0].condition : c.variable
    ])) == toset(["aws:ResourceTag/Project", "aws:ResourceTag/Environment"])
    error_message = "StartInstances must be limited by the Project and Environment tags."
  }
}

run "wildcard_schedule_rejected" {
  command = plan

  variables {
    schedule_name = "nba-analytics-platform-dev-*"
  }

  expect_failures = [var.schedule_name]
}
