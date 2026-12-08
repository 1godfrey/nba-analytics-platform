# EC2 runtime role: what the ingestion container and (later) Airflow may do.
# Not granted: s3:DeleteObject*, access to any other bucket (including the
# Terraform state bucket), other secrets, log group creation, or any IAM.

data "aws_partition" "current" {}

data "aws_iam_policy_document" "ec2_assume" {
  statement {
    sid     = "EC2AssumeRole"
    effect  = "Allow"
    actions = ["sts:AssumeRole"]

    principals {
      type        = "Service"
      identifiers = ["ec2.amazonaws.com"]
    }
  }
}

resource "aws_iam_role" "ec2_runtime" {
  name                 = "${var.name_prefix}-ec2-runtime"
  description          = "Runtime role for the NBA platform EC2 host (SSM, scoped S3, one secret, project logs)"
  assume_role_policy   = data.aws_iam_policy_document.ec2_assume.json
  max_session_duration = 3600

  # Caps effective permissions no matter which inline policy is attached; the
  # CI apply role can only change this role while this boundary is set.
  permissions_boundary = var.permissions_boundary_arn

  tags = {
    Name = "${var.name_prefix}-ec2-runtime"
  }
}

resource "aws_iam_instance_profile" "ec2_runtime" {
  name = "${var.name_prefix}-ec2-runtime"
  role = aws_iam_role.ec2_runtime.name

  tags = {
    Name = "${var.name_prefix}-ec2-runtime"
  }
}

# AWS-managed baseline for Session Manager / managed-node registration.
# Note: it also allows ssm:GetParameter(s) on all parameters; this project
# stores no data in Parameter Store (secrets live in Secrets Manager).
resource "aws_iam_role_policy_attachment" "ssm_core" {
  role       = aws_iam_role.ec2_runtime.name
  policy_arn = "arn:${data.aws_partition.current.partition}:iam::aws:policy/AmazonSSMManagedInstanceCore"
}

locals {
  object_arns = [for p in var.data_prefixes : "${var.data_bucket_arn}/${p}*"]
  # "<group-arn>:*" matches the group's log streams (":log-stream:<name>").
  log_stream_arns = [for arn in values(var.log_group_arns) : "${trimsuffix(arn, ":*")}:*"]
}

data "aws_iam_policy_document" "ec2_runtime" {
  # ListBucket is needed for listings AND so that HeadObject/GetObject on a
  # missing key returns 404 (not 403); Phase 1 relies on existence checks.
  # It exposes key names only, and only in the project bucket.
  statement {
    sid       = "ListProjectBucket"
    effect    = "Allow"
    actions   = ["s3:ListBucket"]
    resources = [var.data_bucket_arn]
  }

  statement {
    sid       = "BucketLocation"
    effect    = "Allow"
    actions   = ["s3:GetBucketLocation"]
    resources = [var.data_bucket_arn]
  }

  # Read and write (no delete) under the application prefixes. Multipart upload
  # cleanup is allowed so large uploads can be aborted; it never removes data.
  statement {
    sid    = "ReadWriteApplicationPrefixes"
    effect = "Allow"
    actions = [
      "s3:GetObject",
      "s3:PutObject",
      "s3:AbortMultipartUpload",
      "s3:ListMultipartUploadParts",
    ]
    resources = local.object_arns
  }

  statement {
    sid    = "ReadProjectSecret"
    effect = "Allow"
    actions = [
      "secretsmanager:GetSecretValue",
      "secretsmanager:DescribeSecret",
    ]
    resources = [var.secret_arn]
  }

  statement {
    sid    = "WriteProjectLogStreams"
    effect = "Allow"
    actions = [
      "logs:CreateLogStream",
      "logs:PutLogEvents",
      "logs:DescribeLogStreams",
    ]
    resources = concat(values(var.log_group_arns), local.log_stream_arns)
  }
}

resource "aws_iam_role_policy" "ec2_runtime" {
  name   = "${var.name_prefix}-ec2-runtime"
  role   = aws_iam_role.ec2_runtime.id
  policy = data.aws_iam_policy_document.ec2_runtime.json
}

# Snowflake read-only role: intentionally NOT created in Phase 2. Its trust
# policy needs the STORAGE_AWS_IAM_USER_ARN and STORAGE_AWS_EXTERNAL_ID that
# Snowflake generates for a storage integration. See infrastructure/README.md.
