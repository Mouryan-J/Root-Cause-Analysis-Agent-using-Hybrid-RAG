<#
.SYNOPSIS
  Open the app: forward a local port to the frontend on the server through
  Session Manager. Keep this window open, browse to http://localhost:<LocalPort>,
  and press Ctrl+C to disconnect. Needs the Session Manager plugin for the AWS CLI.
.PARAMETER LocalPort
  Port on your computer (default 3000; use another if the local Docker stack is running).
#>
param([int]$LocalPort = 3000)
. "$PSScriptRoot\_common.ps1"
$o = Get-TfOutputs
if (-not (Get-Command session-manager-plugin -ErrorAction SilentlyContinue)) {
    throw "Install the Session Manager plugin for the AWS CLI first (see docs/deploy-aws.md)."
}
$params = Write-JsonFile @{ portNumber = @('3000'); localPortNumber = @("$LocalPort") }
try {
    Write-Host "Forwarding http://localhost:$LocalPort -> $($o.instance_id):3000 (Ctrl+C to stop)"
    & aws ssm start-session --region $o.region --target $o.instance_id `
        --document-name AWS-StartPortForwardingSession --parameters "file://$params"
} finally { Remove-Item $params -ErrorAction SilentlyContinue }
