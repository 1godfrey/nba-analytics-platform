output "role_arn" {
  description = "Role ARN (STORAGE_AWS_ROLE_ARN of the integration)."
  value       = aws_iam_role.this.arn
}

output "policy_documents" {
  description = "Trust and permission policy JSON, for review and the IAM policy simulator."
  value = {
    trust = data.aws_iam_policy_document.trust.json
    read  = data.aws_iam_policy_document.read.json
  }
}
