output "github_oidc_provider_arn" {
  description = "GitHub OIDC provider ARN."
  value       = module.github_oidc.oidc_provider_arn
}

output "tf_plan_role_arn" {
  description = "Set as GitHub repository variable TF_PLAN_ROLE_ARN."
  value       = module.github_oidc.plan_role_arn
}

output "tf_apply_role_arn" {
  description = "Set as GitHub repository variable TF_APPLY_ROLE_ARN."
  value       = module.github_oidc.apply_role_arn
}

output "plan_subject" {
  description = "OIDC subject trusted by the plan role."
  value       = module.github_oidc.plan_subject
}

output "apply_subject" {
  description = "OIDC subject trusted by the apply role."
  value       = module.github_oidc.apply_subject
}

output "runtime_boundary_policy_arn" {
  description = "Permissions boundary the dev runtime role must carry."
  value       = module.runtime_boundary.policy_arn
}

output "scheduler_role_arn" {
  description = "Start-only role assumed by the daily ingestion schedule."
  value       = module.scheduler_role.role_arn
}

output "tf_state_bucket" {
  description = "Set as GitHub repository variable TF_STATE_BUCKET."
  value       = module.naming.state_bucket_name
}
