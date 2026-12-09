-- One-time account setup for infrastructure/snowflake. Run by a HUMAN as
-- ACCOUNTADMIN in a Snowsight SQL worksheet ("Run All"). Idempotent.
--
-- Creates what Terraform cannot or should not create for itself:
--   * role NBA_TERRAFORM: only the account privileges the root needs
--   * service user NBA_TERRAFORM_SVC: key-pair login only (TYPE = SERVICE, no password)
--   * warehouse NBA_WH (X-Small, suspends after 60 s)
--   * resource monitor NBA_MONTHLY_CAP: suspends NBA_WH at 5 credits / month
--     (only ACCOUNTADMIN can create resource monitors)
--
-- Before running: replace <PUBLIC_KEY_BODY> with the PUBLIC key body (the lines
-- between -----BEGIN PUBLIC KEY----- and -----END PUBLIC KEY-----, joined into
-- one line). Never paste the private key anywhere.

USE ROLE ACCOUNTADMIN;

-- ------------------------------------------------------------ role
CREATE ROLE IF NOT EXISTS NBA_TERRAFORM
  COMMENT = 'Terraform for infrastructure/snowflake (nba-analytics-platform). Owns NBA objects.';

-- SYSADMIN (and so ACCOUNTADMIN) can see and use everything NBA_TERRAFORM owns.
GRANT ROLE NBA_TERRAFORM TO ROLE SYSADMIN;

GRANT CREATE DATABASE    ON ACCOUNT TO ROLE NBA_TERRAFORM;
GRANT CREATE ROLE        ON ACCOUNT TO ROLE NBA_TERRAFORM;  -- NBA_READER
GRANT CREATE INTEGRATION ON ACCOUNT TO ROLE NBA_TERRAFORM;  -- storage integration
GRANT EXECUTE TASK       ON ACCOUNT TO ROLE NBA_TERRAFORM;  -- the daily load task runs as its owner

-- ------------------------------------------------------------ warehouse + cost cap
CREATE WAREHOUSE IF NOT EXISTS NBA_WH
  WAREHOUSE_SIZE = XSMALL
  AUTO_SUSPEND = 60
  AUTO_RESUME = TRUE
  INITIALLY_SUSPENDED = TRUE
  COMMENT = 'nba-analytics-platform: daily load + queries. Capped by NBA_MONTHLY_CAP.';

CREATE RESOURCE MONITOR IF NOT EXISTS NBA_MONTHLY_CAP
  WITH CREDIT_QUOTA = 5
  FREQUENCY = MONTHLY
  START_TIMESTAMP = IMMEDIATELY
  TRIGGERS
    ON 80 PERCENT DO NOTIFY
    ON 100 PERCENT DO SUSPEND
    ON 110 PERCENT DO SUSPEND_IMMEDIATE;

ALTER WAREHOUSE NBA_WH SET RESOURCE_MONITOR = NBA_MONTHLY_CAP;

-- USAGE with grant option so Terraform can grant it to NBA_READER; nothing else
-- is re-grantable. NBA_TERRAFORM cannot resize the warehouse or change the monitor.
GRANT USAGE ON WAREHOUSE NBA_WH TO ROLE NBA_TERRAFORM WITH GRANT OPTION;
GRANT OPERATE, MONITOR ON WAREHOUSE NBA_WH TO ROLE NBA_TERRAFORM;

-- ------------------------------------------------------------ service user
CREATE USER IF NOT EXISTS NBA_TERRAFORM_SVC
  TYPE = SERVICE
  DEFAULT_ROLE = NBA_TERRAFORM
  DEFAULT_WAREHOUSE = NBA_WH
  RSA_PUBLIC_KEY = '<PUBLIC_KEY_BODY>'
  COMMENT = 'Terraform service user (key-pair auth only).';

GRANT ROLE NBA_TERRAFORM TO USER NBA_TERRAFORM_SVC;

-- ------------------------------------------------------------ check
-- RSA_PUBLIC_KEY_FP must equal the fingerprint printed on your laptop (README).
DESC USER NBA_TERRAFORM_SVC;
SHOW GRANTS TO ROLE NBA_TERRAFORM;
SHOW RESOURCE MONITORS LIKE 'NBA_MONTHLY_CAP';
