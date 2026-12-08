# Private application data bucket.
#
# Key layout mirrors the Phase 1 LocalStorage layout with the leading "data/"
# removed, so partitioning and content-hash filenames are preserved:
#   raw/matches/season=S/extraction_date=D/run_id=R/page_NNNN.json
#   raw/box_scores/season=S/game_date=D/game_id=G/payload_<sha256>.json
#   normalized/player_game_stats/season=S/game_date=D/game_id=G/version_<sha256>.jsonl
#   quarantine/season=S/game_date=D/game_id=G/run_id=R/{response,validation_errors}.json
#   manifests/published_versions/...       (Phase 3)
#   metadata_backups/...                (Phase 3)
#   smoke_tests/...                     (synthetic infrastructure tests only)
# Prefixes are logical; no folder-marker objects are created.

resource "aws_s3_bucket" "data" {
  bucket        = var.bucket_name
  force_destroy = false

  tags = {
    Name = var.bucket_name
  }

  lifecycle {
    prevent_destroy = true
  }
}

resource "aws_s3_bucket_ownership_controls" "data" {
  bucket = aws_s3_bucket.data.id

  rule {
    object_ownership = "BucketOwnerEnforced" # disables ACLs entirely
  }
}

resource "aws_s3_bucket_public_access_block" "data" {
  bucket = aws_s3_bucket.data.id

  block_public_acls       = true
  block_public_policy     = true
  ignore_public_acls      = true
  restrict_public_buckets = true
}

resource "aws_s3_bucket_versioning" "data" {
  bucket = aws_s3_bucket.data.id

  versioning_configuration {
    status = "Enabled"
  }
}

resource "aws_s3_bucket_server_side_encryption_configuration" "data" {
  bucket = aws_s3_bucket.data.id

  rule {
    apply_server_side_encryption_by_default {
      sse_algorithm = "AES256" # SSE-S3
    }
  }
}

resource "aws_s3_bucket_lifecycle_configuration" "data" {
  bucket = aws_s3_bucket.data.id

  rule {
    id     = "abort-incomplete-multipart-uploads"
    status = "Enabled"
    filter {}

    abort_incomplete_multipart_upload {
      days_after_initiation = 7
    }
  }

  # Only NONCURRENT S3 versions (overwritten or deleted objects) expire, and only
  # under these prefixes. Current objects - every immutable raw payload and
  # normalized version - are never expired. manifests/ has no rule at all.
  dynamic "rule" {
    for_each = var.noncurrent_version_expiration_days == null ? [] : var.noncurrent_expiration_prefixes

    content {
      id     = "expire-noncurrent-${trimsuffix(replace(rule.value, "/", "-"), "-")}"
      status = "Enabled"

      filter {
        prefix = rule.value
      }

      noncurrent_version_expiration {
        noncurrent_days = var.noncurrent_version_expiration_days
      }
    }
  }

  # Synthetic smoke-test objects clean themselves up, because the runtime role
  # is deliberately not allowed to delete objects.
  rule {
    id     = "expire-smoke-tests"
    status = "Enabled"

    filter {
      prefix = "smoke_tests/"
    }

    expiration {
      days = var.smoke_test_expiration_days
    }

    noncurrent_version_expiration {
      noncurrent_days = 1
    }
  }

  depends_on = [aws_s3_bucket_versioning.data]
}

data "aws_iam_policy_document" "data" {
  statement {
    sid     = "DenyInsecureTransport"
    effect  = "Deny"
    actions = ["s3:*"]
    resources = [
      aws_s3_bucket.data.arn,
      "${aws_s3_bucket.data.arn}/*",
    ]

    principals {
      type        = "*"
      identifiers = ["*"]
    }

    condition {
      test     = "Bool"
      variable = "aws:SecureTransport"
      values   = ["false"]
    }
  }

  statement {
    sid       = "DenyDataBucketDeletion"
    effect    = "Deny"
    actions   = ["s3:DeleteBucket"]
    resources = [aws_s3_bucket.data.arn]

    principals {
      type        = "*"
      identifiers = ["*"]
    }
  }
}

resource "aws_s3_bucket_policy" "data" {
  bucket = aws_s3_bucket.data.id
  policy = data.aws_iam_policy_document.data.json

  depends_on = [aws_s3_bucket_public_access_block.data]
}
