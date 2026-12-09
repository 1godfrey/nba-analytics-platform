# dbt (transform/) identity and target schemas.
#
# The service user NBA_DBT_SVC is created by a human with setup/dbt_user.sql
# (NBA_TERRAFORM has no CREATE USER). This file creates the role it uses and
# the schemas dbt builds into:
#
#   ANALYTICS (Terraform views, read)  -->  STAGING (dbt views + seeds)  -->  MARTS (dbt views)
#
# NBA_TRANSFORMER owns what dbt creates and grants SELECT on MARTS models to
# NBA_READER (dbt `grants` config). It cannot touch RAW, stages, the integration
# or the tasks.

resource "snowflake_schema" "staging" {
  database = local.db
  name     = "STAGING"
  comment  = "dbt staging/intermediate models and seeds (owned by NBA_TRANSFORMER objects)."
}

resource "snowflake_schema" "marts" {
  database = local.db
  name     = "MARTS"
  comment  = "dbt marts: player games, season stats, leaderboards. Read via NBA_READER."
}

resource "snowflake_account_role" "transformer" {
  name    = "NBA_TRANSFORMER"
  comment = "dbt: read ANALYTICS views, build STAGING and MARTS. Managed by Terraform."
}

resource "snowflake_grant_account_role" "transformer_to_sysadmin" {
  role_name        = snowflake_account_role.transformer.name
  parent_role_name = "SYSADMIN"
}

resource "snowflake_grant_account_role" "transformer_to_dbt_user" {
  role_name = snowflake_account_role.transformer.name
  user_name = var.dbt_user
}

resource "snowflake_grant_privileges_to_account_role" "transformer_warehouse" {
  account_role_name = snowflake_account_role.transformer.name
  privileges        = ["USAGE"]

  on_account_object {
    object_type = "WAREHOUSE"
    object_name = var.snowflake_warehouse
  }
}

resource "snowflake_grant_privileges_to_account_role" "transformer_database" {
  account_role_name = snowflake_account_role.transformer.name
  privileges        = ["USAGE"]

  on_account_object {
    object_type = "DATABASE"
    object_name = snowflake_database.nba.name
  }
}

resource "snowflake_grant_privileges_to_account_role" "transformer_sources_schema" {
  account_role_name = snowflake_account_role.transformer.name
  privileges        = ["USAGE"]

  on_schema {
    schema_name = "${local.db}.${snowflake_schema.analytics.name}"
  }
}

resource "snowflake_grant_privileges_to_account_role" "transformer_sources" {
  for_each = {
    current_manifest          = "${local.db}.${snowflake_schema.analytics.name}.${snowflake_view.current_manifest.name}"
    player_game_stats_current = "${local.db}.${snowflake_schema.analytics.name}.${snowflake_view.player_game_stats_current.name}"
  }

  account_role_name = snowflake_account_role.transformer.name
  privileges        = ["SELECT"]

  on_schema_object {
    object_type = "VIEW"
    object_name = each.value
  }
}

# CREATE TABLE is for dbt seeds (small reference CSVs); models are views.
resource "snowflake_grant_privileges_to_account_role" "transformer_build_schemas" {
  for_each = {
    staging = "${local.db}.${snowflake_schema.staging.name}"
    marts   = "${local.db}.${snowflake_schema.marts.name}"
  }

  account_role_name = snowflake_account_role.transformer.name
  privileges        = ["USAGE", "CREATE VIEW", "CREATE TABLE"]

  on_schema {
    schema_name = each.value
  }
}

resource "snowflake_grant_privileges_to_account_role" "reader_marts_schema" {
  account_role_name = snowflake_account_role.reader.name
  privileges        = ["USAGE"]

  on_schema {
    schema_name = "${local.db}.${snowflake_schema.marts.name}"
  }
}
