# Handoff: NBA Analytics Platform (state on 2026-12-08, late evening Chicago)

This document is for whoever continues the project, human or Claude. It covers
what is running, the rules that apply, what is still open, and how to finish.
The root `README.md` describes the original **target design** (Airflow, FastAPI,
Vercel). It is intentionally not updated yet. Do not rewrite it until the owner
asks.

---

## 1. What is live today

```text
09:00 Chicago  EventBridge Scheduler starts EC2 i-018b3831af533e7a7 (t3.medium, us-east-2)
09:15          systemd timer nba-ingestion-daily: docker nba-ingestion:v0.3.0 --mode incremental --season 2026
               → S3 nba-analytics-data-194722411070-dev (raw/, normalized/, manifests/, quarantine/, metadata_backups/)
               → instance shuts itself down (auto-stop; hold file /opt/nba-platform/config/hold-auto-stop prevents it)
09:45          Snowflake task NBA.RAW.LOAD_DAILY (COPY INTO new normalized files) → child LOAD_MANIFESTS
always         Views: NBA.ANALYTICS.* (Terraform) → NBA.STAGING.* / NBA.MARTS.* (dbt, all views)
               NBA.MARTS.LEADERBOARDS = 7 stats × 4 periods, top 5, ESPN-style ties
alerts         SNS nba-analytics-platform-dev-alerts → owner's email (confirmed; 3 test emails received)
```

| Component | Where | Applied by |
|---|---|---|
| State bucket, lock | `infrastructure/bootstrap` | human |
| CI OIDC roles, scheduler role and group, account guardrails | `infrastructure/cicd` | human (`--profile admin`) |
| VPC, EC2, data bucket, secret container, log groups, budget, schedule, alerting | `infrastructure/environments/dev` | **GitHub Actions** (plan on PR, apply on merge) |
| Snowflake objects, S3 read role, SNS publish role, dbt role and schemas | `infrastructure/snowflake` | human (`--profile admin` + Snowflake key) |
| dbt models | `transform/` | human, from the laptop (`dbt build`) |

Releases: release-please, latest **v0.8.0** (dbt leaderboards).

---

## 2. Standing rules (owner's instructions; still in force)

- **Every `terraform apply` needs the owner's explicit approval** after they have
  seen the plan. Never use `-auto-approve`, and never run `terraform destroy`
  without separate approval.
- **Never commit or push.** The owner commits. Suggest a branch and a
  conventional commit message (`feat:` / `fix:` / `docs:`).
- **The human-applied root (cicd) must be applied before the owner merges a dev
  PR that depends on it.** Last time it wasn't, and CI got a 403.
- Use AWS profile **`admin`** only (account 194722411070). Never use the default
  CLI identity (account 312953912273).
- No permanent IAM access keys. Never ask for credentials in chat. No secrets in
  Terraform state, logs, the repo or GitHub.
- The BBS API key is in Secrets Manager. Never print or log it. **EC2 is the only
  writer:** the laptop must not ingest.
- Do not reboot or replace the instance, empty buckets, delete data, modify the
  backfill database, or run the teardown without approval.
- Do not claim a test passed unless it ran.
- **Snowflake private keys** are in `~/.snowflake/` (`nba_terraform_rsa_key.p8`,
  `nba_dbt_rsa_key.p8`). Never read, print or move them. Pass only the path.
- Keep the root README's target design until the owner asks to update it.

---

## 3. Credentials and local config (not in git)

| What | Where |
|---|---|
| AWS | `aws sso login --profile admin` (sessions expire; ask the owner to sign in) |
| Snowflake account identifier | `infrastructure/snowflake/terraform.tfvars` (git-ignored); not a secret |
| Terraform → Snowflake | user `NBA_TERRAFORM_SVC`, role `NBA_TERRAFORM`, key `~/.snowflake/nba_terraform_rsa_key.p8` |
| dbt → Snowflake | user `NBA_DBT_SVC`, role `NBA_TRANSFORMER`, key `~/.snowflake/nba_dbt_rsa_key.p8` |
| Backends | `backend.hcl` in each root (git-ignored) |
| dbt run env | `DBT_SNOWFLAKE_ACCOUNT=<org>-<account>`, `DBT_SNOWFLAKE_PRIVATE_KEY_PATH=$HOME/.snowflake/nba_dbt_rsa_key.p8` |

Run dbt from `transform/`:
`.venv/Scripts/dbt build --profiles-dir .` (set up the venv from
`transform/requirements.txt`).

Run commands on EC2 through SSM (`aws ssm send-command`, document
`AWS-RunShellScript`, `--profile admin --region us-east-2`). There is no SSH.

---

## 4. Open item A: verify the first full scheduled day (2026-12-09, after 10:00 Chicago)

Do this first. Phase 4, the alerting and dbt are complete once it passes.

1. **Instance and run:**
   - EventBridge started the instance at about 09:00 Chicago (CloudTrail `StartInstances` by the scheduler role).
   - The run log is in CloudWatch `/nba-analytics-platform/dev/ingestion`, stream `daily-<UTC stamp>`.
   - Expected result: **PARTIAL (exit 1)**, with `games_failed=4`. That is normal: the 4 games with points mismatches fail every day.
   - The instance is **stopped** again.
2. **Snowflake load**, queried as `NBA_TERRAFORM` or `NBA_TRANSFORMER`:
   - `TABLE(NBA.INFORMATION_SCHEMA.TASK_HISTORY())`: `LOAD_DAILY` and `LOAD_MANIFESTS` both SUCCEEDED at about 09:45 Chicago.
   - `NBA.ANALYTICS.CURRENT_MANIFEST` now uses the new manifest file.
   - The game and row counts grew, or stayed the same if no new games were published.
3. **Alarms:**
   - `nba-analytics-platform-dev-ingestion-run-missing` goes from INSUFFICIENT_DATA to **OK**, and the owner gets an OK email.
   - `run-failed` and `failed-games-above-4` stay OK.
4. **dbt:**
   - `NBA.MARTS.LEADERBOARDS` `period_end` is later than 2026-12-05, without dbt running.
   - Optionally run `dbt test` again.

If the run-missing alarm stays INSUFFICIENT_DATA after a real run, check its
metric `NbaAnalyticsPlatform/dev IngestionRunsCompleted`. The metric filter
pattern is `"run_completed"`.

---

## 5. Open item B: Option C part 1, static JSON export (APPROVED; not started)

The owner approved this design on 2026-12-08. They chose a static JSON export
instead of FastAPI. Follow the steps in order, and stop for approval at each
apply.

### Design

```text
LOAD_DAILY ─► LOAD_MANIFESTS ─► EXPORT_LEADERBOARDS (new child task, ~09:46 Chicago)
     COPY INTO @NBA.RAW.PUBLIC_STAGE/... FROM (SELECT one OBJECT) FILE_FORMAT=(TYPE=JSON COMPRESSION=NONE) SINGLE=TRUE OVERWRITE=TRUE
          ▼
S3 nba-analytics-public-<acct>-dev  (new bucket; private; versioning; SSE-S3; no public policy)
          ▼  Origin Access Control (bucket policy allows only this distribution)
CloudFront https://<id>.cloudfront.net/v1/leaderboards.json  (HTTPS only; GET/HEAD; CORS GET from *)
```

### Decisions already made
- **Everything goes in the `infrastructure/snowflake` root,** applied by a human.
  The AWS parts are a new module, `infrastructure/modules/public_data`. Reason:
  the CI apply role would otherwise need CloudFront create permissions, which
  can't be limited by name.
- **A separate public bucket.** The data bucket is never exposed. The account-level
  S3 public access block (cicd) stays on, so CloudFront with OAC is the only way
  to read the files.
- **The export role** is a new IAM role trusted only by Snowflake's identity for
  the new storage integration `NBA_S3_PUBLISH`, with its external ID. It may
  write (`PutObject`, `DeleteObject`) and read back (`GetObject`, plus
  `ListBucket` limited to the `v1/` prefix) **only under `v1/`** in the public
  bucket. It has no access to the data bucket. Set the external ID in config,
  like `NBA_S3_READ`.
- **Files:**
  - `v1/leaderboards.json`: latest; CloudFront cache about 5 minutes.
  - `v1/archive/leaderboards_<data_through>.json`: a dated copy, cached long.
- **Task:**
  - `EXPORT_LEADERBOARDS` is a **child of `LOAD_MANIFESTS`**, using warehouse
    `NBA_WH`.
  - Do **not** set `error_integration` on a child task (Snowflake error 091441).
    Errors are already reported through the root task `LOAD_DAILY`.
  - A task can run only one statement, so the two files need either two chained
    child tasks or one SQL stored procedure. `snowflake_procedure_sql` is a
    preview resource, so two chained tasks are simpler.
- **Read access:** the task owner (`NBA_TERRAFORM`) must be able to read
  `NBA.MARTS.LEADERBOARDS`. Grant role `NBA_READER` to role `NBA_TERRAFORM`
  (Terraform owns `NBA_READER`). `MARTS` objects are owned by `NBA_TRANSFORMER`,
  which grants `SELECT` to `NBA_READER` through dbt `grants`.
- **Content type:** Snowflake writes a generic content type, which
  `fetch().json()` accepts. Optionally fix it with a CloudFront response-headers
  policy.

### JSON shape (`schema_version` "1")

```json
{
  "schema_version": "1",
  "generated_at": "<UTC ISO>",
  "season": 2026, "season_type": "Regular Season",
  "data_through": "<max period_end>",
  "rules": { "min_games_pct": 0.7, "leaderboard_size": 5, "ties": "shared rank; all tied at cutoff shown" },
  "boards": [
    { "period": "...", "stat": "...", "period_start": "...", "period_end": "...",
      "leaders": [ { "rank": 1, "tied": false, "player_id": "...", "player_name": "...",
                     "team": "LAL", "value": 36.3, "games_played": 20 } ] }
  ]
}
```

Build it in SQL from `NBA.MARTS.LEADERBOARDS`, ordering leaders by
`display_order`:
- `OBJECT_CONSTRUCT(...)`;
- `ARRAY_AGG(OBJECT_CONSTRUCT(...)) WITHIN GROUP (ORDER BY display_order)`
  for the leaders, nested inside an `ARRAY_AGG` per board.

Consider a dbt model, `marts/leaderboards_export` with one row and one `DOC`
VARIANT column, so the JSON shape is version-controlled and tested in dbt. The
task then only needs `COPY INTO ... FROM (SELECT doc FROM NBA.MARTS.LEADERBOARDS_EXPORT)`.

### Steps
1. **Code, no applies:**
   - the `public_data` module: bucket, versioning, encryption, ownership
     controls, OAC, distribution, bucket policy and export role, with offline
     tests;
   - in the snowflake root: the integration, stage, tasks and grant, plus
     offline tests;
   - optionally the dbt export model and a test.
   - Run `terraform test` everywhere, then `fmt` and `validate`.
2. **Plan, then approval, then apply.** CloudFront takes 5–15 minutes. Before
   any snowflake plan, check that `main.tf` has **no** `error_integration` on
   child tasks.
3. **Verify:**
   - run the export by hand with `EXECUTE TASK` or the same `COPY`;
   - `curl` the CloudFront URL and get 200 and valid JSON;
   - the JSON matches `MARTS.LEADERBOARDS`;
   - direct S3 access to the object is refused;
   - an `Origin` request returns CORS headers;
   - the IAM simulator shows the export role is limited to `v1/` in the public
     bucket.
4. **Watch the next day's export** at about 09:46.

**Cost:** about $0 a month (CloudFront free tier).

---

## 6. Later work (needs the owner's go-ahead)

- **Option C part 2:** a React + D3 frontend on Vercel (the README's target
  design). It needs a Vercel account and reads the CloudFront JSON URL.
- **Root README update:** only when the owner asks. Today's real architecture
  has no Airflow and no FastAPI, but the README keeps the target design.
- **Leaders cross-check:** compare against BBS `/v1/nba/leaders`. This is one
  read-only call, run on EC2, and needs approval.
- **Option D:** a Snowflake `MetadataStore` for ingestion. Low priority.
- **Speed:** an uncached read of `MARTS.LEADERBOARDS` takes about 19 seconds,
  because of stacked views over VARIANT. That's fine for one export a day. If an
  API ever queries it live, use tables or dynamic tables.
- `infrastructure/modules/ec2` user data: a Windows working copy with CRLF line
  endings produces a false `user_data` diff in local plans. Re-check out
  `bootstrap.sh.tftpl`; `.gitattributes` forces LF. CI is unaffected.

---

## 7. Lessons and pitfalls (learned the hard way)

- **EventBridge Scheduler** presents the schedule **group** ARN as
  `aws:SourceArn`, so trusts pin the group `nba-analytics-platform-dev`.
- **Snowflake provider 2.24:**
  - `snowflake_table` and `snowflake_notification_integration` are preview
    features (enabled in `providers.tf`).
  - Mocked `fully_qualified_name` values break tests, so build names from parts.
  - Every plan shows a harmless `show_output` diff on `load_manifests`.
  - Changing a child task suspends it; if the change fails, it stays suspended.
    Check `SHOW TASKS` after any failed apply.
- **`terraform test` reads a local `terraform.tfvars`.** Pin test variables
  explicitly.
- **CloudWatch:** the container logs to CloudWatch in TEXT (`key=value`), not
  JSON. Metric filters use quoted terms. Check every pattern with
  `aws logs test-metric-filter`.
- **Git Bash:** prefix `aws logs ...` commands that use log-group paths with
  `MSYS_NO_PATHCONV=1`.
- **IAM simulator:** pass one resource per call.
- **Docker build context:** must be world-readable (`chmod a+rX`), or the
  container user can't import the code.
- **The owner sometimes commits on a branch and switches back to `main`.**
  Before any plan, run `git status`, `git log` and `git branch` to make sure the
  working copy has the merged code.
- **The root `.gitignore` ignores `profiles.yml`.** There is an exception for
  `transform/profiles.yml`, which only holds `env_var()` references.
- **Snowflake `SYSTEM$SEND_SNOWFLAKE_NOTIFICATION`** isn't available on this
  account. Test task alerts with a throwaway failing task (`SELECT 1/0`) and
  `ERROR_INTEGRATION = NBA_TASK_ERRORS`, then drop it.

---

## 8. Useful checks

```sql
-- task runs (as NBA_TERRAFORM)
SELECT NAME, STATE, SCHEDULED_TIME, COMPLETED_TIME, ERROR_MESSAGE
FROM TABLE(NBA.INFORMATION_SCHEMA.TASK_HISTORY()) ORDER BY SCHEDULED_TIME DESC LIMIT 20;

-- current published data
SELECT COUNT(DISTINCT GAME_ID), COUNT(*), MAX(GAME_DATE) FROM NBA.ANALYTICS.PLAYER_GAME_STATS_CURRENT;

-- leaderboards (as NBA_TRANSFORMER / NBA_READER / SYSADMIN)
SELECT * FROM NBA.MARTS.LEADERBOARDS WHERE period='season_per_game' AND stat='points' ORDER BY display_order;
```

```bash
# alarms (Git Bash)
MSYS_NO_PATHCONV=1 aws cloudwatch describe-alarms --profile admin --region us-east-2 \
  --alarm-name-prefix nba-analytics-platform-dev- --query 'MetricAlarms[].[AlarmName,StateValue]' --output text
```
