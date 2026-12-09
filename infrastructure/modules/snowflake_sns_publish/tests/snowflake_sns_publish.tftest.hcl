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
  role_name              = "nba-analytics-platform-dev-snowflake-alerts"
  topic_arn              = "arn:aws:sns:us-east-2:111111111111:nba-analytics-platform-dev-alerts"
  snowflake_iam_user_arn = "arn:aws:iam::222222222222:user/abc1-s-test"
  external_id            = "TEST_EXTERNAL_ID_123"
}

run "publish_to_one_topic_only" {
  command = plan

  assert {
    condition     = join(",", flatten([for s in data.aws_iam_policy_document.publish.statement : tolist(s.actions)])) == "sns:Publish"
    error_message = "The role may only publish."
  }

  assert {
    condition     = join(",", flatten([for s in data.aws_iam_policy_document.publish.statement : tolist(s.resources)])) == "arn:aws:sns:us-east-2:111111111111:nba-analytics-platform-dev-alerts"
    error_message = "Publishing is limited to the alerts topic."
  }
}

run "trust_is_snowflake_user_with_external_id" {
  command = plan

  assert {
    condition     = join(",", flatten([for p in data.aws_iam_policy_document.trust.statement[0].principals : tolist(p.identifiers)])) == "arn:aws:iam::222222222222:user/abc1-s-test"
    error_message = "Only the integration's Snowflake IAM user may assume the role."
  }

  assert {
    condition = join(",", flatten([
      for c in data.aws_iam_policy_document.trust.statement[0].condition : tolist(c.values) if c.variable == "sts:ExternalId"
    ])) == "TEST_EXTERNAL_ID_123"
    error_message = "The trust must require the integration's external ID."
  }
}

run "wildcard_topic_rejected" {
  command = plan

  variables {
    topic_arn = "arn:aws:sns:us-east-2:111111111111:*"
  }

  expect_failures = [var.topic_arn]
}
