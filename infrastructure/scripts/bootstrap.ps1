<#
.SYNOPSIS
  Stage B: plan the Terraform state bucket (local state). Never applies.

.DESCRIPTION
  Verifies the AWS identity and account, then runs init, fmt -check, validate
  and plan -out=bootstrap.tfplan in infrastructure/bootstrap. Review the plan,
  then apply it yourself:
      terraform -chdir=infrastructure/bootstrap apply bootstrap.tfplan

.EXAMPLE
  .\infrastructure\scripts\bootstrap.ps1 -ExpectedAccountId 123456789012 -AwsProfile admin -Owner "your-name"
#>
[CmdletBinding()]
param(
    [Parameter(Mandatory = $true)][ValidatePattern('^\d{12}$')][string]$ExpectedAccountId,
    [string]$AwsProfile,
    [string]$Region = 'us-east-2',
    [string]$Owner = 'unassigned'
)

. "$PSScriptRoot\lib\common.ps1"
$script:AwsProfile = $AwsProfile
$script:AwsRegion = $Region
if ($AwsProfile) { $env:AWS_PROFILE = $AwsProfile }

Assert-Terraform
Assert-AwsIdentity -ExpectedAccountId $ExpectedAccountId | Out-Null

$dir = Join-Path $InfraRoot 'bootstrap'
$tfvars = @("-var=expected_account_id=$ExpectedAccountId", "-var=aws_region=$Region", "-var=owner=$Owner")
if ($AwsProfile) { $tfvars += "-var=aws_profile=$AwsProfile" }

if (Test-Path (Join-Path $dir 'terraform.tfstate')) {
    Write-Warning 'Local bootstrap state exists: the state bucket was probably created already. The plan below should show no changes.'
}

terraform "-chdir=$dir" init -input=false
if ($LASTEXITCODE -ne 0) { throw 'terraform init failed' }
terraform "-chdir=$dir" fmt -check -recursive
if ($LASTEXITCODE -ne 0) { throw 'terraform fmt -check failed (run terraform fmt -recursive)' }
terraform "-chdir=$dir" validate
if ($LASTEXITCODE -ne 0) { throw 'terraform validate failed' }
terraform "-chdir=$dir" plan -input=false "-out=bootstrap.tfplan" @tfvars
if ($LASTEXITCODE -ne 0) { throw 'terraform plan failed' }

Write-Host ''
Write-Host 'Plan saved to infrastructure/bootstrap/bootstrap.tfplan. NOTHING has been applied.' -ForegroundColor Yellow
Write-Host 'After reviewing and approving it:'
Write-Host '    terraform -chdir=infrastructure/bootstrap apply bootstrap.tfplan'
Write-Host '    terraform -chdir=infrastructure/bootstrap output -raw dev_backend_hcl | Set-Content -Encoding ascii infrastructure/environments/dev/backend.hcl'
Write-Host '    terraform -chdir=infrastructure/bootstrap output -raw cicd_backend_hcl | Set-Content -Encoding ascii infrastructure/cicd/backend.hcl'
Write-Host 'Add  profile = "<sso-profile>"  to both backend.hcl files if you use a named profile.'
Write-Host 'Then back up infrastructure/bootstrap/terraform.tfstate (see infrastructure/bootstrap/README.md).'
