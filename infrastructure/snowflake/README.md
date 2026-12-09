# infrastructure/snowflake

The Snowflake layer over the published S3 data. A **human** applies this root,
the same way as `cicd`. GitHub Actions only runs `validate` and the offline
`terraform test` on it, never `plan` or `apply`.

Apply order: `bootstrap` → `cicd` → `environments/dev` → `snowflake`.

## What it creates

| Where | Object | Purpose |
|---|---|---|
| AWS | IAM role `nba-analytics-platform-dev-snowflake-read` | Read-only access to `normalized/*` and `manifests/*`. It can list only those prefixes. It has no access to `raw/`, `quarantine/` or `metadata_backups/`, and no write or delete. The trust allows only the integration's Snowflake IAM user, and only with its external ID. |
| Snowflake | Storage integration `NBA_S3_READ` | Allowed locations: `s3://<data bucket>/normalized/` and `s3://<data bucket>/manifests/` only. |
| Snowflake | Database `NBA`, schemas `RAW` and `ANALYTICS` | — |
| Snowflake | `RAW.JSONL` file format, plus stages `RAW.NORMALIZED_STAGE` and `RAW.MANIFESTS_STAGE` | — |
| Snowflake | Tables `RAW.PLAYER_GAME_STATS_FILES` and `RAW.PUBLISHED_VERSIONS_FILES` | One `VARIANT` row per JSONL line, plus the file name, row number, the file's last-modified time and the load time. |
| Snowflake | Tasks `RAW.LOAD_DAILY` → `RAW.LOAD_MANIFESTS` | Run `COPY INTO` for new files only, daily at 09:45 America/Chicago, which is 30 minutes after the ingestion run. **Created suspended.** |
| Snowflake | Views `ANALYTICS.CURRENT_MANIFEST` and `ANALYTICS.PLAYER_GAME_STATS_CURRENT` | The publication contract: the latest manifest of each season, and the typed rows of only the files it lists. |
| Snowflake | Role `NBA_READER` (granted to SYSADMIN and to `NBA_TERRAFORM`) | `SELECT` on the two views (and, through dbt grants, on `MARTS`), and `USAGE` on `NBA_WH`. |
| AWS | Bucket `nba-analytics-public-<account>-dev`, CloudFront distribution (OAC) | **Public** static JSON export. The bucket itself is private; only the distribution can read it, and only `v1/*`. See [Public JSON export](#public-json-export). |
| AWS | IAM role `nba-analytics-platform-dev-snowflake-export` | Write and read back objects under `v1/` of the public bucket only. No access to the data bucket. |
| Snowflake | Storage integration `NBA_S3_PUBLISH`, stage `RAW.PUBLIC_STAGE`, task `RAW.EXPORT_LEADERBOARDS` (child of `LOAD_MANIFESTS`) | Unloads `MARTS.LEADERBOARDS_EXPORT` (dbt) after each daily load. **Created suspended.** |

The service user, warehouse and resource monitor are **not** managed here.
`setup/account_setup.sql` creates them once, run as ACCOUNTADMIN:

- `NBA_TERRAFORM` (role) and `NBA_TERRAFORM_SVC` (key pair only);
- `NBA_WH` (X-Small, suspends after 60 s);
- `NBA_MONTHLY_CAP` (suspends `NBA_WH` at 5 credits a month).

**Secrets:**

- Terraform reads the private key from a file outside the repo. Only its path
  is configured.
- Provider configuration is not stored in state or saved plans.
- No Snowflake credential exists on EC2, in GitHub or in the repo.
- The external ID and the Snowflake IAM user ARN are not secrets.

## Step 0: one-time account setup (human)

### 1. Create a key pair (Git Bash on the laptop)

```bash
mkdir -p ~/.snowflake && cd ~/.snowflake
openssl genrsa 2048 | openssl pkcs8 -topk8 -inform PEM -out nba_terraform_rsa_key.p8 -nocrypt
openssl rsa -in nba_terraform_rsa_key.p8 -pubout -out nba_terraform_rsa_key.pub

# Public key body as one line, for the setup script (the public key is not secret):
grep -v "PUBLIC KEY" nba_terraform_rsa_key.pub | tr -d '\r\n'; echo

# Fingerprint, to compare with RSA_PUBLIC_KEY_FP afterwards:
openssl rsa -pubin -in nba_terraform_rsa_key.pub -outform DER | openssl dgst -sha256 -binary | openssl enc -base64
```

Then, in PowerShell, restrict the private key to your Windows user only:

```powershell
icacls "$env:USERPROFILE\.snowflake\nba_terraform_rsa_key.p8" /inheritance:r /grant:r "${env:USERNAME}:R"
```

The key is unencrypted, so Terraform can use it without a passphrase prompt,
just like the AWS SSO cache. Its protection is the file ACL above. Never copy
it into the repo, a ticket or a chat.

### 2. Run the setup script

1. In Snowsight, open a SQL worksheet as **ACCOUNTADMIN**.
2. Paste in `setup/account_setup.sql`.
3. Replace `<PUBLIC_KEY_BODY>` with the one-line public key.
4. Click **Run All**.

Check that `RSA_PUBLIC_KEY_FP` in `DESC USER NBA_TERRAFORM_SVC` equals
`SHA256:<fingerprint>` from step 1.

## dbt service user

dbt (see `transform/`) logs in as `NBA_DBT_SVC` with role `NBA_TRANSFORMER`.
That role can read the two `ANALYTICS` views and build views in `STAGING` and
`MARTS`, plus seed tables in `STAGING`. It cannot touch `RAW`, the stages, the
integration or the tasks. `NBA_TERRAFORM` has no `CREATE USER`, so a human
creates this login.

### 1. Create a key pair (Git Bash on the laptop)

```bash
cd ~/.snowflake
openssl genrsa 2048 | openssl pkcs8 -topk8 -inform PEM -out nba_dbt_rsa_key.p8 -nocrypt
openssl rsa -in nba_dbt_rsa_key.p8 -pubout -out nba_dbt_rsa_key.pub
grep -v "PUBLIC KEY" nba_dbt_rsa_key.pub | tr -d '\r\n'; echo     # one-line public key body
openssl rsa -pubin -in nba_dbt_rsa_key.pub -outform DER | openssl dgst -sha256 -binary | openssl enc -base64
```

Then, in PowerShell:

```powershell
icacls "$env:USERPROFILE\.snowflake\nba_dbt_rsa_key.p8" /inheritance:r /grant:r "${env:USERNAME}:R"
```

### 2. Create the user

1. Paste `setup/dbt_user.sql` into a Snowsight worksheet as **ACCOUNTADMIN**.
2. Replace `<PUBLIC_KEY_BODY>` with the one-line key. Do not save that edit to
   the repo.
3. Click **Run All**.

Check that `RSA_PUBLIC_KEY_FP` equals `SHA256:<fingerprint>` from step 1.

### 3. Apply this root

The apply creates the role, the schemas and the grants, and grants the role to
the user.

## Apply (human, after approval)

```bash
cd infrastructure/snowflake
cp backend.hcl.example backend.hcl            # fill in; git-ignored
cp terraform.tfvars.example terraform.tfvars  # fill in; git-ignored
aws sso login --profile admin
terraform init -backend-config=backend.hcl
terraform plan -out=tfplan
terraform apply tfplan
```

A single apply wires both sides. The integration uses the read role's ARN,
which is known before the role exists. The role's trust uses the Snowflake IAM
user ARN that the new integration reports. Snowflake assumes the role on first
use (`LIST` or `COPY`), so no second apply is needed.

## Verify, then turn on the daily load

Run in Snowsight as SYSADMIN, with warehouse `NBA_WH`:

```sql
LIST @NBA.RAW.NORMALIZED_STAGE;   -- the normalized files
LIST @NBA.RAW.MANIFESTS_STAGE;    -- the manifests
EXECUTE TASK NBA.RAW.LOAD_DAILY;  -- also runs LOAD_MANIFESTS (only when started), or run each COPY by hand
SELECT COUNT(DISTINCT GAME_ID), COUNT(*) FROM NBA.ANALYTICS.PLAYER_GAME_STATS_CURRENT;
```

The counts must match the latest S3 integrity report.

Once they do, set `load_task_enabled = true` in `terraform.tfvars`, then plan
and apply again.

## Public JSON export

`LOAD_DAILY` → `LOAD_MANIFESTS` → `EXPORT_LEADERBOARDS` (about 09:46 Chicago)
reads the one-row dbt model `NBA.MARTS.LEADERBOARDS_EXPORT` and writes:

| File | URL | Cache |
|---|---|---|
| `v1/archive/leaderboards_<data_through>.json` | `https://<distribution>.cloudfront.net/v1/archive/leaderboards_<YYYY-MM-DD>.json` | 1 day |
| `v1/leaderboards.json` (latest; written second) | `https://<distribution>.cloudfront.net/v1/leaderboards.json` | 5 minutes |

`terraform output public_export` shows the URLs. The task refuses to export
when the model returns no document, so an empty mart never overwrites the
latest file. `schema_version` `"1"` is a public contract: add fields only; a
breaking change needs a `v2/` prefix.

Order for a new environment: `dbt build` (creates the model), apply this root,
export by hand once and check it, then set `export_task_enabled = true` and
apply again.

```sql
-- as NBA_TERRAFORM: run the export now. If Snowflake refuses EXECUTE TASK on a
-- child task, run the task definition (SHOW TASKS ... "definition") by hand.
EXECUTE TASK NBA.RAW.EXPORT_LEADERBOARDS;
LIST @NBA.RAW.PUBLIC_STAGE;
```

**Only unload data that is meant to be public to `PUBLIC_STAGE`.** Anything
written under `v1/` is on the internet within minutes.

## Operations

| Task | How |
|---|---|
| Pause the daily load | `load_task_enabled = false`, then apply. |
| Pause the public export | `export_task_enabled = false`, then apply. |
| Refresh the CDN now | `aws cloudfront create-invalidation --distribution-id <id> --paths "/v1/leaderboards.json" --profile admin` |
| Change the load time | `load_task_cron`, then apply. Keep it after the 09:15 ingestion run. |
| Task history | `SELECT * FROM TABLE(NBA.INFORMATION_SCHEMA.TASK_HISTORY()) ORDER BY SCHEDULED_TIME DESC;` |
| Load history | `SELECT * FROM NBA.INFORMATION_SCHEMA.LOAD_HISTORY ORDER BY LAST_LOAD_TIME DESC;` |
| Credit use | `SHOW RESOURCE MONITORS;` (as ACCOUNTADMIN) |

**Notes:**

- A plan always shows an in-place update to `snowflake_task.load_manifests`
  that changes only `show_output`, a read-only status field. This is a quirk of
  provider 2.24 with child tasks, and it is harmless. Applying it changes
  nothing in Snowflake.

- `COPY INTO` remembers loaded files for 64 days and skips them. Published
  files are immutable (`version_<hash>.jsonl`), so a reload is never needed.
  Never use `FORCE = TRUE`.
- When the trial ends, Snowflake needs a payment method or it suspends the
  account. With the cap, expect about 1 credit a month.
