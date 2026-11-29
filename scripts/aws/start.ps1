<#
.SYNOPSIS
  Start the server and wait until Session Manager can reach it. The app's
  containers restart by themselves (restart: unless-stopped).
#>
. "$PSScriptRoot\_common.ps1"
$o = Get-TfOutputs
Invoke-Native aws ec2 start-instances --region $o.region --instance-ids $o.instance_id --output text | Out-Null
Write-Host "Starting $($o.instance_id) ..."
Invoke-Native aws ec2 wait instance-running --region $o.region --instance-ids $o.instance_id
Wait-SsmOnline $o
Write-Host "Running and reachable through Session Manager. Next: .\scripts\aws\connect.ps1"
