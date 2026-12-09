# Offline test: mocked AWS and Snowflake providers. No network, no credentials,
# no private key (the provider block is mocked, so file() is still evaluated:
# point it at this test file, which exists).
mock_provider "aws" {
  mock_data "aws_caller_identity" {
    defaults = {
      account_id = "111111111111"
    }
  }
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

mock_provider "snowflake" {
  mock_resource "snowflake_notification_integration" {
    defaults = {
      aws_sns_iam_user_arn = "arn:aws:iam::222222222222:user/abc1-s-test"
      aws_sns_external_id  = "TEST_SNS_EXTERNAL_ID"
    }
  }

  mock_resource "snowflake_storage_integration_aws" {
    defaults = {
      describe_output = [{ iam_user_arn = "arn:aws:iam::222222222222:user/abc1-s-test", external_id = "", allowed_locations = [], blocked_locations = [], comment = "", enabled = true, id = "", object_acl = "", provider = "S3", role_arn = "", use_privatelink_endpoint = false }]
    }
  }
}

variables {
  expected_account_id         = "111111111111"
  owner                       = "test"
  snowflake_organization_name = "TESTORG"
  snowflake_account_name      = "TA12345"
  snowflake_private_key_path  = "tests/snowflake_root.tftest.hcl"
  load_task_enabled           = false # explicit: terraform test also reads a local terraform.tfvars
}

run "integration_only_allows_published_prefixes" {
  command = apply

  assert {
    condition     = join(",", sort(tolist(snowflake_storage_integration_aws.s3_read.storage_allowed_locations))) == "s3://nba-analytics-data-111111111111-dev/manifests/,s3://nba-analytics-data-111111111111-dev/normalized/"
    error_message = "The integration may only reach normalized/ and manifests/."
  }

  assert {
    condition     = snowflake_storage_integration_aws.s3_read.storage_aws_role_arn == "arn:aws:iam::111111111111:role/nba-analytics-platform-dev-snowflake-read"
    error_message = "The integration must use the project's read role."
  }

  assert {
    condition     = snowflake_storage_integration_aws.s3_read.storage_aws_external_id == "TESTORG_TA12345_NBA_ANALYTICS_PLATFORM_DEV_S3_READ"
    error_message = "The external ID is fixed by configuration."
  }

  assert {
    condition     = module.s3_read_role.role_arn != ""
    error_message = "The read role is created in the same apply."
  }
}

run "tasks_created_suspended_and_ordered" {
  command = apply

  assert {
    condition     = !snowflake_task.load_daily.started && !snowflake_task.load_manifests.started
    error_message = "Load tasks must be created suspended."
  }

  assert {
    condition     = snowflake_task.load_daily.schedule[0].using_cron == "45 9 * * * America/Chicago"
    error_message = "Root task runs at 09:45 America/Chicago."
  }

  assert {
    condition     = contains(tolist(snowflake_task.load_manifests.after), "NBA.RAW.LOAD_DAILY")
    error_message = "Manifests load after normalized files."
  }

  assert {
    condition     = strcontains(snowflake_task.load_daily.sql_statement, "@NBA.RAW.NORMALIZED_STAGE") && !strcontains(upper(snowflake_task.load_daily.sql_statement), "FORCE")
    error_message = "Normalized load reads the normalized stage and never forces reloads."
  }

  assert {
    condition     = strcontains(snowflake_task.load_manifests.sql_statement, "@NBA.RAW.MANIFESTS_STAGE")
    error_message = "Manifest load reads the manifests stage."
  }
}

run "task_errors_go_to_the_alerts_topic" {
  command = apply

  assert {
    condition     = snowflake_notification_integration.task_errors.aws_sns_topic_arn == "arn:aws:sns:us-east-2:111111111111:nba-analytics-platform-dev-alerts"
    error_message = "Task errors publish to the project's alerts topic."
  }

  assert {
    condition     = snowflake_notification_integration.task_errors.notification_provider == "AWS_SNS"
    error_message = "Outbound SNS error notifications."
  }

  assert {
    condition     = snowflake_task.load_daily.error_integration == "NBA_TASK_ERRORS" && snowflake_task.load_manifests.error_integration == null
    error_message = "The root task reports errors for the whole graph; Snowflake rejects error_integration on child tasks."
  }
}

run "dbt_role_is_scoped" {
  command = apply

  assert {
    condition = alltrue([
      for g in snowflake_grant_privileges_to_account_role.transformer_build_schemas :
      join(",", sort(tolist(g.privileges))) == "CREATE TABLE,CREATE VIEW,USAGE"
    ])
    error_message = "dbt may only create views/tables (seeds) in STAGING and MARTS."
  }

  assert {
    condition     = toset([for g in snowflake_grant_privileges_to_account_role.transformer_build_schemas : g.on_schema[0].schema_name]) == toset(["NBA.STAGING", "NBA.MARTS"])
    error_message = "dbt builds only into STAGING and MARTS (never RAW or ANALYTICS)."
  }

  assert {
    condition = alltrue([
      for g in snowflake_grant_privileges_to_account_role.transformer_sources : join(",", tolist(g.privileges)) == "SELECT"
    ])
    error_message = "dbt only reads the ANALYTICS views."
  }

  assert {
    condition     = snowflake_grant_account_role.transformer_to_dbt_user.user_name == "NBA_DBT_SVC"
    error_message = "The role is granted to the dbt service user."
  }
}

run "views_follow_publication_contract" {
  command = apply

  assert {
    condition     = strcontains(snowflake_view.player_game_stats_current.statement, "ON f.OBJECT_KEY = m.NORMALIZED_KEY")
    error_message = "Current rows must come only from files listed in the latest manifest."
  }

  assert {
    condition     = strcontains(snowflake_view.current_manifest.statement, "PARTITION BY SEASON ORDER BY MANIFEST_GENERATED_AT DESC")
    error_message = "Only the latest manifest per season is current."
  }
}

run "task_can_be_enabled" {
  command = plan

  variables {
    load_task_enabled = true
  }

  assert {
    condition     = snowflake_task.load_daily.started && snowflake_task.load_manifests.started
    error_message = "load_task_enabled starts both tasks."
  }
}
