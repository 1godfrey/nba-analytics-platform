# Shared helpers for the infrastructure scripts (Windows PowerShell 5.1+).
# Dot-source:  . "$PSScriptRoot\lib\common.ps1"
# Never prints secret values. AWS CLI output is captured, not echoed.

$ErrorActionPreference = 'Continue'
Set-StrictMode -Version 2.0

$script:InfraRoot = (Resolve-Path (Join-Path $PSScriptRoot '..\..')).Path
$script:RepoRoot = (Resolve-Path (Join-Path $script:InfraRoot '..')).Path
$script:Results = New-Object System.Collections.ArrayList

function Add-Result {
    param([string]$Area, [string]$Check, [ValidateSet('PASS', 'FAIL', 'WARN', 'PENDING', 'SKIP', 'NOT RUN')][string]$Status, [string]$Detail = '')
    [void]$script:Results.Add([pscustomobject]@{ Area = $Area; Check = $Check; Status = $Status; Detail = $Detail })
    $color = @{ PASS = 'Green'; FAIL = 'Red'; WARN = 'Yellow'; PENDING = 'Cyan'; SKIP = 'DarkGray'; 'NOT RUN' = 'DarkGray' }[$Status]
    Write-Host ("[{0,-7}] {1,-12} {2}{3}" -f $Status, $Area, $Check, $(if ($Detail) { " - $Detail" } else { '' })) -ForegroundColor $color
}

function Write-ResultSummary {
    Write-Host ''
    $script:Results | Group-Object Status | Sort-Object Name | ForEach-Object { Write-Host ("{0,-8} {1}" -f $_.Name, $_.Count) }
    $failed = @($script:Results | Where-Object { $_.Status -eq 'FAIL' }).Count
    if ($failed -gt 0) { Write-Host "$failed check(s) FAILED" -ForegroundColor Red }
    return $failed
}

# Runs a native command; returns @{ ExitCode; Out (string); Err (string) }.
function Invoke-Native {
    param([string]$FilePath, [string[]]$Arguments)
    # PowerShell 5.1 wraps native stderr lines in ErrorRecords; split them out.
    $all = & $FilePath @Arguments 2>&1
    $code = $LASTEXITCODE
    $out = @($all | Where-Object { $_ -isnot [System.Management.Automation.ErrorRecord] })
    $err = @($all | Where-Object { $_ -is [System.Management.Automation.ErrorRecord] } | ForEach-Object { $_.Exception.Message })
    return [pscustomobject]@{ ExitCode = $code; Out = (($out | Out-String).Trim()); Err = (($err -join "`n").Trim()) }
}

# Dot-sourced into the calling script's scope, where -AwsProfile is a parameter of the
# same name: initialise only when it does not exist, never overwrite it.
if (-not (Get-Variable -Name AwsProfile -Scope Script -ErrorAction SilentlyContinue)) { $script:AwsProfile = $null }
if (-not (Get-Variable -Name AwsRegion -Scope Script -ErrorAction SilentlyContinue)) { $script:AwsRegion = 'us-east-2' }

function Invoke-Aws {
    param([Parameter(ValueFromRemainingArguments = $true)][string[]]$AwsArgs)
    $all = @($AwsArgs) + @('--region', $script:AwsRegion, '--output', 'json')
    if ($script:AwsProfile) { $all += @('--profile', $script:AwsProfile) }
    $r = Invoke-Native -FilePath 'aws' -Arguments $all
    $json = $null
    if ($r.ExitCode -eq 0 -and $r.Out) { try { $json = $r.Out | ConvertFrom-Json } catch { $json = $null } }
    return [pscustomobject]@{ ExitCode = $r.ExitCode; Json = $json; Out = $r.Out; Err = $r.Err }
}

function Test-Tool {
    param([string]$Name)
    return [bool](Get-Command $Name -ErrorAction SilentlyContinue)
}

# Confirms the caller identity BEFORE anything else touches AWS.
function Assert-AwsIdentity {
    param([Parameter(Mandatory = $true)][string]$ExpectedAccountId)
    $id = Invoke-Aws sts get-caller-identity
    if ($id.ExitCode -ne 0) { throw "AWS authentication failed. Run 'aws sso login --profile <profile>' (or configure credentials). $($id.Err)" }
    $account = $id.Json.Account
    $arn = $id.Json.Arn
    Write-Host "AWS identity: $arn (account $account, region $script:AwsRegion)"
    if ($account -ne $ExpectedAccountId) { throw "Account mismatch: expected $ExpectedAccountId, got $account. Refusing to continue." }
    if ($arn -match ':user/') {
        Write-Warning 'This identity is an IAM user with long-term access keys. IAM Identity Center (aws sso login) is recommended.'
    }
    return $id.Json
}

function Assert-Terraform {
    if (-not (Test-Tool terraform)) { throw 'terraform is not installed (winget install Hashicorp.Terraform).' }
    $v = (terraform version -json | ConvertFrom-Json).terraform_version
    if ([version]$v -lt [version]'1.11.0') { throw "Terraform $v is too old; >= 1.11 is required for native S3 locking." }
    Write-Host "Terraform $v"
}
