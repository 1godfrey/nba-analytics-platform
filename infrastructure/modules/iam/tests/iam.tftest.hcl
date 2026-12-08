# Offline test: mock provider, no AWS calls, no credentials.
mock_provider "aws" {
  override_during = plan # mocked computed values are available at plan time; nothing is "created"

  mock_data "aws_partition" {
    defaults = {
      partition = "aws"
    }
  }

  mock_data "aws_iam_policy_document" {
    defaults = {
      json = "{\"Version\":\"2012-10-17\",\"Statement\":[]}"
    }
  }
}

variables {
  name_prefix     = "nba-analytics-platform-dev"
  data_bucket_arn = "arn:aws:s3:::nba-analytics-data-111111111111-dev"
  secret_arn      = "arn:aws:secretsmanager:us-east-2:111111111111:secret:nba-analytics-platform/dev/bbs-api-AbCdEf"
  log_group_arns = {
    ingestion = "arn:aws:logs:us-east-2:111111111111:log-group:/nba-analytics-platform/dev/ingestion"
    bootstrap = "arn:aws:logs:us-east-2:111111111111:log-group:/nba-analytics-platform/dev/bootstrap"
  }
}

run "runtime_policy_is_least_privilege" {
  command = plan

  assert {
    condition = alltrue(flatten([
      for s in data.aws_iam_policy_document.ec2_runtime.statement : [for a in s.actions : !strcontains(lower(a), "delete")]
    ]))
    error_message = "The runtime role must not be able to delete anything."
  }

  assert {
    condition = alltrue(flatten([
      for s in data.aws_iam_policy_document.ec2_runtime.statement : [for a in s.actions : !strcontains(a, "*")]
    ]))
    error_message = "No wildcard actions."
  }

  assert {
    condition = alltrue(flatten([
      for s in data.aws_iam_policy_document.ec2_runtime.statement :
      [for r in s.resources : r != "*" && !strcontains(r, "tfstate") && (startswith(r, var.data_bucket_arn) || startswith(r, "arn:aws:secretsmanager") || startswith(r, "arn:aws:logs"))]
    ]))
    error_message = "Resources must be the project bucket, the one secret or project log groups (never * or Terraform state)."
  }

  assert {
    condition = alltrue([
      for s in data.aws_iam_policy_document.ec2_runtime.statement :
      s.sid != "ReadProjectSecret" || s.resources == toset([var.secret_arn])
    ])
    error_message = "Only the single project secret may be readable."
  }

  assert {
    condition     = !anytrue([for s in data.aws_iam_policy_document.ec2_runtime.statement : contains(s.actions, "logs:CreateLogGroup")])
    error_message = "The runtime role must not create log groups."
  }

  assert {
    condition     = endswith(aws_iam_role_policy_attachment.ssm_core.policy_arn, ":iam::aws:policy/AmazonSSMManagedInstanceCore")
    error_message = "SSM managed-node policy must be attached."
  }
}

run "permissions_boundary_attached" {
  command = plan

  variables {
    permissions_boundary_arn = "arn:aws:iam::111111111111:policy/nba-analytics-platform-dev-ec2-runtime-boundary"
  }

  assert {
    condition     = aws_iam_role.ec2_runtime.permissions_boundary == var.permissions_boundary_arn
    error_message = "The runtime role must carry the permissions boundary."
  }
}

run "wildcard_prefix_rejected" {
  command = plan

  variables {
    data_prefixes = ["*"]
  }

  expect_failures = [var.data_prefixes]
}
