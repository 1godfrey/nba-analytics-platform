# Offline test: mock provider, no AWS calls, no credentials.
mock_provider "aws" {
  override_during = plan # mocked computed values are available at plan time; nothing is "created"

  mock_data "aws_iam_policy_document" {
    defaults = {
      json = "{\"Version\":\"2012-10-17\",\"Statement\":[]}"
    }
  }
}

variables {
  name_prefix                 = "nba-analytics-platform-dev"
  project_name                = "nba-analytics-platform"
  environment                 = "dev"
  account_id                  = "111111111111"
  aws_region                  = "us-east-2"
  github_owner                = "example-owner"
  github_repository           = "nba-analytics-platform"
  state_bucket_name           = "nba-analytics-platform-tfstate-111111111111-us-east-2"
  state_key                   = "nba-analytics-platform/dev/terraform.tfstate"
  data_bucket_name            = "nba-analytics-data-111111111111-dev"
  budget_name                 = "nba-analytics-platform-dev-monthly-cost"
  runtime_role_name           = "nba-analytics-platform-dev-ec2-runtime"
  runtime_boundary_policy_arn = "arn:aws:iam::111111111111:policy/nba-analytics-platform-dev-ec2-runtime-boundary"
  scheduler_role_name         = "nba-analytics-platform-dev-scheduler"
  ingestion_schedule_name     = "nba-analytics-platform-dev-ingestion-start"
  schedule_group_name         = "nba-analytics-platform-dev"
  alerts_topic_name           = "nba-analytics-platform-dev-alerts"
  alarm_name_prefix           = "nba-analytics-platform-dev"
}

run "trusts_are_exact_and_separate" {
  command = plan

  assert {
    condition = join(",", flatten([
      for c in data.aws_iam_policy_document.trust_plan.statement[0].condition : tolist(c.values) if c.variable == "token.actions.githubusercontent.com:sub"
    ])) == "repo:example-owner/nba-analytics-platform:pull_request"
    error_message = "The plan role must trust only this repository's pull_request jobs."
  }

  assert {
    condition = join(",", flatten([
      for c in data.aws_iam_policy_document.trust_apply.statement[0].condition : tolist(c.values) if c.variable == "token.actions.githubusercontent.com:sub"
    ])) == "repo:example-owner/nba-analytics-platform:environment:dev"
    error_message = "The apply role must trust only the protected dev environment."
  }

  assert {
    condition = alltrue(flatten([
      for d in [data.aws_iam_policy_document.trust_plan, data.aws_iam_policy_document.trust_apply] :
      [for c in d.statement[0].condition : c.test == "StringEquals"]
    ]))
    error_message = "Trust conditions must be exact matches (no StringLike wildcards)."
  }

  assert {
    condition = alltrue([
      for d in [data.aws_iam_policy_document.trust_plan, data.aws_iam_policy_document.trust_apply] :
      join(",", flatten([for c in d.statement[0].condition : tolist(c.values) if c.variable == "token.actions.githubusercontent.com:aud"])) == "sts.amazonaws.com"
    ])
    error_message = "Audience must be sts.amazonaws.com."
  }

  assert {
    condition     = length(aws_iam_openid_connect_provider.github) == 1
    error_message = "Provider is created by default."
  }

  assert {
    condition     = toset(keys(aws_iam_role_policy_attachment.plan)) == toset(["read", "guardrails"])
    error_message = "The plan role gets only the read and guardrail policies."
  }
}

run "read_policy_is_read_only" {
  command = plan

  assert {
    condition = alltrue([
      for s in data.aws_iam_policy_document.read.statement :
      s.sid == "StateLockFile" || alltrue([for a in s.actions : can(regex("^[a-z0-9]+:(Describe|Get|List|View)", a))])
    ])
    error_message = "Outside the lock file, the read policy may only Describe/Get/List/View."
  }

  assert {
    condition = alltrue([
      for s in data.aws_iam_policy_document.read.statement :
      s.sid != "StateLockFile" || alltrue([for r in s.resources : endswith(r, ".tflock")])
    ])
    error_message = "Plan-side writes are limited to the .tflock object."
  }
}

run "apply_policies_are_scoped" {
  command = plan

  # No allow statement grants a whole service.
  assert {
    condition = alltrue(flatten([
      for d in [data.aws_iam_policy_document.apply_core, data.aws_iam_policy_document.apply_ec2, data.aws_iam_policy_document.apply_scheduler, data.aws_iam_policy_document.apply_alerting, data.aws_iam_policy_document.read] :
      [for s in d.statement : [for a in s.actions : !endswith(a, ":*") && a != "*"]]
    ]))
    error_message = "No service-wide wildcard actions in allow policies."
  }

  # IAM writes only on the runtime role / instance profile.
  assert {
    condition = alltrue([
      for s in data.aws_iam_policy_document.apply_core.statement :
      alltrue([for r in s.resources : strcontains(r, "nba-analytics-platform-dev-ec2-runtime")])
      if anytrue([for a in s.actions : startswith(a, "iam:")])
    ])
    error_message = "The apply role may only manage the runtime role and its instance profile."
  }

  assert {
    condition = alltrue([
      for s in data.aws_iam_policy_document.apply_core.statement :
      anytrue([for c in s.condition : c.variable == "iam:PermissionsBoundary" && contains(c.values, var.runtime_boundary_policy_arn)])
      if anytrue([for a in s.actions : contains(["iam:CreateRole", "iam:PutRolePolicy", "iam:AttachRolePolicy"], a)])
    ])
    error_message = "Runtime role creation/policy changes must require the permissions boundary."
  }

  assert {
    condition = !anytrue(flatten([
      for s in data.aws_iam_policy_document.apply_core.statement : [for a in s.actions : contains(["iam:UpdateAssumeRolePolicy", "iam:DeleteRole"], a)]
    ]))
    error_message = "CI must not change who can assume the runtime role."
  }

  assert {
    condition = alltrue([
      for s in data.aws_iam_policy_document.apply_ec2.statement :
      anytrue([for c in s.condition : c.variable == "aws:RequestedRegion"]) if s.sid != "TagOnCreate"
    ])
    error_message = "EC2 writes must be limited to the configured region."
  }
}

run "scheduler_policy_is_one_schedule_and_pass_to_scheduler_only" {
  command = plan

  assert {
    condition = alltrue(flatten([
      for s in data.aws_iam_policy_document.apply_scheduler.statement :
      [for r in s.resources : r == "arn:aws:scheduler:us-east-2:111111111111:schedule/nba-analytics-platform-dev/nba-analytics-platform-dev-ingestion-start"]
      if anytrue([for a in s.actions : startswith(a, "scheduler:")])
    ]))
    error_message = "Schedule writes must target the one named schedule."
  }

  assert {
    condition = alltrue([
      for s in data.aws_iam_policy_document.apply_scheduler.statement :
      join(",", sort(tolist(s.actions))) == "iam:PassRole" &&
      join(",", sort(tolist(s.resources))) == "arn:aws:iam::111111111111:role/nba-analytics-platform-dev-scheduler" &&
      anytrue([for c in s.condition : c.variable == "iam:PassedToService" && join(",", sort(tolist(c.values))) == "scheduler.amazonaws.com"])
      if anytrue([for a in s.actions : startswith(a, "iam:")])
    ])
    error_message = "The apply role may pass only the scheduler role, and only to EventBridge Scheduler."
  }

  assert {
    condition = !anytrue(flatten([
      for s in data.aws_iam_policy_document.apply_scheduler.statement : [for a in s.actions : a != "iam:PassRole" && startswith(a, "iam:")]
    ]))
    error_message = "The scheduler policy must not grant other IAM actions."
  }

  assert {
    condition     = toset(keys(aws_iam_role_policy_attachment.apply)) == toset(["read", "guardrails", "apply_core", "apply_ec2", "apply_scheduler", "apply_alerting"])
    error_message = "The apply role gets exactly the read, guardrail, core, EC2, scheduler and alerting policies."
  }
}

run "alerting_policy_is_topic_filters_and_named_alarms_only" {
  command = plan

  assert {
    condition = alltrue(flatten([
      for s in data.aws_iam_policy_document.apply_alerting.statement : [
        for r in s.resources : contains([
          "arn:aws:sns:us-east-2:111111111111:nba-analytics-platform-dev-alerts",
          "arn:aws:sns:us-east-2:111111111111:nba-analytics-platform-dev-alerts:*",
          "arn:aws:logs:us-east-2:111111111111:log-group:/nba-analytics-platform/dev/*",
          "arn:aws:cloudwatch:us-east-2:111111111111:alarm:nba-analytics-platform-dev-*",
        ], r)
      ]
    ]))
    error_message = "Alerting writes are limited to the alerts topic, project log groups and project-named alarms."
  }

  assert {
    condition = !anytrue(flatten([
      for s in data.aws_iam_policy_document.apply_alerting.statement : [
        for a in s.actions : startswith(a, "iam:") || a == "sns:Publish" || startswith(a, "logs:PutLogEvents") || startswith(a, "logs:Get")
      ]
    ]))
    error_message = "The alerting policy grants no IAM, publishing or log-reading actions."
  }
}

run "guardrails_deny_dangerous_actions" {
  command = plan

  assert {
    condition     = alltrue([for s in data.aws_iam_policy_document.guardrails.statement : s.effect == "Deny"])
    error_message = "The guardrail policy must contain only Deny statements."
  }

  assert {
    condition = alltrue([
      for a in ["secretsmanager:GetSecretValue", "sts:AssumeRole", "ec2:AuthorizeSecurityGroupIngress", "ec2:CreateNatGateway", "s3:DeleteBucket", "iam:DeleteRolePermissionsBoundary"] :
      anytrue([for s in data.aws_iam_policy_document.guardrails.statement : contains(s.actions, a)])
    ])
    error_message = "Secret reads, role chaining, inbound rules, NAT, bucket deletion and boundary removal must be denied."
  }
}

run "reuse_existing_provider" {
  command = plan

  variables {
    create_oidc_provider       = false
    existing_oidc_provider_arn = "arn:aws:iam::111111111111:oidc-provider/token.actions.githubusercontent.com"
  }

  assert {
    condition     = length(aws_iam_openid_connect_provider.github) == 0
    error_message = "No duplicate provider may be created."
  }

  assert {
    condition     = output.oidc_provider_arn == "arn:aws:iam::111111111111:oidc-provider/token.actions.githubusercontent.com"
    error_message = "The existing provider ARN must be used."
  }
}

run "wildcard_owner_rejected" {
  command = plan

  variables {
    github_owner = "*"
  }

  expect_failures = [var.github_owner]
}

run "immutable_id_subjects" {
  command = plan

  variables {
    github_owner_id      = "122405001"
    github_repository_id = "1482744307"
  }

  assert {
    condition     = output.plan_subject == "repo:example-owner@122405001/nba-analytics-platform@1482744307:pull_request"
    error_message = "Plan subject must use the immutable-ID format when IDs are set."
  }

  assert {
    condition     = output.apply_subject == "repo:example-owner@122405001/nba-analytics-platform@1482744307:environment:dev"
    error_message = "Apply subject must use the immutable-ID format when IDs are set."
  }
}

run "owner_id_without_repository_id_rejected" {
  command = plan

  variables {
    github_owner_id = "122405001"
  }

  expect_failures = [var.github_repository_id]
}
