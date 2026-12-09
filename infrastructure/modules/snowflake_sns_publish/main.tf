# Role the Snowflake notification integration assumes to publish task error
# notifications to the project's alerts topic. Publish to that ONE topic only.
#
# Trust: only the IAM user Snowflake generated for this integration, and only
# with the integration's external ID (both from DESC INTEGRATION).

data "aws_iam_policy_document" "trust" {
  statement {
    sid     = "SnowflakeNotificationIntegrationOnly"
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

data "aws_iam_policy_document" "publish" {
  statement {
    sid       = "PublishToAlertsTopicOnly"
    effect    = "Allow"
    actions   = ["sns:Publish"]
    resources = [var.topic_arn]
  }
}

resource "aws_iam_role" "this" {
  name                 = var.role_name
  description          = "Snowflake notification integration: publish task errors to ${var.topic_arn} (publish only)"
  assume_role_policy   = data.aws_iam_policy_document.trust.json
  max_session_duration = 3600

  tags = {
    Name = var.role_name
  }
}

resource "aws_iam_role_policy" "publish" {
  name   = "publish-alerts"
  role   = aws_iam_role.this.id
  policy = data.aws_iam_policy_document.publish.json
}
