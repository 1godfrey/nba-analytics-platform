# Secret CONTAINER only. Terraform never creates a secret version, so the API
# key never appears in Terraform variables, plans or state. Populate it manually
# (see infrastructure/README.md, "Populating the BBS API secret").
#
# Encrypted with the AWS managed key aws/secretsmanager (no KMS key charge).

resource "aws_secretsmanager_secret" "bbs_api" {
  name                    = var.secret_name
  description             = "Big Balls Sports Data API credentials. JSON: {\"BBS_API_KEY\": \"...\"}. Value set manually, never by Terraform."
  recovery_window_in_days = var.recovery_window_in_days

  tags = {
    Name = var.secret_name
  }

  lifecycle {
    prevent_destroy = true
  }
}
