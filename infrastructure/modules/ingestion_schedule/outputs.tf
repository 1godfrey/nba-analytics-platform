output "schedule_arn" {
  description = "Schedule ARN."
  value       = aws_scheduler_schedule.start.arn
}

output "schedule_name" {
  description = "Schedule name."
  value       = aws_scheduler_schedule.start.name
}
