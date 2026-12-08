# Monthly cost budget with email alerts. Alerts are notifications only: AWS
# Budgets data refreshes a few times a day, so alerts can arrive hours after the
# spend, and nothing is stopped or resized automatically (no budget actions).
# Budgets without actions are free.

resource "aws_budgets_budget" "monthly" {
  name         = var.budget_name
  budget_type  = "COST"
  limit_amount = format("%.2f", var.monthly_limit_usd)
  limit_unit   = "USD"
  time_unit    = "MONTHLY"

  # Optional: restrict the budget to resources carrying a cost allocation tag.
  # The tag must be activated in Billing first, and untagged costs (for example
  # some data transfer) are then not counted.
  dynamic "cost_filter" {
    for_each = var.cost_filter_tag == null ? [] : [var.cost_filter_tag]

    content {
      name   = "TagKeyValue"
      values = [format("user:%s$%s", cost_filter.value.key, cost_filter.value.value)]
    }
  }

  dynamic "notification" {
    for_each = toset([for t in var.actual_thresholds_usd : tostring(t)])

    content {
      comparison_operator        = "GREATER_THAN"
      threshold                  = tonumber(notification.value)
      threshold_type             = "ABSOLUTE_VALUE"
      notification_type          = "ACTUAL"
      subscriber_email_addresses = var.notification_emails
    }
  }

  dynamic "notification" {
    for_each = var.forecast_threshold_usd == null ? [] : [var.forecast_threshold_usd]

    content {
      comparison_operator        = "GREATER_THAN"
      threshold                  = notification.value
      threshold_type             = "ABSOLUTE_VALUE"
      notification_type          = "FORECASTED"
      subscriber_email_addresses = var.notification_emails
    }
  }
}
