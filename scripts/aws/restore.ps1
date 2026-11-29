<#
.SYNOPSIS
  Replace the server's database with a backup from S3.
.PARAMETER Key
  The backup's key, e.g. backups/rootcause-20261201T120000Z.dump (see backup.ps1's list).
#>
param([Parameter(Mandatory)][ValidatePattern('^backups/[A-Za-z0-9._-]+\.dump$')][string]$Key)
. "$PSScriptRoot\_common.ps1"
$answer = Read-Host "This replaces all data on the server with $Key. Type 'restore' to continue"
if ($answer -ne 'restore') { Write-Host 'Cancelled.'; return }
Invoke-OnInstance -Comment 'rootcause restore' -Commands @("/opt/rootcause/app/restore.sh '$Key'")
