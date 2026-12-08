<#
.SYNOPSIS
  Post-apply validation of the dev infrastructure. Run only after an approved apply.

.DESCRIPTION
  Local checks (your admin identity, read-only):
    state bucket, data bucket, EC2, EBS, security group, SSM registration,
    IAM policy simulation, GitHub OIDC trust, log groups, budget, second plan.
  Remote checks on the instance (SSM send-command, runs as root, EC2 role):
    tool versions, bootstrap status, data volume mount, Docker test container,
    IMDSv2 from a container, synthetic S3 round trip under smoke_tests/,
    expected AccessDenied cases, secret retrieval WITHOUT printing the value,
    synthetic CloudWatch log event, persistence marker.

  Side effects (all synthetic, non-sensitive):
    - one small object under s3://<data-bucket>/smoke_tests/ (expires after 7 days)
    - one log stream "smoke-test-*" in the ingestion log group (7-day retention)
    - /opt/nba-platform/data/smoke_tests/persistence.txt on the data volume
    - pulls two small public images (hello-world, amazonlinux:2023) from public ECR
  With -ConfirmReboot only: reboots the instance once to prove persistence.

.EXAMPLE
  .\infrastructure\scripts\smoke-test.ps1 -ExpectedAccountId 123456789012 -AwsProfile admin
  .\infrastructure\scripts\smoke-test.ps1 -ExpectedAccountId 123456789012 -AwsProfile admin -ExpectedBudgetEmail you@example.com -ConfirmReboot
#>
[CmdletBinding()]
param(
    [Parameter(Mandatory = $true)][ValidatePattern('^\d{12}$')][string]$ExpectedAccountId,
    [string]$AwsProfile,
    [string]$Region = 'us-east-2',
    [string]$ExpectedBudgetEmail,
    [switch]$ConfirmReboot,
    [switch]$SkipRemote,
    [switch]$SkipSecondPlan
)

. "$PSScriptRoot\lib\common.ps1"
# AWS JSON omits optional properties (Expiration, KeyName, PermissionsBoundary...);
# under StrictMode those reads throw and silently skip checks. Read them as $null.
Set-StrictMode -Off
$script:AwsProfile = $AwsProfile
$script:AwsRegion = $Region
if ($AwsProfile) { $env:AWS_PROFILE = $AwsProfile }

Assert-Terraform
Assert-AwsIdentity -ExpectedAccountId $ExpectedAccountId | Out-Null

$devDir = Join-Path $InfraRoot 'environments\dev'
$o = (terraform "-chdir=$devDir" output -json | Out-String) | ConvertFrom-Json
if (-not $o -or -not $o.ec2_instance_id) { throw 'No Terraform outputs. Run terraform init -backend-config=backend.hcl and apply first.' }

$instanceId = $o.ec2_instance_id.value
$dataBucket = $o.app_data_bucket_name.value
$stateBucket = $o.terraform_state_bucket_name.value
$roleArn = $o.ec2_runtime_role_arn.value
$secretArn = $o.bbs_api_secret_arn.value
$volumeId = $o.app_data_volume_id.value
$sgId = $o.security_group_id.value
$logGroups = $o.log_group_names.value
$budgetName = $o.budget_name.value
$stateKey = 'nba-analytics-platform/dev/terraform.tfstate'

function Test-BucketBaseline([string]$Area, [string]$Bucket) {
    $v = Invoke-Aws s3api get-bucket-versioning --bucket $Bucket
    if ($v.Json.Status -eq 'Enabled') { Add-Result $Area 'versioning enabled' PASS } else { Add-Result $Area 'versioning' FAIL "$($v.Json.Status) $($v.Err)" }
    $e = Invoke-Aws s3api get-bucket-encryption --bucket $Bucket
    $alg = @($e.Json.ServerSideEncryptionConfiguration.Rules)[0].ApplyServerSideEncryptionByDefault.SSEAlgorithm
    if ($alg -eq 'AES256') { Add-Result $Area 'default encryption SSE-S3' PASS } else { Add-Result $Area 'default encryption' FAIL "$alg $($e.Err)" }
    $p = Invoke-Aws s3api get-public-access-block --bucket $Bucket
    $c = $p.Json.PublicAccessBlockConfiguration
    if ($c -and $c.BlockPublicAcls -and $c.BlockPublicPolicy -and $c.IgnorePublicAcls -and $c.RestrictPublicBuckets) { Add-Result $Area 'public access fully blocked' PASS }
    else { Add-Result $Area 'public access block' FAIL $p.Err }
    $own = Invoke-Aws s3api get-bucket-ownership-controls --bucket $Bucket
    if (@($own.Json.OwnershipControls.Rules)[0].ObjectOwnership -eq 'BucketOwnerEnforced') { Add-Result $Area 'ACLs disabled (BucketOwnerEnforced)' PASS } else { Add-Result $Area 'object ownership' FAIL $own.Err }
    $pol = Invoke-Aws s3api get-bucket-policy --bucket $Bucket
    if ($pol.ExitCode -eq 0 -and $pol.Json.Policy -match 'aws:SecureTransport') { Add-Result $Area 'bucket policy denies non-HTTPS' PASS } else { Add-Result $Area 'HTTPS enforcement' FAIL $pol.Err }
}

# ---- Terraform state ------------------------------------------------------------
Test-BucketBaseline 'state' $stateBucket
$h = Invoke-Aws s3api head-object --bucket $stateBucket --key $stateKey
if ($h.ExitCode -eq 0) { Add-Result 'state' "remote state object exists ($stateKey)" PASS } else { Add-Result 'state' 'remote state object' FAIL $h.Err }
$backend = Get-Content -Raw -ErrorAction SilentlyContinue (Join-Path $devDir 'backend.hcl')
if ($backend -match 'use_lockfile\s*=\s*true') { Add-Result 'state' 'native S3 locking (use_lockfile = true)' PASS } else { Add-Result 'state' 'use_lockfile not set in backend.hcl' FAIL }
$tracked = Invoke-Native git @('-C', $RepoRoot, 'ls-files', '--', '*.tfstate', '*.tfstate.*')
if (-not $tracked.Out) { Add-Result 'state' 'no state files tracked by git' PASS } else { Add-Result 'state' 'state tracked by git' FAIL $tracked.Out }

# ---- data bucket ------------------------------------------------------------------
Test-BucketBaseline 's3' $dataBucket
$lc = Invoke-Aws s3api get-bucket-lifecycle-configuration --bucket $dataBucket
$abort = @($lc.Json.Rules | Where-Object { $_.AbortIncompleteMultipartUpload.DaysAfterInitiation -eq 7 })
if ($abort.Count -ge 1) { Add-Result 's3' 'abort incomplete multipart uploads after 7 days' PASS } else { Add-Result 's3' 'multipart abort rule' FAIL }
$currentExpiry = @($lc.Json.Rules | Where-Object { $_.Expiration -and $_.Filter.Prefix -ne 'smoke_tests/' })
if ($currentExpiry.Count -eq 0) { Add-Result 's3' 'no current-object expiration outside smoke_tests/' PASS } else { Add-Result 's3' 'current objects expire' FAIL (($currentExpiry | ForEach-Object ID) -join ',') }
$manifestRules = @($lc.Json.Rules | Where-Object { "$($_.Filter.Prefix)" -like 'manifests*' })
if ($manifestRules.Count -eq 0) { Add-Result 's3' 'manifests/ never expire' PASS } else { Add-Result 's3' 'manifests/ lifecycle rule exists' FAIL }

# ---- EC2 / EBS / SG -------------------------------------------------------------
$di = Invoke-Aws ec2 describe-instances --instance-ids $instanceId
$inst = @(@($di.Json.Reservations)[0].Instances)[0]
if ($inst.State.Name -eq 'running') { Add-Result 'ec2' 'instance running' PASS } else { Add-Result 'ec2' 'instance state' FAIL $inst.State.Name }
Add-Result 'ec2' "instance type $($inst.InstanceType)" $(if ($inst.InstanceType -eq 't3.medium') { 'PASS' } else { 'WARN' })
if ($inst.IamInstanceProfile.Arn -like "*instance-profile/$($o.ec2_instance_profile_name.value)") { Add-Result 'ec2' 'instance profile attached' PASS } else { Add-Result 'ec2' 'instance profile' FAIL $inst.IamInstanceProfile.Arn }
if ($inst.MetadataOptions.HttpTokens -eq 'required' -and $inst.MetadataOptions.HttpPutResponseHopLimit -eq 2) { Add-Result 'ec2' 'IMDSv2 required, hop limit 2' PASS } else { Add-Result 'ec2' 'IMDS options' FAIL ($inst.MetadataOptions | ConvertTo-Json -Compress) }
if (-not $inst.KeyName) { Add-Result 'ec2' 'no SSH key pair' PASS } else { Add-Result 'ec2' 'SSH key pair attached' FAIL $inst.KeyName }
$st = Invoke-Aws ec2 describe-instance-status --instance-ids $instanceId
$s0 = @($st.Json.InstanceStatuses)[0]
if ($s0 -and $s0.InstanceStatus.Status -eq 'ok' -and $s0.SystemStatus.Status -eq 'ok') { Add-Result 'ec2' 'status checks passed' PASS }
else { Add-Result 'ec2' 'status checks' PENDING 'not ok yet (initializing?) - rerun in a few minutes' }
$vols = Invoke-Aws ec2 describe-volumes --filters "Name=attachment.instance-id,Values=$instanceId"
foreach ($v in @($vols.Json.Volumes)) {
    if ($v.Encrypted) { Add-Result 'ec2' "EBS $($v.VolumeId) encrypted ($($v.Size) GiB $($v.VolumeType))" PASS } else { Add-Result 'ec2' "EBS $($v.VolumeId) NOT encrypted" FAIL }
}
if (@($vols.Json.Volumes | Where-Object { $_.VolumeId -eq $volumeId }).Count -eq 1) { Add-Result 'ec2' 'data volume attached' PASS } else { Add-Result 'ec2' 'data volume not attached' FAIL }
$sg = Invoke-Aws ec2 describe-security-groups --group-ids $sgId
$sg0 = @($sg.Json.SecurityGroups)[0]
if (@($sg0.IpPermissions).Count -eq 0) { Add-Result 'ec2' 'security group has no inbound rules' PASS } else { Add-Result 'ec2' 'inbound rules present' FAIL }
$egress = (@($sg0.IpPermissionsEgress) | ForEach-Object { "$($_.IpProtocol)/$($_.FromPort)" }) -join ','
Add-Result 'ec2' "egress rules: $egress" $(if ($egress -eq 'tcp/443') { 'PASS' } else { 'WARN' })

# ---- SSM ------------------------------------------------------------------------
$ssm = Invoke-Aws ssm describe-instance-information --filters "Key=InstanceIds,Values=$instanceId"
$ping = @($ssm.Json.InstanceInformationList)[0].PingStatus
if ($ping -eq 'Online') { Add-Result 'ssm' 'managed node Online' PASS } else { Add-Result 'ssm' 'managed node' FAIL "PingStatus=$ping" }
if (Test-Tool session-manager-plugin) { Add-Result 'ssm' 'Session Manager plugin installed (interactive test: see README)' PASS }
else { Add-Result 'ssm' 'Session Manager plugin' PENDING 'not installed; needed for aws ssm start-session' }

# ---- remote checks ------------------------------------------------------------
function Invoke-RemoteScript([string]$Script, [int]$TimeoutSec = 600) {
    $payload = @{
        InstanceIds  = @($instanceId)
        DocumentName = 'AWS-RunShellScript'
        Comment      = 'nba-analytics-platform smoke test (synthetic)'
        Parameters   = @{ commands = @($Script -split "`r?`n"); executionTimeout = @("$TimeoutSec") }
    } | ConvertTo-Json -Depth 6
    $f = Join-Path ([IO.Path]::GetTempPath()) ("ssm-cmd-{0}.json" -f [guid]::NewGuid())
    [IO.File]::WriteAllText($f, $payload)
    try { $send = Invoke-Aws ssm send-command --cli-input-json "file://$f" } finally { Remove-Item -Force $f }
    if ($send.ExitCode -ne 0) { return [pscustomobject]@{ Status = 'SendFailed'; Out = ''; Err = $send.Err } }
    $cid = $send.Json.Command.CommandId
    $deadline = (Get-Date).AddSeconds($TimeoutSec + 60)
    do {
        Start-Sleep -Seconds 5
        $inv = Invoke-Aws ssm get-command-invocation --command-id $cid --instance-id $instanceId
        $status = $inv.Json.Status
    } while (($status -in @('Pending', 'InProgress', 'Delayed', $null)) -and (Get-Date) -lt $deadline)
    return [pscustomobject]@{ Status = $status; Out = $inv.Json.StandardOutputContent; Err = $inv.Json.StandardErrorContent }
}

function ConvertFrom-KeyValue([string]$Text) {
    $h = @{}
    foreach ($line in ($Text -split "`r?`n")) { if ($line -match '^([a-z0-9_]+)=(.*)$') { $h[$Matches[1]] = $Matches[2] } }
    return $h
}

$remote = @'
#!/bin/bash
set +e
B='__BUCKET__'; R='__REGION__'; S='__SECRET__'; T='__STATE__'; L='__LOGGROUP__'
kv() { printf '%s=%s\n' "$1" "$(echo "$2" | tr '\n' ' ' | sed 's/ *$//')"; }
kv docker_version "$(docker --version 2>&1)"
kv compose_version "$(docker compose version 2>&1)"
kv aws_version "$(aws --version 2>&1)"
kv git_version "$(git --version 2>&1)"
kv docker_active "$(systemctl is-active docker)"
kv ssm_agent_active "$(systemctl is-active amazon-ssm-agent)"
kv data_mount "$(findmnt -no SOURCE,FSTYPE,TARGET /opt/nba-platform/data 2>&1)"
kv data_guard "$(/usr/local/sbin/nba-require-data-volume >/dev/null 2>&1 && echo ok || echo missing)"
kv fstab_uuid "$(grep -cE '^UUID=[^ ]+ /opt/nba-platform/data ' /etc/fstab)"
kv bootstrap_status "$(cat /var/lib/nba-platform/bootstrap-status.json 2>/dev/null)"
kv docker_tcp_listeners "$(ss -ltnp 2>/dev/null | grep -c dockerd)"
kv hello_world "$(docker run --rm public.ecr.aws/docker/library/hello-world:latest 2>&1 | grep -c 'Hello from Docker')"
kv imdsv1_host "$(curl -s -o /dev/null -w '%{http_code}' http://169.254.169.254/latest/meta-data/instance-id)"
docker pull -q public.ecr.aws/amazonlinux/amazonlinux:2023 >/dev/null 2>&1
kv imdsv2_container "$(docker run --rm public.ecr.aws/amazonlinux/amazonlinux:2023 curl -s -o /dev/null -w '%{http_code}' -X PUT -H 'X-aws-ec2-metadata-token-ttl-seconds: 60' http://169.254.169.254/latest/api/token 2>/dev/null)"
df -h / /opt/nba-platform/data | sed 's/^/df: /'
lsblk -o NAME,SIZE,TYPE,FSTYPE,MOUNTPOINTS | sed 's/^/lsblk: /'
K="smoke_tests/$(date -u +%Y%m%dT%H%M%SZ)-$RANDOM.txt"; F=$(mktemp)
echo "nba-analytics-platform synthetic smoke test $(date -u +%FT%TZ)" > "$F"
aws s3api put-object --bucket "$B" --key "$K" --body "$F" --region "$R" >/dev/null 2>&1; kv s3_put "$?"
aws s3api get-object --bucket "$B" --key "$K" --region "$R" "$F.back" >/dev/null 2>&1; kv s3_get "$?"
kv s3_roundtrip_match "$([ "$(sha256sum < "$F")" = "$(sha256sum < "$F.back")" ] && echo yes || echo no)"
kv s3_head_missing "$(aws s3api head-object --bucket "$B" --key smoke_tests/does-not-exist --region "$R" 2>&1 | grep -oE '\(404\)|\(403\)' | head -1)"
kv s3_list_prefix "$(aws s3api list-objects-v2 --bucket "$B" --prefix smoke_tests/ --max-keys 1 --region "$R" >/dev/null 2>&1 && echo ok || echo denied)"
kv s3_delete "$(aws s3api delete-object --bucket "$B" --key "$K" --region "$R" 2>&1 | grep -q AccessDenied && echo denied || echo ALLOWED)"
kv s3_put_unlisted_prefix "$(aws s3api put-object --bucket "$B" --key "unlisted/$K" --body "$F" --region "$R" 2>&1 | grep -q AccessDenied && echo denied || echo ALLOWED)"
kv state_bucket_access "$(aws s3api list-objects-v2 --bucket "$T" --max-keys 1 --region "$R" 2>&1 | grep -q AccessDenied && echo denied || echo ALLOWED)"
rm -f "$F" "$F.back"
out=$(aws secretsmanager get-secret-value --secret-id "$S" --region "$R" --query SecretString --output text 2>&1); rc=$?
if [ $rc -eq 0 ]; then
  kv secret_read "$(printf '%s' "$out" | python3 -c 'import json,sys
try:
    d = json.load(sys.stdin)
    print("ok_has_key" if isinstance(d, dict) and d.get("BBS_API_KEY") else "ok_missing_key")
except Exception:
    print("ok_not_json")')"
elif echo "$out" | grep -q ResourceNotFoundException; then kv secret_read pending_no_value
elif echo "$out" | grep -q AccessDenied; then kv secret_read denied
else kv secret_read error; fi
unset out
kv other_secret "$(aws secretsmanager get-secret-value --secret-id nba-analytics-platform/dev/not-permitted --region "$R" 2>&1 | grep -q AccessDenied && echo denied || echo ALLOWED)"
LS="smoke-test-$(date -u +%Y%m%dT%H%M%SZ)-$RANDOM"
aws logs create-log-stream --log-group-name "$L" --log-stream-name "$LS" --region "$R" >/dev/null 2>&1 &&
aws logs put-log-events --log-group-name "$L" --log-stream-name "$LS" --region "$R" \
  --log-events "timestamp=$(date +%s%3N),message=nba-analytics-platform synthetic smoke-test event" >/dev/null 2>&1
kv log_write "$?"
kv log_group_create "$(aws logs create-log-group --log-group-name /nba-analytics-platform/dev/not-permitted --region "$R" 2>&1 | grep -q AccessDenied && echo denied || echo ALLOWED)"
P=/opt/nba-platform/data/smoke_tests; mkdir -p "$P"
[ -f "$P/persistence.txt" ] || echo "written $(date -u +%FT%TZ) boot $(cat /proc/sys/kernel/random/boot_id)" > "$P/persistence.txt"
kv persistence_marker "$(cat "$P/persistence.txt")"
kv boot_id "$(cat /proc/sys/kernel/random/boot_id)"
'@
$remote = $remote.Replace('__BUCKET__', $dataBucket).Replace('__REGION__', $Region).Replace('__SECRET__', $secretArn).Replace('__STATE__', $stateBucket).Replace('__LOGGROUP__', $logGroups.ingestion)

$r = $null
if ($SkipRemote) { Add-Result 'remote' 'on-instance checks' SKIP '-SkipRemote' }
elseif ($ping -ne 'Online') { Add-Result 'remote' 'on-instance checks' PENDING 'instance not Online in SSM' }
else {
    Write-Host 'Running on-instance checks through SSM (1-3 minutes)...'
    $r = Invoke-RemoteScript $remote
    if ($r.Status -ne 'Success') { Add-Result 'remote' 'send-command' FAIL "$($r.Status) $($r.Err)" }
    $kv = ConvertFrom-KeyValue $r.Out
    ($r.Out -split "`r?`n" | Where-Object { $_ -match '^(df|lsblk): ' }) | ForEach-Object { Write-Host "    $_" }

    function Check-Kv([string]$Area, [string]$Key, [scriptblock]$Ok, [string]$Label, [string]$PendingWhen) {
        $val = $kv[$Key]
        if ($PendingWhen -and $val -eq $PendingWhen) { Add-Result $Area $Label PENDING $val }
        elseif (& $Ok $val) { Add-Result $Area $Label PASS $val }
        else { Add-Result $Area $Label FAIL "$val" }
    }
    Check-Kv 'ec2' 'docker_version' { param($v) $v -match '^Docker version' } 'docker --version'
    Check-Kv 'ec2' 'compose_version' { param($v) $v -match 'Docker Compose version' } 'docker compose version'
    Check-Kv 'ec2' 'aws_version' { param($v) $v -match '^aws-cli/2' } 'aws --version (v2)'
    Check-Kv 'ec2' 'git_version' { param($v) $v -match '^git version' } 'git --version'
    Check-Kv 'ec2' 'docker_active' { param($v) $v -eq 'active' } 'systemctl is-active docker'
    Check-Kv 'ssm' 'ssm_agent_active' { param($v) $v -eq 'active' } 'amazon-ssm-agent active'
    Check-Kv 'ec2' 'bootstrap_status' { param($v) $v -match '"status":"succeeded"' } 'bootstrap completed'
    Check-Kv 'ec2' 'docker_tcp_listeners' { param($v) $v -eq '0' } 'Docker socket not exposed on TCP'
    Check-Kv 'ec2' 'hello_world' { param($v) $v -match '^[1-9][0-9]*$' } 'docker runs a test container'
    Check-Kv 'ec2' 'imdsv1_host' { param($v) $v -eq '401' } 'IMDSv1 rejected on host (401)'
    Check-Kv 'ec2' 'imdsv2_container' { param($v) $v -eq '200' } 'IMDSv2 reachable from a container (hop limit 2)'
    Check-Kv 'persist' 'data_mount' { param($v) $v -match '/opt/nba-platform/data' -and $v -match 'xfs' } 'findmnt /opt/nba-platform/data'
    Check-Kv 'persist' 'fstab_uuid' { param($v) $v -eq '1' } 'fstab entry by UUID'
    Check-Kv 'persist' 'data_guard' { param($v) $v -eq 'ok' } 'nba-require-data-volume guard'
    Check-Kv 's3' 's3_put' { param($v) $v -eq '0' } 'EC2 role PutObject smoke_tests/'
    Check-Kv 's3' 's3_roundtrip_match' { param($v) $v -eq 'yes' } 'EC2 round trip content matches'
    Check-Kv 's3' 's3_head_missing' { param($v) $v -eq '(404)' } 'missing key returns 404 (existence checks work)'
    Check-Kv 's3' 's3_list_prefix' { param($v) $v -eq 'ok' } 'EC2 role ListBucket'
    Check-Kv 'iam' 's3_delete' { param($v) $v -eq 'denied' } 'EC2 role cannot DeleteObject'
    Check-Kv 'iam' 's3_put_unlisted_prefix' { param($v) $v -eq 'denied' } 'EC2 role cannot write outside allowed prefixes'
    Check-Kv 'iam' 'state_bucket_access' { param($v) $v -eq 'denied' } 'EC2 role cannot access Terraform state'
    Check-Kv 'iam' 'other_secret' { param($v) $v -eq 'denied' } 'EC2 role cannot read other secrets'
    Check-Kv 'iam' 'log_group_create' { param($v) $v -eq 'denied' } 'EC2 role cannot create log groups'
    Check-Kv 'secrets' 'secret_read' { param($v) $v -eq 'ok_has_key' } 'EC2 role retrieves BBS secret (value not printed)' 'pending_no_value'
    Check-Kv 'logs' 'log_write' { param($v) $v -eq '0' } 'synthetic log event written by EC2 role'
    $marker = $kv['persistence_marker']
    $bootBefore = $kv['boot_id']
}

# ---- persistence across reboot (approval required) -------------------------------
if ($r -and $ConfirmReboot) {
    Write-Host 'Rebooting the instance (approved with -ConfirmReboot)...' -ForegroundColor Yellow
    Invoke-Aws ec2 reboot-instances --instance-ids $instanceId | Out-Null
    Start-Sleep -Seconds 60
    $deadline = (Get-Date).AddMinutes(10)
    do {
        Start-Sleep -Seconds 15
        $ping2 = @((Invoke-Aws ssm describe-instance-information --filters "Key=InstanceIds,Values=$instanceId").Json.InstanceInformationList)[0].PingStatus
    } while ($ping2 -ne 'Online' -and (Get-Date) -lt $deadline)
    $after = Invoke-RemoteScript @'
#!/bin/bash
echo "boot_id=$(cat /proc/sys/kernel/random/boot_id)"
echo "data_mount=$(findmnt -no SOURCE,FSTYPE,TARGET /opt/nba-platform/data)"
echo "persistence_marker=$(cat /opt/nba-platform/data/smoke_tests/persistence.txt 2>&1)"
echo "docker_active=$(systemctl is-active docker)"
'@ 120
    $kv2 = ConvertFrom-KeyValue $after.Out
    if ($kv2['boot_id'] -and $kv2['boot_id'] -ne $bootBefore) { Add-Result 'persist' 'instance rebooted (new boot id)' PASS } else { Add-Result 'persist' 'reboot not observed' FAIL }
    if ($kv2['persistence_marker'] -eq $marker) { Add-Result 'persist' 'marker file survived reboot' PASS } else { Add-Result 'persist' 'marker after reboot' FAIL $kv2['persistence_marker'] }
    if ($kv2['data_mount'] -match 'xfs' -and $kv2['docker_active'] -eq 'active') { Add-Result 'persist' 'volume remounted and Docker started after reboot' PASS } else { Add-Result 'persist' 'post-reboot mount/docker' FAIL ($kv2 | ConvertTo-Json -Compress) }
}
elseif ($r) { Add-Result 'persist' 'survives reboot' PENDING 'marker written; rerun with -ConfirmReboot to reboot and verify' }

# ---- IAM policy simulation -------------------------------------------------------
function Test-Sim([string]$Label, [string]$Action, [string]$Resource, [bool]$ExpectAllowed) {
    $s = Invoke-Aws iam simulate-principal-policy --policy-source-arn $roleArn --action-names $Action --resource-arns $Resource
    if ($s.ExitCode -ne 0) { Add-Result 'iam' $Label FAIL $s.Err; return }
    $decision = @($s.Json.EvaluationResults)[0].EvalDecision
    $ok = (($decision -eq 'allowed') -eq $ExpectAllowed)
    Add-Result 'iam' "$Label (simulated)" $(if ($ok) { 'PASS' } else { 'FAIL' }) $decision
}
$b = "arn:aws:s3:::$dataBucket"
Test-Sim 'PutObject raw/' 's3:PutObject' "$b/raw/box_scores/x.json" $true
Test-Sim 'GetObject normalized/' 's3:GetObject' "$b/normalized/player_game_stats/x.jsonl" $true
Test-Sim 'DeleteObject raw/ denied' 's3:DeleteObject' "$b/raw/box_scores/x.json" $false
Test-Sim 'DeleteObjectVersion denied' 's3:DeleteObjectVersion' "$b/raw/box_scores/x.json" $false
Test-Sim 'GetObject on state bucket denied' 's3:GetObject' "arn:aws:s3:::$stateBucket/$stateKey" $false
Test-Sim 'GetObject on unrelated bucket denied' 's3:GetObject' 'arn:aws:s3:::some-unrelated-bucket/x' $false
Test-Sim 'GetSecretValue on project secret' 'secretsmanager:GetSecretValue' $secretArn $true
Test-Sim 'GetSecretValue on other secret denied' 'secretsmanager:GetSecretValue' "arn:aws:secretsmanager:${Region}:${ExpectedAccountId}:secret:other-AbCdEf" $false
Test-Sim 'iam:PassRole denied' 'iam:PassRole' $roleArn $false

# ---- GitHub OIDC trust ------------------------------------------------------------
# The CI roles live in the human-applied infrastructure/cicd root.
$cicdDir = Join-Path $InfraRoot 'cicd'
$c = $null
try { $c = (terraform "-chdir=$cicdDir" output -json 2>$null | Out-String) | ConvertFrom-Json } catch { $c = $null }
if ($c -and $c.tf_plan_role_arn) {
    foreach ($pair in @(@($c.tf_plan_role_arn.value, $c.plan_subject.value), @($c.tf_apply_role_arn.value, $c.apply_subject.value))) {
        $roleName = ($pair[0] -split '/')[-1]
        $gr = Invoke-Aws iam get-role --role-name $roleName
        $doc = $gr.Json.Role.AssumeRolePolicyDocument
        if ($doc -is [string]) { $doc = [uri]::UnescapeDataString($doc) | ConvertFrom-Json }
        $stmt = @($doc.Statement)[0]
        $sub = $stmt.Condition.StringEquals.'token.actions.githubusercontent.com:sub'
        $aud = $stmt.Condition.StringEquals.'token.actions.githubusercontent.com:aud'
        $hasLike = [bool]($stmt.Condition.PSObject.Properties.Name -match 'Like')
        if ($sub -eq $pair[1] -and $aud -eq 'sts.amazonaws.com' -and -not $hasLike) { Add-Result 'iam' "$roleName trust limited to $sub" PASS }
        else { Add-Result 'iam' "$roleName trust policy" FAIL ($stmt.Condition | ConvertTo-Json -Compress -Depth 5) }
        if ($gr.Json.Role.PermissionsBoundary) { Add-Result 'iam' "$roleName has a permissions boundary" WARN 'unexpected' }
    }
    $rr = Invoke-Aws iam get-role --role-name (($roleArn -split '/')[-1])
    if ($rr.Json.Role.PermissionsBoundary.PermissionsBoundaryArn -eq $c.runtime_boundary_policy_arn.value) { Add-Result 'iam' 'EC2 runtime role has the runtime permissions boundary' PASS }
    else { Add-Result 'iam' 'EC2 runtime role permissions boundary' FAIL "$($rr.Json.Role.PermissionsBoundary.PermissionsBoundaryArn)" }
}
else { Add-Result 'iam' 'GitHub OIDC roles' SKIP 'no outputs from infrastructure/cicd (init it with its backend.hcl first)' }

# ---- CloudWatch Logs ----------------------------------------------------------------
$lg = Invoke-Aws logs describe-log-groups --log-group-name-prefix '/nba-analytics-platform/dev/'
foreach ($name in @($logGroups.PSObject.Properties | ForEach-Object { $_.Value })) {
    $g = @($lg.Json.logGroups | Where-Object { $_.logGroupName -eq $name })[0]
    if ($g -and $g.retentionInDays -eq 7) { Add-Result 'logs' "$name (7-day retention)" PASS } elseif ($g) { Add-Result 'logs' "$name retention $($g.retentionInDays)" WARN } else { Add-Result 'logs' "$name missing" FAIL }
}
$bs = Invoke-Aws logs describe-log-streams --log-group-name $logGroups.bootstrap --max-items 5
if (@($bs.Json.logStreams).Count -ge 1) { Add-Result 'logs' 'bootstrap log uploaded by the instance' PASS } else { Add-Result 'logs' 'bootstrap log stream' PENDING 'none yet' }
Add-Result 'logs' 'ingestion/Airflow log forwarding' 'NOT RUN' 'applications not deployed in Phase 2'

# ---- Budget -------------------------------------------------------------------------
$bd = Invoke-Aws budgets describe-budget --account-id $ExpectedAccountId --budget-name $budgetName
if ($bd.Json.Budget.BudgetLimit.Amount -and [decimal]$bd.Json.Budget.BudgetLimit.Amount -eq 50) { Add-Result 'budget' "$budgetName = 50 USD monthly" PASS } else { Add-Result 'budget' 'budget amount' FAIL $bd.Err }
$nt = Invoke-Aws budgets describe-notifications-for-budget --account-id $ExpectedAccountId --budget-name $budgetName
$got = (@($nt.Json.Notifications) | ForEach-Object { "{0}:{1}" -f $_.NotificationType, ([double]$_.Threshold).ToString([Globalization.CultureInfo]::InvariantCulture) } | Sort-Object) -join ','
if ($got -eq 'ACTUAL:25,ACTUAL:40,ACTUAL:50,FORECASTED:50') { Add-Result 'budget' "thresholds $got" PASS } else { Add-Result 'budget' "thresholds $got" FAIL }
$n0 = @($nt.Json.Notifications)[0]
if ($n0) {
    $subs = Invoke-Aws budgets describe-subscribers-for-notification --account-id $ExpectedAccountId --budget-name $budgetName --notification "NotificationType=$($n0.NotificationType),ComparisonOperator=$($n0.ComparisonOperator),Threshold=$($n0.Threshold),ThresholdType=$($n0.ThresholdType)"
    $emails = @($subs.Json.Subscribers | Where-Object { $_.SubscriptionType -eq 'EMAIL' } | ForEach-Object Address)
    if ($ExpectedBudgetEmail) {
        if ($emails -contains $ExpectedBudgetEmail) { Add-Result 'budget' 'notification email matches' PASS } else { Add-Result 'budget' 'notification email' FAIL "$($emails.Count) subscriber(s), expected address not found" }
    }
    else { Add-Result 'budget' "email subscribers: $($emails.Count)" WARN 'pass -ExpectedBudgetEmail to verify the address' }
}

# ---- second plan (idempotency) ---------------------------------------------------
if (-not $SkipSecondPlan) {
    $p = Invoke-Native terraform @("-chdir=$devDir", 'plan', '-input=false', '-detailed-exitcode', '-no-color', '-lock-timeout=60s')
    switch ($p.ExitCode) {
        0 { Add-Result 'terraform' 'second plan: No changes' PASS }
        2 { Add-Result 'terraform' 'second plan shows changes (drift)' FAIL (($p.Out -split "`r?`n" | Where-Object { $_ -match '^\s+[-+~]|will be|must be' } | Select-Object -First 15) -join ' | ') }
        default { Add-Result 'terraform' 'second plan errored' FAIL $p.Err }
    }
}

$failed = Write-ResultSummary
exit [int]($failed -gt 0)
