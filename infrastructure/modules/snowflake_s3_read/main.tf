# Role the Snowflake storage integration assumes to READ the published data:
# normalized player files and published-version manifests. Nothing else.
#
# No access to raw/, quarantine/ or metadata_backups/, and no write, delete or
# ACL actions. The bucket uses SSE-S3, so no KMS permissions are needed.
#
# Trust: only the IAM user Snowflake generated for this account's integration,
# and only with this integration's external ID (confused-deputy protection).

locals {
  bucket_arn = "arn:${var.partition}:s3:::${var.bucket_name}"

  # "normalized" -> "normalized/*"
  object_arns   = [for p in var.read_prefixes : "${local.bucket_arn}/${p}/*"]
  list_prefixes = [for p in var.read_prefixes : "${p}/*"]
}

data "aws_iam_policy_document" "trust" {
  statement {
    sid     = "SnowflakeIntegrationOnly"
    effect  = "Allow"
    actions = ["sts:AssumeRole"]

    principals {
      type        = "AWS"
      identifiers = [var.snowflake_iam_user_arn]
    }

    condition {
      test     = "StringEquals"
      variable = "sts:ExternalId"
      values   = [var.external_id]
    }
  }
}

data "aws_iam_policy_document" "read" {
  statement {
    sid       = "ReadPublishedObjects"
    effect    = "Allow"
    actions   = ["s3:GetObject", "s3:GetObjectVersion"]
    resources = local.object_arns
  }

  statement {
    sid       = "ListPublishedPrefixes"
    effect    = "Allow"
    actions   = ["s3:ListBucket"]
    resources = [local.bucket_arn]

    condition {
      test     = "StringLike"
      variable = "s3:prefix"
      values   = local.list_prefixes
    }
  }

  statement {
    sid       = "BucketLocation"
    effect    = "Allow"
    actions   = ["s3:GetBucketLocation"]
    resources = [local.bucket_arn]
  }
}

resource "aws_iam_role" "this" {
  name                 = var.role_name
  description          = "Snowflake storage integration: read ${join(", ", var.read_prefixes)} in ${var.bucket_name} (read only)"
  assume_role_policy   = data.aws_iam_policy_document.trust.json
  max_session_duration = 3600

  tags = {
    Name = var.role_name
  }
}

resource "aws_iam_role_policy" "read" {
  name   = "read-published-data"
  role   = aws_iam_role.this.id
  policy = data.aws_iam_policy_document.read.json
}
