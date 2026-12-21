param(
    [Parameter(Mandatory = $true)]
    [ValidatePattern('^[a-z][a-z0-9-]{4,28}[a-z0-9]$')]
    [string]$ProjectId,
    [string]$Region = 'asia-east1'
)

$ErrorActionPreference = 'Stop'
$ProjectRoot = Split-Path -Parent $MyInvocation.MyCommand.Path
Set-Location -LiteralPath $ProjectRoot

foreach ($CommandName in @('gcloud', 'firebase')) {
    if (-not (Get-Command $CommandName -ErrorAction SilentlyContinue)) {
        throw "$CommandName CLI is missing. Install and sign in first; see README.md under Firebase deployment."
    }
}
$Python = Join-Path $ProjectRoot 'venv\Scripts\python.exe'
if (-not (Test-Path -LiteralPath $Python)) { throw 'Run setup.bat first.' }
$EnvPath = Join-Path $ProjectRoot '.env'
if (-not (Test-Path -LiteralPath $EnvPath)) { throw 'Missing .env. Run setup.bat first.' }

$Values = @{}
foreach ($Line in Get-Content -LiteralPath $EnvPath) {
    if ($Line -match '^([A-Z_]+)=(.*)$') { $Values[$Matches[1]] = $Matches[2] }
}
foreach ($Required in @('ADMIN_PASSWORD', 'SECRET_KEY')) {
    if (-not $Values[$Required]) { throw "$Required is missing from .env." }
}
if (-not $Values['AGENT_TOKEN'] -or $Values['AGENT_TOKEN'].Length -lt 32) {
    $RandomBytes = [byte[]]::new(48)
    $Generator = [Security.Cryptography.RandomNumberGenerator]::Create()
    try { $Generator.GetBytes($RandomBytes) } finally { $Generator.Dispose() }
    $Values['AGENT_TOKEN'] = [Convert]::ToBase64String($RandomBytes).TrimEnd('=').Replace('+', '-').Replace('/', '_')
    $EnvLines = @(Get-Content -LiteralPath $EnvPath | Where-Object { $_ -notmatch '^AGENT_TOKEN=' })
    $EnvLines += "AGENT_TOKEN=$($Values['AGENT_TOKEN'])"
    [IO.File]::WriteAllText($EnvPath, ([string]::Join([Environment]::NewLine, $EnvLines) + [Environment]::NewLine), [Text.UTF8Encoding]::new($false))
}

function Invoke-Gcloud {
    & gcloud @args
    if ($LASTEXITCODE -ne 0) { throw "gcloud failed with exit code $LASTEXITCODE." }
}

function Set-CloudSecret([string]$Name, [string]$Value) {
    $SecretExists = $false
    & gcloud secrets describe $Name --project $ProjectId --format='value(name)' 2>$null | Out-Null
    if ($LASTEXITCODE -eq 0) { $SecretExists = $true }
    if (-not $SecretExists) { Invoke-Gcloud secrets create $Name --replication-policy=automatic --project $ProjectId --quiet }
    $TempSecret = Join-Path ([IO.Path]::GetTempPath()) ("relaydesk-" + [Guid]::NewGuid().ToString('N') + '.secret')
    try {
        [IO.File]::WriteAllText($TempSecret, $Value, [Text.UTF8Encoding]::new($false))
        Invoke-Gcloud secrets versions add $Name --data-file=$TempSecret --project $ProjectId --quiet
    }
    finally {
        if (Test-Path -LiteralPath $TempSecret) { [IO.File]::Delete($TempSecret) }
    }
}

Write-Output 'Checking Google Cloud and Firebase sign-in…'
Invoke-Gcloud auth list --filter=status:ACTIVE --format='value(account)'
& firebase projects:list --project $ProjectId | Out-Null
if ($LASTEXITCODE -ne 0) { throw "Firebase project '$ProjectId' is unavailable to the signed-in account." }

Write-Output 'Enabling Cloud Run, Cloud Build, and Secret Manager APIs…'
Invoke-Gcloud services enable run.googleapis.com cloudbuild.googleapis.com secretmanager.googleapis.com --project $ProjectId --quiet
Set-CloudSecret 'relaydesk-admin-password' $Values['ADMIN_PASSWORD']
Set-CloudSecret 'relaydesk-session-secret' $Values['SECRET_KEY']
Set-CloudSecret 'relaydesk-agent-token' $Values['AGENT_TOKEN']

$Origins = "https://$ProjectId.web.app,https://$ProjectId.firebaseapp.com"
$SecretBindings = 'ADMIN_PASSWORD=relaydesk-admin-password:latest,SESSION_SECRET=relaydesk-session-secret:latest,AGENT_TOKEN=relaydesk-agent-token:latest'
Write-Output "Deploying the single-instance relay to Cloud Run in $Region…"
Invoke-Gcloud run deploy relaydesk-relay --source cloud --project $ProjectId --region $Region --ingress all --allow-unauthenticated --max 1 --session-affinity --timeout 3600 --concurrency 10 --memory 1Gi --no-cpu-throttling --set-secrets $SecretBindings --set-env-vars "ALLOWED_WEB_ORIGINS=$Origins,COOKIE_SECURE=true" --quiet
$RelayUrl = (& gcloud run services describe relaydesk-relay --project $ProjectId --region $Region --format='value(status.url)').Trim()
if ($LASTEXITCODE -ne 0 -or -not $RelayUrl.StartsWith('https://')) { throw 'Cloud Run deployed, but its HTTPS URL could not be read.' }

$EnvLines = @(Get-Content -LiteralPath $EnvPath | Where-Object { $_ -notmatch '^CLOUD_RELAY_URL=' })
$EnvLines += "CLOUD_RELAY_URL=$RelayUrl"
[IO.File]::WriteAllText($EnvPath, ([string]::Join([Environment]::NewLine, $EnvLines) + [Environment]::NewLine), [Text.UTF8Encoding]::new($false))
$FirebaseConfigPath = Join-Path $ProjectRoot 'firebase.json'
$FirebaseConfig = Get-Content -LiteralPath $FirebaseConfigPath -Raw | ConvertFrom-Json
foreach ($Rewrite in $FirebaseConfig.hosting.rewrites) {
    if ($Rewrite.run) { $Rewrite.run.region = $Region }
}
[IO.File]::WriteAllText($FirebaseConfigPath, ($FirebaseConfig | ConvertTo-Json -Depth 10) + [Environment]::NewLine, [Text.UTF8Encoding]::new($false))
& $Python (Join-Path $ProjectRoot 'cloud\build_firebase.py') --relay-url $RelayUrl
if ($LASTEXITCODE -ne 0) { throw 'Firebase Hosting build failed.' }
Write-Output 'Deploying Firebase Hosting…'
& firebase deploy --only hosting --project $ProjectId
if ($LASTEXITCODE -ne 0) { throw 'Firebase Hosting deployment failed.' }

Write-Output "Deployment complete: https://$ProjectId.web.app"
Write-Output 'Keep the local FastAPI server running, then start run-remote-agent.bat on the Windows PC.'
