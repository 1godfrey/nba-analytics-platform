# Public, read-only static JSON export (leaderboards) for a browser frontend.
#
#   Snowflake task --(storage integration NBA_S3_PUBLISH, export role: write <prefix>/ only)-->
#   S3 public export bucket (PRIVATE: no public policy, no ACLs, public access block on)
#   --(CloudFront origin access control; bucket policy allows only this distribution)-->
#   https://<id>.cloudfront.net/<prefix>/leaderboards.json
#
# This bucket only ever holds data that is meant to be public. The application
# data bucket is never exposed. CloudFront is the only reader; nothing in this
# module grants public S3 access, so the account-level public access block stays on.

locals {
  bucket_arn  = "arn:${var.partition}:s3:::${var.bucket_name}"
  objects_arn = "${local.bucket_arn}/${var.export_prefix}/*"
  stage_url   = "s3://${var.bucket_name}/${var.export_prefix}/"
  origin_id   = "s3-${var.bucket_name}"
}

# ================================================================ bucket

resource "aws_s3_bucket" "this" {
  bucket        = var.bucket_name
  force_destroy = false

  tags = {
    Name = var.bucket_name
  }
}

resource "aws_s3_bucket_ownership_controls" "this" {
  bucket = aws_s3_bucket.this.id

  rule {
    object_ownership = "BucketOwnerEnforced" # disables ACLs entirely
  }
}

# CloudFront reads through a service-principal policy limited to one
# distribution, which S3 does not treat as public, so all four blocks stay on.
resource "aws_s3_bucket_public_access_block" "this" {
  bucket = aws_s3_bucket.this.id

  block_public_acls       = true
  block_public_policy     = true
  ignore_public_acls      = true
  restrict_public_buckets = true
}

resource "aws_s3_bucket_versioning" "this" {
  bucket = aws_s3_bucket.this.id

  versioning_configuration {
    status = "Enabled"
  }
}

resource "aws_s3_bucket_server_side_encryption_configuration" "this" {
  bucket = aws_s3_bucket.this.id

  rule {
    apply_server_side_encryption_by_default {
      sse_algorithm = "AES256" # SSE-S3: CloudFront OAC can read it without KMS grants
    }
  }
}

resource "aws_s3_bucket_lifecycle_configuration" "this" {
  bucket = aws_s3_bucket.this.id

  rule {
    id     = "abort-incomplete-multipart-uploads"
    status = "Enabled"
    filter {}

    abort_incomplete_multipart_upload {
      days_after_initiation = 7
    }
  }

  # The latest file is overwritten every day; keep its old versions for a while
  # (rollback), then let them expire. Current objects never expire.
  rule {
    id     = "expire-noncurrent-versions"
    status = "Enabled"
    filter {}

    noncurrent_version_expiration {
      noncurrent_days = var.noncurrent_version_expiration_days
    }
  }

  depends_on = [aws_s3_bucket_versioning.this]
}

data "aws_iam_policy_document" "bucket" {
  statement {
    sid       = "CloudFrontReadsExportOnly"
    effect    = "Allow"
    actions   = ["s3:GetObject"]
    resources = [local.objects_arn]

    principals {
      type        = "Service"
      identifiers = ["cloudfront.amazonaws.com"]
    }

    condition {
      test     = "StringEquals"
      variable = "AWS:SourceArn"
      values   = [aws_cloudfront_distribution.this.arn]
    }
  }

  statement {
    sid       = "DenyInsecureTransport"
    effect    = "Deny"
    actions   = ["s3:*"]
    resources = [local.bucket_arn, "${local.bucket_arn}/*"]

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
}

resource "aws_s3_bucket_policy" "this" {
  bucket = aws_s3_bucket.this.id
  policy = data.aws_iam_policy_document.bucket.json

  depends_on = [aws_s3_bucket_public_access_block.this]
}

# ================================================================ export role
# Assumed only by the Snowflake IAM user of the publish integration, with its
# external ID. Writes and reads back objects under <prefix>/ of this bucket only.
# No DeleteObjectVersion: old versions can't be destroyed, only superseded.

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

data "aws_iam_policy_document" "export" {
  statement {
    sid       = "WriteExportObjects"
    effect    = "Allow"
    actions   = ["s3:PutObject", "s3:GetObject", "s3:DeleteObject"]
    resources = [local.objects_arn]
  }

  statement {
    sid       = "ListExportPrefix"
    effect    = "Allow"
    actions   = ["s3:ListBucket"]
    resources = [local.bucket_arn]

    condition {
      test     = "StringLike"
      variable = "s3:prefix"
      values   = ["${var.export_prefix}/*"]
    }
  }

  statement {
    sid       = "BucketLocation"
    effect    = "Allow"
    actions   = ["s3:GetBucketLocation"]
    resources = [local.bucket_arn]
  }
}

resource "aws_iam_role" "export" {
  name                 = var.export_role_name
  description          = "Snowflake storage integration: write ${var.export_prefix}/ in ${var.bucket_name} (public export)"
  assume_role_policy   = data.aws_iam_policy_document.trust.json
  max_session_duration = 3600

  tags = {
    Name = var.export_role_name
  }
}

resource "aws_iam_role_policy" "export" {
  name   = "write-public-export"
  role   = aws_iam_role.export.id
  policy = data.aws_iam_policy_document.export.json
}

# ================================================================ CloudFront

resource "aws_cloudfront_origin_access_control" "this" {
  name                              = "${var.name_prefix}-oac"
  description                       = "Signed requests from the public export distribution to ${var.bucket_name}"
  origin_access_control_origin_type = "s3"
  signing_behavior                  = "always"
  signing_protocol                  = "sigv4"
}

# Snowflake does not set Cache-Control, so the default TTL applies.
resource "aws_cloudfront_cache_policy" "latest" {
  name        = "${var.name_prefix}-latest"
  comment     = "Latest export: short cache so the daily refresh shows up quickly"
  min_ttl     = 0
  default_ttl = var.latest_ttl_seconds
  max_ttl     = var.latest_ttl_seconds

  parameters_in_cache_key_and_forwarded_to_origin {
    enable_accept_encoding_gzip   = true
    enable_accept_encoding_brotli = true

    cookies_config {
      cookie_behavior = "none"
    }
    headers_config {
      header_behavior = "none"
    }
    query_strings_config {
      query_string_behavior = "none"
    }
  }
}

resource "aws_cloudfront_cache_policy" "archive" {
  name        = "${var.name_prefix}-archive"
  comment     = "Dated archive files: change at most once a day"
  min_ttl     = 0
  default_ttl = var.archive_ttl_seconds
  max_ttl     = var.archive_ttl_seconds

  parameters_in_cache_key_and_forwarded_to_origin {
    enable_accept_encoding_gzip   = true
    enable_accept_encoding_brotli = true

    cookies_config {
      cookie_behavior = "none"
    }
    headers_config {
      header_behavior = "none"
    }
    query_strings_config {
      query_string_behavior = "none"
    }
  }
}

# CORS for browser fetch() from any origin, a proper JSON content type
# (Snowflake writes a generic one), and basic security headers.
resource "aws_cloudfront_response_headers_policy" "json" {
  name    = "${var.name_prefix}-json"
  comment = "CORS GET from ${join(", ", var.cors_allowed_origins)}; application/json; nosniff; HSTS"

  cors_config {
    access_control_allow_credentials = false
    access_control_max_age_sec       = 86400
    origin_override                  = true

    access_control_allow_headers {
      items = ["*"]
    }
    access_control_allow_methods {
      items = ["GET", "HEAD"]
    }
    access_control_allow_origins {
      items = var.cors_allowed_origins
    }
  }

  custom_headers_config {
    items {
      header   = "Content-Type"
      value    = "application/json; charset=utf-8"
      override = true
    }
  }

  security_headers_config {
    content_type_options {
      override = true
    }
    strict_transport_security {
      access_control_max_age_sec = 31536000
      include_subdomains         = false
      override                   = true
    }
  }
}

resource "aws_cloudfront_distribution" "this" {
  enabled         = true
  is_ipv6_enabled = true
  http_version    = "http2and3"
  price_class     = var.price_class
  comment         = "${var.name_prefix}: public static JSON export (${var.export_prefix}/)"

  origin {
    origin_id                = local.origin_id
    domain_name              = aws_s3_bucket.this.bucket_regional_domain_name
    origin_access_control_id = aws_cloudfront_origin_access_control.this.id
  }

  default_cache_behavior {
    target_origin_id           = local.origin_id
    viewer_protocol_policy     = "https-only"
    allowed_methods            = ["GET", "HEAD"]
    cached_methods             = ["GET", "HEAD"]
    compress                   = true
    cache_policy_id            = aws_cloudfront_cache_policy.latest.id
    response_headers_policy_id = aws_cloudfront_response_headers_policy.json.id
  }

  ordered_cache_behavior {
    path_pattern               = "${var.export_prefix}/archive/*"
    target_origin_id           = local.origin_id
    viewer_protocol_policy     = "https-only"
    allowed_methods            = ["GET", "HEAD"]
    cached_methods             = ["GET", "HEAD"]
    compress                   = true
    cache_policy_id            = aws_cloudfront_cache_policy.archive.id
    response_headers_policy_id = aws_cloudfront_response_headers_policy.json.id
  }

  restrictions {
    geo_restriction {
      restriction_type = "none"
    }
  }

  viewer_certificate {
    cloudfront_default_certificate = true
  }

  tags = {
    Name = "${var.name_prefix}-cdn"
  }
}
