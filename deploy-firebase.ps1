param(
    [string]$ProjectId = 'relaydesk-ryse-20261221',
    [string]$WebAppId = '1:756366075788:web:42867d2b9388ed852498a9'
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
if (-not $Values['ADMIN_PASSWORD'] -or $Values['ADMIN_PASSWORD'].Length -lt 12) { throw 'ADMIN_PASSWORD is missing or too short in .env.' }

function Invoke-Firebase {
    & firebase @args
    if ($LASTEXITCODE -ne 0) { throw "Firebase CLI failed with exit code $LASTEXITCODE." }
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

Write-Output "Checking Firebase project $ProjectId..."
Invoke-Firebase projects:list --project $ProjectId | Out-Null

$SdkConfigPath = Join-Path ([IO.Path]::GetTempPath()) ("relaydesk-firebase-" + [Guid]::NewGuid().ToString('N') + '.json')
try {
    Invoke-Firebase apps:sdkconfig WEB $WebAppId --project $ProjectId --out $SdkConfigPath
    if (-not (Test-Path -LiteralPath $SdkConfigPath)) { throw 'Could not download the Firebase Web app config.' }
    $SdkConfig = Get-Content -LiteralPath $SdkConfigPath -Raw | ConvertFrom-Json
    if (-not $SdkConfig.apiKey -or -not $SdkConfig.databaseURL) {
        throw 'Realtime Database is not ready. In Firebase Console, open Realtime Database, create the default database in asia-southeast1 using Locked mode, then rerun this script.'
    }

    Write-Output 'Enabling anonymous Firebase Authentication for the free relay...'
    Invoke-Firebase deploy --only auth --project $ProjectId

    if (-not $Values['FIREBASE_AGENT_UID'] -or -not $Values['FIREBASE_AGENT_REFRESH_TOKEN']) {
        $AuthUrl = "https://identitytoolkit.googleapis.com/v1/accounts:signUp?key=$($SdkConfig.apiKey)"
        $AgentAuth = Invoke-RestMethod -Method Post -Uri $AuthUrl -ContentType 'application/json' -Body '{"returnSecureToken":true}'
        Set-EnvValue 'FIREBASE_AGENT_UID' $AgentAuth.localId
        Set-EnvValue 'FIREBASE_AGENT_REFRESH_TOKEN' $AgentAuth.refreshToken
        $Values['FIREBASE_AGENT_UID'] = $AgentAuth.localId
        $Values['FIREBASE_AGENT_REFRESH_TOKEN'] = $AgentAuth.refreshToken
    }

    Set-EnvValue 'FIREBASE_API_KEY' $SdkConfig.apiKey
    Set-EnvValue 'FIREBASE_DATABASE_URL' $SdkConfig.databaseURL
    & $Python (Join-Path $ProjectRoot 'build_firebase_free.py') --firebase-config $SdkConfigPath --agent-uid $Values['FIREBASE_AGENT_UID']
    if ($LASTEXITCODE -ne 0) { throw 'Firebase Spark build failed.' }

    Write-Output 'Deploying secure Realtime Database rules and Firebase Hosting...'
    Invoke-Firebase deploy --only database,hosting --project $ProjectId
    Write-Output "Free Firebase deployment complete: https://$ProjectId.web.app"
    Write-Output 'Keep run.bat running, then start run-remote-agent.bat to connect this Windows PC.'
}
finally {
    if (Test-Path -LiteralPath $SdkConfigPath) { [IO.File]::Delete($SdkConfigPath) }
}
