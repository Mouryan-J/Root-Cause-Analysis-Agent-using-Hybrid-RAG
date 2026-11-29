<#
.SYNOPSIS
  Build the two images on this computer, push them to ECR and deploy them on
  the server. The GitHub workflow (.github/workflows/deploy.yml) does the same
  from a commit on main; use this for the first deploy or without GitHub.
.PARAMETER Tag
  Image tag. Default: the current commit, plus a timestamp if the working tree has changes.
#>
param([string]$Tag)
. "$PSScriptRoot\_common.ps1"
$o = Get-TfOutputs

if (-not $Tag) {
    $Tag = (Invoke-Native git -C $RepoRoot rev-parse --short=12 HEAD).Trim()
    $dirty = Invoke-Native git -C $RepoRoot status --porcelain -- src frontend scripts data infra Dockerfile pyproject.toml uv.lock
    if ($dirty) { $Tag = "$Tag-dev-$(Get-Date -Format yyyyMMddHHmmss)" }
}
$apiImage = "$($o.ecr_repositories.api):$Tag"
$frontendImage = "$($o.ecr_repositories.frontend):$Tag"
$apiRepo = ($o.ecr_repositories.api -split '/')[-1]
$frontendRepo = ($o.ecr_repositories.frontend -split '/')[-1]

# Tags are immutable in ECR: if this tag was pushed before, deploy those images.
Invoke-NativeQuiet aws ecr describe-images --region $o.region --repository-name $apiRepo --image-ids "imageTag=$Tag" | Out-Null
$apiExists = $LASTEXITCODE -eq 0
Invoke-NativeQuiet aws ecr describe-images --region $o.region --repository-name $frontendRepo --image-ids "imageTag=$Tag" | Out-Null
if ($apiExists -and $LASTEXITCODE -eq 0) {
    Write-Host "== images for $Tag are already in ECR; reusing them"
} else {
    Write-Host "== build $Tag"
    Invoke-Native docker build --platform linux/amd64 -t $apiImage $RepoRoot
    $publicMode = if ($o.public_access) { 'true' } else { 'false' }
    Invoke-Native docker build --platform linux/amd64 --build-arg "NEXT_PUBLIC_PUBLIC_MODE=$publicMode" -t $frontendImage (Join-Path $RepoRoot 'frontend')

    Write-Host "== push"
    # The two programs pass the ECR password to each other inside cmd.exe, so it
    # never goes through PowerShell: Windows PowerShell 5.1 can put a byte-order
    # mark in front of text it pipes to a program, and ECR then rejects the
    # password (400 Bad Request).
    & cmd /d /s /c "aws ecr get-login-password --region $($o.region) | docker login --username AWS --password-stdin $($o.registry)" | Out-Null
    if ($LASTEXITCODE -ne 0) { throw 'docker login to ECR failed' }
    Invoke-Native docker push $apiImage | Out-Null
    Invoke-Native docker push $frontendImage | Out-Null
}

Write-Host "== upload the deploy bundle"
Invoke-Native aws s3 cp (Join-Path $RepoRoot 'infra\server') "s3://$($o.ops_bucket)/deploy/$Tag/" --recursive --region $o.region --only-show-errors

Write-Host "== deploy on the server"
# A server Terraform just created (or rebuilt) needs a minute before Session
# Manager reaches it and its first boot has installed Docker and Compose.
Wait-SsmOnline $o 600
Invoke-OnInstance -Comment "rootcause deploy $Tag" -Commands @(
    'set -e'
    'cloud-init status --wait >/dev/null 2>&1 || true'
    "docker compose version >/dev/null || { echo 'Docker Compose is missing: the first boot did not finish (see /var/log/cloud-init-output.log)' >&2; exit 1; }"
    'install -d -m 0700 /opt/rootcause/app'
    "aws s3 cp --recursive s3://$($o.ops_bucket)/deploy/$Tag/ /opt/rootcause/app/ --region $($o.region) --only-show-errors"
    'chmod 700 /opt/rootcause/app/*.sh'
    "/opt/rootcause/app/deploy.sh '$Tag'"
)
if ($o.public_url) { Write-Host "Deployed $Tag. Public link: $($o.public_url)" }
else { Write-Host "Deployed $Tag. Open it with .\scripts\aws\connect.ps1" }
