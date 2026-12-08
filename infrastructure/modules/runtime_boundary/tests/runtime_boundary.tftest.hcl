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
  policy_name      = "nba-analytics-platform-dev-ec2-runtime-boundary"
  project_name     = "nba-analytics-platform"
  environment      = "dev"
  account_id       = "111111111111"
  aws_region       = "us-east-2"
  data_bucket_name = "nba-analytics-data-111111111111-dev"
}

run "boundary_caps_runtime_permissions" {
  command = plan

  assert {
    condition = alltrue(flatten([
      for s in data.aws_iam_policy_document.boundary.statement : [for a in s.actions : !strcontains(lower(a), "delete") || startswith(a, "ec2messages:")]
    ]))
    error_message = "The boundary must not allow deletes (ec2messages:DeleteMessage is SSM agent messaging)."
  }

  assert {
    condition = alltrue(flatten([
      for s in data.aws_iam_policy_document.boundary.statement : [for a in s.actions : !endswith(a, ":*") && a != "*"]
    ]))
    error_message = "No service-wide wildcards in the boundary."
  }

  assert {
    condition = alltrue([
      for s in data.aws_iam_policy_document.boundary.statement :
      s.sid == "SsmManagedNode" || alltrue([for r in s.resources : r != "*" && !strcontains(r, "tfstate")])
    ])
    error_message = "Only SSM agent actions may use Resource *; Terraform state is never reachable."
  }

  assert {
    condition     = !anytrue([for s in data.aws_iam_policy_document.boundary.statement : anytrue([for a in s.actions : startswith(a, "iam:") || startswith(a, "sts:")])])
    error_message = "The runtime role must never get IAM or STS permissions."
  }
}
