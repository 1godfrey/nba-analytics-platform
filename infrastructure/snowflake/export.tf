# Public static JSON export of the leaderboards (Option C, part 1).
#
#   LOAD_DAILY (09:45 Chicago) -> LOAD_MANIFESTS -> EXPORT_LEADERBOARDS
#     reads NBA.MARTS.LEADERBOARDS_EXPORT (dbt: one row, one JSON document)
#     unloads it to @RAW.PUBLIC_STAGE (integration NBA_S3_PUBLISH, write role)
#       v1/archive/leaderboards_<data_through>.json  (first)
#       v1/leaderboards.json                         (then: latest)
#   S3 public export bucket (private) -> CloudFront (OAC) -> https://<id>.cloudfront.net/v1/...
#
# The application data bucket is never exposed: NBA_S3_PUBLISH can only reach
# v1/ of the separate public bucket, and NBA_S3_READ cannot write anywhere.

locals {
  public_bucket       = module.naming.public_data_bucket_name
  public_export_path  = "v1"
  public_stage_url    = "s3://${local.public_bucket}/${local.public_export_path}/"
  export_role_arn     = "arn:${data.aws_partition.current.partition}:iam::${data.aws_caller_identity.current.account_id}:role/${module.naming.snowflake_export_role_name}"
  export_external_id  = upper("${var.snowflake_organization_name}_${var.snowflake_account_name}_${replace(var.project_name, "-", "_")}_${var.environment}_s3_publish")
  export_source_model = "${local.db}.${snowflake_schema.marts.name}.LEADERBOARDS_EXPORT"
}

# ================================================================ AWS side

resource "snowflake_storage_integration_aws" "s3_publish" {
  name                      = "NBA_S3_PUBLISH"
  enabled                   = true
  storage_provider          = "S3"
  storage_aws_role_arn      = local.export_role_arn
  storage_aws_external_id   = local.export_external_id
  storage_allowed_locations = [local.public_stage_url]
  comment                   = "Write-only target for the PUBLIC static JSON export (${local.public_stage_url}). Managed by Terraform."
}

module "public_data" {
  source = "../modules/public_data"

  bucket_name            = local.public_bucket
  name_prefix            = module.naming.public_cdn_name
  export_role_name       = module.naming.snowflake_export_role_name
  export_prefix          = local.public_export_path
  snowflake_iam_user_arn = snowflake_storage_integration_aws.s3_publish.describe_output[0].iam_user_arn
  external_id            = local.export_external_id
  partition              = data.aws_partition.current.partition
}

# ================================================================ Snowflake side

resource "snowflake_stage_external_s3" "public" {
  database            = local.db
  schema              = snowflake_schema.raw.name
  name                = "PUBLIC_STAGE"
  url                 = local.public_stage_url
  storage_integration = snowflake_storage_integration_aws.s3_publish.name
  comment             = "PUBLIC export target (CloudFront). Only unload data that is meant to be public."

  depends_on = [module.public_data]
}

# The export task runs as its owner, NBA_TERRAFORM, which must read the dbt mart.
# MARTS objects are owned by NBA_TRANSFORMER and grant SELECT to NBA_READER (dbt
# grants), so NBA_TERRAFORM inherits NBA_READER.
resource "snowflake_grant_account_role" "reader_to_terraform" {
  role_name        = snowflake_account_role.reader.name
  parent_role_name = var.snowflake_role
}

locals {
  export_stage   = "@${local.db}.${snowflake_schema.raw.name}.${snowflake_stage_external_s3.public.name}"
  export_tmp     = "${local.db}.${snowflake_schema.raw.name}.LEADERBOARDS_EXPORT_DOC"
  unload_options = "FILE_FORMAT = (TYPE = JSON COMPRESSION = NONE) SINGLE = TRUE OVERWRITE = TRUE"

  # One read of the (slow) view into a session temp table, so both files carry the
  # same document. Refuses to export when there is no document, so an empty mart
  # never overwrites the latest file. The archive is written before the latest file.
  # data_through comes from TO_CHAR(<DATE>), so the dynamic file name is safe.
  # A scripting RETURN is not recorded in TASK_HISTORY.RETURN_VALUE, so the result
  # message is also set with SYSTEM$SET_RETURN_VALUE.
  export_sql = <<-SQL
    EXECUTE IMMEDIATE $$
    DECLARE
      data_through VARCHAR;
      result VARCHAR;
      no_document EXCEPTION (-20001, 'LEADERBOARDS_EXPORT returned no document; nothing exported');
    BEGIN
      CREATE OR REPLACE TEMPORARY TABLE ${local.export_tmp} AS SELECT doc FROM ${local.export_source_model};
      SELECT TO_CHAR(MAX(doc:data_through::DATE), 'YYYY-MM-DD') INTO :data_through FROM ${local.export_tmp};
      IF (data_through IS NULL) THEN
        RAISE no_document;
      END IF;
      EXECUTE IMMEDIATE 'COPY INTO ${local.export_stage}/archive/leaderboards_' || data_through || '.json FROM (SELECT doc FROM ${local.export_tmp}) ${local.unload_options}';
      COPY INTO ${local.export_stage}/leaderboards.json FROM (SELECT doc FROM ${local.export_tmp}) ${local.unload_options};
      result := 'exported leaderboards through ' || data_through;
      CALL SYSTEM$SET_RETURN_VALUE(:result);
      RETURN result;
    END;
    $$
  SQL
}

resource "snowflake_task" "export_leaderboards" {
  database      = local.db
  schema        = snowflake_schema.raw.name
  name          = "EXPORT_LEADERBOARDS"
  warehouse     = var.snowflake_warehouse
  started       = var.export_task_enabled
  sql_statement = local.export_sql
  after         = ["${local.db}.${snowflake_schema.raw.name}.${snowflake_task.load_manifests.name}"]
  comment       = "Child of LOAD_MANIFESTS: unload MARTS.LEADERBOARDS_EXPORT to the public CloudFront bucket (v1/)."

  # No error_integration: child tasks report errors through LOAD_DAILY.

  user_task_timeout_ms = 600000

  depends_on = [snowflake_grant_account_role.reader_to_terraform]
}
