# Shared helpers for the scripts in scripts/aws. Dot-source it: . "$PSScriptRoot\_common.ps1"
# Needs the AWS CLI v2 (signed in, e.g. `aws login --profile rootcause`)
# and Terraform, with infra/terraform already applied.
$ErrorActionPreference = 'Stop'
$RepoRoot = (Resolve-Path "$PSScriptRoot\..\..").Path
$TfDir = Join-Path $RepoRoot 'infra\terraform'

function Invoke-Native {
    # Run a native command and throw if it fails (Windows PowerShell 5.1 does not).
    param([Parameter(Mandatory)][string]$Exe, [Parameter(ValueFromRemainingArguments)][string[]]$Arguments)
    $out = & $Exe @Arguments
    if ($LASTEXITCODE -ne 0) { throw "$Exe $($Arguments[0]) $($Arguments[1]) failed (exit $LASTEXITCODE)" }
    return $out
}

function Invoke-NativeQuiet {
    # Run a native command whose failure is an expected answer (such as "not
    # found"): hide its error output, return its standard output, and leave the
    # exit code in $LASTEXITCODE for the caller. Do not write `& exe 2>$null`
    # here instead: Windows PowerShell 5.1 turns redirected error output into
    # PowerShell errors, and $ErrorActionPreference = 'Stop' makes them fatal.
    param([Parameter(Mandatory)][string]$Exe, [Parameter(ValueFromRemainingArguments)][string[]]$Arguments)
    $ErrorActionPreference = 'Continue'   # local to this function
    & $Exe @Arguments 2>$null
}

function Get-TfOutputs {
    $json = Invoke-Native terraform "-chdir=$TfDir" output -json
    $raw = ($json -join "`n") | ConvertFrom-Json
    $o = [ordered]@{}
    foreach ($p in $raw.PSObject.Properties) { $o[$p.Name] = $p.Value.value }
    if (-not $o['instance_id']) { throw "No Terraform outputs in $TfDir. Run terraform apply there first." }
    return [pscustomobject]$o
}

function Write-JsonFile {
    # UTF-8 without a BOM (the AWS CLI rejects a BOM in file:// input).
    param([Parameter(Mandatory)]$Object)
    $path = [IO.Path]::Combine([IO.Path]::GetTempPath(), "rootcause-$([guid]::NewGuid()).json")
    [IO.File]::WriteAllText($path, ($Object | ConvertTo-Json -Depth 6 -Compress), (New-Object Text.UTF8Encoding($false)))
    return $path
}

function Invoke-OnInstance {
    # Run shell commands on the server as root through Session Manager and
    # print their output. Throws if they fail.
    param([Parameter(Mandatory)][string[]]$Commands, [string]$Comment = 'rootcause', [int]$TimeoutSeconds = 1200)
    $o = Get-TfOutputs
    $request = Write-JsonFile @{
        InstanceIds  = @($o.instance_id)
        DocumentName = 'AWS-RunShellScript'
        Comment      = $Comment
        Parameters   = @{ commands = $Commands; executionTimeout = @("$TimeoutSeconds") }
    }
    try {
        $id = Invoke-Native aws ssm send-command --region $o.region --cli-input-json "file://$request" --query Command.CommandId --output text
    } finally { Remove-Item $request -ErrorAction SilentlyContinue }
    Write-Host "Running on $($o.instance_id) (command $id) ..."
    do {
        Start-Sleep -Seconds 3
        $raw = Invoke-NativeQuiet aws ssm get-command-invocation --region $o.region --command-id $id --instance-id $o.instance_id --output json
        $inv = if ($LASTEXITCODE -eq 0 -and $raw) { ($raw -join "`n") | ConvertFrom-Json } else { $null }
    } while (-not $inv -or $inv.Status -in 'Pending', 'InProgress', 'Delayed')
    if ($inv.StandardOutputContent) { Write-Host $inv.StandardOutputContent }
    if ($inv.StandardErrorContent) { Write-Host $inv.StandardErrorContent -ForegroundColor Yellow }
    if ($inv.Status -ne 'Success') { throw "Command on the server ended with status $($inv.Status)" }
}

function Wait-SsmOnline {
    param([Parameter(Mandatory)]$Outputs, [int]$TimeoutSeconds = 300)
    $deadline = (Get-Date).AddSeconds($TimeoutSeconds)
    while ((Get-Date) -lt $deadline) {
        $ping = Invoke-NativeQuiet aws ssm describe-instance-information --region $Outputs.region `
            --filters "Key=InstanceIds,Values=$($Outputs.instance_id)" --query 'InstanceInformationList[0].PingStatus' --output text
        if ($ping -eq 'Online') { return }
        Start-Sleep -Seconds 5
    }
    throw "The server did not come online in Session Manager within $TimeoutSeconds s."
}
