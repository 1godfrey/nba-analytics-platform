# Schedule group + role assumed by EventBridge Scheduler to START the project's
# dev instance for the daily ingestion run. The role cannot stop, terminate or
# modify anything: the instance powers itself off after the run (OS shutdown ->
# "stopped").
#
# Created in the human-applied cicd root because the CI apply role cannot create
# IAM roles. CI may only create the one named schedule inside this group and pass
# this role to scheduler.amazonaws.com.
#
# Scheduler presents the schedule GROUP ARN as aws:SourceArn (not the schedule
# ARN), so the trust is pinned to this project's own group, not "default".

locals {
  schedule_group_arn = "arn:${var.partition}:scheduler:${var.aws_region}:${var.account_id}:schedule-group/${var.schedule_group_name}"
}

resource "aws_scheduler_schedule_group" "this" {
  name = var.schedule_group_name

  tags = {
    Name = var.schedule_group_name
  }
}

data "aws_iam_policy_document" "trust" {
  statement {
    sid     = "EventBridgeSchedulerProjectGroupOnly"
    effect  = "Allow"
    actions = ["sts:AssumeRole"]

    principals {
      type        = "Service"
      identifiers = ["scheduler.amazonaws.com"]
    }

    # Confused-deputy protection: only schedules in this account's project group.
    condition {
      test     = "StringEquals"
      variable = "aws:SourceAccount"
      values   = [var.account_id]
    }

    condition {
      test     = "ArnEquals"
      variable = "aws:SourceArn"
      values   = [local.schedule_group_arn]
    }
  }
}

data "aws_iam_policy_document" "start_instance" {
  statement {
    sid       = "StartProjectInstanceOnly"
    effect    = "Allow"
    actions   = ["ec2:StartInstances"]
    resources = ["arn:${var.partition}:ec2:${var.aws_region}:${var.account_id}:instance/*"]

    condition {
      test     = "StringEquals"
      variable = "aws:ResourceTag/Project"
      values   = [var.project_name]
    }

    condition {
      test     = "StringEquals"
      variable = "aws:ResourceTag/Environment"
      values   = [var.environment]
    }
  }
}

resource "aws_iam_role" "this" {
  name                 = var.role_name
  description          = "EventBridge Scheduler: start the ${var.project_name} ${var.environment} instance (start only)"
  assume_role_policy   = data.aws_iam_policy_document.trust.json
  max_session_duration = 3600

  tags = {
    Name = var.role_name
  }
}

resource "aws_iam_role_policy" "start_instance" {
  name   = "start-project-instance"
  role   = aws_iam_role.this.id
  policy = data.aws_iam_policy_document.start_instance.json
}
