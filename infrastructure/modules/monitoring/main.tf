# Log groups only. Shipping application logs (ingestion, Airflow) is configured
# when those applications are deployed; the EC2 bootstrap uploads its own log.
# No custom metrics, alarms or dashboards are created in Phase 2.

resource "aws_cloudwatch_log_group" "this" {
  for_each = toset(var.components)

  name              = "/${var.project_name}/${var.environment}/${each.value}"
  retention_in_days = var.retention_in_days

  tags = {
    Name      = "/${var.project_name}/${var.environment}/${each.value}"
    Component = each.value
  }
}
