# Policy documents for the GitHub Terraform roles.
# Managed policies are limited to 6,144 characters each, hence the split.

locals {
  state_bucket_arn = "${local.arn}:s3:::${var.state_bucket_name}"
  data_bucket_arn  = "${local.arn}:s3:::${var.data_bucket_name}"
  runtime_role_arn = "${local.arn}:iam::${local.acct}:role/${var.runtime_role_name}"
  runtime_ip_arn   = "${local.arn}:iam::${local.acct}:instance-profile/${var.runtime_role_name}"
  ssm_core_arn     = "${local.arn}:iam::aws:policy/AmazonSSMManagedInstanceCore"
  secret_arns      = "${local.arn}:secretsmanager:${local.region}:${local.acct}:secret:${var.project_name}/${var.environment}/*"
  log_group_arns   = "${local.arn}:logs:${local.region}:${local.acct}:log-group:/${var.project_name}/${var.environment}/*"
  budget_arn       = "${local.arn}:budgets::${local.acct}:budget/${var.budget_name}"
  ami_param_arn    = "${local.arn}:ssm:${local.region}::parameter/aws/service/ami-amazon-linux-latest/*"
  ci_role_arns     = "${local.arn}:iam::${local.acct}:role/${var.name_prefix}-github-*"
  scheduler_role   = "${local.arn}:iam::${local.acct}:role/${var.scheduler_role_name}"
  schedule_arn     = "${local.arn}:scheduler:${local.region}:${local.acct}:schedule/${var.schedule_group_name}/${var.ingestion_schedule_name}"
  alerts_topic_arn = "${local.arn}:sns:${local.region}:${local.acct}:${var.alerts_topic_name}"
  alarm_arns       = "${local.arn}:cloudwatch:${local.region}:${local.acct}:alarm:${var.alarm_name_prefix}-*"
  region_condition = { test = "StringEquals", variable = "aws:RequestedRegion", values = [var.aws_region] }
}

# ---------------------------------------------------------------- read (plan + apply)
data "aws_iam_policy_document" "read" {
  statement {
    sid       = "StateList"
    effect    = "Allow"
    actions   = ["s3:ListBucket"]
    resources = [local.state_bucket_arn]

    condition {
      test     = "StringLike"
      variable = "s3:prefix"
      values   = [var.state_key, "${var.state_key}.tflock", "env:/*"] # env:/ is listed during init
    }
  }

  statement {
    sid       = "StateRead"
    effect    = "Allow"
    actions   = ["s3:GetObject"]
    resources = ["${local.state_bucket_arn}/${var.state_key}"]
  }

  statement {
    sid       = "StateLockFile"
    effect    = "Allow"
    actions   = ["s3:GetObject", "s3:PutObject", "s3:DeleteObject"]
    resources = ["${local.state_bucket_arn}/${var.state_key}.tflock"]
  }

  # Describe/list calls that do not support resource-level permissions.
  statement {
    sid       = "NotResourceScopableReads"
    effect    = "Allow"
    actions   = ["ec2:Describe*", "logs:DescribeLogGroups", "logs:DescribeMetricFilters", "cloudwatch:DescribeAlarms"]
    resources = ["*"]
  }

  statement {
    sid    = "DataBucketConfigRead"
    effect = "Allow"
    actions = [
      "s3:ListBucket", # HeadBucket during refresh; key names only, no object reads
      "s3:GetBucket*",
      "s3:GetAccelerateConfiguration",
      "s3:GetEncryptionConfiguration",
      "s3:GetLifecycleConfiguration",
      "s3:GetReplicationConfiguration",
    ]
    resources = [local.data_bucket_arn]
  }

  statement {
    sid    = "ProjectIamRead"
    effect = "Allow"
    actions = [
      "iam:GetRole",
      "iam:GetRolePolicy",
      "iam:ListRolePolicies",
      "iam:ListAttachedRolePolicies",
      "iam:ListInstanceProfilesForRole",
      "iam:GetInstanceProfile",
    ]
    resources = [local.runtime_role_arn, local.runtime_ip_arn]
  }

  statement {
    sid       = "PolicyRead"
    effect    = "Allow"
    actions   = ["iam:GetPolicy", "iam:GetPolicyVersion"]
    resources = [var.runtime_boundary_policy_arn, local.ssm_core_arn]
  }

  statement {
    sid       = "SecretMetadataRead"
    effect    = "Allow"
    actions   = ["secretsmanager:DescribeSecret", "secretsmanager:GetResourcePolicy"]
    resources = [local.secret_arns]
  }

  statement {
    sid       = "LogGroupTagsRead"
    effect    = "Allow"
    actions   = ["logs:ListTagsForResource", "logs:ListTagsLogGroup"]
    resources = [local.log_group_arns]
  }

  statement {
    sid       = "BudgetRead"
    effect    = "Allow"
    actions   = ["budgets:ViewBudget", "budgets:ListTagsForResource"]
    resources = [local.budget_arn]
  }

  statement {
    sid       = "AmiParameterRead"
    effect    = "Allow"
    actions   = ["ssm:GetParameter", "ssm:GetParameters"]
    resources = [local.ami_param_arn]
  }

  statement {
    sid       = "IngestionScheduleRead"
    effect    = "Allow"
    actions   = ["scheduler:GetSchedule"]
    resources = [local.schedule_arn]
  }

  statement {
    sid    = "AlertsTopicRead"
    effect = "Allow"
    actions = [
      "sns:GetTopicAttributes",
      "sns:ListTagsForResource",
      "sns:ListSubscriptionsByTopic",
      "sns:GetSubscriptionAttributes",
    ]
    resources = [local.alerts_topic_arn, "${local.alerts_topic_arn}:*"]
  }

  statement {
    sid       = "AlarmTagsRead"
    effect    = "Allow"
    actions   = ["cloudwatch:ListTagsForResource"]
    resources = [local.alarm_arns]
  }
}

# ---------------------------------------------------------- guardrails (plan + apply)
data "aws_iam_policy_document" "guardrails" {
  statement {
    sid    = "NoSecretValuesNoRoleChaining"
    effect = "Deny"
    actions = [
      "secretsmanager:GetSecretValue",
      "secretsmanager:PutSecretValue",
      "secretsmanager:DeleteSecret",
      "sts:AssumeRole", # e.g. a runtime role re-trusted to CI could otherwise be assumed
    ]
    resources = ["*"]
  }

  statement {
    sid       = "NoApplicationDataAccess"
    effect    = "Deny"
    actions   = ["s3:GetObject*", "s3:PutObject*", "s3:DeleteObject*", "s3:RestoreObject"]
    resources = ["${local.data_bucket_arn}/*"]
  }

  statement {
    sid    = "NoBucketDeletionOrAccountS3Changes"
    effect = "Deny"
    actions = [
      "s3:DeleteBucket",
      "s3:PutAccountPublicAccessBlock",
      "s3:DeleteAccountPublicAccessBlock",
    ]
    resources = ["*"]
  }

  statement {
    sid    = "NoChangesToCiIdentityOrBoundary"
    effect = "Deny"
    actions = [
      "iam:Create*",
      "iam:Delete*",
      "iam:Put*",
      "iam:Update*",
      "iam:Attach*",
      "iam:Detach*",
      "iam:Tag*",
      "iam:Untag*",
      "iam:SetDefaultPolicyVersion",
      "iam:AddClientIDToOpenIDConnectProvider",
      "iam:RemoveClientIDFromOpenIDConnectProvider",
      "iam:PassRole",
    ]
    resources = [local.ci_role_arns, var.runtime_boundary_policy_arn, "${local.arn}:iam::${local.acct}:oidc-provider/*"]
  }

  statement {
    sid       = "BoundaryCannotBeRemoved"
    effect    = "Deny"
    actions   = ["iam:DeleteRolePermissionsBoundary"]
    resources = ["*"]
  }

  statement {
    sid    = "NoInboundAccessOrCostlyNetworking"
    effect = "Deny"
    actions = [
      "ec2:AuthorizeSecurityGroupIngress",
      "ec2:CreateNatGateway",
      "ec2:AllocateAddress",
      "ec2:AssociateAddress",
      "ec2:CreateKeyPair",
      "ec2:ImportKeyPair",
      "ec2:CreateVpcPeeringConnection",
      "ec2:CreateTransitGateway",
      "ec2:CreateClientVpnEndpoint",
      "ec2:CreateVpnGateway",
    ]
    resources = ["*"]
  }

  statement {
    sid       = "NoUnencryptedVolumes"
    effect    = "Deny"
    actions   = ["ec2:RunInstances", "ec2:CreateVolume"]
    resources = ["*"]

    condition {
      test     = "Bool"
      variable = "ec2:Encrypted"
      values   = ["false"]
    }
  }

  statement {
    sid       = "ImdsV2Only"
    effect    = "Deny"
    actions   = ["ec2:RunInstances", "ec2:ModifyInstanceMetadataOptions"]
    resources = ["*"]

    condition {
      test     = "StringNotEquals"
      variable = "ec2:MetadataHttpTokens"
      values   = ["required"]
    }

    condition {
      test     = "Null"
      variable = "ec2:MetadataHttpTokens"
      values   = ["false"] # only when the key is present in the request
    }
  }
}

# --------------------------------------------------------------- apply: non-EC2 services
data "aws_iam_policy_document" "apply_core" {
  statement {
    sid       = "StateWrite"
    effect    = "Allow"
    actions   = ["s3:PutObject"]
    resources = ["${local.state_bucket_arn}/${var.state_key}"]
  }

  statement {
    sid    = "DataBucketConfigWrite"
    effect = "Allow"
    actions = [
      "s3:CreateBucket",
      "s3:PutBucket*",
      "s3:DeleteBucketPolicy",
      "s3:PutEncryptionConfiguration",
      "s3:PutLifecycleConfiguration",
    ]
    resources = [local.data_bucket_arn]
  }

  # The runtime role can only be created or changed with the boundary attached.
  statement {
    sid       = "RuntimeRoleBounded"
    effect    = "Allow"
    actions   = ["iam:CreateRole", "iam:PutRolePolicy", "iam:DeleteRolePolicy", "iam:PutRolePermissionsBoundary"]
    resources = [local.runtime_role_arn]

    condition {
      test     = "StringEquals"
      variable = "iam:PermissionsBoundary"
      values   = [var.runtime_boundary_policy_arn]
    }
  }

  statement {
    sid       = "RuntimeRoleSsmCoreOnly"
    effect    = "Allow"
    actions   = ["iam:AttachRolePolicy", "iam:DetachRolePolicy"]
    resources = [local.runtime_role_arn]

    condition {
      test     = "StringEquals"
      variable = "iam:PermissionsBoundary"
      values   = [var.runtime_boundary_policy_arn]
    }

    condition {
      test     = "ArnEquals"
      variable = "iam:PolicyARN"
      values   = [local.ssm_core_arn]
    }
  }

  # No DeleteRole / UpdateAssumeRolePolicy: changing who can assume the runtime
  # role is a human apply. (CreateRole only matters if the role is missing.)
  statement {
    sid       = "RuntimeRoleMetadata"
    effect    = "Allow"
    actions   = ["iam:UpdateRole", "iam:UpdateRoleDescription", "iam:TagRole", "iam:UntagRole"]
    resources = [local.runtime_role_arn]
  }

  statement {
    sid    = "RuntimeInstanceProfile"
    effect = "Allow"
    actions = [
      "iam:CreateInstanceProfile",
      "iam:DeleteInstanceProfile",
      "iam:AddRoleToInstanceProfile",
      "iam:RemoveRoleFromInstanceProfile",
      "iam:TagInstanceProfile",
      "iam:UntagInstanceProfile",
    ]
    resources = [local.runtime_ip_arn]
  }

  statement {
    sid       = "PassRuntimeRoleToEc2Only"
    effect    = "Allow"
    actions   = ["iam:PassRole"]
    resources = [local.runtime_role_arn]

    condition {
      test     = "StringEquals"
      variable = "iam:PassedToService"
      values   = ["ec2.amazonaws.com"]
    }
  }

  statement {
    sid    = "SecretContainer"
    effect = "Allow"
    actions = [
      "secretsmanager:CreateSecret",
      "secretsmanager:UpdateSecret",
      "secretsmanager:TagResource",
      "secretsmanager:UntagResource",
    ]
    resources = [local.secret_arns]
  }

  statement {
    sid    = "ProjectLogGroups"
    effect = "Allow"
    actions = [
      "logs:CreateLogGroup",
      "logs:DeleteLogGroup",
      "logs:PutRetentionPolicy",
      "logs:DeleteRetentionPolicy",
      "logs:TagResource",
      "logs:UntagResource",
      "logs:TagLogGroup",
      "logs:UntagLogGroup",
    ]
    resources = [local.log_group_arns]
  }

  statement {
    sid       = "ProjectBudget"
    effect    = "Allow"
    actions   = ["budgets:ModifyBudget", "budgets:TagResource", "budgets:UntagResource"]
    resources = [local.budget_arn]
  }
}

# ------------------------------------------------------------- apply: ingestion schedule
# One named schedule, whose target role (created by a human in the cicd root)
# may be passed only to EventBridge Scheduler. That role can only start the
# project's instance, so CI gains no new IAM power here.
data "aws_iam_policy_document" "apply_scheduler" {
  statement {
    sid       = "IngestionScheduleWrite"
    effect    = "Allow"
    actions   = ["scheduler:CreateSchedule", "scheduler:UpdateSchedule", "scheduler:DeleteSchedule"]
    resources = [local.schedule_arn]
  }

  statement {
    sid       = "PassSchedulerRoleToSchedulerOnly"
    effect    = "Allow"
    actions   = ["iam:PassRole"]
    resources = [local.scheduler_role]

    condition {
      test     = "StringEquals"
      variable = "iam:PassedToService"
      values   = ["scheduler.amazonaws.com"]
    }
  }
}

# --------------------------------------------------------------------- apply: alerting
# One SNS topic (and its email subscriptions), metric filters on the project's
# own log groups, and alarms named <prefix>-*. No IAM, no publishing.
data "aws_iam_policy_document" "apply_alerting" {
  statement {
    sid    = "AlertsTopicWrite"
    effect = "Allow"
    actions = [
      "sns:CreateTopic",
      "sns:DeleteTopic",
      "sns:SetTopicAttributes",
      "sns:TagResource",
      "sns:UntagResource",
      "sns:Subscribe",
      "sns:Unsubscribe",
      "sns:SetSubscriptionAttributes",
    ]
    resources = [local.alerts_topic_arn, "${local.alerts_topic_arn}:*"]
  }

  statement {
    sid       = "ProjectLogMetricFilters"
    effect    = "Allow"
    actions   = ["logs:PutMetricFilter", "logs:DeleteMetricFilter"]
    resources = [local.log_group_arns]
  }

  statement {
    sid       = "ProjectAlarms"
    effect    = "Allow"
    actions   = ["cloudwatch:PutMetricAlarm", "cloudwatch:DeleteAlarms", "cloudwatch:TagResource", "cloudwatch:UntagResource"]
    resources = [local.alarm_arns]
  }
}

# ------------------------------------------------------------------------- apply: EC2
data "aws_iam_policy_document" "apply_ec2" {
  # Creating new resources cannot affect existing ones; limited to the region.
  statement {
    sid    = "CreateNetworkInRegion"
    effect = "Allow"
    actions = [
      "ec2:CreateVpc",
      "ec2:CreateSubnet",
      "ec2:CreateInternetGateway",
      "ec2:CreateRouteTable",
      "ec2:CreateSecurityGroup",
      "ec2:CreateVpcEndpoint",
      "ec2:AttachInternetGateway",
      "ec2:AssociateRouteTable",
      "ec2:CreateRoute",
      "ec2:AuthorizeSecurityGroupEgress",
      "ec2:AttachVolume",
      "ec2:AssociateIamInstanceProfile",
      "ec2:ReplaceIamInstanceProfileAssociation",
    ]
    resources = ["*"]

    condition {
      test     = local.region_condition.test
      variable = local.region_condition.variable
      values   = local.region_condition.values
    }
  }

  # Instances and volumes: burstable types only, gp3, size-capped.
  statement {
    sid       = "LaunchWithCostGuardrails"
    effect    = "Allow"
    actions   = ["ec2:RunInstances", "ec2:CreateVolume"]
    resources = ["*"]

    condition {
      test     = local.region_condition.test
      variable = local.region_condition.variable
      values   = local.region_condition.values
    }

    condition {
      test     = "StringLikeIfExists"
      variable = "ec2:InstanceType"
      values   = var.allowed_instance_type_patterns
    }

    condition {
      test     = "NumericLessThanEqualsIfExists"
      variable = "ec2:VolumeSize"
      values   = [tostring(var.max_volume_size_gib)]
    }

    condition {
      test     = "StringEqualsIfExists"
      variable = "ec2:VolumeType"
      values   = ["gp3"]
    }
  }

  # Tags may be written while creating a resource (provider default_tags).
  statement {
    sid       = "TagOnCreate"
    effect    = "Allow"
    actions   = ["ec2:CreateTags"]
    resources = ["*"]

    condition {
      test     = "StringEquals"
      variable = "ec2:CreateAction"
      values = [
        "CreateVpc", "CreateSubnet", "CreateInternetGateway", "CreateRouteTable",
        "CreateSecurityGroup", "CreateVpcEndpoint", "RunInstances", "CreateVolume",
        "AuthorizeSecurityGroupEgress",
      ]
    }
  }

  # Modify/stop/delete: only resources tagged Project=<project>.
  statement {
    sid    = "ManageProjectTaggedResources"
    effect = "Allow"
    actions = [
      "ec2:CreateTags",
      "ec2:DeleteTags",
      "ec2:ModifyVpcAttribute",
      "ec2:DeleteVpc",
      "ec2:ModifySubnetAttribute",
      "ec2:DeleteSubnet",
      "ec2:DetachInternetGateway",
      "ec2:DeleteInternetGateway",
      "ec2:ReplaceRoute",
      "ec2:DeleteRoute",
      "ec2:DisassociateRouteTable",
      "ec2:DeleteRouteTable",
      "ec2:RevokeSecurityGroupEgress",
      "ec2:RevokeSecurityGroupIngress",
      "ec2:ModifySecurityGroupRules",
      "ec2:UpdateSecurityGroupRuleDescriptionsEgress",
      "ec2:DeleteSecurityGroup",
      "ec2:ModifyVpcEndpoint",
      "ec2:DeleteVpcEndpoints",
      "ec2:DetachVolume",
      "ec2:ModifyVolume",
      "ec2:DeleteVolume",
      "ec2:StartInstances",
      "ec2:StopInstances",
      "ec2:RebootInstances",
      "ec2:TerminateInstances",
      "ec2:ModifyInstanceAttribute",
      "ec2:ModifyInstanceMetadataOptions",
      "ec2:ModifyInstanceCreditSpecification",
      "ec2:ModifyInstanceMaintenanceOptions",
      "ec2:DisassociateIamInstanceProfile",
    ]
    resources = ["*"]

    condition {
      test     = local.region_condition.test
      variable = local.region_condition.variable
      values   = local.region_condition.values
    }

    condition {
      test     = "StringEquals"
      variable = "aws:ResourceTag/Project"
      values   = [var.project_name]
    }
  }
}
