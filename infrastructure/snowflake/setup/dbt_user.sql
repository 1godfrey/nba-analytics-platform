-- One-time: the dbt service user. Run by a HUMAN as ACCOUNTADMIN in a Snowsight
-- worksheet ("Run All"), BEFORE applying infrastructure/snowflake (Terraform then
-- creates role NBA_TRANSFORMER and grants it to this user). Idempotent.
--
-- NBA_TERRAFORM deliberately has no CREATE USER, so logins are only ever created here.
--
-- Before running: replace <PUBLIC_KEY_BODY> with the one-line body of
-- ~/.snowflake/nba_dbt_rsa_key.pub (see infrastructure/snowflake/README.md).
-- Never paste the private key anywhere.

USE ROLE ACCOUNTADMIN;

CREATE USER IF NOT EXISTS NBA_DBT_SVC
  TYPE = SERVICE
  DEFAULT_ROLE = NBA_TRANSFORMER   -- created by Terraform; dbt also sets the role explicitly
  DEFAULT_WAREHOUSE = NBA_WH
  DEFAULT_NAMESPACE = NBA
  RSA_PUBLIC_KEY = '<PUBLIC_KEY_BODY>'
  COMMENT = 'dbt service user (key-pair auth only). Role NBA_TRANSFORMER.';

-- RSA_PUBLIC_KEY_FP must equal the fingerprint printed on your laptop.
DESC USER NBA_DBT_SVC;
