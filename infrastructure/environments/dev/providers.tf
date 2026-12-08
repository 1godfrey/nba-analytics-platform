provider "aws" {
  region  = var.aws_region
  profile = var.aws_profile

  # Refuses to plan or apply in any other account.
  allowed_account_ids = [var.expected_account_id]

  default_tags {
    tags = local.common_tags
  }
}
