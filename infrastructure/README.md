# NBA Analytics Platform: AWS infrastructure (Phase 2)

Terraform for a small, secure, cost-capped AWS footprint in **us-east-2** (`dev`).
It will host the Phase 1 ingestion container, and later Airflow, without NAT
gateways, load balancers, SSH or long-lived CI keys.

> **Status (2026-12-07):** bootstrap, cicd and dev are **applied** in account
> 194722411070 (us-east-2). Smoke test: 72 pass, 0 fail. Pending: the BBS secret
> value, the reboot persistence test (needs approval), the Session Manager plugin
> locally, the GitHub repository settings and the cost allocation tag activation.

There are three Terraform roots, applied in this order:

| Root | State | Applied by | Contains |
|---|---|---|---|
| `bootstrap/` | local file (back it up) | you, once | Terraform state bucket |
| `cicd/` | S3 `nba-analytics-platform/cicd/terraform.tfstate` | you (admin SSO profile) | GitHub OIDC provider, plan + apply roles, runtime permissions boundary, account S3 public-access block |
| `environments/dev/` | S3 `nba-analytics-platform/dev/terraform.tfstate` | you for the first apply, then GitHub Actions | everything else |

CI never manages its own roles: the `cicd` root is outside the workflow, so a
pull request cannot widen the permissions it runs with.

## Architecture

```mermaid
flowchart LR
  subgraph gh[GitHub]
    GHA[GitHub Actions<br/>environment: dev]
  end
  subgraph aws[AWS account · us-east-2]
    subgraph vpc[VPC 10.20.0.0/16]
      subgraph pub[Public subnet 10.20.1.0/24 · 1 AZ]
        EC2[EC2 t3.medium · AL2023<br/>Docker + Compose · SSM agent<br/>IMDSv2 only · no inbound]
        EBS[(EBS gp3 15 GiB<br/>/opt/nba-platform/data<br/>persistent, encrypted)]
      end
      IGW[Internet gateway]
      S3EP[S3 gateway endpoint<br/>free]
    end
    DATA[(S3 app data bucket<br/>raw/ normalized/ quarantine/<br/>manifests/ metadata_backups/)]
    STATE[(S3 Terraform state<br/>native lock file)]
    SM[Secrets Manager<br/>nba-analytics-platform/dev/bbs-api]
    CW[CloudWatch Logs<br/>ingestion · airflow · bootstrap<br/>7-day retention]
    BUD[AWS Budget $50<br/>alerts 25/40/50 + forecast]
    SSM[Systems Manager<br/>Session Manager]
    OIDC[IAM OIDC provider<br/>token.actions.githubusercontent.com]
  end
  BBS[BBS API]
  SNOW[Snowflake · Phase 4]
  EC2 --- EBS
  EC2 -- HTTPS 443 out --> IGW --> BBS
  EC2 -- runtime role --> S3EP --> DATA
  EC2 -- runtime role --> SM
  EC2 -- runtime role --> CW
  EC2 <-. agent, outbound .-> SSM
  GHA -- AssumeRoleWithWebIdentity --> OIDC
  OIDC -- PR: plan role (read-only) --> STATE
  OIDC -- main: apply role (scoped, guardrails) --> STATE
  DATA -. future read-only role .-> SNOW
```

## Layout and module responsibilities

```text
infrastructure/
├── bootstrap/            state bucket (local state; see bootstrap/README.md)
├── cicd/                 GitHub OIDC + CI roles + runtime boundary (human-applied)
├── modules/
│   ├── naming/           shared resource names (no resources)
│   ├── runtime_boundary/ permissions boundary required on the EC2 runtime role
│   ├── networking/       VPC, public subnet, IGW, route table, S3 gateway endpoint,
│   │                     app security group (no ingress, egress 443), locked-down default SG
│   ├── s3/               app data bucket: private, versioned, SSE-S3, HTTPS-only, lifecycle
│   ├── iam/              EC2 runtime role + instance profile (SSM core, scoped S3/secret/logs)
│   ├── ec2/              AL2023 instance, separate persistent data volume, bootstrap template
│   ├── secrets/          BBS API secret container (no value)
│   ├── monitoring/       CloudWatch log groups with retention
│   ├── budget/           monthly cost budget + email alerts
│   └── github_oidc/      GitHub OIDC provider (or reuse) + plan role + apply role + policies
├── environments/dev/     root module wiring the modules; remote S3 backend
└── scripts/              validate.ps1 · bootstrap.ps1 · plan.ps1 · smoke-test.ps1
.github/workflows/terraform-dev.yml   PR → plan, merge to main → apply (dev only)
```

Each resource module has `main.tf`, `variables.tf`, `outputs.tf` and
`versions.tf`. Every module except `naming`, `secrets` and `monitoring` also has
offline `tests/*.tftest.hcl`; those three are trivial and checked with `validate`.

**Versions:** Terraform `>= 1.11, < 2.0` (validated with 1.12.2) and AWS provider
`~> 6.0`, locked at **6.75.0** in `.terraform.lock.hcl` with hashes for
windows_amd64, linux_amd64 and darwin_arm64. Native S3 state locking needs
Terraform ≥ 1.11. `override_during` in tests needs ≥ 1.11.

## AWS resource inventory (dev)

| Resource | Name / detail | Monthly cost driver |
|---|---|---|
| S3 bucket (bootstrap) | `nba-analytics-platform-tfstate-<acct>-us-east-2` | KB of state |
| VPC, subnet, IGW, route table, default-SG lockdown | `nba-analytics-platform-dev-*` | free |
| S3 gateway endpoint | `com.amazonaws.us-east-2.s3` | free |
| Security group + 1 egress rule | tcp/443 → 0.0.0.0/0; **no ingress** | free |
| EC2 instance | t3.medium, AL2023 x86_64, standard credits, public IPv4 | instance-hours, IPv4 |
| EBS root | 15 GiB gp3, encrypted, deleted with the instance | GB-month |
| EBS data volume + attachment | 15 GiB gp3, encrypted, `prevent_destroy`, final snapshot | GB-month |
| IAM role + instance profile + inline policy | `…-ec2-runtime` + `AmazonSSMManagedInstanceCore`, permissions boundary `…-ec2-runtime-boundary` | free |
| S3 bucket (data) | `nba-analytics-data-<acct>-dev` + policy, PAB, versioning, SSE, lifecycle | GB-month, requests |
| Secrets Manager secret | `nba-analytics-platform/dev/bbs-api` (container only) | $0.40 |
| CloudWatch log groups ×3 | `/nba-analytics-platform/dev/{ingestion,airflow,bootstrap}`, 7 days | GB ingested |
| AWS Budget | `nba-analytics-platform-dev-monthly-cost` | free (no actions) |
| *cicd root:* IAM OIDC provider (account-level) | `token.actions.githubusercontent.com` | free |
| *cicd root:* IAM roles ×2 + managed policies ×4 + attachments ×6 | `…-github-plan`, `…-github-apply`, `…-tf-{read,guardrails,apply-core,apply-ec2}` | free |
| *cicd root:* runtime permissions boundary | `…-ec2-runtime-boundary` | free |
| *cicd root:* account S3 public access block | all four settings on | free |

`plan.ps1` and `bootstrap.ps1` print the exact counts for each root.
Not provisioned: NAT gateway, load balancers, Elastic IP, RDS, MWAA, ECS/Fargate,
interface endpoints, customer-managed KMS keys, DynamoDB, dashboards.

**Tagging.** Provider `default_tags` apply `Project`, `Environment`, `ManagedBy`
and `Owner` to every taggable resource, plus a component `Name` tag. Exceptions:
- the route, route-table association and volume attachment cannot be tagged;
- the root EBS volume gets its tags through `root_block_device.tags`;
- the bootstrap state bucket uses `Environment=shared`.

To see project costs in Cost Explorer, activate `Project` as a cost allocation
tag (Billing → Cost allocation tags → select `Project` → Activate). It can take
up to 24 hours to appear.

## Networking

- **Public subnet, no inbound access.** The instance gets an auto-assigned
  public IPv4 address (`associate_public_ip_address = true`), so it reaches the
  internet through the internet gateway with no NAT gateway, which would cost
  about $32 a month plus data charges. The security group has **zero ingress
  rules**, so nothing on the internet can open a connection to it: no SSH, no
  Airflow UI, no database ports.
- **Egress: TCP 443 only.** That covers the BBS API, Snowflake, Docker Hub and
  public ECR, GitHub (the Compose download), Amazon Linux `dnf` repositories, SSM
  and every AWS API. DNS (the VPC resolver) and NTP (Amazon Time Sync at
  169.254.169.123) are not filtered by security groups. If something later needs
  port 80 (for example plain-HTTP OCSP), add it to `egress_tcp_ports` and note
  why.
- The VPC's **default security group** is emptied, so nothing can use it by
  accident.
- The **S3 gateway endpoint** is free and keeps S3 traffic on the AWS network.
- The public IP changes on every stop/start. Nothing depends on it, so no Elastic
  IP is needed (an Elastic IP is also billed while the instance is stopped).

## S3 application data bucket

`nba-analytics-data-<account-id>-dev` has all public access blocked, ACLs
disabled, SSE-S3 encryption, versioning, an HTTPS-only policy, a policy denying
`s3:DeleteBucket`, `force_destroy = false` and `prevent_destroy`.

**Key layout.** The keys are the Phase 1 `LocalStorage` paths with the leading
`data/` removed, so partitioning and content-hash filenames stay identical:

| Prefix | Example key | Phase |
|---|---|---|
| `raw/matches/` | `raw/matches/season=2026/extraction_date=2026-12-07/run_id=<uuid>/page_0000.json` | 3 |
| `raw/box_scores/` | `raw/box_scores/season=2026/game_date=2026-12-05/game_id=<id>/payload_<sha256>.json` | 3 |
| `normalized/player_game_stats/` | `normalized/player_game_stats/season=2026/game_date=…/game_id=…/version_<sha256>.jsonl` | 3 |
| `quarantine/` | `quarantine/season=2026/game_date=…/game_id=…/run_id=…/response.json` | 3 |
| `manifests/published_versions/` | published-version manifest (contract in the root README) | 3 |
| `metadata_backups/` | consistent SQLite backups (`sqlite3 .backup`) | 3 |
| `smoke_tests/` | synthetic infrastructure test objects | 2 |

Prefixes are logical, so no folder-marker objects are created.

**Lifecycle** (configurable):
- Incomplete multipart uploads are aborted after 7 days.
- Under `raw/`, `normalized/`, `quarantine/` and `metadata_backups/`, only
  **noncurrent** versions expire, after 90 days.
- **Current objects never expire.**
- `manifests/` has no rule at all.
- `smoke_tests/` objects expire after 7 days. The runtime role cannot delete, so
  this is how synthetic test data is cleaned up.
- Everything stays in S3 Standard. The dataset is tiny, and archive classes would
  add minimum-duration and retrieval charges.

**S3 versioning vs. application versions.** The application already stores
corrections as *new objects* (`payload_<newhash>.json`, `version_<newhash>.jsonl`)
and never overwrites a content-addressed key. S3 object versioning is an extra
safety net for *accidental* overwrites or deletes of the same key. Under normal
operation, application data creates no noncurrent S3 versions at all.

## IAM

| Role | Trusted by | Can | Cannot |
|---|---|---|---|
| `…-dev-ec2-runtime` (instance profile) | `ec2.amazonaws.com` | SSM managed node (`AmazonSSMManagedInstanceCore`); `s3:ListBucket` + `GetBucketLocation` on the data bucket; `GetObject`/`PutObject`/`AbortMultipartUpload`/`ListMultipartUploadParts` on the 6 prefixes; `GetSecretValue`/`DescribeSecret` on **one** secret ARN; `CreateLogStream`/`PutLogEvents`/`DescribeLogStreams` on the 3 project log groups | delete any object or version; touch other buckets or the **state bucket**; read other secrets; create log groups; any IAM |
| `…-dev-github-plan` (cicd root) | GitHub OIDC, `aud = sts.amazonaws.com`, `sub = repo:<owner>/nba-analytics-platform:pull_request` (exact `StringEquals`) | read the dev state; create/delete **only** the `.tflock` file; read-only Describe/Get/List on project resources (`tf-read`) | write anything; read secret values; read application data objects; assume other roles |
| `…-dev-github-apply` (cicd root) | GitHub OIDC, `sub = repo:<owner>/nba-analytics-platform:environment:dev` (exact) | `tf-read` plus `tf-apply-core` (state write; project data bucket config; runtime role **only with the runtime boundary attached** and only `AmazonSSMManagedInstanceCore` as a managed policy; `iam:PassRole` of the runtime role to EC2 only; the BBS secret container; project log groups; the project budget) and `tf-apply-ec2` (network/instance/volume creation in us-east-2 with `t3.*`/`t3a.*`, gp3 ≤ 64 GiB; modify/delete only `Project`-tagged resources) | everything in `tf-guardrails` (explicit Deny): read/write secret values, read/write/delete data objects, delete buckets, change account S3 settings, modify the CI roles/boundary/OIDC provider, remove a permissions boundary, add SG ingress, NAT gateways, Elastic IPs, key pairs, VPC peering, unencrypted volumes, IMDSv1, `sts:AssumeRole` |
| Snowflake read-only role | *not created* (see below) | | |

Notes:
- `s3:ListBucket` is required so a `HeadObject` on a missing key returns **404**
  rather than 403. Phase 1's content-addressed storage depends on existence
  checks. It exposes key names, never content, and only in the project bucket.
- `AmazonSSMManagedInstanceCore` is AWS's standard managed-node policy. It also
  allows `ssm:GetParameter*` on all parameters. This project keeps nothing in
  Parameter Store; secrets live in Secrets Manager.
- **Actions that cannot be scoped to a resource**, so the plan role uses
  `Resource: "*"`: `ec2:Describe*` and `logs:DescribeLogGroups`. These are
  read-only.
- **GitHub trust:**
  - GitHub issues this repository's tokens with **immutable IDs** in the subject:
    `repo:1godfrey@122405001/nba-analytics-platform@1482744307:pull_request`.
    `github_owner_id` and `github_repository_id` in `cicd/terraform.tfvars`
    make the trust match that format. A re-created repository with the same
    name gets a new ID and is not trusted. If `configure-aws-credentials` fails
    with "Not authorized to perform sts:AssumeRoleWithWebIdentity", look up the
    failed `AssumeRoleWithWebIdentity` event in CloudTrail (us-east-2):
    `userIdentity.userName` is the subject GitHub actually sent.
  - The plan role trusts only `pull_request` tokens from this repository. Fork
    PRs get no OIDC token, and the workflow skips them anyway.
  - The apply role trusts only jobs that declare `environment: dev`. Restrict
    that environment to the `main` branch (see [CI/CD](#cicd-github-actions)),
    otherwise any branch could use it.
- **Why the apply role cannot escalate:**
  - It cannot change its own role, the plan role, the boundary policy or the
    OIDC provider (explicit Deny; they live in the `cicd` root).
  - The only role it can create or change is `…-ec2-runtime`, and only while
    the runtime boundary is attached. The boundary caps that role at SSM-agent
    actions, the data bucket, the project's secrets and log groups, whatever
    inline policy is written. It cannot change the role's trust policy or
    delete it.
  - It cannot read secret values or data objects itself, or assume any role.
  - **Residual risk:** it can launch a `t3` instance with the runtime instance
    profile, which gives that instance the runtime permissions (bounded as
    above). That is why `main` must be protected: only reviewed code should
    reach the apply job.
  - The EC2 policy is written from the AWS service authorization reference and
    tested offline only. If the first CI apply hits `AccessDenied`, the error
    names the missing action; add it to `apply_ec2` in `modules/github_oidc`
    and apply the `cicd` root (by hand).
- **Snowflake.** Planned: a separate role `…-dev-snowflake-read` with
  `s3:GetObject`/`GetObjectVersion` on `raw/*`, `normalized/*` and `manifests/*`,
  plus `s3:ListBucket` restricted to those prefixes. **No** access to
  `quarantine/` or `metadata_backups/`. Its trust policy needs the
  `STORAGE_AWS_IAM_USER_ARN` and `STORAGE_AWS_EXTERNAL_ID` that Snowflake
  generates when the storage integration is created, so it is created in
  Phase 4 and its values are not guessed.

## EC2 host

- **AMI.** AL2023 x86_64 is resolved from the AWS public SSM parameter
  `/aws/service/ami-amazon-linux-latest/al2023-ami-kernel-default-x86_64`.
  `ignore_changes = [ami]` stops a new AMI release from replacing the host on the
  next apply. Roll it deliberately with
  `terraform apply "-replace=module.ec2.aws_instance.this"` (the data volume
  survives).
- **Instance settings:**
  - IMDSv2 only (`http_tokens = required`), with hop limit **2** so Docker
    containers can get role credentials.
  - Standard T3 credits, basic monitoring, no key pair.
  - Encrypted gp3 root volume of 15 GiB.
- **Persistent data volume.** A separate encrypted 15 GiB gp3 volume in the same
  AZ, with `prevent_destroy`, a final snapshot on deletion, and
  `stop_instance_before_detaching`. Replacing the instance detaches it and
  attaches it to the new one.
- **Instance setup** (`modules/ec2/templates/bootstrap.sh.tftpl`, run once by
  cloud-init and re-runnable as `sudo /usr/local/sbin/nba-bootstrap.sh`). It:
  - installs `docker git jq lsof sysstat xfsprogs nvme-cli awscli-2
    amazon-ssm-agent python3` from AL2023 repositories only;
  - installs the Docker Compose plugin **v5.8.1** from its GitHub release and
    checks its **SHA-256** before installing;
  - creates the service account `nba` with uid/gid **10001**, matching the
    ingestion container user, so bind-mounted files have the right owner;
  - finds the data volume through `/dev/disk/by-id/nvme-Amazon_Elastic_Block_Store_<volume id>`.
    This works however the NVMe devices are numbered;
  - formats the volume as XFS **only if it has neither a filesystem nor a
    partition table**, otherwise refuses or reuses it. It is never reformatted;
  - mounts it by **UUID** with `nofail`, so the instance always boots and stays
    reachable through SSM;
  - makes the empty mount point **immutable** (`chattr +i`), so if the volume is
    missing, writes to `/opt/nba-platform/data` fail instead of filling the root
    disk;
  - stops Docker from starting without the volume
    (`RequiresMountsFor=/opt/nba-platform/data`) and installs a guard script,
    `nba-require-data-volume`, for future services;
  - configures Docker with the local Unix socket only (never TCP), json-file log
    rotation (10 MB × 3) and `live-restore`;
  - writes `/var/log/nba-bootstrap.log` and
    `/var/lib/nba-platform/bootstrap-status.json`, and uploads the log to
    `/nba-analytics-platform/dev/bootstrap`;
  - contains no secrets, never reads secrets, does not install Airflow and does
    not start ingestion.
- **Directories:**

  | Path | Disk | Owner / mode | Use |
  |---|---|---|---|
  | `/opt/nba-platform` | root | root:nba 0755 | |
  | `/opt/nba-platform/config` | root | root:nba 0750 | non-secret config |
  | `/opt/nba-platform/{logs,ingestion,airflow}` | root | nba 0750 | code and compose files (redeployable) |
  | `/opt/nba-platform/data` | **data volume** | nba 0750 | persistent state: `ingestion/` (SQLite), `airflow/`, `backups/` |

- **Docker group warning:** membership in `docker` is equivalent to root on the
  host. No user is added to it. SSM sessions use `sudo`.
- **Sizing:** t3.medium has 2 vCPUs and 4 GiB. The default Airflow Docker
  Compose stack (Celery, Redis, Postgres, several services) usually does **not**
  fit in 4 GiB. Phase 5 must use a slim setup (LocalExecutor, one scheduler plus
  the API server, Postgres) and be load-tested before resizing.

## Secrets: populating the BBS API secret

Terraform creates only the **container** `nba-analytics-platform/dev/bbs-api`,
encrypted with the AWS-managed key `aws/secretsmanager`, with a 30-day recovery
window and `prevent_destroy`. It never creates a version, so the key is never in
Terraform variables, plans, state, outputs, user data, Git, images or logs.

Rotate the key at the provider first if it has ever been shared, pasted or
committed. Phase 1 found it in no tracked file, but it is in your local `.env`.

**Option A: AWS Console (recommended).** Open Secrets Manager → `nba-analytics-platform/dev/bbs-api`
→ *Retrieve secret value* → *Set secret value* → Plaintext:
`{"BBS_API_KEY":"<key>"}` → Save.

**Option B: PowerShell, with the key never on the command line or in history.**

```powershell
$sec = Read-Host -AsSecureString 'BBS API key'          # not echoed, not saved in PSReadLine history
$ptr = [Runtime.InteropServices.Marshal]::SecureStringToBSTR($sec)
$tmp = [IO.Path]::Combine($env:TEMP, [guid]::NewGuid().ToString() + '.json')
try {
    [IO.File]::WriteAllText($tmp, (@{ BBS_API_KEY = [Runtime.InteropServices.Marshal]::PtrToStringBSTR($ptr) } | ConvertTo-Json -Compress))
    icacls $tmp /inheritance:r /grant:r "$($env:USERNAME):(R,W)" | Out-Null
    aws secretsmanager put-secret-value --secret-id nba-analytics-platform/dev/bbs-api `
        --secret-string "file://$tmp" --region us-east-2 --profile <profile> --query VersionId --output text
} finally {
    Remove-Item -Force -ErrorAction SilentlyContinue $tmp
    [Runtime.InteropServices.Marshal]::ZeroFreeBSTR($ptr); Remove-Variable sec
}
```

Process arguments contain only the temporary file path. The file is readable
only by you and is deleted at once.

**Future retrieval (Phase 3) through the EC2 role, with no keys:**

```python
import json, boto3
key = json.loads(boto3.client("secretsmanager", region_name="us-east-2")
                 .get_secret_value(SecretId=SECRET_ARN)["SecretString"])["BBS_API_KEY"]
```

Inside a container, boto3 gets the role credentials from IMDSv2 (hop limit 2).
Do not log the value; Phase 1's redaction filter already masks it.

## CloudWatch

| | Status |
|---|---|
| Log groups `/nba-analytics-platform/dev/{ingestion,airflow,bootstrap}`, 7-day retention | provisioned on apply |
| Bootstrap log upload (instance → `bootstrap` group, once per setup run) | configured; verified by the smoke test |
| Ingestion log forwarding (Docker `awslogs` driver or CloudWatch agent) | **not configured** (Phase 3) |
| Airflow log forwarding | **not configured** (Phase 5) |

No custom metrics, alarms or dashboards exist yet. Future monitoring should
cover:
- ingestion run status (exit code);
- games published, Regular Season coverage %, unresolved games and data-quality
  failures (from `report --coverage --failures`);
- BBS requests used against the 900/day budget;
- pipeline duration and data freshness (latest fully published date);
- EC2 disk and memory usage (CloudWatch agent: `disk_used_percent`,
  `mem_used_percent`).

Publish them as a few custom metrics from the run itself (about $0.30 per metric
per month), not as high-frequency agents.

## Cost estimate (us-east-2, on-demand, December 2026)

**Assumptions:**
- No Free Tier and no credits.
- Prices from AWS public pricing as checked on 2026-12-07: t3.medium $0.0416/h,
  public IPv4 $0.005/h, gp3 $0.08/GB-month, Secrets Manager $0.40/secret-month,
  budgets without actions free.
- S3 Standard ($0.023/GB-month, PUT $0.005/1k) and CloudWatch Logs ingestion
  ($0.50/GB) are AWS's long-standing list prices, not re-checked today.
- Data volume: under 1 GB in S3, under 0.2 GB of logs a month, and a few
  thousand S3 requests a month.

| Item | ① 24×7 t3.medium (730 h) | ② stopped when idle (~120 h) | ③ 24×7 t3.large |
|---|---:|---:|---:|
| EC2 compute | $30.37 | $4.99 | $60.74 |
| Public IPv4 (released while stopped) | $3.65 | $0.60 | $3.65 |
| EBS gp3 30 GiB (billed while stopped) | $2.40 | $2.40 | $2.40 |
| S3 storage + requests (incl. state) | ~$0.10 | ~$0.10 | ~$0.10 |
| Secrets Manager (1 secret + calls) | $0.40 | $0.40 | $0.40 |
| CloudWatch Logs (ingest + 7-day storage) | ~$0.10 | ~$0.05 | ~$0.10 |
| Data transfer (API calls, small uploads; S3 via gateway endpoint) | <$0.10 | <$0.05 | <$0.10 |
| AWS Budgets (no actions) · VPC · IGW · gateway endpoint · IAM | $0 | $0 | $0 |
| **Total** | **≈ $37.1** | **≈ $8.6** | **≈ $67.5** |
| Optional: EBS snapshots of the data volume (~1–15 GB stored) | +$0.05–0.75 | same | same |

- ① fits the $50 target with about $13 of headroom.
- ② is the chosen mode (stop when idle). It fits easily, but anything scheduled
  on the host (the daily 05:00 ingestion, later Airflow) only runs while the
  instance is running. Either start it before the run by hand, or add an
  EventBridge Scheduler pair later (start at 04:50, stop at about 06:00; two
  schedules plus a small role allowed `ec2:StartInstances`/`StopInstances` on
  this instance only, about $0/month). Not built in Phase 2. Stopping keeps the
  data volume and its contents; the public IP changes, which nothing depends on.
- ③ **exceeds the budget.** Before any upgrade, consider these alternatives:
  - keep t3.medium and tune Airflow (LocalExecutor, fewer workers, swap);
  - run t3.large only during the pipeline window;
  - a 1-year Compute Savings Plan.
- T3 standard credits: when credits run out, the CPU is throttled to the
  baseline (20% per vCPU on t3.medium) rather than billed.
- **The budget is scoped to this project** with
  `budget_cost_filter_tag = { key = "Project", value = "nba-analytics-platform" }`
  (set in `terraform.tfvars` and in the workflow). **You must activate the tag**
  after the first apply, or the budget sees $0: Billing → Cost allocation tags →
  User-defined → select `Project` → Activate. A tag key only appears there
  after a tagged resource exists, and activation takes up to 24 hours. Untagged
  charges (some data transfer, for example) are excluded.
- Budget alerts are **notifications, not limits**. AWS refreshes billing data
  several times a day, so an alert can arrive hours after the spend. Nothing is
  stopped automatically. Email subscribers need no confirmation.

## Deployment (exact commands)

Prerequisites:
- Terraform ≥ 1.11 (have 1.12.2) and AWS CLI v2 (have 2.27.28).
- The Session Manager plugin, only for interactive shells:
  `winget install Amazon.SessionManagerPlugin`, then open a new terminal.
- Optional: GitHub CLI (`winget install GitHub.cli`) and the scanners
  (`winget install TerraformLinters.tflint`, `pip install checkov`).
- On this 7.2 GB laptop, quit Docker Desktop (`wsl --shutdown`) before Terraform
  runs. Loading the AWS provider schema needs about 1–2 GB, and it crashed with
  `cannot allocate memory` while Docker's VM was running.
- In Windows PowerShell 5.1, quote Terraform arguments that contain a dot,
  such as `"-out=dev.tfplan"` or `"-backend-config=backend.hcl"`. Unquoted, PowerShell
  splits them in two ("Too many command line arguments").

**Stage A: authentication.** Use the IAM Identity Center profile (`admin`),
never IAM user access keys:

```powershell
aws sso login --profile admin
aws sts get-caller-identity --profile admin        # Account must be the expected ID; ARN an assumed SSO role
aws iam list-open-id-connect-providers --profile admin   # empty list -> keep create_github_oidc_provider = true
```

If the last command lists `…oidc-provider/token.actions.githubusercontent.com`,
set `create_github_oidc_provider = false` and
`existing_github_oidc_provider_arn = "<that ARN>"` in `cicd/terraform.tfvars`.

**Stage B: state bucket.** Stop after the plan and review it.

```powershell
.\infrastructure\scripts\validate.ps1
.\infrastructure\scripts\bootstrap.ps1 -ExpectedAccountId <id> -AwsProfile admin -Owner "<name>"
# after approval:
terraform -chdir=infrastructure/bootstrap apply bootstrap.tfplan
terraform -chdir=infrastructure/bootstrap output -raw cicd_backend_hcl | Set-Content -Encoding ascii infrastructure/cicd/backend.hcl
terraform -chdir=infrastructure/bootstrap output -raw dev_backend_hcl  | Set-Content -Encoding ascii infrastructure/environments/dev/backend.hcl
Add-Content infrastructure/cicd/backend.hcl 'profile = "admin"'
Add-Content infrastructure/environments/dev/backend.hcl 'profile = "admin"'
```

**Stage C: CI/CD identities.** Stop after the plan and review it.

```powershell
Copy-Item infrastructure/cicd/terraform.tfvars.example infrastructure/cicd/terraform.tfvars   # fill in
.\infrastructure\scripts\plan.ps1 -Root cicd -ExpectedAccountId <id> -AwsProfile admin
# after approval:
terraform -chdir=infrastructure/cicd apply cicd.tfplan
terraform -chdir=infrastructure/cicd output   # role ARNs for the GitHub settings below
```

**Stage D: dev environment, first apply by hand.** Stop after the plan and
review it. The first apply is done by you because it creates resources (such as
the default security group's tags) that the CI apply role's tag conditions rely on.

```powershell
Copy-Item infrastructure/environments/dev/terraform.tfvars.example infrastructure/environments/dev/terraform.tfvars   # fill in
.\infrastructure\scripts\plan.ps1 -Root dev -ExpectedAccountId <id> -AwsProfile admin
# after approval:
terraform -chdir=infrastructure/environments/dev apply dev.tfplan
```

**Stage E: after the first apply.**
- Populate the BBS secret ([Secrets](#secrets-populating-the-bbs-api-secret)).
- Activate the `Project` cost allocation tag (see the cost section).
- Configure GitHub ([CI/CD](#cicd-github-actions)). From then on, change dev
  through pull requests.

## CI/CD: GitHub Actions

`.github/workflows/terraform-dev.yml` runs only when `infrastructure/**` or the
workflow changes:

| Event | Jobs | AWS role |
|---|---|---|
| Pull request into `main` (same repository) | `fmt -check`, `validate` (all roots), module `terraform test`, then `terraform plan` for dev; the plan is posted as one PR comment (updated on each push) and in the job summary | `…-github-plan` (read-only) |
| Push to `main` (the merge) | the same static checks, then `plan` → refuse if anything would be destroyed or replaced → `apply` of that saved plan, in the same job | `…-github-apply`, environment `dev` |

- The apply uses the saved plan file, so it needs no `-auto-approve`, and it
  applies exactly what was planned in that job. It is never uploaded: this
  repository is public, and plan files contain variable values.
- Destroys and replacements are refused in CI. Review them and apply by hand.
- `bootstrap/` and `cicd/` are never applied by CI.
- Fork PRs are skipped (no OIDC token, no secrets).

**One-time GitHub setup** (Settings of the repository; the GitHub CLI is not
needed):

1. **Environment.** Settings → Environments → New environment → `dev`.
   - Deployment branches and tags → *Selected branches and tags* → add `main`.
     **Required:** the apply role trusts any job in this environment.
   - Optional: *Required reviewers* → yourself, to approve each apply in the
     Actions UI after the merge.
2. **Variables.** Settings → Secrets and variables → Actions → Variables →
   New repository variable:

   | Name | Value |
   |---|---|
   | `AWS_ACCOUNT_ID` | your 12-digit account ID |
   | `TF_OWNER` | the `owner` tag value (same as in tfvars) |
   | `TF_STATE_BUCKET` | `terraform -chdir=infrastructure/bootstrap output -raw state_bucket_name` |
   | `TF_PLAN_ROLE_ARN` | `terraform -chdir=infrastructure/cicd output -raw tf_plan_role_arn` |
   | `TF_APPLY_ROLE_ARN` | `terraform -chdir=infrastructure/cicd output -raw tf_apply_role_arn` |

   Role ARNs and the account ID are identifiers, not credentials.
3. **Secret.** Same page → Secrets → New repository secret →
   `BUDGET_ALERT_EMAIL` = the budget alert address. It is a sensitive Terraform
   variable, so plans show `(sensitive value)` in PR comments.
4. **Branch protection (recommended).** Settings → Branches (or Rules) → `main`:
   require a pull request and the `fmt / validate / test` and `plan (pull
   request)` checks.

The budget cost-filter tag is fixed in the workflow (`Project =
nba-analytics-platform`). If you change it in `terraform.tfvars`, change the
workflow too, or CI will plan a budget change.

Never use `-auto-approve`. Never run `terraform destroy` without explicit
approval.

## Validation

| Script | When | AWS calls |
|---|---|---|
| `validate.ps1` | any time | none: fmt, validate, `terraform test` with mocks, secret scan |
| `bootstrap.ps1` / `plan.ps1 -Root cicd\|dev` | before an apply | read-only (plan); the plan review flags inbound rules, public S3, IMDSv1, unencrypted EBS, wildcard/delete IAM, secret versions, expensive resource types and deletions |
| `smoke-test.ps1` | after an apply | read-only checks + synthetic S3/log/file writes; IAM simulation; second plan (`-detailed-exitcode`) |

```powershell
.\infrastructure\scripts\smoke-test.ps1 -ExpectedAccountId <id> -AwsProfile admin -ExpectedBudgetEmail <email>
.\infrastructure\scripts\smoke-test.ps1 -ExpectedAccountId <id> -AwsProfile admin -ConfirmReboot   # only with approval: one reboot
```

The smoke test reports the secret as **PENDING** until you populate it. Then it
checks that the EC2 role can read it, printing only `ok_has_key`. Interactive
Session Manager and Airflow port forwarding are manual:

```powershell
aws ssm start-session --target <instance-id> --region us-east-2 --profile admin
# on the host:
sudo -i; docker --version; docker compose version; aws --version; git --version; df -h; lsblk; findmnt /opt/nba-platform/data; systemctl is-active docker
# Phase 5 (Airflow not installed yet; nothing listens on 8080 today):
aws ssm start-session --target <instance-id> --document-name AWS-StartPortForwardingSession `
    --parameters portNumber=8080,localPortNumber=8080 --region us-east-2 --profile admin
```

## Operations and disaster recovery

```powershell
$id = terraform -chdir=infrastructure/environments/dev output -raw ec2_instance_id
aws ec2 stop-instances  --instance-ids $id --profile admin    # stops compute and IPv4 charges; EBS still billed
aws ec2 start-instances --instance-ids $id --profile admin    # new public IP; volume remounts from fstab
aws ssm start-session --target $id --region us-east-2 --profile admin
aws ce get-cost-and-usage --time-period Start=2026-12-01,End=2027-01-01 --granularity MONTHLY --metrics UnblendedCost --profile admin
```

| Scenario | Procedure |
|---|---|
| Instance broken or AMI update | `terraform apply "-replace=module.ec2.aws_instance.this"` (plan first). The attachment is recreated, the setup script finds the existing filesystem and **does not format it**, and data is intact |
| Data volume corrupted / lost | snapshot first if possible: `aws ec2 create-snapshot --volume-id <vol>`. Restore: create a volume from the snapshot in the same AZ, then `terraform state rm module.ec2.aws_ebs_volume.data` + `terraform import module.ec2.aws_ebs_volume.data <new-vol-id>` and apply (the attachment follows) |
| Routine backups (recommended) | an AWS Backup or Data Lifecycle Manager policy for daily snapshots with 7-day retention (about $0.05–0.75/month). Not provisioned yet. In Phase 3, also upload `sqlite3 ingestion.db ".backup …"` to `metadata_backups/` |
| SQLite backup (Phase 3) | never copy a live DB file. Use `sqlite3 /opt/nba-platform/data/ingestion/ingestion.db ".backup /tmp/ingestion-<ts>.db"` (or Python `Connection.backup`), then `aws s3 cp` to `metadata_backups/` |
| Bad Terraform state | `aws s3api list-object-versions --bucket <state-bucket> --prefix nba-analytics-platform/dev/terraform.tfstate`, then download the good version (`get-object --version-id`) and inspect it. After making sure nobody else is running Terraform, upload it as the current version, then run `terraform plan` to confirm |
| Stuck lock | check that no run is active, then `terraform force-unlock <LOCK_ID>` (it deletes `<key>.tflock`) |

## Teardown runbook (not executed; needs separate approval)

Protected resources can't be destroyed until their guard is removed **on
purpose**. Nothing below removes a guard automatically, and nothing empties a
bucket.

1. Stop workloads (later phases: Airflow, ingestion). Export anything you want to
   keep, for example a final SQLite backup.
2. Snapshot the data volume: `aws ec2 create-snapshot --volume-id <vol> --description final`.
3. `terraform -chdir=infrastructure/environments/dev plan -destroy "-out=destroy.tfplan"`
   and review it. This plan **fails** while `prevent_destroy` guards remain on
   the data bucket, data volume and secret, which is intended.
4. To destroy only the compute and network layers while keeping data, target
   them:
   `"-target=module.ec2.aws_volume_attachment.data" "-target=module.ec2.aws_instance.this" "-target=module.networking" "-target=module.budget" "-target=module.monitoring" "-target=module.iam"`.
5. Fully removing the protected resources requires, in order:
   - remove `prevent_destroy` in the module source;
   - delete the bucket-deletion `Deny` statement from the bucket policy (apply);
   - empty every object version yourself (a deliberate, separate action);
   - the secret enters its 30-day recovery window;
   - the data volume gets a final snapshot.
6. Destroy order (Terraform handles it): attachment → instance → instance
   profile/role → SG/subnet/IGW/VPC → log groups, budget → data bucket,
   secret, data volume.
7. Then `infrastructure/cicd` (CI roles, boundary, OIDC provider), by hand.
   Disable the workflow first.
8. The **state bucket** goes last, from `infrastructure/bootstrap`, after the dev
   and cicd states are no longer needed, with the same guard-removal steps.

## Current limitations

- The GitHub Actions workflow has not run yet (needs the repository settings
  and a first pull request).
- The CI apply role's EC2 permissions are condition-scoped and only tested
  offline; the first CI apply may surface a missing action (see IAM notes).
- The project budget depends on activating the `Project` cost allocation tag.
- Stop-when-idle means nothing scheduled on the host runs while it is stopped;
  there is no start/stop automation yet.
- One AZ, one instance: there is no high availability. Recovery means replacing
  the instance and re-attaching the volume.
- No automated EBS snapshots and no application log forwarding yet.
- The setup script was syntax-checked (`bash -n`) and its rendering was tested,
  but it has not run on a real AL2023 instance yet.

## Future integration points

- **Phase 3:** S3Storage adapter and data migration (handoff below).
- **Phase 4:** Snowflake storage integration and read-only role (trust from
  Snowflake's generated ARN and external ID), external stage on `normalized/`
  and `manifests/`.
- **Phase 5:** slim Airflow on Docker Compose under `/opt/nba-platform/airflow`,
  with state on the data volume, UI only through SSM port forwarding, and logs to
  `/nba-analytics-platform/dev/airflow`.
- **CI/CD:** Terraform plan/apply exists (above). Next: an application deploy
  role using SSM `send-command`, and EventBridge Scheduler start/stop.

## Phase 3 handoff: S3 storage adapter

| Item | Value / source |
|---|---|
| Bucket | `terraform output -raw app_data_bucket_name` → `S3_BUCKET_NAME` |
| Region | `us-east-2` → `AWS_REGION` |
| Prefixes (writable) | `raw/`, `normalized/`, `quarantine/`, `manifests/`, `metadata_backups/` (+ `smoke_tests/`) |
| Key mapping | Phase 1 relative location `data/<x>` ⇄ S3 key `<x>` (strip/add the `data/` prefix only) |
| Authentication | EC2 instance profile through IMDSv2 (hop limit 2 for containers). **No access keys**; boto3's default credential chain |
| Persistent metadata directory | host `/opt/nba-platform/data/ingestion/` → container `/app/data` (SQLite `metadata/ingestion.db`), owned by uid 10001 |
| Secret | `terraform output -raw bbs_api_secret_arn` (key `BBS_API_KEY` in the JSON) |
| Logs | `/nba-analytics-platform/dev/ingestion` (Docker `awslogs` driver, or keep the JSON file + agent) |
| New config variables | `STORAGE_MODE=s3`, `S3_BUCKET_NAME`, `AWS_REGION`, `BBS_SECRET_ARN` (or `BBS_API_KEY` resolved from it at startup) |

IAM limits the adapter must respect:
- **No deletes.** The adapter must never rely on `DeleteObject`; temporary or
  failed uploads cannot be cleaned up by the app. Use a single `PutObject` for
  these small files rather than temp-key-then-copy.
- **No overwrites of content-addressed keys.** Use `PutObject` with
  `If-None-Match: *`; S3 conditional writes need only `s3:PutObject`.
- `exists()` is `HeadObject`. A 404 means the object is missing; a 403 means a
  permissions problem and must not be treated as missing.
- Writes outside the six prefixes are denied.

Recommended migration of the existing local data:
1. Freeze ingestion (no runs during the copy).
2. Back up `data/metadata/ingestion.db` with `sqlite3 .backup`.
3. Run `python -m ingestion.src.report --integrity`; it must report 0 missing
   files.
4. Upload `data/raw`, `data/normalized` and `data/quarantine` with
   `aws s3 sync data/<x> s3://<bucket>/<x> --size-only` from an approved admin
   session. Keys keep their content-hash names, and nothing is deleted locally.
5. Verify object counts per prefix and spot-check the SHA-256 of several
   `payload_*` and `version_*` files against their names and hashes in the
   metadata.
6. Copy the SQLite backup to the EC2 data volume (through S3
   `metadata_backups/`), then run `report --integrity` there with the S3 adapter.

Phase 3 **must preserve content hashes and published-version relationships**:
`games.latest_content_hash`, `normalized_file_path`, `raw_file_path` and
`game_versions` must keep pointing to identical bytes. Keep the stored relative
locations (`data/…`) and map them to keys in the adapter rather than rewriting
history.
