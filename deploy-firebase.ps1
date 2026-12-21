param(
    [string]$ProjectId = 'relaydesk-ryse-20261221'
)

$ErrorActionPreference = 'Stop'
$ProjectRoot = Split-Path -Parent $MyInvocation.MyCommand.Path
Set-Location -LiteralPath $ProjectRoot

if (-not (Get-Command firebase -ErrorAction SilentlyContinue)) {
    throw 'Firebase CLI is missing. Install firebase-tools and run firebase login.'
}
$Python = Join-Path $ProjectRoot 'venv\Scripts\python.exe'
if (-not (Test-Path -LiteralPath $Python)) { throw 'Run setup.bat first.' }
$EnvPath = Join-Path $ProjectRoot '.env'
if (-not (Test-Path -LiteralPath $EnvPath)) { throw 'Missing .env. Run setup.bat first.' }

$Values = @{}
foreach ($Line in Get-Content -LiteralPath $EnvPath) {
    if ($Line -match '^([A-Z_0-9]+)=(.*)$') { $Values[$Matches[1]] = $Matches[2] }
}

function Set-EnvValue([string]$Name, [string]$Value) {
    $lines = @(Get-Content -LiteralPath $EnvPath)
    $pattern = '^' + [regex]::Escape($Name) + '='
    $found = $false
    for ($i = 0; $i -lt $lines.Count; $i++) {
        if ($lines[$i] -match $pattern) { $lines[$i] = "$Name=$Value"; $found = $true }
    }
    if (-not $found) { $lines += "$Name=$Value" }
    [IO.File]::WriteAllText($EnvPath, ([string]::Join([Environment]::NewLine, $lines) + [Environment]::NewLine), [Text.UTF8Encoding]::new($false))
}

if ($Values['SUPABASE_URL']) {
    try {
        $SupabaseUri = [Uri]$Values['SUPABASE_URL']
        if ($SupabaseUri.Host -in @('supabase.com', 'www.supabase.com') -and $SupabaseUri.AbsolutePath -match '^/dashboard/project/([a-z0-9]{20})(?:/|$)') {
            $Values['SUPABASE_URL'] = "https://$($Matches[1]).supabase.co"
            Set-EnvValue 'SUPABASE_URL' $Values['SUPABASE_URL']
            Write-Output 'Converted the Supabase dashboard URL to the project API URL.'
        }
    }
    catch { throw 'SUPABASE_URL is not a valid URL.' }
}

if (-not $Values['SUPABASE_URL']) {
    $Values['SUPABASE_URL'] = (Read-Host 'Paste the Supabase Project URL').Trim()
    Set-EnvValue 'SUPABASE_URL' $Values['SUPABASE_URL']
}
if (-not $Values['SUPABASE_PUBLISHABLE_KEY']) {
    $Values['SUPABASE_PUBLISHABLE_KEY'] = (Read-Host 'Paste the Supabase publishable key').Trim()
    Set-EnvValue 'SUPABASE_PUBLISHABLE_KEY' $Values['SUPABASE_PUBLISHABLE_KEY']
}
if (-not $Values['SUPABASE_SECRET_KEY']) {
    $SecureSecret = Read-Host 'Paste the Supabase secret key (input is hidden)' -AsSecureString
    $SecretPointer = [Runtime.InteropServices.Marshal]::SecureStringToBSTR($SecureSecret)
    try { $Values['SUPABASE_SECRET_KEY'] = [Runtime.InteropServices.Marshal]::PtrToStringBSTR($SecretPointer) }
    finally { [Runtime.InteropServices.Marshal]::ZeroFreeBSTR($SecretPointer) }
    Set-EnvValue 'SUPABASE_SECRET_KEY' $Values['SUPABASE_SECRET_KEY']
}
if (-not $Values['SUPABASE_URL'].StartsWith('https://')) { throw 'SUPABASE_URL must start with https://.' }

function Invoke-Firebase {
    & firebase @args
    if ($LASTEXITCODE -ne 0) { throw "Firebase CLI failed with exit code $LASTEXITCODE." }
}

Write-Output "Checking Firebase Hosting project $ProjectId..."
Invoke-Firebase projects:list --project $ProjectId | Out-Null

$AdminHeaders = @{ apikey = $Values['SUPABASE_SECRET_KEY'] }
if ($Values['SUPABASE_SECRET_KEY'].StartsWith('eyJ')) {
    $AdminHeaders['Authorization'] = "Bearer $($Values['SUPABASE_SECRET_KEY'])"
}
try {
    $null = Invoke-RestMethod -Method Get -Uri ($Values['SUPABASE_URL'].TrimEnd('/') + '/rest/v1/relay_status?select=status_id&limit=1') -Headers $AdminHeaders -UserAgent 'remote-control-deploy/1.0' -TimeoutSec 15
}
catch {
    throw 'Supabase is not ready. Create the tables and policies by running supabase\schema.sql in the Supabase SQL Editor, and enable Anonymous sign-ins.'
}

& $Python (Join-Path $ProjectRoot 'build_firebase_supabase.py') --supabase-url $Values['SUPABASE_URL'] --publishable-key $Values['SUPABASE_PUBLISHABLE_KEY']
if ($LASTEXITCODE -ne 0) { throw 'Firebase Hosting build for Supabase failed.' }

Write-Output 'Deploying the Supabase-connected dashboard to Firebase Hosting...'
Invoke-Firebase deploy --only hosting --project $ProjectId
Write-Output "Deployment complete: https://$ProjectId.web.app"
Write-Output 'Keep run.bat and run-remote-agent.bat running on the Windows PC.'
