<#
.SYNOPSIS
  Back the database up to S3, then stop the server (you pay for compute only
  while it runs; the disk and the backups stay).
.PARAMETER SkipBackup
  Stop without taking a backup first.
#>
param([switch]$SkipBackup)
. "$PSScriptRoot\_common.ps1"
$o = Get-TfOutputs
if (-not $SkipBackup) {
    Invoke-OnInstance -Comment 'rootcause backup before stop' -Commands @('/opt/rootcause/app/backup.sh')
}
Invoke-Native aws ec2 stop-instances --region $o.region --instance-ids $o.instance_id --output text | Out-Null
Write-Host "Stopping $($o.instance_id) ..."
Invoke-Native aws ec2 wait instance-stopped --region $o.region --instance-ids $o.instance_id
Write-Host "Stopped."
