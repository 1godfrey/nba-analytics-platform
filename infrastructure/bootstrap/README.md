# Terraform state bootstrap

Creates the S3 bucket that stores Terraform state for every other configuration:
`nba-analytics-platform-tfstate-<account-id>-us-east-2`.

| Setting | Value |
|---|---|
| Public access | all four blocks on; bucket policy denies non-HTTPS requests |
| Versioning | enabled. Superseded state versions are kept 90 days, and the 10 newest are always kept |
| Encryption | SSE-S3 (AES256), no KMS key cost |
| Ownership | `BucketOwnerEnforced` (ACLs disabled) |
| Deletion protection | `prevent_destroy`, `force_destroy = false`, and a bucket policy that denies `s3:DeleteBucket` to everyone |
| Locking | native S3 lock file (`use_lockfile = true`, Terraform ≥ 1.11). **No DynamoDB table** |

## Why this configuration uses local state

It creates the bucket that would hold its own state, so it cannot use that bucket
as its backend before the bucket exists. It therefore keeps **local state**
(`infrastructure/bootstrap/terraform.tfstate`, git-ignored). This state is small
and rarely changes: it describes one bucket and its settings.

**Preserving it (recommended): keep it local and back it up.**

```powershell
# after a successful apply
Copy-Item infrastructure/bootstrap/terraform.tfstate "$env:USERPROFILE\Documents\nba-tf-bootstrap-$(Get-Date -Format yyyyMMdd).tfstate"
```

If the file is lost, nothing breaks. The bucket keeps working as a backend. To
manage the bucket with Terraform again, re-import it:
`terraform import aws_s3_bucket.state <bucket-name>`, plus the other
`aws_s3_bucket_*` resources (`import` blocks also work).

**Optional: migrate it into the bucket.** Add `backend "s3" {}` to
`versions.tf` and run
`terraform init -migrate-state -backend-config=...` with the key
`nba-analytics-platform/bootstrap/terraform.tfstate`. This is circular: the
bucket would then hold the state that manages it. Before you could ever destroy
the bucket, you would first have to migrate the state back to local. This
project does not do this by default.

## Commands (Stage B)

```powershell
.\infrastructure\scripts\bootstrap.ps1 -ExpectedAccountId <12-digit-id> -AwsProfile <profile> -Owner "<name>"
# review the plan, then (only after approval):
terraform -chdir=infrastructure/bootstrap apply bootstrap.tfplan
terraform -chdir=infrastructure/bootstrap output -raw dev_backend_hcl | Set-Content -Encoding ascii infrastructure/environments/dev/backend.hcl
```

## State bucket, lock file, data bucket and SQLite metadata

| Thing | What it is | Who writes it |
|---|---|---|
| **Terraform state bucket** | `…-tfstate-…`: the JSON description of the AWS resources Terraform manages. Versioned for recovery | Terraform (your admin identity; the GitHub plan role only reads it) |
| **State lock file** | `<state key>.tflock`: a short-lived object Terraform creates while a plan or apply runs, so two runs cannot change the same state at once. It is deleted when the run ends | Terraform |
| **Application data bucket** | `nba-analytics-data-<account>-dev`: NBA raw JSON, normalized JSONL, quarantine, manifests and metadata backups | the ingestion application on EC2 (Phase 3+) |
| **Application SQLite metadata** | `ingestion.db`: ingestion state (game status, published versions, API budget). It lives on the EC2 data volume and is backed up to `metadata_backups/` in a later phase | the ingestion application |

The EC2 runtime role has **no access** to the state bucket. No secret value is
ever stored in Terraform state: the BBS secret's value is set outside Terraform.
