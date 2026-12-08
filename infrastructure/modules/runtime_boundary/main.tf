# Permissions boundary for the EC2 runtime role.
#
# The CI apply role may create/modify the runtime role ONLY with this boundary
# attached, and may not change the boundary itself (it is managed in the
# human-applied cicd root). Whatever inline policy CI puts on the runtime role,
# its effective permissions can never exceed this document.

data "aws_iam_policy_document" "boundary" {
  # Exactly the actions of AWS's AmazonSSMManagedInstanceCore (checked 2026-12-07).
  statement {
    sid    = "SsmManagedNode"
    effect = "Allow"
    actions = [
      "ssm:DescribeAssociation",
      "ssm:GetDeployablePatchSnapshotForInstance",
      "ssm:GetDocument",
      "ssm:DescribeDocument",
      "ssm:GetManifest",
      "ssm:GetParameter",
      "ssm:GetParameters",
      "ssm:ListAssociations",
      "ssm:ListInstanceAssociations",
      "ssm:PutInventory",
      "ssm:PutComplianceItems",
      "ssm:PutConfigurePackageResult",
      "ssm:UpdateAssociationStatus",
      "ssm:UpdateInstanceAssociationStatus",
      "ssm:UpdateInstanceInformation",
      "ssmmessages:CreateControlChannel",
      "ssmmessages:CreateDataChannel",
      "ssmmessages:OpenControlChannel",
      "ssmmessages:OpenDataChannel",
      "ec2messages:AcknowledgeMessage",
      "ec2messages:DeleteMessage",
      "ec2messages:FailMessage",
      "ec2messages:GetEndpoint",
      "ec2messages:GetMessages",
      "ec2messages:SendReply",
    ]
    resources = ["*"]
  }

  statement {
    sid       = "DataBucketList"
    effect    = "Allow"
    actions   = ["s3:ListBucket", "s3:GetBucketLocation"]
    resources = ["arn:${var.partition}:s3:::${var.data_bucket_name}"]
  }

  # No delete actions, ever.
  statement {
    sid       = "DataBucketReadWrite"
    effect    = "Allow"
    actions   = ["s3:GetObject", "s3:PutObject", "s3:AbortMultipartUpload", "s3:ListMultipartUploadParts"]
    resources = ["arn:${var.partition}:s3:::${var.data_bucket_name}/*"]
  }

  statement {
    sid       = "ProjectSecrets"
    effect    = "Allow"
    actions   = ["secretsmanager:GetSecretValue", "secretsmanager:DescribeSecret"]
    resources = ["arn:${var.partition}:secretsmanager:${var.aws_region}:${var.account_id}:secret:${var.project_name}/${var.environment}/*"]
  }

  statement {
    sid       = "ProjectLogs"
    effect    = "Allow"
    actions   = ["logs:CreateLogStream", "logs:PutLogEvents", "logs:DescribeLogStreams"]
    resources = ["arn:${var.partition}:logs:${var.aws_region}:${var.account_id}:log-group:/${var.project_name}/${var.environment}/*"]
  }
}

resource "aws_iam_policy" "boundary" {
  name        = var.policy_name
  description = "Permissions boundary for the ${var.project_name} ${var.environment} EC2 runtime role (managed outside CI)"
  policy      = data.aws_iam_policy_document.boundary.json

  tags = {
    Name = var.policy_name
  }
}
