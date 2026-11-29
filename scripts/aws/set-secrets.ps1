<#
.SYNOPSIS
  Store the app's secrets in Parameter Store as encrypted SecureString values
  under /rootcause/. The server reads them at each deploy.

.DESCRIPTION
  Asks for each value at a hidden prompt (press Enter to keep a value that is
  already set). Values are passed to AWS through a temporary file, not the
  command line, and are never printed. API_SECRET_KEY and POSTGRES_PASSWORD
  are generated for you; the API key is copied to the clipboard so you can
  paste it into the app's key prompt.

  Use a separate Claude key for this server, named rca-agent-aws in the Claude
  Console, so it can be revoked without touching your local key.

.EXAMPLE
  .\scripts\aws\set-secrets.ps1
  .\scripts\aws\set-secrets.ps1 -Only COHERE_API_KEY
#>
param([string]$Only)
. "$PSScriptRoot\_common.ps1"

$o = Get-TfOutputs
$path = $o.parameter_path

$entries = @(
    @{ Name = 'ANTHROPIC_API_KEY'; Help = 'Claude key for this server (create one named rca-agent-aws)'; Required = $true }
    @{ Name = 'OPENAI_API_KEY'; Help = 'OpenAI key (triage and remediation)'; Required = $true }
    @{ Name = 'COHERE_API_KEY'; Help = 'Cohere production key (embeddings and rerank)'; Required = $true }
    @{ Name = 'NEO4J_URI'; Help = 'Neo4j Aura URI, neo4j+s://xxxx.databases.neo4j.io (optional)'; Required = $false }
    @{ Name = 'NEO4J_USER'; Help = 'Neo4j Aura user (optional)'; Required = $false }
    @{ Name = 'NEO4J_PASSWORD'; Help = 'Neo4j Aura password (optional)'; Required = $false }
    @{ Name = 'LANGFUSE_PUBLIC_KEY'; Help = 'Langfuse public key (optional)'; Required = $false }
    @{ Name = 'LANGFUSE_SECRET_KEY'; Help = 'Langfuse secret key (optional)'; Required = $false }
    # The Langfuse SDK defaults to the EU region (https://cloud.langfuse.com).
    @{ Name = 'LANGFUSE_BASE_URL'; Help = 'Langfuse region URL, only for a US project: https://us.cloud.langfuse.com (optional)'; Required = $false }
)

function Test-Parameter([string]$Name) {
    Invoke-NativeQuiet aws ssm get-parameter --region $o.region --name "$path/$Name" --query Parameter.Name --output text | Out-Null
    return $LASTEXITCODE -eq 0
}

function Set-Parameter([string]$Name, [string]$Value) {
    $file = Write-JsonFile @{ Name = "$path/$Name"; Value = $Value; Type = 'SecureString'; Overwrite = $true; Tier = 'Standard' }
    try { Invoke-Native aws ssm put-parameter --region $o.region --cli-input-json "file://$file" --output text | Out-Null }
    finally { Remove-Item $file -ErrorAction SilentlyContinue }
}

function New-Secret([int]$Length) {
    $chars = [char[]]'ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789'
    $bytes = New-Object byte[] $Length
    [Security.Cryptography.RandomNumberGenerator]::Create().GetBytes($bytes)
    return -join ($bytes | ForEach-Object { $chars[$_ % $chars.Length] })
}

foreach ($e in $entries) {
    if ($Only -and $e.Name -ne $Only) { continue }
    $exists = Test-Parameter $e.Name
    $note = if ($exists) { ' [set; Enter keeps it]' } elseif ($e.Required) { ' [required]' } else { ' [Enter skips]' }
    $secure = Read-Host -AsSecureString "$($e.Name): $($e.Help)$note"
    $plain = [Runtime.InteropServices.Marshal]::PtrToStringBSTR([Runtime.InteropServices.Marshal]::SecureStringToBSTR($secure))
    if ([string]::IsNullOrWhiteSpace($plain)) {
        if ($e.Required -and -not $exists) { throw "$($e.Name) is required." }
        continue
    }
    Set-Parameter $e.Name $plain.Trim()
    $plain = $null
    Write-Host "  stored $path/$($e.Name)"
}

if (-not $Only -or $Only -eq 'POSTGRES_PASSWORD') {
    if (Test-Parameter 'POSTGRES_PASSWORD') {
        # Postgres keeps the password it was first started with; changing it here
        # would lock the app out of its own database.
        Write-Host "  POSTGRES_PASSWORD already set; left unchanged"
    } else {
        Set-Parameter 'POSTGRES_PASSWORD' (New-Secret 32)
        Write-Host "  generated $path/POSTGRES_PASSWORD"
    }
}

if (-not $Only -or $Only -eq 'API_SECRET_KEY') {
    if ((Test-Parameter 'API_SECRET_KEY') -and -not $Only) {
        Write-Host "  API_SECRET_KEY already set; run with -Only API_SECRET_KEY to replace it"
    } else {
        $key = New-Secret 48
        Set-Parameter 'API_SECRET_KEY' $key
        Set-Clipboard -Value $key
        $key = $null
        Write-Host "  generated $path/API_SECRET_KEY and copied it to the clipboard: paste it into the app when it asks for the key"
    }
}
Write-Host "Done. The server picks the values up at the next deploy."
