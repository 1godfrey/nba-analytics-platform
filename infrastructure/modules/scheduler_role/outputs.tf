output "role_arn" {
  description = "Scheduler role ARN."
  value       = aws_iam_role.this.arn
}

output "schedule_group_name" {
  description = "Schedule group whose schedules may use the role."
  value       = aws_scheduler_schedule_group.this.name
}

output "policy_documents" {
  description = "Rendered trust and permission policies (for review)."
  value = {
    trust          = data.aws_iam_policy_document.trust.json
    start_instance = data.aws_iam_policy_document.start_instance.json
  }
}
