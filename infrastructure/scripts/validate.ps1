<#
.SYNOPSIS
  Offline static validation. No AWS credentials, no AWS API calls, no backend.

.DESCRIPTION
  1. terraform fmt -check -recursive
  2. terraform init -backend=false + validate for every root configuration
  3. terraform test (mock provider) for every module with tests/
  4. Secret scan of infrastructure/ (prints file names only, never values)
  5. Optional scanners (tflint, checkov, trivy) when installed

.EXAMPLE
  .\infrastructure\scripts\validate.ps1
#>
[CmdletBinding()]
param()

. "$PSScriptRoot\lib\common.ps1"
Assert-Terraform

# --- 1. formatting ------------------------------------------------------------
$fmt = Invoke-Native terraform @("-chdir=$InfraRoot", 'fmt', '-check', '-recursive', '-no-color')
if ($fmt.ExitCode -eq 0) { Add-Result 'static' 'terraform fmt -check -recursive' PASS }
else { Add-Result 'static' 'terraform fmt -check -recursive' FAIL ("unformatted: " + ($fmt.Out -replace "`r?`n", ', ')) }

# --- 2. validate roots --------------------------------------------------------
foreach ($root in 'bootstrap', 'cicd', 'environments/dev') {
    $dir = Join-Path $InfraRoot $root
    $init = Invoke-Native terraform @("-chdir=$dir", 'init', '-backend=false', '-input=false', '-no-color')
    if ($init.ExitCode -ne 0) { Add-Result 'static' "init $root" FAIL $init.Err; continue }
    $val = Invoke-Native terraform @("-chdir=$dir", 'validate', '-no-color')
    if ($val.ExitCode -eq 0) { Add-Result 'static' "validate $root" PASS }
    else { Add-Result 'static' "validate $root" FAIL ($val.Err + $val.Out) }
}

# --- 3. module tests (mock provider) -----------------------------------------
Get-ChildItem (Join-Path $InfraRoot 'modules') -Directory | ForEach-Object {
    $dir = $_.FullName
    $name = $_.Name
    $init = Invoke-Native terraform @("-chdir=$dir", 'init', '-backend=false', '-input=false', '-no-color')
    if ($init.ExitCode -ne 0) { Add-Result 'test' "init module $name" FAIL $init.Err; return }
    if (Test-Path (Join-Path $dir 'tests')) {
        $t = Invoke-Native terraform @("-chdir=$dir", 'test', '-no-color')
        $summary = ($t.Out -split "`r?`n" | Where-Object { $_ -match '^(Success|Failure)!' }) -join ' '
        if ($t.ExitCode -eq 0) { Add-Result 'test' "terraform test modules/$name" PASS $summary }
        else { Add-Result 'test' "terraform test modules/$name" FAIL ($summary + ' ' + $t.Err) }
    }
    else {
        $val = Invoke-Native terraform @("-chdir=$dir", 'validate', '-no-color')
        if ($val.ExitCode -eq 0) { Add-Result 'test' "validate modules/$name (no tests)" PASS }
        else { Add-Result 'test' "validate modules/$name" FAIL $val.Err }
    }
}

# --- 4. secret scan -------------------------------------------------------------
$patterns = @{
    'AWS access key id'      = 'A(KIA|SIA)[0-9A-Z]{16}'
    'AWS secret key literal' = '(?i)aws_secret_access_key\s*[=:]\s*["'']?[A-Za-z0-9/+]{40}'
    'private key block'      = '-----BEGIN [A-Z ]*PRIVATE KEY-----'
    'bearer token literal'   = '(?i)bearer\s+[A-Za-z0-9._-]{20,}'
}
$files = Get-ChildItem $InfraRoot -Recurse -File | Where-Object { $_.FullName -notmatch '\\\.terraform\\' -and $_.Extension -ne '.exe' }
$hits = @()
foreach ($f in $files) {
    $text = Get-Content -Raw -ErrorAction SilentlyContinue $f.FullName
    if (-not $text) { continue }
    foreach ($k in $patterns.Keys) { if ($text -match $patterns[$k]) { $hits += "$($f.Name) ($k)" } }
}
# Compare against the real BBS key from .env WITHOUT printing it.
$envFile = Join-Path $RepoRoot '.env'
if (Test-Path $envFile) {
    $line = Select-String -Path $envFile -Pattern '^\s*BBS_API_KEY\s*=\s*(.+)$' | Select-Object -First 1
    if ($line) {
        $key = $line.Matches[0].Groups[1].Value.Trim().Trim('"').Trim("'")
        if ($key.Length -ge 8) {
            foreach ($f in $files) {
                $text = Get-Content -Raw -ErrorAction SilentlyContinue $f.FullName
                if ($text -and $text.Contains($key)) { $hits += "$($f.Name) (BBS_API_KEY value)" }
            }
        }
        Remove-Variable key -ErrorAction SilentlyContinue
    }
}
if ($hits.Count -eq 0) { Add-Result 'secrets' "scan of $($files.Count) infrastructure files" PASS }
else { Add-Result 'secrets' 'scan of infrastructure files' FAIL ($hits -join '; ') }

$tracked = Invoke-Native git @('-C', $RepoRoot, 'ls-files', '--', '*.tfstate', '*.tfstate.*', '*.tfplan', '*terraform.tfvars', '*backend.hcl')
if (-not $tracked.Out) { Add-Result 'secrets' 'no state/plan/tfvars/backend.hcl tracked by git' PASS }
else { Add-Result 'secrets' 'state/plan/tfvars tracked by git' FAIL $tracked.Out }

# --- 5. optional scanners -------------------------------------------------------
if (Test-Tool tflint) {
    $r = Invoke-Native tflint @("--chdir=$InfraRoot", '--recursive', '--no-color')
    if ($r.ExitCode -eq 0) { Add-Result 'optional' 'tflint' PASS } else { Add-Result 'optional' 'tflint' FAIL $r.Out }
}
else { Add-Result 'optional' 'tflint' 'NOT RUN' 'not installed (winget install TerraformLinters.tflint)' }
if (Test-Tool checkov) {
    $r = Invoke-Native checkov @('-d', $InfraRoot, '--quiet', '--compact', '--framework', 'terraform')
    if ($r.ExitCode -eq 0) { Add-Result 'optional' 'checkov' PASS } else { Add-Result 'optional' 'checkov' WARN 'findings reported; review output' }
}
else { Add-Result 'optional' 'checkov' 'NOT RUN' 'not installed (pip install checkov)' }
if (Test-Tool trivy) {
    $r = Invoke-Native trivy @('config', '--quiet', '--exit-code', '1', $InfraRoot)
    if ($r.ExitCode -eq 0) { Add-Result 'optional' 'trivy config' PASS } else { Add-Result 'optional' 'trivy config' WARN 'findings reported; review output' }
}
else { Add-Result 'optional' 'trivy config' 'NOT RUN' 'not installed (winget install AquaSecurity.Trivy)' }

$failed = Write-ResultSummary
exit [int]($failed -gt 0)
