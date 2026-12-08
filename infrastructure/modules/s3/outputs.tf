output "bucket_name" {
  description = "Application data bucket name."
  value       = aws_s3_bucket.data.bucket
}

output "bucket_arn" {
  description = "Application data bucket ARN."
  value       = aws_s3_bucket.data.arn
}
