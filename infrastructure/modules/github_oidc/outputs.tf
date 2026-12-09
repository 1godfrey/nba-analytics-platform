output "oidc_provider_arn" {
  description = "GitHub OIDC provider ARN (created or existing)."
  value       = local.oidc_provider_arn
}

output "plan_role_arn" {
  description = "Role for terraform plan on pull requests (GitHub variable TF_PLAN_ROLE_ARN)."
  value       = aws_iam_role.plan.arn
}

output "apply_role_arn" {
  description = "Role for terraform apply in the protected environment (GitHub variable TF_APPLY_ROLE_ARN)."
  value       = aws_iam_role.apply.arn
}

output "plan_subject" {
  description = "OIDC subject trusted by the plan role."
  value       = local.plan_subject
}

output "apply_subject" {
  description = "OIDC subject trusted by the apply role."
  value       = local.apply_subject
}

output "policy_documents" {
  description = "Rendered policy JSON (for size checks and review)."
  value = {
    read            = data.aws_iam_policy_document.read.json
    guardrails      = data.aws_iam_policy_document.guardrails.json
    apply_core      = data.aws_iam_policy_document.apply_core.json
    apply_ec2       = data.aws_iam_policy_document.apply_ec2.json
    apply_scheduler = data.aws_iam_policy_document.apply_scheduler.json
    apply_alerting  = data.aws_iam_policy_document.apply_alerting.json
  }
}
