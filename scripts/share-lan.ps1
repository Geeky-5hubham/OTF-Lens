<#
.SYNOPSIS
  Shares OTF Lens with other people on your network WITHOUT Docker: one command, one port.

.DESCRIPTION
  Uses its own state in .share\ (fresh database, fresh random secrets, demo data), separate from your .demo dev copy.
    - backend  : 127.0.0.1:<BackendPort>  (not reachable from the network)
    - web + API: 0.0.0.0:<Port>           (the built UI, proxying /api to the backend) <- the only port other people use
  It creates one account per name in -Users (read-only "viewer" role) with random passwords, opens the Windows firewall port for
  the local subnet (asks for administrator approval once if needed), and prints the URL and logins. Logins are also saved to
  .share\credentials.txt (that folder is git-ignored; delete the file after handing the logins out).

  Optional AI chat: set these in your shell before running (the key stays in the backend process memory only):
    $env:OTFLENS_LLM_PROVIDER="openai"; $env:OTFLENS_LLM_ENDPOINT="https://generativelanguage.googleapis.com/v1beta/openai"
    $env:OTFLENS_LLM_MODEL="gemini-3.1-flash-lite"; $env:OTFLENS_LLM_API_KEY="<key>"

.PARAMETER Users          Accounts to create for other people (default: guest1, guest2, guest3).
.PARAMETER Stop           Stop the shared copy.
.PARAMETER Unlock         Unlock an account after too many failed sign-ins (works while the copy is running), e.g. -Unlock admin
.PARAMETER ResetPassword  Set a new random password for an account, unlock it and print it, e.g. -ResetPassword admin
#>
[CmdletBinding()]
param(
  [int]$Port = 8080,
  [int]$BackendPort = 8001,
  [string[]]$Users = @("guest1", "guest2", "guest3"),
  [string]$HostName,
  [string]$Unlock,
  [string]$ResetPassword,
  [switch]$Stop
)
$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot
$state = Join-Path $root ".share"
$pidFile = Join-Path $state "pids.txt"
New-Item -ItemType Directory -Force $state | Out-Null

function Stop-Shared {
  if (Test-Path $pidFile) {
    Get-Content $pidFile | ForEach-Object { if ($_ -match '^\d+$') { Stop-Process -Id ([int]$_) -Force -ErrorAction SilentlyContinue } }
    Remove-Item $pidFile -Force
  }
}
function New-Secret([int]$bytes) {
  $b = New-Object byte[] $bytes
  [System.Security.Cryptography.RandomNumberGenerator]::Create().GetBytes($b)
  -join ($b | ForEach-Object { $_.ToString("x2") })
}
function New-Password { (New-Secret 6) + "-Aa9" }  # 12 hex chars + suffix: random, meets typical complexity rules

if ($Stop) { Stop-Shared; Write-Host "Stopped."; exit 0 }

if (-not $HostName) {
  $route = Get-NetRoute -DestinationPrefix "0.0.0.0/0" -ErrorAction SilentlyContinue | Sort-Object RouteMetric, InterfaceMetric | Select-Object -First 1
  $ip = if ($route) { Get-NetIPAddress -InterfaceIndex $route.InterfaceIndex -AddressFamily IPv4 -ErrorAction SilentlyContinue | Select-Object -First 1 -ExpandProperty IPAddress }
  $HostName = if ($ip) { $ip } else { "localhost" }
}
$url = "http://${HostName}:${Port}"

# ---- persistent secrets (kept across restarts so sessions and stored connection secrets keep working)
$secretFile = Join-Path $state "secret_key.txt"
if (-not (Test-Path $secretFile)) { Set-Content $secretFile (New-Secret 32) -Encoding ascii }
$adminFile = Join-Path $state "admin_password.txt"
if (-not (Test-Path $adminFile)) { Set-Content $adminFile (New-Password) -Encoding ascii }
$adminPassword = (Get-Content $adminFile -Raw).Trim()

$py = Join-Path $root ".venv\Scripts\python.exe"
if (-not (Test-Path $py)) { throw "Python virtualenv not found at $py. Create it first (see README)." }
$dist = Join-Path $root "frontend\dist\index.html"
if (-not (Test-Path $dist)) {
  Write-Host "Building the UI (first time only)..."
  Push-Location (Join-Path $root "frontend"); npm.cmd run build; Pop-Location
}

# ---- backend (loopback only)
$env:OTFLENS_ENV = "production"
$env:OTFLENS_SECRET_KEY = (Get-Content $secretFile -Raw).Trim()
$env:OTFLENS_BOOTSTRAP_ADMIN_USER = "admin"
$env:OTFLENS_BOOTSTRAP_ADMIN_PASSWORD = $adminPassword
$env:OTFLENS_DATABASE_URL = "sqlite:///" + ((Join-Path $state "app.db") -replace '\\', '/')
$env:OTFLENS_CACHE_DIR = Join-Path $state "cache"
$env:OTFLENS_DEMO_MODE = "true"
$env:OTFLENS_DEMO_WAREHOUSE = Join-Path $state "warehouse"
$env:OTFLENS_COOKIE_SECURE = "false"
$env:OTFLENS_CORS_ORIGINS = '["' + $url + '","http://localhost:' + $Port + '"]'
if ($env:OTFLENS_LLM_API_KEY) { $env:OTFLENS_LLM_API_KEY_REF = "env://OTFLENS_LLM_API_KEY" }
# short lockout so a typo is not a long outage; limits are per device because the proxy forwards the real client address
$env:OTFLENS_LOGIN_LOCK_AFTER = "10"
$env:OTFLENS_LOGIN_LOCK_MINUTES = "2"
$env:OTFLENS_LOGIN_RATE_LIMIT_PER_MINUTE = "30"

if ($Unlock) {
  & $py -m otflens.cli user unlock $Unlock
  exit $LASTEXITCODE
}
if ($ResetPassword) {
  $newPw = New-Password
  & $py -m otflens.cli user reset-password $ResetPassword --password $newPw
  if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
  if ($ResetPassword -eq "admin") { Set-Content $adminFile $newPw -Encoding ascii }
  Write-Host "New password for ${ResetPassword}: $newPw   (sessions already signed in stay valid)"
  exit 0
}
Stop-Shared  # restart cleanly if it was already running

Write-Host "Preparing demo data..."
& $py -m otflens.demo.seed | Out-Null
$be = Start-Process -FilePath $py -ArgumentList "-m", "uvicorn", "otflens.api.app:app", "--host", "127.0.0.1", "--port", $BackendPort, "--proxy-headers", "--forwarded-allow-ips", "127.0.0.1" `
  -WorkingDirectory (Join-Path $root "backend") -WindowStyle Hidden -PassThru
Add-Content $pidFile $be.Id

# ---- web (the only network-facing port)
$env:OTFLENS_BACKEND_URL = "http://127.0.0.1:$BackendPort"
$fe = Start-Process -FilePath "node.exe" -ArgumentList "node_modules\vite\bin\vite.js", "preview", "--host", "0.0.0.0", "--port", $Port, "--strictPort" `
  -WorkingDirectory (Join-Path $root "frontend") -WindowStyle Hidden -PassThru
Add-Content $pidFile $fe.Id

$ready = $false
for ($i = 0; $i -lt 40; $i++) {
  try { if ((Invoke-WebRequest -UseBasicParsing -TimeoutSec 3 "http://127.0.0.1:$Port/api/v1/auth/me" -ErrorAction Stop).StatusCode) { $ready = $true; break } }
  catch { if ($_.Exception.Response) { $ready = $true; break } }  # a 401 still proves the proxy and backend answer
  Start-Sleep -Seconds 2
}
if (-not $ready) { Stop-Shared; throw "The shared copy did not start. Check that port $Port is free and run the backend manually to see errors." }

# ---- accounts for other people (viewer = read-only); an existing credentials file is kept, only new accounts are appended
$credFile = Join-Path $state "credentials.txt"
$lines = @("OTF Lens - $url", "admin (keep private): admin / $adminPassword")
if (Test-Path $credFile) { $lines += @(Get-Content $credFile | Select-Object -Skip 2) }
& $py -m otflens.cli user unlock admin | Out-Null  # a restart should never leave the admin locked out
$h = @{ "Content-Type" = "application/json"; "X-Requested-With" = "otflens" }
try {
  $login = Invoke-RestMethod -Method Post -Uri "http://127.0.0.1:$Port/api/v1/auth/login" -Headers $h -Body (@{ username = "admin"; password = $adminPassword } | ConvertTo-Json)
  $h["Authorization"] = "Bearer " + $login.access_token
  $existing = (Invoke-RestMethod -Uri "http://127.0.0.1:$Port/api/v1/admin/users" -Headers $h).items.username
  foreach ($u in $Users) {
    if ($existing -contains $u) { continue }
    $pw = New-Password
    Invoke-RestMethod -Method Post -Uri "http://127.0.0.1:$Port/api/v1/admin/users" -Headers $h -Body (@{ username = $u; password = $pw; role = "viewer"; display_name = $u } | ConvertTo-Json) | Out-Null
    $lines += "${u}: $u / $pw   (viewer)"
  }
} catch {
  Write-Warning "Could not sign in as admin to create accounts (was the admin password changed in the UI?). Use  .\scripts\share-lan.ps1 -ResetPassword admin  to set a known one."
}
Set-Content $credFile $lines -Encoding ascii

# ---- firewall: allow the port from the local subnet only
$ruleName = "OTF Lens $Port"
if (-not (Get-NetFirewallRule -DisplayName $ruleName -ErrorAction SilentlyContinue)) {
  $cmd = "New-NetFirewallRule -DisplayName '$ruleName' -Direction Inbound -Protocol TCP -LocalPort $Port -Action Allow -RemoteAddress LocalSubnet -Profile Any | Out-Null"
  try {
    Start-Process powershell -Verb RunAs -Wait -ArgumentList "-NoProfile", "-Command", $cmd  # shows the Windows approval prompt
  } catch { Write-Warning "Could not open the firewall automatically (approval declined?). Run once as Administrator:`n  $cmd" }
}
$fw = [bool](Get-NetFirewallRule -DisplayName $ruleName -ErrorAction SilentlyContinue)

Write-Host ""
Write-Host "OTF Lens is shared at: $url" -ForegroundColor Green
Get-Content $credFile | ForEach-Object { Write-Host "  $_" }
Write-Host "  Firewall rule for port ${Port}: $(if ($fw) { 'present (local subnet only)' } else { 'MISSING - others cannot connect until it is added' })"
Write-Host "  Stop: .\scripts\share-lan.ps1 -Stop     Logins also saved in .share\credentials.txt (delete after handing out)."
