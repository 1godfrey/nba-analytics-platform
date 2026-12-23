# NBA Analytics Platform

An end-to-end NBA data platform. It extracts player box scores from the Big Balls
Sports Data (BBS) API, stores them immutably and turns them into daily leaderboards.
The leaderboards show the top five players for points, rebounds, assists, steals,
blocks, turnovers and three-pointers made. Each statistic has four periods: the
latest game day, the last 7 days, season totals and season per-game averages.

**Live site:** https://nba-analytics-platform-j1hw.vercel.app

> **Paused since 2026-12-23.** The daily EC2 start is disabled
> (`ingestion_schedule_enabled = false`, which also removes the run-missing alarm)
> and the three Snowflake tasks are suspended (`load_task_enabled` and
> `export_task_enabled` set to `false` in the git-ignored Snowflake tfvars). The
> site keeps showing the last export. To resume, set all three back to `true` and
> apply the dev root (CI, on merge) and the Snowflake root (by hand).

## Current architecture (live since 2026-12-09)

```text
BBS API ──► Python ingestion (Docker on EC2) ──► S3 (raw, normalized, manifests)
                                                      │  external stage, COPY INTO
                                                      ▼
            Snowflake RAW tables ──► dbt views (STAGING, MARTS) ──► MARTS.LEADERBOARDS_EXPORT
                                                                          │  Snowflake task unload
                                                                          ▼
     React + D3 (Vercel) ◄── CloudFront ◄── public S3 bucket: v1/leaderboards.json, v1/archive/
Infrastructure: Terraform · CI/CD: GitHub Actions + release-please · Alerts: SNS email
```

Daily schedule (America/Chicago), with no human steps:

| Time | Step | Where |
|---|---|---|
| 09:00 | EventBridge Scheduler starts the EC2 instance | `infrastructure/environments/dev` |
| 09:15 | systemd timer runs `incremental --season 2026`; the instance stops itself afterwards | `deploy/ec2/` |
| 09:45 | Snowflake task `LOAD_DAILY` loads new normalized files, then `LOAD_MANIFESTS` | `infrastructure/snowflake` |
| ~09:46 | `EXPORT_LEADERBOARDS` writes `leaderboards.json` and a dated archive copy | `infrastructure/snowflake/export.tf` |
| ~09:51 | CloudFront's 5-minute cache expires; the site shows the new data | `frontend/` |

The dbt models are views, so the leaderboards change as soon as the load
finishes; dbt runs only when the models change. The normal daily result is
**PARTIAL (exit 1)**: four games fail points reconciliation every day (see Known
source limitations).

| Phase | Status |
|---|---|
| 1. Local ingestion | complete (2026-12-07) |
| 2. AWS infrastructure | applied to dev (2026-12-07) |
| 3. Ingestion on S3 and EC2, daily schedule | complete (2026-12-08) |
| 4. Snowflake load | complete (2026-12-08) |
| Failure alerts (option B) | live (2026-12-08) |
| dbt leaderboards (option A) | live (2026-12-08) |
| Static JSON export and Vercel frontend (option C) | live (2026-12-09) |
| First full scheduled day | verified end to end (2026-12-09) |

## Target design

This is the final target. The current architecture above is a cheaper step on
the way to it: a static JSON file on CloudFront stands in for FastAPI, and
EventBridge, systemd and Snowflake tasks stand in for Airflow.

```text
BBS API ──► Python ingestion ──► S3 (raw + normalized) ──► Snowflake (external stage, COPY INTO)
            (this phase: local)                              │
                                                             ▼
                         Airflow on EC2 (daily 05:00 America/Chicago) ──► dbt Core
                                                                           │
                              React + D3 (Vercel) ◄── FastAPI ◄────────────┘
Infrastructure: Terraform · CI/CD: GitHub Actions · Budget: $50 + Snowflake trial
```

## Phase 1 scope (implemented)

Phase 1 is local Python ingestion only. It discovers completed games, paginates
defensively, pulls player box scores, validates and reconciles them, normalizes
them, and stores immutable raw and normalized JSON locally. Ingestion state is
tracked in SQLite, with retries, backfill, incremental, single-game and recovery
modes. At the end of Phase 1, no AWS resources, Terraform, Snowflake, dbt, Airflow,
API or frontend code existed yet; later phases added them (see below).

### Phase 1 status (closeout, 2026-12-07 UTC)

| | |
|---|---|
| Implementation | complete: all five modes, validation, immutable storage, SQLite metadata, read-only reporting, Docker image |
| Season 2026 discovered | 415 games: 349 Regular Season, 66 Pre Season |
| Regular Season published | 323 of 349 (**92.5 %**); 22 awaiting data, 4 failed points reconciliation |
| Pre Season | 66 discovered, metadata retained, **excluded** from box-score extraction, none published |
| Player-game rows (published versions) | 7,097 rows, 489 distinct players, game dates 2026-10-20 → 2026-12-05 |
| File integrity | 0 missing referenced files, 0 unreferenced files, 0 orphaned temp files |
| Tests | ruff clean, unit tests pass, line coverage ≈ 96 % |

These figures are a snapshot. Run `python -m ingestion.src.report --coverage`
for current values. Source coverage is **not** complete: see Known source
limitations.

### Analytics scope decision: Regular Season only

Leaderboards are defined over **Regular Season** games. Preseason games are
still discovered and their metadata (teams, scores, dates) is kept, but their
box scores are not extracted. The source returned `box_available=false` for
every preseason game checked, so retrying them only spent the daily budget.
This is configured, not hard-coded:

```dotenv
BOX_SCORE_EXCLUDED_SEASON_TYPES=Pre Season   # comma-separated, case-insensitive
```

- Exclusion is **derived at selection and report time**. No status is
  overwritten and no published data is deleted. Removing the value re-enables
  the games on the next run (their stored retry schedule still applies; use
  `--force-refresh` to ignore it).
- It applies to `backfill`, `incremental` and `retry-failed`, for every status
  and even with `--force-refresh`. Runs print `Games excluded by season type: N`
  and log a `selection_excluded` event.
- `--mode single-game --game-id …` is an explicit operator override: an excluded
  game is processed anyway, with a warning (`excluded_game_explicitly_requested`).
- dbt must still filter `season_type = 'Regular Season'`; the ingestion setting
  controls API spend, not analytical scope.

## Phase 2: AWS infrastructure (applied to dev)

Terraform for the AWS footprint lives in [infrastructure/](infrastructure/README.md):
- remote state (an S3 bucket with native lock files);
- one VPC and public subnet with no NAT gateway and no inbound rules;
- a private, versioned, encrypted data bucket using the Phase 1 key layout
  without the `data/` prefix;
- a least-privilege EC2 runtime role with no deletes and no state access;
- an AL2023 t3.medium host managed only through SSM, with IMDSv2 and a separate
  persistent encrypted data volume;
- a BBS secret container (no value in Terraform);
- CloudWatch log groups with 7-day retention;
- a $50 monthly budget with alerts;
- GitHub OIDC roles in a separate, human-applied `cicd` root: a read-only plan
  role for pull requests and a scoped apply role (permissions boundary plus
  explicit denies) for merges to `main`;
- a GitHub Actions workflow (`.github/workflows/terraform-dev.yml`): plan on PRs
  into `main`, apply on merge.

| Status | Detail |
|---|---|
| Implemented and statically validated | `terraform fmt` and `validate` for the bootstrap, cicd and dev roots; offline `terraform test` cases (mock provider); PowerShell scripts for validate, plan, plan review and smoke testing |
| Applied 2026-12-07 | bootstrap (7), cicd (15) and dev (29 resources) in us-east-2; smoke test 72 pass / 0 fail; BBS secret value, reboot test and GitHub settings pending |
| Estimated cost | about $37/month running 24×7, about $9/month if stopped when idle. t3.large would exceed $50 |

Not in Phase 2: the S3Storage adapter, data migration, Airflow, Snowflake, dbt and
application deploy workflows.

## Phase 3: ingestion on S3 (complete, 2026-12-08)

| Step | Status |
|---|---|
| 1. S3 storage adapter, config and tests (local only, no AWS or BBS calls) | **done** (2026-12-08) |
| 2. Migrate existing local data to S3 | **done** (2026-12-08) |
| 3. Deploy the ingestion container on EC2 | **done** (2026-12-08, `v0.3.0`) |
| 4. First cloud ingestion run (uses BBS requests) | **done** (2026-12-08) |

What Step 1 added:
- `STORAGE_MODE=s3` with `S3_BUCKET_NAME` and `AWS_REGION` selects `S3Storage`.
  It uses the same layout and the same location strings as local storage
  (`data/raw/...`); the S3 key is the location without `data/`, so metadata
  written locally stays valid after migration.
- Every S3 write is a single `PutObject` with `If-None-Match: *` and a SHA-256
  checksum. An existing content-addressed object is re-read and its hash
  re-verified, never overwritten. `exists()` is `HeadObject`: 404 means missing,
  while 403 or any other error raises instead of being treated as missing. The
  adapter never deletes and never copies.
- `BBS_SECRET_ID` loads the API key from Secrets Manager at startup when
  `BBS_API_KEY` is not set. Errors report only the AWS error code, never the
  value. The report CLI never reads the secret.
- After each non-dry run: a **published-versions manifest**
  (`manifests/published_versions/season=S/manifest_<UTC>_<run8>.jsonl`; locally
  under `data/manifests/`) and, in S3 mode, a consistent **SQLite backup**
  (`metadata_backups/ingestion_db/backup_date=D/...`). A manifest failure turns
  a successful run into PARTIAL (exit 1); a backup failure is reported as a note.
- `report --integrity` and the other reports work against S3
  (`STORAGE_MODE=s3`).
- Tests: the same storage contract runs against both backends, with S3 emulated
  in-process by moto, plus an end-to-end backfill into S3 and an integrity
  report against it.

What Step 2 did:
- `python -m ingestion.src.migrate --bucket <bucket> --expected-account-id <id>
  [--profile <p>] [--execute] [--report-file <path>]` runs a dry run by
  default. It refuses (exit 2) if the AWS account doesn't match, a run holds the
  lock, a referenced file is missing, or temp files are left over. With
  `--execute` it uploads each file write-once (`If-None-Match: *`, SHA-256
  checksum), then re-verifies every object's SHA-256 and the per-prefix counts.
  Only if every check passes does it upload a SQLite backup and a manifest per
  season. An object that already exists with different bytes is reported as a
  conflict and never overwritten. It never modifies anything local.
- Result: 776 files (20.2 MB) were uploaded and verified, with 0 conflicts:
  raw 445 (415 box scores and 30 discovery pages), normalized 323,
  quarantine 8. The manifest lists 323 published games, and the database backup
  is in `metadata_backups/`. `report --integrity` with `STORAGE_MODE=s3` shows
  0 missing files, identical to the local report.
- From now on EC2 is the only writer. Don't run ingestion from the laptop
  against either backend.

What Step 3 did (deployed through SSM `AWS-RunShellScript`, no SSH, no reboot):
- **Code:** tag `v0.3.0` is checked out (`--depth 1`) at
  `/opt/nba-platform/ingestion/releases/v0.3.0`, and it was verified to be
  commit `f9f875a`. The symlink `ingestion/current` points to it.
- **Image:** `nba-ingestion:v0.3.0` was built on the host and labelled with the
  version and commit. The image contains no `.env`.
- **Metadata:** the SQLite database was restored from the migration backup in
  `metadata_backups/`. Its SHA-256 matched the S3 checksum, it passed
  `integrity_check`, and it has 415 games, 323 of them published. It is at
  `/opt/nba-platform/data/ingestion/metadata/ingestion.db` (owned by `nba`,
  uid 10001, mode 0640) on the persistent data volume.
- **Settings:** `/opt/nba-platform/config/ingestion.env` (root:nba 0640)
  contains no secret values: `STORAGE_MODE=s3`, the bucket, the region and
  `BBS_SECRET_ID`. The container reads the key from Secrets Manager through the
  instance role.
- **Verified from inside the container:** the key loads from Secrets Manager
  (`ok_has_key`; the value was never printed), and `report --integrity`
  against S3 shows 0 missing files, identical to the laptop.
- **Pitfall:** Docker keeps the build-context file modes, and files copied in
  are owned by root. Sources must stay world-readable (`a+rX`), or the `app`
  user can't import them. The release folder is still protected by its
  parent, `/opt/nba-platform/ingestion` (0750).

Running a command on EC2 (as root through SSM; the container runs as uid 10001):

```bash
docker run --rm --env-file /opt/nba-platform/config/ingestion.env \
  -v /opt/nba-platform/data/ingestion:/app/data -v /opt/nba-platform/logs:/app/logs \
  nba-ingestion:v0.3.0 --mode discover --season 2026      # uses BBS requests
docker run --rm --env-file /opt/nba-platform/config/ingestion.env \
  -v /opt/nba-platform/data/ingestion:/app/data -v /opt/nba-platform/logs:/app/logs \
  --entrypoint python nba-ingestion:v0.3.0 -m ingestion.src.report --integrity
```

To deploy a new release, clone the new tag into `releases/<tag>`, verify the
commit, build `nba-ingestion:<tag>`, then switch `current`. Never replace the
database on the data volume.

What Step 4 did (the first runs on EC2, 2026-12-08, `v0.3.0`):
- `discover`: SUCCESS, 5 requests, 419 games (4 new since the laptop backfill;
  66 Pre Season, 353 Regular Season).
- `incremental` (window 2026-12-01 to 2026-12-07): **PARTIAL, exit 1, as
  expected**. It selected 56 games and used 61 requests:
  - 26 published games were rechecked and unchanged;
  - 26 games are still AWAITING_DATA, including the 4 new ones;
  - 4 games FAILED on points-mismatch validation. These are the same 4 that
    failed in the Phase 1 backfill, a known source data issue, and they are
    quarantined again.
- Each run wrote a manifest to `manifests/published_versions/` and a database
  backup to `metadata_backups/`.
- `report --integrity` against S3 afterwards: 0 missing; 419 raw, 323
  normalized, 40 discovery pages.
- Coverage: Regular Season 323/353 (91.5%), unchanged. Requests used today:
  66 of the 900 budget.
- Full run output is on the host:
  `/opt/nba-platform/logs/step4-{discover,incremental}-20261208T204033Z.out`.

### Scheduled daily ingestion (since 2026-12-08)

- **09:00 America/Chicago:** EventBridge Scheduler
  (`nba-analytics-platform-dev/nba-analytics-platform-dev-ingestion-start`)
  starts the instance. Its role, `…-dev-scheduler`, may only start instances
  tagged with this project and `dev`. The role and the schedule group are in
  `infrastructure/cicd`; the schedule is in `environments/dev`.
- **09:15 Chicago:** the systemd timer `nba-ingestion-daily.timer`
  (from `deploy/ec2/`) runs `incremental --season 2026` with the image in
  `/opt/nba-platform/config/deploy.env`, capped at 40 minutes.
  - Output goes to CloudWatch `/nba-analytics-platform/dev/ingestion`, stream
    `daily-<UTC stamp>`, and to `/opt/nba-platform/logs/daily-<stamp>.out`.
  - The Python app's own logs still go to `/opt/nba-platform/logs`.
- **Auto-stop:** the host powers off (EC2 "stopped") one minute after the run,
  whether it succeeded or failed, but **only** if all of these hold:
  - it booted after 09:00 today;
  - it has been up less than 30 minutes;
  - `/opt/nba-platform/config/hold-auto-stop` doesn't exist.

  If you are already working on the instance at 09:15, the run still happens
  and the instance stays up.
- **Operations:**

  | To… | Do this |
  |---|---|
  | Keep the instance up after the run | `sudo touch /opt/nba-platform/config/hold-auto-stop` (remove it afterwards) |
  | Pause the daily start | set `ingestion_schedule_enabled = false` (PR) |
  | Change the time | change `ingestion_schedule_expression` **and** `SCHEDULED_START` in `deploy.env` **and** the timer's `OnCalendar` |
  | Deploy a new release | build `nba-ingestion:<tag>` on the host and change `IMAGE` in `deploy.env` |
  | Run now | `sudo systemctl start nba-ingestion-daily.service` (doesn't stop a host that was already up) |
- **Order of applies:** changes to the scheduler role or the CI permissions go
  in `infrastructure/cicd`, which is applied by hand. Apply it **before** merging
  the PR that depends on it.
- **Verified 2026-12-08:**
  - IAM simulator: start allowed; stop and terminate denied.
  - An on-demand run through systemd finished PARTIAL (exit 1), as expected.
    The full log reached CloudWatch and contained no secrets. The hold file
    prevented a power-off.

## Phase 4: Snowflake load (complete, 2026-12-08)

Terraform for Snowflake lives in [infrastructure/snowflake](infrastructure/snowflake/README.md),
a root that a person applies (never CI). It uses the `admin` AWS profile and the
`NBA_TERRAFORM_SVC` key pair.
- A storage integration and IAM role give Snowflake read access to
  `normalized/` and `manifests/` only; `raw/` and `quarantine/` are refused by
  both the integration and IAM.
- `NBA.RAW` tables are loaded with `COPY INTO`, which keeps `METADATA$FILENAME`.
  `NBA.ANALYTICS.CURRENT_MANIFEST` picks the newest manifest, and only the
  versions it lists count (see the Snowflake publication contract below).
- Tasks: `LOAD_DAILY` (root, cron 09:45 America/Chicago) → `LOAD_MANIFESTS` →
  `EXPORT_LEADERBOARDS`. Reruns load 0 files.
- Verified: 323 games and 7,097 rows on 2026-12-08, the same as the S3 report;
  324 games after the 2026-12-09 run.

## Failure alerts (live, 2026-12-08)

Email through the SNS topic `nba-analytics-platform-dev-alerts`. A PARTIAL run
with the usual four failed games does **not** alert.

| Alarm or source | Fires when |
|---|---|
| `…-ingestion-run-failed` | a run ends with exit code 2, 3 or 4 |
| `…-ingestion-failed-games-above-4` | a run reports more than 4 failed games |
| `…-ingestion-run-missing` | no `run_completed` log line for 26 hours |
| Snowflake `NBA_TASK_ERRORS` integration | `LOAD_DAILY` or any child task fails |

The alarms use metric filters on the CloudWatch log group
`/nba-analytics-platform/dev/ingestion`. Because run-missing covers more than a
day, CloudWatch evaluates it only once an hour (at about :13), using data up to
the top of the hour. Its OK and ALARM changes can lag the run by up to an hour.

## dbt leaderboards (live, 2026-12-08)

dbt Core project in [transform/](transform/README.md). Everything is a view in
`NBA.STAGING` and `NBA.MARTS`, built as `NBA_TRANSFORMER` (user `NBA_DBT_SVC`).
CI runs `dbt parse` only.
- **Scope:** Regular Season only; suspected duplicate games are removed and team
  aliases are merged (seed `team_aliases`).
- **Appeared:** participation `PLAYED`, or `UNKNOWN` with minutes > 0.
- **Per-game boards:** a player qualifies with appearances in at least 70% of
  their team's games.
- **Ties:** like ESPN. Tied players share a rank, everyone tied at the cutoff is
  shown, and ties are ordered by name.
- `MARTS.LEADERBOARDS`: 7 stats × 4 periods. `MARTS.LEADERBOARDS_EXPORT`: the
  same data as one JSON document.
- An uncached read of `MARTS.LEADERBOARDS` takes about 19 s (stacked views over
  VARIANT). This is fine for one export a day; revisit before adding an API.

## Public JSON export and frontend (live, 2026-12-09)

- **Export:** after each load, `EXPORT_LEADERBOARDS` unloads the document to the
  public bucket as `v1/leaderboards.json` and `v1/archive/leaderboards_<data_through>.json`.
  It refuses to overwrite the latest file with an empty document, and records
  "exported leaderboards through <date>" in `TASK_HISTORY.RETURN_VALUE`.
- **CDN:** https://dx2ukvabsm3wd.cloudfront.net/v1/leaderboards.json, HTTPS only.
  The bucket is private and reachable only through CloudFront (origin access
  control). Cache: 5 minutes for the latest file, 1 day for the archive.
- **Frontend:** Vite, React and D3 in [frontend/](frontend/README.md), deployed by
  Vercel from `main`. Vercel skips the build when nothing under `frontend/`
  changed. CI (`.github/workflows/frontend.yml`) runs audit, lint, typecheck,
  tests and build.

**Checking a day's run:** the instance is stopped again; the stream
`daily-<UTC stamp>` in `/nba-analytics-platform/dev/ingestion` shows
`run_completed`; `TASK_HISTORY` shows the three tasks SUCCEEDED; and
`data_through` in the public JSON moved forward (when new games were published).

## Repository structure

```text
deploy/ec2/                EC2 systemd timer, run script and auto-stop
infrastructure/            Terraform: bootstrap, cicd, environments/dev, snowflake, modules
transform/                 dbt project (staging and marts views)
frontend/                  Vite + React + D3 site (Vercel)
.github/workflows/         Terraform, dbt, frontend and release workflows
ingestion/
├── src/
│   ├── config.py          settings: .env + environment, validated at startup
│   ├── exceptions.py      typed errors (fatal / budget / per-game)
│   ├── models.py          Pydantic source models, normalized schema, enums
│   ├── api_client.py      requests.Session client: auth, rate limit, budget, retries
│   ├── extract.py         discovery pagination, box-score fetch, game selection
│   ├── validate.py        schema vs. business-rule validation, reconciliation
│   ├── transform.py       one normalized record per (game_id, player_id)
│   ├── storage.py         Storage protocol + LocalStorage, hashing, atomic writes
│   ├── metadata.py        MetadataStore protocol + SQLite implementation
│   ├── logging_config.py  structured console + rotating JSON file logs, redaction
│   ├── timeutils.py       UTC / America-Chicago helpers
│   ├── main.py            CLI and importable orchestration (IngestionRunner)
│   └── report.py          read-only metadata inspection CLI
├── tests/                 unit tests (pytest + responses), fixtures/, integration/
├── requirements.txt       full dev environment (pinned)
├── requirements-runtime.txt  runtime-only deps (Docker image)
└── Dockerfile
pyproject.toml             pytest / coverage / ruff configuration
.dockerignore
```

## Local setup (Windows / PowerShell)

```powershell
cd C:\Users\mwalu\nba-analytics-platform
.\.venv\Scripts\Activate.ps1
python -m pip install -r ingestion/requirements.txt
python -m ingestion.src.main --help
```

Dependencies are pinned in the two requirements files. They were validated on
Python 3.12.3 and Windows 11. `tzdata` is required because Windows Python ships
without an IANA timezone database, and `zoneinfo("America/Chicago")` fails without it.

## Configuration

Settings come from the repository-root `.env`, merged with the process
environment. **Environment variables take precedence.** Loading `.env` does not
change `os.environ`. Every problem is reported at startup in one error message,
and the process exits with code 2. The API key never appears in `repr`, in logs
or in error messages.

| Variable | Default | Notes |
|---|---|---|
| `BBS_API_KEY` | — (required unless `BBS_SECRET_ID`) | Bearer token |
| `BBS_SECRET_ID` | | Secrets Manager secret holding `{"BBS_API_KEY": "..."}`; read at startup when `BBS_API_KEY` is unset |
| `NBA_SEASON` | — (required) | `2026` means the 2026–27 season |
| `BBS_BASE_URL` | `https://api.bigballsdata.com` | |
| `BBS_REQUESTS_PER_MINUTE` | 60 | 1–100 (server limit is 100) |
| `BBS_DAILY_REQUEST_LIMIT` / `BBS_DAILY_REQUEST_BUDGET` | 1000 / 900 | the budget must not exceed the limit |
| `BBS_TIMEOUT_SECONDS` | 30 | |
| `BBS_MAX_RETRIES` | 3 | retries after the first attempt |
| `BBS_BACKOFF_BASE_SECONDS` / `BBS_MAX_BACKOFF_SECONDS` | 2 / 120 | |
| `BBS_PAGE_SIZE` | 100 | max 100 |
| `BBS_INCLUDE_SPORT_PARAM` | true | sends `sport=basketball` |
| `NBA_LOOKBACK_DAYS` | 7 | incremental window |
| `BOX_SCORE_EXCLUDED_SEASON_TYPES` | empty | recommended `Pre Season` (set in `.env.example`); see Analytics scope decision |
| `RETRY_BASE_MINUTES` / `RETRY_MAX_HOURS` | 60 / 20 | retry schedule |
| `RUN_LOCK_STALE_MINUTES` | 120 | stale-lock takeover |
| `APP_TIMEZONE` | `America/Chicago` | |
| `LOG_LEVEL` | INFO | |
| `STORAGE_MODE` | local | `local` or `s3` |
| `LOCAL_DATA_DIR`, `NORMALIZED_DATA_DIR`, `QUARANTINE_DIR`, `METADATA_DB_PATH`, `LOG_DIR` | `data/raw`, `data/normalized`, `data/quarantine`, `data/metadata/ingestion.db`, `logs` | relative paths resolve from the repo root |
| `AWS_REGION`, `S3_BUCKET_NAME` | | required when `STORAGE_MODE=s3` |
| `WRITE_MANIFEST` | true | published-versions manifest after each run |
| `METADATA_BACKUP_ENABLED` | true for s3, false for local | SQLite backup to `metadata_backups/` after each run |

See `.env.example`. Local runs need no AWS credentials; S3 mode and `BBS_SECRET_ID` use the default AWS credential chain (the instance profile on EC2).

## BBS API endpoints (schema verified with live requests on 2026-12-06)

| Endpoint | Use |
|---|---|
| `GET /v1/matches?sport=basketball&league=nba&season=2026&status=finished&limit=100&offset=N` | discovery |
| `GET /v1/nba/games/{game_id}/box` | player box scores |
| `GET /v1/nba/leaders?stat=…` | not used (future dbt validation) |
| `GET /v1/nba/games` | **deprecated** (sunset 2027-04-01), not used |

Verified behavior:

- **Matches.** `pagination = {total, limit, offset}`. `limit=100` is honored.
  Offsets advance with no overlap, and the list is ordered newest first. Each match
  has `id` (canonical UUID, equal to `match_id`), `season` (int), `season_type`,
  `game_date` (NBA-local date), `kickoff_utc`, `status`, `home`/`away`
  (`id`, `name`, `short_name`) and `score.home`/`score.away`. **Scores are numeric
  strings** such as `"112"`. `archive_stats.{home,away}` holds team totals (`ast`,
  `stl`, `blk`, `fg3m`, `reb`, `tov`, …) and is null for the most recent games.
- **`sport=basketball`** returns the same total with or without the parameter.
- **Date filtering.** `date=2026-12-03` returned games with `game_date` 2026-12-02;
  it appears to filter on the UTC kickoff date. Server-side date filtering is
  therefore **not used**. The incremental window is applied locally on `game_date`.
- **`/v1/matches/{id}`** exists but returns a different shape: no `season`,
  `game_date` or `season_type`, and integer scores. It is not used. Single-game
  mode reads stored metadata, or else paginates discovery until it finds the game.
- **Box score.** Rows sit in `data.home[]` and `data.away[]`, and percentages are
  numeric strings (`"0.4762"`). `meta` holds `box_available`, `players_returned`,
  `players_unassigned`, `box_first_written_at`, `box_last_updated_at` and
  `box_rows_revised`. A finished game can return `box_available: false` with
  empty arrays.
- Response headers include `X-RateLimit-Limit/-Remaining/-Reset/-Limit-Minute/-Limit-Day`
  and `X-Request-Id`. `X-RateLimit-Remaining` is a **per-minute** count. No
  daily-remaining header was observed.

## CLI execution modes

```powershell
python -m ingestion.src.main --mode backfill     --season 2026 [--max-games N] [--force-refresh] [--dry-run]
python -m ingestion.src.main --mode incremental  --season 2026 --lookback-days 7 [--as-of-date YYYY-MM-DD] [--max-games N]
python -m ingestion.src.main --mode single-game  --game-id 03b3ec17-146c-4bf0-923a-202bc8153ce6 [--force-refresh]
python -m ingestion.src.main --mode retry-failed --season 2026 [--max-games N] [--force-refresh]
python -m ingestion.src.main --mode discover     --season 2026
```

| Mode | Discovery | Selected games |
|---|---|---|
| `backfill` | full season | games not yet SUCCESS: PENDING, plus FAILED/AWAITING_DATA when due. Oldest first. Resumable |
| `incremental` | full season | **window**: every game with `game_date` in the `N` dates before the as-of date (Chicago), SUCCESS games included so corrections are caught. **Plus**: due FAILED/AWAITING_DATA games and PENDING games before the window |
| `single-game` | only if the game is not stored | that game, always |
| `retry-failed` | none (uses stored metadata) | FAILED + AWAITING_DATA games that are due |
| `discover` | full season | none. Prints counts, date range and season types |

Games whose `season_type` is in `BOX_SCORE_EXCLUDED_SEASON_TYPES` are removed from
the selection in `backfill`, `incremental` and `retry-failed`; discovery still
stores them.

| Option | Behavior |
|---|---|
| `--season` | defaults to `NBA_SEASON` |
| `--max-games N` | caps the games selected for box-score extraction (after ordering). Not valid with discover or single-game |
| `--dry-run` | discovers and plans, then prints the planned games. **No box-score requests and no ingestion data written.** No raw pages, metadata rows or run history. Discovery requests are still counted in the persistent API usage counter |
| `--force-refresh` | backfill: re-extracts every game, including SUCCESS. incremental/retry-failed: ignores retry schedules. single-game: re-discovers metadata and re-normalizes. Not valid with discover |
| `--as-of-date` | incremental only. Execution date for reproducible windows (default: today in America/Chicago) |
| `--lookback-days` | incremental only |
| `--log-level` | overrides `LOG_LEVEL` |

**Exit codes:** `0` success (games still awaiting data are reported but do not
fail the run) · `1` partial, meaning some games FAILED or discovery could not
complete · `2` fatal: bad arguments, bad configuration, or HTTP 401/403 ·
`3` API budget or quota exhausted, with remaining work kept for the next run ·
`4` another run holds the lock.

**Airflow integration (later):** call `ingestion.src.main.run_ingestion(settings, RunOptions(...))`.
It returns a `RunSummary` with `.status`, `.exit_code` and its counters.

## Data quality rules

Source schema validation and business rules are separate. Every finding has a
stable `code` and is either an **error**, which blocks publication, or a
**warning**, which is only recorded.

**Game level (discovery).** These are errors: an unsafe or missing `id`, an
invalid `game_date`, a season mismatch, a status other than `finished`, the same
team on both sides, and schema/type errors (`season` must be an int; scores must
be ints or numeric strings). These are warnings: a missing final score,
`match_id ≠ id`, and a missing `season_type` (recorded as `unknown`). IDs are
deduplicated. A duplicate whose content differs from the first copy is reported
as a conflict.

**Box score level.** These are errors:

- envelope schema problems
- `box_available=false` with player rows present
- an empty team array when `box_available=true`
- a missing or invalid `player_id` or name
- a missing or null required stat (`points`, `rebounds`, `assists`, `steals`,
  `blocks`, `turnovers`, `three_pointers_made`)
- a non-integer counting stat (no coercion: `"6"` is rejected)
- a negative counting stat (`plus_minus` may be negative)
- duplicate player IDs, or a player on both teams
- makes greater than attempts, or 3PM greater than FGM
- a percentage that is not numeric or falls outside [0, 1]
- a `players_returned` mismatch, or `players_unassigned > 0`
- **points reconciliation**: the sum of home players' points must equal the final
  home score, and likewise for away. Arrays are never swapped to make totals match

These are warnings: `archive_stats` team-total mismatches for assists, steals,
blocks and 3PM (rebounds and turnovers are not reconciled because team-level
semantics are unverified), OREB + DREB ≠ REB, 2·FGM + 3PM + FTM ≠ PTS, missing
`seconds_played` (participation `UNKNOWN`), and zero seconds with nonzero stats.

**Participation:** `PLAYED` when `seconds_played > 0`, `DID_NOT_PLAY` when it is
`0`, and `UNKNOWN` when it is null. A missing value is never treated as zero.
Zero-point and zero-second rows are kept.

## Retry and rate-limit behavior

- Every HTTP attempt, retries included, first reserves one unit of the
  **persistent daily budget**. This is a SQLite counter per UTC date, updated
  atomically with `BEGIN IMMEDIATE`, so separate runs and processes share it. The
  attempt then waits on a **60/minute sliding-window** limiter. If the server
  reports `X-RateLimit-Remaining: 0`, the client waits for `X-RateLimit-Reset`.
- Retried: timeouts, connection errors, 408, 429, 500, 502, 503 and 504. Up to 3
  retries with exponential backoff (`base·2^(n-1)`, capped at 120 s, equal
  jitter). `Retry-After` is honored as seconds or as an HTTP date.
- Not retried: 400 (fails the request), 401/403 (stops the run, exit 2), 404 (game
  recorded FAILED and rescheduled), and invalid JSON (source response error).
- A 429 is treated as **daily quota exhaustion**, which stops the run and keeps
  its work for exit 3, in two cases. The first is when the body mentions
  daily/quota or a daily-remaining header reads `0`. The second is when
  `Retry-After` exceeds `BBS_MAX_BACKOFF_SECONDS`. Every other 429 is retried.
- Responses carrying `Deprecation`, `Sunset` or `Link: rel="successor-version"`
  headers log a warning.
- **Limitation:** the local counter only sees this application's requests. Calls
  made with the same key elsewhere (curl, Postman, live tests that use a temporary
  database) are invisible to it. Keep the budget below the server limit, which the
  default of 900 vs. 1000 does.

## Local storage

```text
data/raw/matches/season=2026/extraction_date=YYYY-MM-DD/run_id=<uuid>/page_0000.json   (one file per discovery page)
data/raw/box_scores/season=2026/game_date=D/game_id=G/payload_<sha256>.json            (one file per distinct payload)
data/normalized/player_game_stats/season=2026/game_date=D/game_id=G/version_<sha256>.jsonl
data/quarantine/season=2026/game_date=D/game_id=G/run_id=R/{response.json,validation_errors.json}
data/metadata/ingestion.db
logs/ingestion.log  (JSON lines, rotated at 5 MB × 5)
```

- **Raw payloads** are stored exactly as received, including unavailable and
  invalid responses. `extraction_date` is the UTC date.
- **Content hash** (`payload_<sha256>`): SHA-256 of canonical JSON (sorted keys)
  built from all of `data` (player rows sorted by `player_id`) and all of `meta`
  **except** `box_first_written_at`, `box_last_updated_at` and `box_rows_revised`.
  Run IDs, extraction times and request IDs are never in the payload. An identical
  payload is never written twice, and a corrected payload becomes a new file.
- **Normalized version hash** (`version_<sha256>`): SHA-256 of the normalized rows
  without `extracted_at` and `ingestion_run_id`.
- All writes are **atomic**: a same-directory temp file, then fsync, then
  `os.replace`. Content-addressed files are never overwritten. When the same name
  appears again, its hash is re-verified, and a mismatch raises an integrity error.
  An interrupted write can leave a hidden `.*.tmp` file. Such files are never read
  and are reported as `orphaned_temp_files` at startup.

### Normalized schema (`schema_version = "1"`)

One JSON object per line, with logical key `(game_id, player_id)`:
`game_id, player_id, player_name, game_date, season, season_type, team_id, team_name,
team_abbreviation, opponent_team_id, opponent_team_name, opponent_team_abbreviation,
is_home, game_status, starter, minutes, seconds_played, participation_status, points,
rebounds, offensive_rebounds, defensive_rebounds, assists, steals, blocks, turnovers,
fouls, plus_minus, field_goals_made, field_goals_attempted, field_goal_pct,
three_pointers_made, three_pointers_attempted, three_point_pct, free_throws_made,
free_throws_attempted, free_throw_pct, source_first_written_at, source_last_updated_at,
extracted_at, ingestion_run_id, schema_version`.

IDs are strings, percentages are floats (null stays null), and timestamps are UTC
ISO 8601 with a `Z` suffix. The team comes only from the game's home/away array,
never from roster data.

### How downstream consumers avoid double counting

A game can have several immutable normalized versions after corrections.
**Load only the version that the metadata currently publishes for each game:**
`games.normalized_file_path`, or `game_versions` filtered to the row matching
`games.latest_content_hash`. `python -m ingestion.src.report --latest-versions`
prints this list. In Snowflake, load every version and keep the rows whose
`(game_id, version hash)` matches the ingestion log. A per-game
`QUALIFY ROW_NUMBER() OVER (PARTITION BY game_id ORDER BY published_at DESC) = 1`
over the version log gives the same result.

## SQLite metadata design

| Table | Purpose |
|---|---|
| `games` | One row per `game_id`: discovery metadata, `status` (outcome of the **latest attempt**: PENDING/PROCESSING/SUCCESS/AWAITING_DATA/FAILED), `attempt_count`, expected points, retry schedule, `last_error`, and the **latest published version** (`latest_content_hash`, `raw_file_path`, `normalized_file_path`, `published_at`) |
| `game_versions` | every published version per game |
| `game_attempts` | every attempt: outcome NEW/UPDATED/UNCHANGED/AWAITING_DATA/FAILED/SKIPPED/INTERRUPTED, request id, error, quarantine path |
| `ingestion_runs` | run history and counters |
| `api_usage` | requests per UTC date |
| `run_lock` | prevents concurrent runs; heartbeat per game; a lock older than 2 h is taken over |

A failed or unavailable refresh changes `status` but **never clears the published
version**. Metadata is written in transactions, which roll back on error. The
`MetadataStore` protocol is the seam where a Snowflake implementation
(`METADATA.NBA_GAME_INGESTION_LOG`) will plug in.

**Files and SQLite are not one distributed transaction.** Files are written
first, and they are immutable and content-addressed. Metadata is written second.
If the process dies in between, the game stays `PROCESSING`. The next run, which
holds the lock, marks it `FAILED` and retryable now (attempt `INTERRUPTED`), and
the retry reuses the files already written. At startup, every published file is
also checked for existence. A missing one is flagged for re-extraction.

## Idempotency, late data and corrections

- Re-running any mode produces no duplicate logical rows. Unchanged payloads give
  outcome `UNCHANGED`, with no new raw or normalized files.
- **Late data:** `box_available=false` → `AWAITING_DATA` with `next_retry_at`
  (60 min · 2^(n-1), capped at 20 h, so at most about one retry per daily run).
  No players are invented and nothing is set to zero. Unresolved games outside the
  window are still retried by incremental runs and by `retry-failed`. The 7-day
  window is a design choice, not a verified maximum source delay. In manual
  testing, a Dec 3 game first appeared on Dec 5.
- **Corrections:** incremental runs re-check every SUCCESS game in the window. A
  different content hash produces a new raw version and a new normalized version,
  outcome `UPDATED`, and a `source_correction_detected` warning. Previous versions
  stay. If only `box_last_updated_at` changes and the content does not, the event
  is logged without creating a version. A change to a game's final score during
  discovery moves a SUCCESS game back to PENDING for revalidation.
- Older games can be refreshed manually with `--mode single-game --game-id … --force-refresh`
  or `--mode backfill --force-refresh`.

### Retry schedule summary

| Situation | Next attempt |
|---|---|
| `AWAITING_DATA` or `FAILED` (incl. data-quality failures) | `60 min × 2^(attempt−1)`, capped at 20 h (`RETRY_BASE_MINUTES`, `RETRY_MAX_HOURS`) |
| interrupted (`PROCESSING` found by the next run) | immediately |
| game in an excluded season type | never, while excluded |
| `--force-refresh` | ignores the schedule |

Data-quality failures are retried because the source may correct the payload;
validation is never relaxed to make a game pass. A failed refresh of a game that
already has a published version keeps that version.

## Tests

```powershell
python -m ruff check ingestion
python -m ruff format --check ingestion
python -m pytest ingestion/tests -m "not integration" -v
python -m pytest ingestion/tests -m "not integration" --cov=ingestion.src --cov-report=term-missing --cov-report=html --cov-fail-under=85
```

Unit tests use `responses`, temporary directories and SQLite databases, and fake
clocks and sleeps. They never use the network, real credentials or AWS. Fixtures
in `ingestion/tests/fixtures/` are **synthetic** (see the README there).

**Live tests (opt-in, about 18 requests):**
`python -m pytest ingestion/tests/integration -m integration -v -s`.
They write only to pytest temp directories and skip when no `BBS_API_KEY` is
available. Their requests use a temporary database, so they are **not** counted
in `data/metadata/ingestion.db`.

## Inspecting results

The report CLI opens SQLite **read-only** (`mode=ro`), makes **no API requests**,
does not need `BBS_API_KEY`, and never writes or deletes files.

```powershell
python -m ingestion.src.report                       # overview: statuses, API usage + remaining budget, coverage table, unresolved games, recent runs
python -m ingestion.src.report --coverage            # coverage by season type, timelines, suspected duplicates
python -m ingestion.src.report --daily-coverage      # per game_date: discovered / eligible / published / missing
python -m ingestion.src.report --failures            # unresolved games by category, points-mismatch detail, retry due / not yet due
python -m ingestion.src.report --integrity           # missing referenced files, unreferenced files, temp files (exit 1 if files are missing)
python -m ingestion.src.report --game-id 03b3ec17-146c-4bf0-923a-202bc8153ce6
python -m ingestion.src.report --latest-versions     # current published file per game
python -m ingestion.src.report --coverage --excluded-season-types=     # what-if: no exclusions
python -m ingestion.src.report --db C:\path\to\copy.db --season 2026
Get-ChildItem data/raw, data/normalized, data/quarantine, data/metadata, logs -Recurse -File
Get-Content logs/ingestion.log -Tail 20
Get-Content (python -m ingestion.src.report --latest-versions | Select-Object -First 1).Split("`t")[3] -TotalCount 1
```

### Coverage definitions

| Term | Meaning |
|---|---|
| Discovered | game stored from `/v1/matches` (status finished) |
| Excluded | season type is in `BOX_SCORE_EXCLUDED_SEASON_TYPES` (derived from config, not stored) |
| Eligible | discovered and not excluded |
| Published | has a published normalized version (`normalized_file_path` and `latest_content_hash` set), regardless of the latest attempt's status |
| Unpublished | eligible and not published |
| Awaiting / Failed / Pending | latest-attempt status of eligible games (`AWAITING_DATA` / `FAILED` / `PENDING` or `PROCESSING`) |
| **Coverage %** | published eligible games ÷ eligible games |
| Latest fully published date | latest `game_date` on which every eligible game is published |
| Complete through | last date before the first date with an unpublished eligible game |

Status columns count eligible games only, so an excluded game never lowers
coverage. A game can be published **and** have a failed latest attempt (a
failed refresh); it counts as published and is listed separately.

**Suspected duplicates** are listed but never filtered: two games with the same
`game_date`, kickoff, home score and away score that share at least one team ID.
The source contains a second Portland team entity ("Portland Trailblazers"), so
some games appear twice under different IDs.

## Docker

```powershell
docker build -f ingestion/Dockerfile -t nba-ingestion:local .
docker run --rm --env-file .env -v "${PWD}/data:/app/data" -v "${PWD}/logs:/app/logs" nba-ingestion:local --mode discover --season 2026
```

The image uses `python:3.12-slim`, runs as non-root user `app` (uid 10001) and
installs only runtime dependencies. `.env` is excluded by `.dockerignore` and is
never copied into the image; credentials are passed at runtime with `--env-file`
or `-e`.

**Persistent storage.** Everything stateful lives under the mounted `/app/data`
(raw, normalized, quarantine, `metadata/ingestion.db`) and `/app/logs`. Stored
locations are relative POSIX paths (`data/normalized/...`), so a database written
on Windows is readable in the container and vice versa. Without the mounts all
state is lost when the container exits.

```powershell
# read-only reports from the container (no API key needed)
docker run --rm -v "${PWD}/data:/app/data" --entrypoint python nba-ingestion:local -m ingestion.src.report --coverage
```

**Validated at closeout (Docker 28.3.2, image built from this repo):** runs as
uid 10001; the image contains only `ingestion/src` and runtime packages (no
`.env`, database, tests or data); logs go to stdout/stderr and the mounted log
file; no API key or `Authorization` header appeared in container output; exit
codes 0/1/2/3/4 were each reproduced against a local mock API; SQLite state
persisted across containers. These tests used a mock server and temporary data,
not the live API or the primary database. In a container the run lock's PID is
always 1; a killed container's lock is taken over after `RUN_LOCK_STALE_MINUTES`.

## Troubleshooting

| Symptom | Cause / fix |
|---|---|
| `ZoneInfoNotFoundError: America/Chicago` | `pip install -r ingestion/requirements.txt` (installs `tzdata`) |
| exit 2, "Configuration error" | read the listed variables; check `.env` |
| exit 2, "Authentication failed (HTTP 401)" | invalid or expired `BBS_API_KEY` |
| exit 3 | the daily budget was used; rerun after midnight UTC. Pending games resume automatically |
| exit 4 | another run is in progress. A crashed run's lock expires after `RUN_LOCK_STALE_MINUTES` |
| a game stays AWAITING_DATA | the source has no box score yet. Check `report --game-id`. Preseason games may never get one |
| a game is FAILED with `DataQualityError` | see `data/quarantine/.../validation_errors.json`. The previous published version is kept |

## Known source limitations

- **Endpoint counts differ.** In earlier manual testing, the matches endpoint
  reported 411 completed games and the legacy `/v1/nba/games` endpoint reported
  327. On 2026-12-06 the matches endpoint reported **414 = 348 "Regular Season"
  + 66 "Pre Season"**. The preseason games probably account for most of the gap,
  but this is not proven. Coverage and update timing may also differ. After the
  backfill, Regular Season box-score coverage is 92.5 % (323/349); the remaining
  games are awaiting data, failed validation or are suspected duplicates.
- **Preseason box scores.** All 66 preseason games returned `box_available=false`
  during the backfill. They are excluded (see Analytics scope decision).
- **Duplicate team entity.** The source has both "Portland Trail Blazers" and
  "Portland Trailblazers" with different team IDs, plus abbreviation variants
  (GS/GSW, SA/SAS, UTAH/UTA, WSH/WAS). At closeout, 13 groups of suspected
  duplicate games existed; 11 unpublished games duplicate an already published
  game. Ingestion does not merge or drop them. If the source later publishes box
  scores for both copies, players would be double counted, so dbt must
  deduplicate (see the Snowflake contract below).
- **Mislabeled season type.** One game dated 2026-10-16 is labeled "Regular
  Season" but duplicates a preseason game. The label is stored as received.
- **Points mismatches.** Four Regular Season games fail points reconciliation:
  player points and `archive_stats` agree with each other but differ from the
  final score by 1–3 points on one side. Swapping home and away does not fix any
  of them. They stay FAILED and are retried on schedule; no statistics are
  invented and no teams are swapped.
- **Missing `seconds_played`.** Some payloads omit `seconds_played` for every
  player; participation is then `UNKNOWN`, never `DID_NOT_PLAY`.
- **Recent games** usually show `box_available=false` for one to two days.
- `/v1/matches` is offset-paginated and newest first. Games added during a walk
  cause duplicates (deduplicated) rather than gaps. A changing `total` is logged.
- API terms, quotas, endpoint availability and response schemas may change. The
  legacy endpoint is already deprecated.

## Architecture seams (implemented)

**`Storage` protocol** (`ingestion/src/storage.py`), implemented by
`LocalStorage(raw_dir, normalized_dir, quarantine_dir, project_root)`:

```python
write_matches_page(season, extraction_date, run_id, offset, payload) -> StoredObject
write_box_score_raw(season, game_date, game_id, content_hash, payload) -> StoredObject
write_normalized(season, game_date, game_id, normalized_hash, records) -> StoredObject
write_quarantine(season, game_date, game_id, run_id, response, diagnostics) -> StoredObject
exists(location) -> bool
```

- Keys are generated from season, date, game ID and content hash only (layout in
  Local storage). IDs that fail `SAFE_ID_RE` become `unknown-<hash>`.
- `StoredObject.location` is stored in metadata as a **project-relative POSIX
  path** (`location_for`). If a data directory is configured outside the project
  root, an absolute path is stored instead; keep data under the root for
  portability.
- Existence checks go through `exists(location)`: at startup for every published
  file, and before reusing a content-addressed file.

**`MetadataStore` protocol** (`ingestion/src/metadata.py`), implemented by
`SQLiteMetadataStore`: run lock, discovery upsert, `mark_processing`,
`record_success` / `record_unchanged` / `record_awaiting_data` /
`record_failure`, interruption recovery, run history and the daily API counter.
**Publication** happens only in `record_success`, which in one transaction sets
the game's `latest_content_hash`, `raw_file_path`, `normalized_file_path`,
`published_at` and appends a `game_versions` row. Files are always written first.

## Planned (not implemented in Phase 1)

### S3 migration approach

1. *(Done in Phase 3 Step 1.)* Implement `S3Storage` with the same protocol and keys, with the prefixes
   `raw/…`, `normalized/…`, `quarantine/…` replacing `data/raw/…` etc. Write
   with `If-None-Match: *` (or a head-then-put) so content-addressed objects are
   never overwritten; `exists()` becomes `HeadObject`.
2. Select it with `STORAGE_MODE=s3`, `S3_BUCKET_NAME`, `AWS_REGION`.
3. *(Done in Phase 3 Step 2 with `ingestion.src.migrate`, not `aws s3 sync`.)* Migrate history by copying `data/raw`, `data/normalized` and
   `data/quarantine` to the same-named prefixes, keeping their keys
   (`aws s3 sync data/raw s3://<bucket>/raw`, and so on). Keep the stored
   `data/…` locations in metadata and strip the `data/` prefix inside
   `S3Storage`; do not rewrite history. SQLite goes to the EC2 data volume via
   `metadata_backups/`, not as a data prefix. Verify with `report --integrity`
   adapted to S3. Nothing is deleted locally. Full steps:
   [infrastructure/README.md › Phase 3 handoff](infrastructure/README.md#phase-3-handoff-s3-storage-adapter).
4. Metadata stays in SQLite (on the EC2 volume, backed up to S3) until a
   Snowflake `MetadataStore` exists. Windows coupling is limited to the dev
   environment; paths in metadata are already POSIX.

### Snowflake publication contract (manifest implemented in Phase 3)

Downstream loads must use the **published version manifest**, never "all files
in the prefix". One row per game, the currently published version:

| Field | Source |
|---|---|
| `game_id`, `season`, `season_type`, `game_date` | `games` |
| `content_hash` | `games.latest_content_hash` (raw payload content hash) |
| `normalized_hash` | `games.normalized_hash` (normalized version hash) |
| `normalized_key`, `raw_key` | S3 keys: `games.normalized_file_path` / `games.raw_file_path` without `data/` |
| `published_at` | `games.published_at` |
| `publication_revision` | rank of the version in `game_versions` ordered by `published_at` |
| `player_count` | rows in the normalized file |
| `schema_version` | `"1"` |
| `manifest_generated_at`, `ingestion_run_id` | manifest writer |

Written as `manifests/published_versions/season=2026/manifest_<UTC>_<run8>.jsonl`
after each non-dry run. Snowflake loads all normalized files with `COPY INTO`
(keeping `METADATA$FILENAME`) and joins to the latest manifest on
`normalized_key` = the loaded file's key. The normalized records themselves
carry no hash. dbt then filters `season_type = 'Regular Season'`,
deduplicates suspected duplicate games, applies participation rules for per-game
averages and checks against `/v1/nba/leaders`. Corrections create a new manifest
row; old versions remain loadable for audit.

### Other phases

Terraform, the React/D3 frontend and CI/CD are done (see above). Still planned,
toward the Target design:
- **Snowflake `MetadataStore`:** `METADATA.NBA_GAME_INGESTION_LOG`.
- **Airflow:** call `run_ingestion()` daily at 05:00 America/Chicago, branching on
  `exit_code` (1 → alert, 3 → retry tomorrow, 4 → skip).
- **FastAPI** in front of Snowflake, replacing the static JSON file. dbt models
  would likely become tables or dynamic tables first.
