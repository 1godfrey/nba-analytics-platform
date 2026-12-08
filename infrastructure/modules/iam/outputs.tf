output "ec2_runtime_role_arn" {
  description = "EC2 runtime role ARN."
  value       = aws_iam_role.ec2_runtime.arn
}

output "ec2_runtime_role_name" {
  description = "EC2 runtime role name."
  value       = aws_iam_role.ec2_runtime.name
}

output "ec2_instance_profile_name" {
  description = "EC2 instance profile name."
  value       = aws_iam_instance_profile.ec2_runtime.name
}

output "ec2_instance_profile_arn" {
  description = "EC2 instance profile ARN."
  value       = aws_iam_instance_profile.ec2_runtime.arn
}
