output "role_arn" {
  description = "Scheduler role ARN."
  value       = aws_iam_role.this.arn
}

output "policy_documents" {
  description = "Rendered trust and permission policies (for review)."
  value = {
    trust          = data.aws_iam_policy_document.trust.json
    start_instance = data.aws_iam_policy_document.start_instance.json
  }
}
