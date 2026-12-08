<#
.SYNOPSIS
  Plan a remote-state root (cicd or dev) and review the plan. Never applies.

.DESCRIPTION
  Verifies identity, runs init (remote backend), fmt -check, validate and
  plan -out=<root>.tfplan, then inspects the plan JSON for:
    creates / updates / deletes / replacements, inbound rules, public S3
    settings, IMDSv1, unencrypted volumes, wildcard or delete IAM actions,
    secret versions, expensive resource types and secrets in user data.
  The plan JSON is written to a temp file and deleted afterwards.

  Order: bootstrap (bootstrap.ps1) -> cicd -> dev. After the first dev apply,
  dev changes go through the GitHub Actions workflow.

.EXAMPLE
  .\infrastructure\scripts\plan.ps1 -Root cicd -ExpectedAccountId 123456789012 -AwsProfile admin
  .\infrastructure\scripts\plan.ps1 -Root dev  -ExpectedAccountId 123456789012 -AwsProfile admin
#>
[CmdletBinding()]
param(
    [Parameter(Mandatory = $true)][ValidatePattern('^\d{12}$')][string]$ExpectedAccountId,
    [string]$AwsProfile,
    [string]$Region = 'us-east-2',
    [ValidateSet('dev', 'cicd')][string]$Root = 'dev'
)

. "$PSScriptRoot\lib\common.ps1"
$script:AwsProfile = $AwsProfile
$script:AwsRegion = $Region
if ($AwsProfile) { $env:AWS_PROFILE = $AwsProfile }

Assert-Terraform
Assert-AwsIdentity -ExpectedAccountId $ExpectedAccountId | Out-Null

$rel = if ($Root -eq 'cicd') { 'cicd' } else { 'environments/dev' }
$dir = Join-Path $InfraRoot $rel
$planFile = "$Root.tfplan"
foreach ($f in 'backend.hcl', 'terraform.tfvars') {
    if (-not (Test-Path (Join-Path $dir $f))) { throw "$f is missing in infrastructure/$rel (copy $f.example and fill it in)." }
}
$tfvarsText = Get-Content -Raw (Join-Path $dir 'terraform.tfvars')
if ($tfvarsText -match '(?m)^[^#]*<[A-Za-z0-9_.@-]+>') { throw 'terraform.tfvars still contains <PLACEHOLDER> values.' }
if ($tfvarsText -notmatch [regex]::Escape($ExpectedAccountId)) { throw 'terraform.tfvars expected_account_id does not match -ExpectedAccountId.' }

terraform "-chdir=$dir" init -input=false "-backend-config=backend.hcl"
if ($LASTEXITCODE -ne 0) { throw 'terraform init failed' }
terraform "-chdir=$dir" fmt -check -recursive
if ($LASTEXITCODE -ne 0) { throw 'terraform fmt -check failed' }
terraform "-chdir=$dir" validate
if ($LASTEXITCODE -ne 0) { throw 'terraform validate failed' }
terraform "-chdir=$dir" plan -input=false -lock-timeout=5m "-out=$planFile"
if ($LASTEXITCODE -ne 0) { throw 'terraform plan failed' }

# ---- plan review ---------------------------------------------------------------
$jsonFile = Join-Path ([IO.Path]::GetTempPath()) ("$Root-plan-{0}.json" -f [guid]::NewGuid())
try {
    terraform "-chdir=$dir" show -json $planFile | Set-Content -Encoding utf8 $jsonFile
    $plan = Get-Content -Raw $jsonFile | ConvertFrom-Json
}
finally { Remove-Item -Force -ErrorAction SilentlyContinue $jsonFile }

$changes = @($plan.resource_changes | Where-Object { $_.mode -eq 'managed' })
$creates = @($changes | Where-Object { ($_.change.actions -join ',') -eq 'create' })
$updates = @($changes | Where-Object { ($_.change.actions -join ',') -eq 'update' })
$deletes = @($changes | Where-Object { ($_.change.actions -join ',') -eq 'delete' })
$replaces = @($changes | Where-Object { $_.change.actions -contains 'delete' -and $_.change.actions -contains 'create' })

Write-Host ''
Write-Host "==== Plan summary ($Root) ====" -ForegroundColor Cyan
Write-Host ("create {0} | update {1} | delete {2} | replace {3}" -f $creates.Count, $updates.Count, $deletes.Count, $replaces.Count)
$creates | Group-Object type | Sort-Object Name | ForEach-Object { Write-Host ("  + {0,-55} x{1}" -f $_.Name, $_.Count) }
foreach ($c in $updates) { Write-Host "  ~ $($c.address)" -ForegroundColor Yellow }
foreach ($c in ($deletes + $replaces)) { Write-Host "  - $($c.address) ($($c.change.actions -join '/'))" -ForegroundColor Red }

if ($deletes.Count + $replaces.Count -eq 0) { Add-Result 'plan' 'no deletions or replacements' PASS }
else { Add-Result 'plan' 'deletions/replacements present' WARN 'review every - line above before approving' }

function Get-ByType([string]$Type) { return @($changes | Where-Object { $_.type -eq $Type -and $_.change.actions -notcontains 'delete' }) }

# Null-safe property read: under StrictMode a missing property (e.g. a value that is
# unknown until apply, or a statement without a Sid) would throw, not return $null.
function Get-P($Obj, [string]$Name) {
    if ($null -eq $Obj) { return $null }
    $prop = $Obj.PSObject.Properties[$Name]
    if ($prop) { return $prop.Value } else { return $null }
}

# Inbound access
$ingress = @(Get-ByType 'aws_vpc_security_group_ingress_rule') + @(Get-ByType 'aws_security_group_rule' | Where-Object { $_.change.after.type -eq 'ingress' })
$inlineIngress = @(Get-ByType 'aws_security_group' | Where-Object { (Get-P $_.change.after 'ingress') -and @(Get-P $_.change.after 'ingress').Count -gt 0 })
if ($ingress.Count + $inlineIngress.Count -eq 0) { Add-Result 'security' 'no inbound security group rules (no SSH/Airflow/DB exposure)' PASS }
else { Add-Result 'security' 'inbound rules present' FAIL (($ingress + $inlineIngress | ForEach-Object address) -join ', ') }

# S3 public access + encryption
foreach ($pab in (@(Get-ByType 'aws_s3_bucket_public_access_block') + @(Get-ByType 'aws_s3_account_public_access_block'))) {
    $a = $pab.change.after
    if ($a.block_public_acls -and $a.block_public_policy -and $a.ignore_public_acls -and $a.restrict_public_buckets) { Add-Result 'security' "public access blocked: $($pab.address)" PASS }
    else { Add-Result 'security' "public access NOT fully blocked: $($pab.address)" FAIL }
}
$buckets = @(Get-ByType 'aws_s3_bucket')
$sse = @(Get-ByType 'aws_s3_bucket_server_side_encryption_configuration')
if ($sse.Count -ge $buckets.Count) { Add-Result 'security' "default encryption configured for $($buckets.Count) bucket(s)" PASS }
else { Add-Result 'security' 'a bucket lacks default encryption' FAIL }
foreach ($b in $buckets) {
    if ($b.change.after.force_destroy -eq $false) { Add-Result 'security' "force_destroy=false: $($b.address)" PASS }
    else { Add-Result 'security' "force_destroy not false: $($b.address)" FAIL }
}

# EC2 / EBS
foreach ($i in Get-ByType 'aws_instance') {
    $a = $i.change.after
    $imds = @($a.metadata_options)[0]
    if ($imds.http_tokens -eq 'required') { Add-Result 'security' 'IMDSv2 required (IMDSv1 disabled)' PASS } else { Add-Result 'security' 'IMDSv1 allowed' FAIL }
    if (@($a.root_block_device)[0].encrypted -eq $true) { Add-Result 'security' 'root volume encrypted' PASS } else { Add-Result 'security' 'root volume NOT encrypted' FAIL }
    if (-not (Get-P $a 'key_name')) { Add-Result 'security' 'no SSH key pair' PASS } else { Add-Result 'security' "SSH key pair set: $(Get-P $a 'key_name')" FAIL }
    if (@($a.credit_specification)[0].cpu_credits -eq 'standard') { Add-Result 'cost' 'T3 standard CPU credits' PASS } else { Add-Result 'cost' 'unlimited CPU credits' WARN }
    if ((Get-P $a 'user_data') -and (Get-P $a 'user_data') -match '(?i)BBS_API_KEY\s*=|aws_secret_access_key') { Add-Result 'security' 'user data references a secret' FAIL }
    else { Add-Result 'security' 'user data contains no secret assignments' PASS }
}
foreach ($v in Get-ByType 'aws_ebs_volume') {
    if ($v.change.after.encrypted -eq $true) { Add-Result 'security' "EBS encrypted: $($v.address)" PASS } else { Add-Result 'security' "EBS NOT encrypted: $($v.address)" FAIL }
}

# IAM
# Resource="*" write statements that were reviewed: the SSM agent actions (not resource-scopable)
# and the CI EC2 statements, which are constrained by region/tag/instance-type/volume conditions.
$reviewedSids = 'SsmManagedNode', 'CreateNetworkInRegion', 'LaunchWithCostGuardrails', 'TagOnCreate', 'ManageProjectTaggedResources'
$policyResources = @(Get-ByType 'aws_iam_role_policy') + @(Get-ByType 'aws_iam_policy')
foreach ($p in $policyResources) {
    try {
        $doc = Get-P $p.change.after 'policy'
        if (-not $doc) { Add-Result 'iam' "policy unknown until apply (not reviewed): $($p.address)" WARN; continue }
        $stmts = @((ConvertFrom-Json $doc).Statement)
        $allow = @($stmts | Where-Object { (Get-P $_ 'Effect') -eq 'Allow' })
        $serviceWild = @($allow | Where-Object { @(@(Get-P $_ 'Action') | Where-Object { $_ -eq '*' -or $_ -match '^[a-z0-9-]+:\*$' }).Count -gt 0 -or (Get-P $_ 'NotAction') })
        $starWrites = @($allow | Where-Object { @(Get-P $_ 'Resource') -contains '*' -and @(@(Get-P $_ 'Action') | Where-Object { $_ -notmatch ':(Describe|Get|List)' }).Count -gt 0 })
        $unreviewed = @($starWrites | Where-Object { $reviewedSids -notcontains (Get-P $_ 'Sid') })
        $sids = { param($list) (@($list | ForEach-Object { Get-P $_ 'Sid' }) -join ',') }
        $denies = @($stmts).Count - $allow.Count
        if ($serviceWild.Count -gt 0) { Add-Result 'iam' "service-wide wildcard or NotAction: $($p.address)" FAIL (& $sids $serviceWild) }
        elseif ($unreviewed.Count -gt 0) { Add-Result 'iam' "unreviewed Resource=* writes: $($p.address)" FAIL (& $sids $unreviewed) }
        elseif ($starWrites.Count -gt 0) { Add-Result 'iam' "Resource=* writes only in reviewed statements: $($p.address)" PASS (& $sids $starWrites) }
        else { Add-Result 'iam' "no wildcard write permissions: $($p.address)" PASS ("{0} allow / {1} deny statements" -f $allow.Count, $denies) }
        if ($p.address -match 'ec2_runtime') {
            $del = @($allow | Where-Object { @(@(Get-P $_ 'Action') | Where-Object { $_ -match '(?i)delete' }).Count -gt 0 })
            if ($del.Count -eq 0) { Add-Result 'iam' 'EC2 runtime role has no delete actions' PASS } else { Add-Result 'iam' 'EC2 runtime role can delete' FAIL }
        }
        if ($p.type -eq 'aws_iam_policy') {
            $len = ($doc -replace '\s', '').Length
            if ($len -le 6144) { Add-Result 'iam' "managed policy size $len/6144: $($p.address)" PASS } else { Add-Result 'iam' "managed policy too large ($len/6144): $($p.address)" FAIL }
        }
    }
    catch { Add-Result 'iam' "review error: $($p.address)" FAIL $_.Exception.Message }
}
$admin = @(Get-ByType 'aws_iam_role_policy_attachment' | Where-Object { (Get-P $_.change.after 'policy_arn') -match 'AdministratorAccess|PowerUserAccess|IAMFullAccess|AmazonS3FullAccess' })
if ($admin.Count -eq 0) { Add-Result 'iam' 'no broad AWS-managed policies attached' PASS } else { Add-Result 'iam' 'broad managed policy attached' FAIL (($admin | ForEach-Object address) -join ',') }
foreach ($r in Get-ByType 'aws_iam_role') {
    try {
        $trust = Get-P $r.change.after 'assume_role_policy'
        if (-not $trust) { Add-Result 'iam' "trust policy unknown until apply (not reviewed): $($r.address)" WARN; continue }
        if ($trust -notmatch 'token.actions.githubusercontent.com') { continue }
        $t = @((ConvertFrom-Json $trust).Statement)[0]
        $eq = Get-P (Get-P $t 'Condition') 'StringEquals'
        $sub = Get-P $eq 'token.actions.githubusercontent.com:sub'
        $aud = Get-P $eq 'token.actions.githubusercontent.com:aud'
        $hasLike = [bool](@((Get-P $t 'Condition').PSObject.Properties.Name) -match 'Like')
        if ($sub -and $aud -eq 'sts.amazonaws.com' -and -not $hasLike) { Add-Result 'iam' "GitHub trust exact subject: $($r.address)" PASS $sub }
        else { Add-Result 'iam' "GitHub trust not exact: $($r.address)" FAIL }
    }
    catch { Add-Result 'iam' "review error: $($r.address)" FAIL $_.Exception.Message }
}

# Secrets
if (@(Get-ByType 'aws_secretsmanager_secret_version').Count -eq 0) { Add-Result 'security' 'no Terraform-managed secret values' PASS }
else { Add-Result 'security' 'Terraform manages a secret version' FAIL }

# Expensive resources
$expensive = 'aws_nat_gateway', 'aws_lb', 'aws_alb', 'aws_elb', 'aws_eip', 'aws_db_instance', 'aws_rds_cluster', 'aws_mwaa_environment', 'aws_ecs_service', 'aws_ecs_cluster', 'aws_kms_key', 'aws_eks_cluster', 'aws_dynamodb_table', 'aws_cloudwatch_dashboard'
$found = @($creates | Where-Object { $expensive -contains $_.type })
$found += @($creates | Where-Object { $_.type -eq 'aws_vpc_endpoint' -and $_.change.after.vpc_endpoint_type -ne 'Gateway' })
if ($found.Count -eq 0) { Add-Result 'cost' 'no NAT/LB/EIP/RDS/MWAA/ECS/KMS/interface endpoints/DynamoDB' PASS }
else { Add-Result 'cost' 'expensive resources planned' FAIL (($found | ForEach-Object address) -join ', ') }

$failed = Write-ResultSummary
Write-Host ''
Write-Host "Plan saved to infrastructure/$rel/$planFile. NOTHING has been applied." -ForegroundColor Yellow
Write-Host "After reviewing and approving it:  terraform -chdir=infrastructure/$rel apply $planFile"
exit [int]($failed -gt 0)
