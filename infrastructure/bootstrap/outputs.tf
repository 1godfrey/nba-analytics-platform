output "aws_account_id" {
  description = "Account the state bucket was created in."
  value       = data.aws_caller_identity.current.account_id
}

output "state_bucket_name" {
  description = "Terraform state bucket name (use as `bucket` in environments/dev/backend.hcl)."
  value       = aws_s3_bucket.state.bucket
}

output "state_bucket_arn" {
  description = "Terraform state bucket ARN."
  value       = aws_s3_bucket.state.arn
}

output "aws_region" {
  description = "Region of the state bucket."
  value       = var.aws_region
}

output "dev_backend_hcl" {
  description = "Contents for infrastructure/environments/dev/backend.hcl."
  value       = <<-EOT
    bucket       = "${aws_s3_bucket.state.bucket}"
    key          = "${var.project_name}/dev/terraform.tfstate"
    region       = "${var.aws_region}"
    encrypt      = true
    use_lockfile = true
  EOT
}

output "cicd_backend_hcl" {
  description = "Contents for infrastructure/cicd/backend.hcl (add `profile = \"<sso-profile>\"` when using a named profile)."
  value       = <<-EOT
    bucket       = "${aws_s3_bucket.state.bucket}"
    key          = "${var.project_name}/cicd/terraform.tfstate"
    region       = "${var.aws_region}"
    encrypt      = true
    use_lockfile = true
  EOT
}
