output "policy_arn" {
  description = "Boundary policy ARN."
  value       = aws_iam_policy.boundary.arn
}

output "policy_name" {
  description = "Boundary policy name."
  value       = aws_iam_policy.boundary.name
}
