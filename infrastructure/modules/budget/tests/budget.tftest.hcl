# Offline test: mock provider, no AWS calls, no credentials.
mock_provider "aws" {
  override_during = plan # mocked computed values are available at plan time; nothing is "created"

  mock_data "aws_partition" {
    defaults = {
      partition = "aws"
    }
  }

  mock_data "aws_iam_policy_document" {
    defaults = {
      json = "{\"Version\":\"2012-10-17\",\"Statement\":[]}"
    }
  }
}

variables {
  budget_name         = "nba-analytics-platform-dev-monthly-cost"
  monthly_limit_usd   = 50
  notification_emails = ["alerts@example.com"]
}

run "budget_thresholds" {
  command = plan

  assert {
    condition     = aws_budgets_budget.monthly.limit_amount == "50.00" && aws_budgets_budget.monthly.time_unit == "MONTHLY"
    error_message = "Monthly limit must be 50 USD."
  }

  assert {
    condition = toset([
      for n in aws_budgets_budget.monthly.notification : "${n.notification_type}:${n.threshold}" if n.threshold_type == "ABSOLUTE_VALUE"
    ]) == toset(["ACTUAL:25", "ACTUAL:40", "ACTUAL:50", "FORECASTED:50"])
    error_message = "Expected actual alerts at 25/40/50 and a forecast alert at 50."
  }
}

run "invalid_email_rejected" {
  command = plan

  variables {
    notification_emails = ["not-an-email"]
  }

  expect_failures = [var.notification_emails]
}
