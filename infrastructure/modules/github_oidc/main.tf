# GitHub Actions -> AWS via OpenID Connect (no long-lived access keys).
#
# Two roles:
#   plan  - trusted for pull_request jobs of this exact repository. Read-only
#           (plus the state lock file). Used by `terraform plan` on PRs.
#   apply - trusted only for jobs running in the protected GitHub environment
#           (default "dev", which must allow only the main branch). Can change
#           the dev stack's resources, scoped by name, tag and region, with
#           explicit guardrail denies. It cannot change these CI roles, the OIDC
#           provider or the runtime permissions boundary (managed in the cicd
#           root, applied by a human).
#
# The OIDC provider is an ACCOUNT-LEVEL singleton per URL; set
# create_oidc_provider = false to reuse an existing one.

locals {
  oidc_host = "token.actions.githubusercontent.com"
  # Built from known values (not the resource attribute) so the trust and
  # permission policies are fully known, and reviewable, at plan time. The roles
  # depend on the provider explicitly.
  oidc_provider_arn = (
    var.create_oidc_provider
    ? "arn:${var.partition}:iam::${var.account_id}:oidc-provider/${local.oidc_host}"
    : var.existing_oidc_provider_arn
  )
  repo = "${var.github_owner}/${var.github_repository}"
  # GitHub may issue subjects that pin the owner and repository IDs, e.g.
  #   repo:octo@123/app@456:pull_request
  # so a deleted and re-created repository with the same name cannot assume the roles.
  subject_repo = (
    var.github_repository_id != null
    ? "${var.github_owner}@${var.github_owner_id}/${var.github_repository}@${var.github_repository_id}"
    : local.repo
  )

  # pull_request events from branches of this repository. Fork PRs never
  # receive an OIDC token, and the workflow skips them as well.
  plan_subject  = "repo:${local.subject_repo}:pull_request"
  apply_subject = "repo:${local.subject_repo}:environment:${var.github_environment}"

  arn    = "arn:${var.partition}"
  acct   = var.account_id
  region = var.aws_region
}

resource "aws_iam_openid_connect_provider" "github" {
  count = var.create_oidc_provider ? 1 : 0

  url            = "https://${local.oidc_host}"
  client_id_list = ["sts.amazonaws.com"]
  # thumbprint_list omitted: AWS validates GitHub's certificate through its
  # trusted root CAs; the argument is optional since AWS provider 5.

  tags = {
    Name = "github-actions-oidc"
  }
}

data "aws_iam_policy_document" "trust_plan" {
  statement {
    sid     = "GitHubPullRequestsOfThisRepo"
    effect  = "Allow"
    actions = ["sts:AssumeRoleWithWebIdentity"]

    principals {
      type        = "Federated"
      identifiers = [local.oidc_provider_arn]
    }

    condition {
      test     = "StringEquals"
      variable = "${local.oidc_host}:aud"
      values   = ["sts.amazonaws.com"]
    }

    condition {
      test     = "StringEquals"
      variable = "${local.oidc_host}:sub"
      values   = [local.plan_subject]
    }
  }
}

data "aws_iam_policy_document" "trust_apply" {
  statement {
    sid     = "GitHubProtectedEnvironmentOnly"
    effect  = "Allow"
    actions = ["sts:AssumeRoleWithWebIdentity"]

    principals {
      type        = "Federated"
      identifiers = [local.oidc_provider_arn]
    }

    condition {
      test     = "StringEquals"
      variable = "${local.oidc_host}:aud"
      values   = ["sts.amazonaws.com"]
    }

    condition {
      test     = "StringEquals"
      variable = "${local.oidc_host}:sub"
      values   = [local.apply_subject]
    }
  }
}

resource "aws_iam_role" "plan" {
  depends_on = [aws_iam_openid_connect_provider.github]

  name                 = "${var.name_prefix}-github-plan"
  description          = "GitHub Actions ${local.repo} pull requests: terraform plan (read-only)"
  assume_role_policy   = data.aws_iam_policy_document.trust_plan.json
  max_session_duration = 3600

  tags = {
    Name = "${var.name_prefix}-github-plan"
  }
}

resource "aws_iam_role" "apply" {
  depends_on = [aws_iam_openid_connect_provider.github]

  name                 = "${var.name_prefix}-github-apply"
  description          = "GitHub Actions ${local.repo} environment ${var.github_environment}: terraform apply (scoped)"
  assume_role_policy   = data.aws_iam_policy_document.trust_apply.json
  max_session_duration = 3600

  tags = {
    Name = "${var.name_prefix}-github-apply"
  }
}

resource "aws_iam_policy" "read" {
  name        = "${var.name_prefix}-tf-read"
  description = "Terraform plan/refresh of the ${var.environment} stack: state, lock file, read-only describes"
  policy      = data.aws_iam_policy_document.read.json
}

resource "aws_iam_policy" "guardrails" {
  name        = "${var.name_prefix}-tf-guardrails"
  description = "Explicit denies for the GitHub Terraform roles"
  policy      = data.aws_iam_policy_document.guardrails.json
}

resource "aws_iam_policy" "apply_core" {
  name        = "${var.name_prefix}-tf-apply-core"
  description = "Terraform apply: state, data bucket config, runtime role (bounded), secret container, logs, budget"
  policy      = data.aws_iam_policy_document.apply_core.json
}

resource "aws_iam_policy" "apply_ec2" {
  name        = "${var.name_prefix}-tf-apply-ec2"
  description = "Terraform apply: VPC, security group, EC2 instance and EBS (region, tag and size scoped)"
  policy      = data.aws_iam_policy_document.apply_ec2.json
}

resource "aws_iam_policy" "apply_scheduler" {
  name        = "${var.name_prefix}-tf-apply-scheduler"
  description = "Terraform apply: the daily ingestion start schedule and passing its start-only role to EventBridge Scheduler"
  policy      = data.aws_iam_policy_document.apply_scheduler.json
}

resource "aws_iam_policy" "apply_alerting" {
  name        = "${var.name_prefix}-tf-apply-alerting"
  description = "Terraform apply: the alerts SNS topic, log metric filters and project alarms"
  policy      = data.aws_iam_policy_document.apply_alerting.json
}

resource "aws_iam_role_policy_attachment" "plan" {
  for_each = {
    read       = aws_iam_policy.read.arn
    guardrails = aws_iam_policy.guardrails.arn
  }

  role       = aws_iam_role.plan.name
  policy_arn = each.value
}

resource "aws_iam_role_policy_attachment" "apply" {
  for_each = {
    read            = aws_iam_policy.read.arn
    guardrails      = aws_iam_policy.guardrails.arn
    apply_core      = aws_iam_policy.apply_core.arn
    apply_ec2       = aws_iam_policy.apply_ec2.arn
    apply_scheduler = aws_iam_policy.apply_scheduler.arn
    apply_alerting  = aws_iam_policy.apply_alerting.arn
  }

  role       = aws_iam_role.apply.name
  policy_arn = each.value
}
