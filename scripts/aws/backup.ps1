<#
.SYNOPSIS
  Back the database up to S3 now (also done by stop.ps1). Lists the backups.
#>
. "$PSScriptRoot\_common.ps1"
$o = Get-TfOutputs
Invoke-OnInstance -Comment 'rootcause backup' -Commands @('/opt/rootcause/app/backup.sh')
Invoke-Native aws s3 ls "s3://$($o.ops_bucket)/backups/" --region $o.region
