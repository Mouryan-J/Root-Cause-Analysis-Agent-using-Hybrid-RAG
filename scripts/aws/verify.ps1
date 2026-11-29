<#
.SYNOPSIS
  Check Phase 5's "done when" from your computer.
    Public link (public_access = true):
      1. the only inbound rule is port 80 from CloudFront's address range,
      2. direct connections to the server fail (80, 3000, 8000, 22, 5432),
      3. the public HTTPS link serves the app, and the API answers through it,
      4. Session Manager reaches the server and the app is healthy on it.
    Private (public_access = false): no inbound rules at all, and optionally the
    app through your port forward (-LocalPort, with connect.ps1 running).
#>
param([int]$LocalPort = 0)
. "$PSScriptRoot\_common.ps1"
$o = Get-TfOutputs
$results = New-Object System.Collections.Generic.List[object]
function Add-Result($Check, [bool]$Pass, $Detail) { $results.Add([pscustomobject]@{ Check = $Check; Result = $(if ($Pass) { 'PASS' } else { 'FAIL' }); Detail = $Detail }) }

function Test-Tcp([string]$Address, [int]$Port, [int]$TimeoutMs = 4000) {
    $client = New-Object Net.Sockets.TcpClient
    try { return ($client.ConnectAsync($Address, $Port).Wait($TimeoutMs) -and $client.Connected) }
    catch { return $false }
    finally { $client.Dispose() }
}

function Get-Status([string]$Url, [hashtable]$Headers = @{}) {
    # HTTP status without following redirects; 0 if there was no response.
    # Not Invoke-WebRequest -MaximumRedirection 0: Windows PowerShell 5.1 reports
    # a redirect as an error with no status code, so a 301 would read as 0.
    $request = [Net.HttpWebRequest]::Create($Url)
    $request.AllowAutoRedirect = $false
    $request.Timeout = 20000
    foreach ($k in $Headers.Keys) { $request.Headers[$k] = $Headers[$k] }
    try { $response = $request.GetResponse() }
    catch [Net.WebException] { $response = $_.Exception.Response }
    if (-not $response) { return 0 }
    try { return [int]$response.StatusCode } finally { $response.Close() }
}

# 1. Inbound rules.
$sgJson = Invoke-Native aws ec2 describe-instances --region $o.region --instance-ids $o.instance_id `
    --query 'Reservations[0].Instances[0].SecurityGroups[*].GroupId' --output json
$groups = ($sgJson -join "`n") | ConvertFrom-Json
$rules = @()
foreach ($g in $groups) {
    $json = Invoke-Native aws ec2 describe-security-group-rules --region $o.region `
        --filters "Name=group-id,Values=$g" --query 'SecurityGroupRules[?IsEgress==`false`]' --output json
    $rules += @(($json -join "`n") | ConvertFrom-Json)
}
$cloudfrontList = (Invoke-Native aws ec2 describe-managed-prefix-lists --region $o.region `
    --filters 'Name=prefix-list-name,Values=com.amazonaws.global.cloudfront.origin-facing' `
    --query 'PrefixLists[0].PrefixListId' --output text).Trim()
if ($o.public_access) {
    $onlyCloudFront = ($rules.Count -eq 1) -and ($rules[0].FromPort -eq 80) -and ($rules[0].ToPort -eq 80) -and ($rules[0].PrefixListId -eq $cloudfrontList)
    Add-Result 'Only inbound rule: port 80 from CloudFront' $onlyCloudFront "$($rules.Count) inbound rule(s)"
} else {
    Add-Result 'No inbound security group rules' ($rules.Count -eq 0) "$($rules.Count) inbound rule(s)"
}

# 2. A direct (non-CloudFront) connection fails.
$ip = $o.instance_public_ip
foreach ($port in 80, 3000, 8000, 22, 5432) {
    $open = Test-Tcp $ip $port
    Add-Result "Direct connection to ${ip}:$port fails" (-not $open) $(if ($open) { 'connected!' } else { 'refused or timed out' })
}

# 3. The public link.
if ($o.public_access) {
    $url = $o.public_url
    Add-Result "Public link serves the app ($url)" ((Get-Status "$url/") -eq 200) "HTTP $(Get-Status "$url/")"
    Add-Result 'API health through the public link' ((Get-Status "$url/api/health") -eq 200) "HTTP $(Get-Status "$url/api/health")"
    $visitor = @{ 'X-Visitor-Id' = "verify-$([guid]::NewGuid())" }
    Add-Result 'A visitor can list samples' ((Get-Status "$url/api/samples" $visitor) -eq 200) "HTTP $(Get-Status "$url/api/samples" $visitor)"
    Add-Result 'Requests without a visitor ID are refused' ((Get-Status "$url/api/incidents") -eq 400) "HTTP $(Get-Status "$url/api/incidents")"
    $http = Get-Status ($url -replace '^https://', 'http://')
    Add-Result 'Plain HTTP redirects to HTTPS' ($http -in 301, 302, 307, 308) "HTTP $http"
}

# 4. Session Manager, and health on the server itself.
try {
    Wait-SsmOnline $o 60
    Add-Result 'Session Manager reaches the server' $true 'Online'
    try {
        Invoke-OnInstance -Comment 'rootcause verify' -TimeoutSeconds 120 -Commands @('curl -fsS http://127.0.0.1:3000/api/health')
        Add-Result 'App healthy on the server' $true 'HTTP 200'
    } catch { Add-Result 'App healthy on the server' $false $_.Exception.Message }
} catch { Add-Result 'Session Manager reaches the server' $false $_.Exception.Message }

if ($LocalPort -gt 0) {
    $s = Get-Status "http://localhost:$LocalPort/api/health"
    Add-Result "App through the port forward (localhost:$LocalPort)" ($s -eq 200) "HTTP $s"
}

$results | Format-Table -AutoSize -Wrap
if ($results.Result -contains 'FAIL') { exit 1 }
