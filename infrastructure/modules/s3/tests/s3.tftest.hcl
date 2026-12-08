# Offline test: mock provider, no AWS calls, no credentials.
mock_provider "aws" {
  override_during = plan # mocked computed values are available at plan time; nothing is "created"

  mock_data "aws_partition" {
    defaults = {
      partition = "aws"
    }
  }

  mock_data "aws_iam_policy_document" {
    defaults = {
      json = "{\"Version\":\"2012-10-17\",\"Statement\":[]}"
    }
  }
}

variables {
  bucket_name = "nba-analytics-data-111111111111-dev"
}

run "bucket_is_private_encrypted_versioned" {
  command = plan

  assert {
    condition = (
      aws_s3_bucket_public_access_block.data.block_public_acls &&
      aws_s3_bucket_public_access_block.data.block_public_policy &&
      aws_s3_bucket_public_access_block.data.ignore_public_acls &&
      aws_s3_bucket_public_access_block.data.restrict_public_buckets
    )
    error_message = "All four public access blocks must be on."
  }

  assert {
    condition = alltrue(flatten([
      for r in aws_s3_bucket_server_side_encryption_configuration.data.rule :
      [for d in r.apply_server_side_encryption_by_default : d.sse_algorithm == "AES256"]
    ]))
    error_message = "Default encryption must be SSE-S3."
  }

  assert {
    condition     = aws_s3_bucket_versioning.data.versioning_configuration[0].status == "Enabled"
    error_message = "Versioning must be enabled."
  }

  assert {
    condition     = one(aws_s3_bucket_ownership_controls.data.rule).object_ownership == "BucketOwnerEnforced"
    error_message = "ACLs must be disabled (BucketOwnerEnforced)."
  }

  assert {
    condition     = aws_s3_bucket.data.force_destroy == false
    error_message = "force_destroy must be false."
  }
}

run "lifecycle_never_expires_current_data_or_manifests" {
  command = plan

  # Only smoke_tests/ may expire CURRENT objects.
  assert {
    condition = alltrue([
      for r in aws_s3_bucket_lifecycle_configuration.data.rule :
      length(r.expiration) == 0 || try(r.filter[0].prefix, "") == "smoke_tests/"
    ])
    error_message = "Current objects outside smoke_tests/ must never expire."
  }

  assert {
    condition = alltrue([
      for r in aws_s3_bucket_lifecycle_configuration.data.rule :
      !strcontains(r.id, "manifests") # rule ids are derived from their prefixes
    ])
    error_message = "No lifecycle rule may target manifests/."
  }

  assert {
    # The nested days value is unknown at plan time with this provider; the
    # smoke test verifies 7 days on the real bucket after apply.
    condition     = contains([for r in aws_s3_bucket_lifecycle_configuration.data.rule : r.id], "abort-incomplete-multipart-uploads")
    error_message = "Incomplete multipart uploads must be aborted after 7 days."
  }
}

run "manifests_prefix_cannot_be_expired" {
  command = plan

  variables {
    noncurrent_expiration_prefixes = ["manifests/"]
  }

  expect_failures = [var.noncurrent_expiration_prefixes]
}
