output "bucket_name" {
  description = "Public export bucket (private; served only through CloudFront)."
  value       = aws_s3_bucket.this.bucket
}

output "stage_url" {
  description = "S3 URL of the export prefix (the Snowflake stage URL and the integration's only allowed location)."
  value       = local.stage_url
}

output "export_role_arn" {
  description = "Role ARN (STORAGE_AWS_ROLE_ARN of the publish integration)."
  value       = aws_iam_role.export.arn
}

output "distribution_id" {
  description = "CloudFront distribution ID (for cache invalidations)."
  value       = aws_cloudfront_distribution.this.id
}

output "base_url" {
  description = "Public HTTPS base URL of the export prefix."
  value       = "https://${aws_cloudfront_distribution.this.domain_name}/${var.export_prefix}/"
}

output "policy_documents" {
  description = "Trust, export and bucket policy JSON, for review and the IAM policy simulator."
  value = {
    trust  = data.aws_iam_policy_document.trust.json
    export = data.aws_iam_policy_document.export.json
    bucket = data.aws_iam_policy_document.bucket.json
  }
}
