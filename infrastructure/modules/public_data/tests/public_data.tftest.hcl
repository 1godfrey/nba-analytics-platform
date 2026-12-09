# Offline test: mock provider, no AWS calls, no credentials.
mock_provider "aws" {
  mock_data "aws_iam_policy_document" {
    defaults = {
      json = "{\"Version\":\"2012-10-17\",\"Statement\":[]}"
    }
  }

  mock_resource "aws_cloudfront_distribution" {
    defaults = {
      arn         = "arn:aws:cloudfront::111111111111:distribution/E2TESTDIST"
      domain_name = "d111111abcdef8.cloudfront.net"
    }
  }
}

variables {
  bucket_name            = "nba-analytics-public-111111111111-dev"
  name_prefix            = "nba-analytics-platform-dev-public"
  export_role_name       = "nba-analytics-platform-dev-snowflake-export"
  snowflake_iam_user_arn = "arn:aws:iam::222222222222:user/abc1-s-test"
  external_id            = "TEST_EXTERNAL_ID_123"
}

run "trust_is_snowflake_user_with_external_id" {
  command = apply

  assert {
    condition     = join(",", flatten([for p in data.aws_iam_policy_document.trust.statement[0].principals : tolist(p.identifiers)])) == "arn:aws:iam::222222222222:user/abc1-s-test"
    error_message = "Only the publish integration's Snowflake IAM user may assume the role."
  }

  assert {
    condition = join(",", flatten([
      for c in data.aws_iam_policy_document.trust.statement[0].condition : tolist(c.values) if c.variable == "sts:ExternalId" && c.test == "StringEquals"
    ])) == "TEST_EXTERNAL_ID_123"
    error_message = "The trust must require the integration's external ID."
  }
}

run "export_role_writes_only_the_export_prefix" {
  command = apply

  assert {
    condition     = join(",", sort(distinct(flatten([for s in data.aws_iam_policy_document.export.statement : tolist(s.actions)])))) == "s3:DeleteObject,s3:GetBucketLocation,s3:GetObject,s3:ListBucket,s3:PutObject"
    error_message = "Only object write/read-back, list and bucket location (no DeleteObjectVersion, no ACL or policy actions)."
  }

  assert {
    condition     = join(",", tolist(data.aws_iam_policy_document.export.statement[0].resources)) == "arn:aws:s3:::nba-analytics-public-111111111111-dev/v1/*"
    error_message = "Objects may be written only under v1/ of the public bucket."
  }

  assert {
    condition = join(",", flatten([
      for c in data.aws_iam_policy_document.export.statement[1].condition : tolist(c.values) if c.variable == "s3:prefix"
    ])) == "v1/*"
    error_message = "Listing is limited to the export prefix."
  }

  assert {
    condition     = output.stage_url == "s3://nba-analytics-public-111111111111-dev/v1/"
    error_message = "The stage URL is the export prefix."
  }
}

run "bucket_is_private_and_read_only_by_the_distribution" {
  command = apply

  assert {
    condition = alltrue([
      aws_s3_bucket_public_access_block.this.block_public_acls,
      aws_s3_bucket_public_access_block.this.block_public_policy,
      aws_s3_bucket_public_access_block.this.ignore_public_acls,
      aws_s3_bucket_public_access_block.this.restrict_public_buckets,
    ])
    error_message = "All public access blocks stay on; CloudFront is the only reader."
  }

  assert {
    condition     = aws_s3_bucket_ownership_controls.this.rule[0].object_ownership == "BucketOwnerEnforced"
    error_message = "ACLs are disabled."
  }

  assert {
    condition     = join(",", flatten([for p in data.aws_iam_policy_document.bucket.statement[0].principals : tolist(p.identifiers)])) == "cloudfront.amazonaws.com"
    error_message = "Only the CloudFront service principal may read."
  }

  assert {
    condition = join(",", flatten([
      for c in data.aws_iam_policy_document.bucket.statement[0].condition : tolist(c.values) if c.variable == "AWS:SourceArn" && c.test == "StringEquals"
    ])) == "arn:aws:cloudfront::111111111111:distribution/E2TESTDIST"
    error_message = "Reads are limited to this distribution."
  }

  assert {
    condition     = join(",", tolist(data.aws_iam_policy_document.bucket.statement[0].actions)) == "s3:GetObject" && join(",", tolist(data.aws_iam_policy_document.bucket.statement[0].resources)) == "arn:aws:s3:::nba-analytics-public-111111111111-dev/v1/*"
    error_message = "CloudFront may only GET objects under v1/."
  }

  assert {
    condition     = aws_s3_bucket_versioning.this.versioning_configuration[0].status == "Enabled"
    error_message = "Versioning keeps previous exports."
  }
}

run "cdn_is_https_get_only_with_cors" {
  command = apply

  assert {
    condition     = aws_cloudfront_distribution.this.default_cache_behavior[0].viewer_protocol_policy == "https-only" && aws_cloudfront_distribution.this.ordered_cache_behavior[0].viewer_protocol_policy == "https-only"
    error_message = "HTTPS only."
  }

  assert {
    condition     = join(",", sort(tolist(aws_cloudfront_distribution.this.default_cache_behavior[0].allowed_methods))) == "GET,HEAD"
    error_message = "Read-only methods."
  }

  assert {
    condition     = aws_cloudfront_distribution.this.ordered_cache_behavior[0].path_pattern == "v1/archive/*"
    error_message = "Archive files get their own (longer) cache behaviour."
  }

  assert {
    condition     = aws_cloudfront_cache_policy.latest.max_ttl == 300 && aws_cloudfront_cache_policy.archive.default_ttl == 86400
    error_message = "Latest is cached ~5 minutes, archive files a day."
  }

  assert {
    condition     = join(",", tolist(aws_cloudfront_response_headers_policy.json.cors_config[0].access_control_allow_origins[0].items)) == "*" && !aws_cloudfront_response_headers_policy.json.cors_config[0].access_control_allow_credentials
    error_message = "CORS: any origin, no credentials."
  }

  assert {
    condition     = output.base_url == "https://d111111abcdef8.cloudfront.net/v1/"
    error_message = "Base URL is the distribution's v1/ prefix."
  }
}

run "prefix_with_slash_rejected" {
  command = plan

  variables {
    export_prefix = "v1/*"
  }

  expect_failures = [var.export_prefix]
}

run "empty_prefix_rejected" {
  command = plan

  variables {
    export_prefix = ""
  }

  expect_failures = [var.export_prefix]
}
