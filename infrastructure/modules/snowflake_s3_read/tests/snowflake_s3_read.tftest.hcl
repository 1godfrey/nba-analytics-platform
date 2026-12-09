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
  role_name              = "nba-analytics-platform-dev-snowflake-read"
  bucket_name            = "nba-analytics-data-111111111111-dev"
  snowflake_iam_user_arn = "arn:aws:iam::222222222222:user/abc1-s-test"
  external_id            = "TEST_EXTERNAL_ID_123"
}

run "trust_is_snowflake_user_with_external_id" {
  command = plan

  assert {
    condition     = join(",", flatten([for p in data.aws_iam_policy_document.trust.statement[0].principals : tolist(p.identifiers)])) == "arn:aws:iam::222222222222:user/abc1-s-test"
    error_message = "Only the integration's Snowflake IAM user may assume the role."
  }

  assert {
    condition = join(",", flatten([
      for c in data.aws_iam_policy_document.trust.statement[0].condition : tolist(c.values) if c.variable == "sts:ExternalId" && c.test == "StringEquals"
    ])) == "TEST_EXTERNAL_ID_123"
    error_message = "The trust must require the integration's external ID."
  }
}

run "read_only_and_prefix_scoped" {
  command = plan

  assert {
    condition     = join(",", sort(distinct(flatten([for s in data.aws_iam_policy_document.read.statement : tolist(s.actions)])))) == "s3:GetBucketLocation,s3:GetObject,s3:GetObjectVersion,s3:ListBucket"
    error_message = "Only read and list actions are allowed."
  }

  assert {
    condition     = join(",", sort(tolist(data.aws_iam_policy_document.read.statement[0].resources))) == "arn:aws:s3:::nba-analytics-data-111111111111-dev/manifests/*,arn:aws:s3:::nba-analytics-data-111111111111-dev/normalized/*"
    error_message = "Objects are readable only under normalized/ and manifests/."
  }

  assert {
    condition = join(",", sort(flatten([
      for c in data.aws_iam_policy_document.read.statement[1].condition : tolist(c.values) if c.variable == "s3:prefix"
    ]))) == "manifests/*,normalized/*"
    error_message = "Listing is limited to the published prefixes."
  }
}

run "raw_prefix_rejected" {
  command = plan

  variables {
    read_prefixes = ["normalized", "raw"]
  }

  expect_failures = [var.read_prefixes]
}

run "wildcard_prefix_rejected" {
  command = plan

  variables {
    read_prefixes = ["*"]
  }

  expect_failures = [var.read_prefixes]
}
