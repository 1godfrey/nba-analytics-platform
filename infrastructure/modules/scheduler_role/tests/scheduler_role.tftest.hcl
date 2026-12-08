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
  role_name           = "nba-analytics-platform-dev-scheduler"
  schedule_group_name = "nba-analytics-platform-dev"
  project_name        = "nba-analytics-platform"
  environment         = "dev"
  account_id          = "111111111111"
  aws_region          = "us-east-2"
}

run "trust_is_scheduler_and_project_group" {
  command = plan

  assert {
    condition     = toset(flatten([for p in data.aws_iam_policy_document.trust.statement[0].principals : tolist(p.identifiers)])) == toset(["scheduler.amazonaws.com"])
    error_message = "Only EventBridge Scheduler may assume the role."
  }

  # Scheduler sends the schedule GROUP ARN as aws:SourceArn.
  assert {
    condition = join(",", flatten([
      for c in data.aws_iam_policy_document.trust.statement[0].condition : tolist(c.values) if c.variable == "aws:SourceArn"
    ])) == "arn:aws:scheduler:us-east-2:111111111111:schedule-group/nba-analytics-platform-dev"
    error_message = "The trust must pin the project's schedule group ARN."
  }

  assert {
    condition = join(",", flatten([
      for c in data.aws_iam_policy_document.trust.statement[0].condition : tolist(c.values) if c.variable == "aws:SourceAccount"
    ])) == "111111111111"
    error_message = "The trust must pin the source account."
  }

  assert {
    condition     = aws_scheduler_schedule_group.this.name == "nba-analytics-platform-dev"
    error_message = "The project schedule group is created here."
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

run "default_group_rejected" {
  command = plan

  variables {
    schedule_group_name = "default"
  }

  expect_failures = [var.schedule_group_name]
}
