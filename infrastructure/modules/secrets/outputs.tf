output "bbs_api_secret_arn" {
  description = "ARN of the BBS API secret (not the value)."
  value       = aws_secretsmanager_secret.bbs_api.arn
}

output "bbs_api_secret_name" {
  description = "Name of the BBS API secret."
  value       = aws_secretsmanager_secret.bbs_api.name
}
