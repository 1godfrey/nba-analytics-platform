# Snowflake warehouse layer for the published S3 data. Applied by a HUMAN only
# (admin SSO profile + the NBA_TERRAFORM_SVC key pair); GitHub Actions never plans
# or applies this root. Order: bootstrap -> cicd -> environments/dev -> snowflake.
#
# Prerequisite, once, as ACCOUNTADMIN: setup/account_setup.sql (role
# NBA_TERRAFORM, service user, warehouse NBA_WH, 5-credit resource monitor).
#
# Data flow:
#   S3 normalized/ + manifests/  --(storage integration, read-only IAM role)-->
#   external stages --(COPY INTO, task 09:45 Chicago)--> RAW.*_FILES (VARIANT)
#   --> ANALYTICS views (latest manifest per season; only published versions).

data "aws_caller_identity" "current" {}

data "aws_partition" "current" {}

module "naming" {
  source = "../modules/naming"

  project_name = var.project_name
  environment  = var.environment
  account_id   = data.aws_caller_identity.current.account_id
  aws_region   = var.aws_region
}

locals {
  bucket = module.naming.data_bucket_name

  read_prefixes = ["normalized", "manifests"]

  # Known before anything exists, so the integration and the role can be created
  # in one apply: the integration only stores the ARN; Snowflake assumes the role
  # on first use (LIST / COPY), after the trust below exists.
  s3_role_arn = "arn:${data.aws_partition.current.partition}:iam::${data.aws_caller_identity.current.account_id}:role/${module.naming.snowflake_s3_read_role_name}"

  # Set by us (not generated) so it never changes if the integration is replaced.
  # An external ID is not a secret; it prevents confused-deputy use of the role.
  external_id = upper("${var.snowflake_organization_name}_${var.snowflake_account_name}_${replace(var.project_name, "-", "_")}_${var.environment}_s3_read")

  db = snowflake_database.nba.name
}

# ================================================================ AWS side

resource "snowflake_storage_integration_aws" "s3_read" {
  name                      = "NBA_S3_READ"
  enabled                   = true
  storage_provider          = "S3"
  storage_aws_role_arn      = local.s3_role_arn
  storage_aws_external_id   = local.external_id
  storage_allowed_locations = [for p in local.read_prefixes : "s3://${local.bucket}/${p}/"]
  comment                   = "Read-only: published normalized files and manifests of ${local.bucket}. Managed by Terraform."
}

module "s3_read_role" {
  source = "../modules/snowflake_s3_read"

  role_name              = module.naming.snowflake_s3_read_role_name
  bucket_name            = local.bucket
  read_prefixes          = local.read_prefixes
  snowflake_iam_user_arn = snowflake_storage_integration_aws.s3_read.describe_output[0].iam_user_arn
  external_id            = local.external_id
  partition              = data.aws_partition.current.partition
}

# ================================================================ database

resource "snowflake_database" "nba" {
  name                           = var.database_name
  drop_public_schema_on_creation = true
  data_retention_time_in_days    = 1
  comment                        = "NBA analytics platform (${var.environment} data). Managed by Terraform."
}

resource "snowflake_schema" "raw" {
  database = local.db
  name     = "RAW"
  comment  = "Files loaded as-is from S3 (one VARIANT row per JSONL line + source file)."
}

resource "snowflake_schema" "analytics" {
  database = local.db
  name     = "ANALYTICS"
  comment  = "Typed views over the currently published versions (latest manifest)."
}

resource "snowflake_file_format_json" "jsonl" {
  database          = local.db
  schema            = snowflake_schema.raw.name
  name              = "JSONL"
  compression       = "AUTO"
  strip_outer_array = false
  comment           = "One JSON object per line (normalized files and manifests)."
}

locals {
  file_format_fqn = "${local.db}.${snowflake_schema.raw.name}.${snowflake_file_format_json.jsonl.name}"
}

resource "snowflake_stage_external_s3" "normalized" {
  database            = local.db
  schema              = snowflake_schema.raw.name
  name                = "NORMALIZED_STAGE"
  url                 = "s3://${local.bucket}/normalized/"
  storage_integration = snowflake_storage_integration_aws.s3_read.name
  comment             = "Normalized player-game files (immutable, one file per published version)."

  file_format {
    format_name = local.file_format_fqn
  }

  depends_on = [module.s3_read_role]
}

resource "snowflake_stage_external_s3" "manifests" {
  database            = local.db
  schema              = snowflake_schema.raw.name
  name                = "MANIFESTS_STAGE"
  url                 = "s3://${local.bucket}/manifests/"
  storage_integration = snowflake_storage_integration_aws.s3_read.name
  comment             = "Published-version manifests (one per run and season)."

  file_format {
    format_name = local.file_format_fqn
  }

  depends_on = [module.s3_read_role]
}

# ================================================================ RAW tables
# Schema-on-read: a new field in the JSON never breaks the load.

resource "snowflake_table" "player_game_stats_files" {
  database = local.db
  schema   = snowflake_schema.raw.name
  name     = "PLAYER_GAME_STATS_FILES"
  comment  = "Every normalized file ever published (all versions). Use ANALYTICS views for current data."

  column {
    name     = "RECORD"
    type     = "VARIANT"
    not_null = true
  }
  column {
    name     = "FILE_NAME"
    type     = "VARCHAR(16777216)"
    not_null = true
  }
  column {
    name = "FILE_ROW_NUMBER"
    type = "NUMBER(38,0)"
  }
  column {
    name = "FILE_LAST_MODIFIED"
    type = "TIMESTAMP_NTZ(9)"
  }
  column {
    name = "LOADED_AT"
    type = "TIMESTAMP_LTZ(9)"
  }
}

resource "snowflake_table" "published_versions_files" {
  database = local.db
  schema   = snowflake_schema.raw.name
  name     = "PUBLISHED_VERSIONS_FILES"
  comment  = "Every published-versions manifest (one row per game per manifest)."

  column {
    name     = "RECORD"
    type     = "VARIANT"
    not_null = true
  }
  column {
    name     = "FILE_NAME"
    type     = "VARCHAR(16777216)"
    not_null = true
  }
  column {
    name = "FILE_ROW_NUMBER"
    type = "NUMBER(38,0)"
  }
  column {
    name = "FILE_LAST_MODIFIED"
    type = "TIMESTAMP_NTZ(9)"
  }
  column {
    name = "LOADED_AT"
    type = "TIMESTAMP_LTZ(9)"
  }
}

# ================================================================ daily load
# COPY INTO skips files it has already loaded (load metadata), so each run
# loads only new files. Versioned files are immutable; FORCE is never used.
# Normalized files load first, then manifests, so a manifest never points at a
# file that is not loaded yet.

locals {
  copy_sql = {
    for k, v in {
      normalized = {
        table   = snowflake_table.player_game_stats_files.name
        stage   = snowflake_stage_external_s3.normalized.name
        pattern = ".*player_game_stats/.*[.]jsonl"
      }
      manifests = {
        table   = snowflake_table.published_versions_files.name
        stage   = snowflake_stage_external_s3.manifests.name
        pattern = ".*published_versions/.*[.]jsonl"
      }
    } :
    k => join(" ", [
      "COPY INTO ${local.db}.RAW.${v.table} (RECORD, FILE_NAME, FILE_ROW_NUMBER, FILE_LAST_MODIFIED, LOADED_AT)",
      "FROM (SELECT $1, METADATA$FILENAME, METADATA$FILE_ROW_NUMBER, METADATA$FILE_LAST_MODIFIED, CURRENT_TIMESTAMP() FROM @${local.db}.RAW.${v.stage})",
      "FILE_FORMAT = (FORMAT_NAME = '${local.file_format_fqn}')",
      "PATTERN = '${v.pattern}'",
      "ON_ERROR = ABORT_STATEMENT",
    ])
  }
}

resource "snowflake_task" "load_daily" {
  database      = local.db
  schema        = snowflake_schema.raw.name
  name          = "LOAD_DAILY"
  warehouse     = var.snowflake_warehouse
  started       = var.load_task_enabled
  sql_statement = local.copy_sql.normalized
  comment       = "Root: load new normalized files. Then LOAD_MANIFESTS."

  schedule {
    using_cron = var.load_task_cron
  }

  user_task_timeout_ms            = 600000 # 10 min
  suspend_task_after_num_failures = 3
  error_integration               = snowflake_notification_integration.task_errors.name
}

resource "snowflake_task" "load_manifests" {
  database      = local.db
  schema        = snowflake_schema.raw.name
  name          = "LOAD_MANIFESTS"
  warehouse     = var.snowflake_warehouse
  started       = var.load_task_enabled
  sql_statement = local.copy_sql.manifests
  after         = ["${local.db}.${snowflake_schema.raw.name}.${snowflake_task.load_daily.name}"]
  comment       = "Child of LOAD_DAILY: load new manifests."

  # No error_integration here: Snowflake allows it only on the root task, and
  # child tasks report errors through LOAD_DAILY's integration.

  user_task_timeout_ms = 600000
}

# ================================================================ ANALYTICS views
# The publication contract: current data = the files listed in the LATEST
# manifest of each season, joined on normalized_key.

locals {
  # METADATA$FILENAME may be relative to the stage URL; manifest keys are full
  # object keys ("normalized/..."). Normalize to the full key.
  normalized_object_key = "IFF(STARTSWITH(FILE_NAME, 'normalized/'), FILE_NAME, 'normalized/' || FILE_NAME)"
}

resource "snowflake_view" "current_manifest" {
  database = local.db
  schema   = snowflake_schema.analytics.name
  name     = "CURRENT_MANIFEST"
  comment  = "One row per published game: the latest manifest of each season."

  statement = <<-SQL
    WITH m AS (
      SELECT
        RECORD,
        FILE_NAME,
        RECORD:season::NUMBER AS SEASON,
        RECORD:manifest_generated_at::TIMESTAMP_TZ AS MANIFEST_GENERATED_AT
      FROM ${local.db}.RAW.${snowflake_table.published_versions_files.name}
    ),
    latest AS (
      SELECT SEASON, FILE_NAME
      FROM m
      QUALIFY ROW_NUMBER() OVER (PARTITION BY SEASON ORDER BY MANIFEST_GENERATED_AT DESC, FILE_NAME DESC) = 1
    )
    SELECT
      m.RECORD:game_id::VARCHAR AS GAME_ID,
      m.SEASON,
      m.RECORD:season_type::VARCHAR AS SEASON_TYPE,
      m.RECORD:game_date::DATE AS GAME_DATE,
      m.RECORD:content_hash::VARCHAR AS CONTENT_HASH,
      m.RECORD:normalized_hash::VARCHAR AS NORMALIZED_HASH,
      m.RECORD:normalized_key::VARCHAR AS NORMALIZED_KEY,
      m.RECORD:raw_key::VARCHAR AS RAW_KEY,
      m.RECORD:published_at::TIMESTAMP_TZ AS PUBLISHED_AT,
      m.RECORD:publication_revision::NUMBER AS PUBLICATION_REVISION,
      m.RECORD:player_count::NUMBER AS PLAYER_COUNT,
      m.RECORD:schema_version::VARCHAR AS SCHEMA_VERSION,
      m.MANIFEST_GENERATED_AT,
      m.RECORD:ingestion_run_id::VARCHAR AS INGESTION_RUN_ID,
      m.FILE_NAME AS MANIFEST_FILE
    FROM m
    JOIN latest ON m.SEASON = latest.SEASON AND m.FILE_NAME = latest.FILE_NAME
  SQL
}

resource "snowflake_view" "player_game_stats_current" {
  database = local.db
  schema   = snowflake_schema.analytics.name
  name     = "PLAYER_GAME_STATS_CURRENT"
  comment  = "Typed player-game rows of the currently published version of each game. Not yet filtered by season type or deduplicated across suspected duplicate games (dbt, later)."

  statement = <<-SQL
    WITH f AS (
      SELECT
        RECORD,
        ${local.normalized_object_key} AS OBJECT_KEY,
        FILE_ROW_NUMBER,
        LOADED_AT
      FROM ${local.db}.RAW.${snowflake_table.player_game_stats_files.name}
      -- Defensive: one row per physical file line even if a file were loaded twice.
      QUALIFY ROW_NUMBER() OVER (PARTITION BY OBJECT_KEY, FILE_ROW_NUMBER ORDER BY LOADED_AT DESC) = 1
    )
    SELECT
      f.RECORD:game_id::VARCHAR AS GAME_ID,
      f.RECORD:player_id::VARCHAR AS PLAYER_ID,
      f.RECORD:player_name::VARCHAR AS PLAYER_NAME,
      f.RECORD:game_date::DATE AS GAME_DATE,
      f.RECORD:season::NUMBER AS SEASON,
      f.RECORD:season_type::VARCHAR AS SEASON_TYPE,
      f.RECORD:team_id::VARCHAR AS TEAM_ID,
      f.RECORD:team_name::VARCHAR AS TEAM_NAME,
      f.RECORD:team_abbreviation::VARCHAR AS TEAM_ABBREVIATION,
      f.RECORD:opponent_team_id::VARCHAR AS OPPONENT_TEAM_ID,
      f.RECORD:opponent_team_name::VARCHAR AS OPPONENT_TEAM_NAME,
      f.RECORD:opponent_team_abbreviation::VARCHAR AS OPPONENT_TEAM_ABBREVIATION,
      f.RECORD:is_home::BOOLEAN AS IS_HOME,
      f.RECORD:game_status::VARCHAR AS GAME_STATUS,
      f.RECORD:starter::BOOLEAN AS STARTER,
      f.RECORD:minutes::NUMBER AS MINUTES,
      f.RECORD:seconds_played::NUMBER AS SECONDS_PLAYED,
      f.RECORD:participation_status::VARCHAR AS PARTICIPATION_STATUS,
      f.RECORD:points::NUMBER AS POINTS,
      f.RECORD:rebounds::NUMBER AS REBOUNDS,
      f.RECORD:offensive_rebounds::NUMBER AS OFFENSIVE_REBOUNDS,
      f.RECORD:defensive_rebounds::NUMBER AS DEFENSIVE_REBOUNDS,
      f.RECORD:assists::NUMBER AS ASSISTS,
      f.RECORD:steals::NUMBER AS STEALS,
      f.RECORD:blocks::NUMBER AS BLOCKS,
      f.RECORD:turnovers::NUMBER AS TURNOVERS,
      f.RECORD:fouls::NUMBER AS FOULS,
      f.RECORD:plus_minus::NUMBER AS PLUS_MINUS,
      f.RECORD:field_goals_made::NUMBER AS FIELD_GOALS_MADE,
      f.RECORD:field_goals_attempted::NUMBER AS FIELD_GOALS_ATTEMPTED,
      f.RECORD:field_goal_pct::FLOAT AS FIELD_GOAL_PCT,
      f.RECORD:three_pointers_made::NUMBER AS THREE_POINTERS_MADE,
      f.RECORD:three_pointers_attempted::NUMBER AS THREE_POINTERS_ATTEMPTED,
      f.RECORD:three_point_pct::FLOAT AS THREE_POINT_PCT,
      f.RECORD:free_throws_made::NUMBER AS FREE_THROWS_MADE,
      f.RECORD:free_throws_attempted::NUMBER AS FREE_THROWS_ATTEMPTED,
      f.RECORD:free_throw_pct::FLOAT AS FREE_THROW_PCT,
      f.RECORD:source_first_written_at::TIMESTAMP_TZ AS SOURCE_FIRST_WRITTEN_AT,
      f.RECORD:source_last_updated_at::TIMESTAMP_TZ AS SOURCE_LAST_UPDATED_AT,
      f.RECORD:extracted_at::TIMESTAMP_TZ AS EXTRACTED_AT,
      f.RECORD:ingestion_run_id::VARCHAR AS INGESTION_RUN_ID,
      f.RECORD:schema_version::VARCHAR AS SCHEMA_VERSION,
      m.NORMALIZED_HASH,
      m.PUBLICATION_REVISION,
      m.PUBLISHED_AT,
      f.OBJECT_KEY AS SOURCE_KEY,
      f.LOADED_AT
    FROM f
    JOIN ${local.db}.${snowflake_schema.analytics.name}.${snowflake_view.current_manifest.name} m
      ON f.OBJECT_KEY = m.NORMALIZED_KEY
  SQL
}

# ================================================================ reader role
# Read-only consumers (BI, notebooks, later dbt sources). Views run with the
# owner's rights, so NBA_READER needs no access to RAW.

resource "snowflake_account_role" "reader" {
  name    = "NBA_READER"
  comment = "Read-only: ANALYTICS views of the NBA database. Managed by Terraform."
}

resource "snowflake_grant_account_role" "reader_to_sysadmin" {
  role_name        = snowflake_account_role.reader.name
  parent_role_name = "SYSADMIN"
}

resource "snowflake_grant_privileges_to_account_role" "reader_database" {
  account_role_name = snowflake_account_role.reader.name
  privileges        = ["USAGE"]

  on_account_object {
    object_type = "DATABASE"
    object_name = snowflake_database.nba.name
  }
}

resource "snowflake_grant_privileges_to_account_role" "reader_schema" {
  account_role_name = snowflake_account_role.reader.name
  privileges        = ["USAGE"]

  on_schema {
    schema_name = "${local.db}.${snowflake_schema.analytics.name}"
  }
}

resource "snowflake_grant_privileges_to_account_role" "reader_views" {
  for_each = {
    current_manifest          = "${local.db}.${snowflake_schema.analytics.name}.${snowflake_view.current_manifest.name}"
    player_game_stats_current = "${local.db}.${snowflake_schema.analytics.name}.${snowflake_view.player_game_stats_current.name}"
  }

  account_role_name = snowflake_account_role.reader.name
  privileges        = ["SELECT"]

  on_schema_object {
    object_type = "VIEW"
    object_name = each.value
  }
}

# NBA_TERRAFORM holds USAGE on NBA_WH WITH GRANT OPTION (setup script).
resource "snowflake_grant_privileges_to_account_role" "reader_warehouse" {
  account_role_name = snowflake_account_role.reader.name
  privileges        = ["USAGE"]

  on_account_object {
    object_type = "WAREHOUSE"
    object_name = var.snowflake_warehouse
  }
}
