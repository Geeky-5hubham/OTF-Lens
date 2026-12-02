<#
.SYNOPSIS
  OTF Lens smoke test: wait for readiness, log in, list connections, assert demo data exists.
.EXAMPLE
  .\scripts\smoke-test.ps1
  .\scripts\smoke-test.ps1 -BaseUrl https://otflens.example.com -TimeoutSeconds 300
.NOTES
  Credentials come from OTFLENS_BOOTSTRAP_ADMIN_USER / OTFLENS_BOOTSTRAP_ADMIN_PASSWORD (or parameters).
  Exits non-zero on the first failure.
#>
[CmdletBinding()]
param(
    [string]$BaseUrl = $(if ($env:OTFLENS_BASE_URL) { $env:OTFLENS_BASE_URL } else { 'http://localhost:8080' }),
    [string]$Username = $(if ($env:OTFLENS_BOOTSTRAP_ADMIN_USER) { $env:OTFLENS_BOOTSTRAP_ADMIN_USER } else { 'admin' }),
    [string]$Password = $(if ($env:OTFLENS_BOOTSTRAP_ADMIN_PASSWORD) { $env:OTFLENS_BOOTSTRAP_ADMIN_PASSWORD } else { 'admin-dev-password-INSECURE' }),
    [int]$TimeoutSeconds = $(if ($env:SMOKE_TIMEOUT_SECONDS) { [int]$env:SMOKE_TIMEOUT_SECONDS } else { 180 }),
    [bool]$RequireDemo = $(if ($env:SMOKE_REQUIRE_DEMO -eq 'false') { $false } else { $true })
)

$ErrorActionPreference = 'Stop'
$BaseUrl = $BaseUrl.TrimEnd('/')

function Fail([string]$Message) {
    Write-Error "SMOKE TEST FAILED: $Message" -ErrorAction Continue
    exit 1
}

function Invoke-Api {
    param([string]$Method, [string]$Path, [hashtable]$Headers = @{}, [string]$Body = $null)
    $params = @{
        Uri             = "$BaseUrl$Path"
        Method          = $Method
        Headers         = $Headers
        TimeoutSec      = 30
        UseBasicParsing = $true
    }
    if ($Body) { $params.Body = $Body; $params.ContentType = 'application/json' }
    try {
        # Throws on non-2xx in both Windows PowerShell 5.1 and PowerShell 7+.
        return Invoke-WebRequest @params
    } catch {
        $status = $null
        if ($_.Exception.Response) { $status = [int]$_.Exception.Response.StatusCode }
        if ($status) {
            $text = [string]$_.ErrorDetails.Message
            if ($text.Length -gt 2000) { $text = $text.Substring(0, 2000) }
            if ($text) { Write-Host "--- response body ---`n$text" }
            Fail "$Method $Path returned HTTP $status"
        }
        Fail "$Method $Path : $($_.Exception.Message)"
    }
}

# 1) readiness through the reverse proxy
Write-Host "[smoke] waiting for $BaseUrl/readyz (timeout ${TimeoutSeconds}s)"
$deadline = (Get-Date).AddSeconds($TimeoutSeconds)
$ready = $false
while ((Get-Date) -lt $deadline) {
    try {
        $r = Invoke-WebRequest -Uri "$BaseUrl/readyz" -UseBasicParsing -TimeoutSec 5
        if ($r.StatusCode -eq 200) { $ready = $true; break }
    } catch { }
    Start-Sleep -Seconds 3
}
if (-not $ready) { Fail "/readyz not ready after ${TimeoutSeconds}s" }
Write-Host '[smoke] readyz OK'

# 2) login
Write-Host "[smoke] POST /api/v1/auth/login as '$Username'"
$loginBody = @{ username = $Username; password = $Password } | ConvertTo-Json -Compress
$login = Invoke-Api -Method POST -Path '/api/v1/auth/login' -Body $loginBody
$token = ($login.Content | ConvertFrom-Json).access_token
if (-not $token) { Fail 'login response has no access_token' }
Write-Host '[smoke] login OK'

# 3) connections (demo data)
Write-Host '[smoke] GET /api/v1/connections'
$resp = Invoke-Api -Method GET -Path '/api/v1/connections' -Headers @{ Authorization = "Bearer $token" }
$data = $resp.Content | ConvertFrom-Json
$items = @()
if ($data -is [System.Array]) { $items = $data }
elseif ($null -ne $data.items) { $items = @($data.items) }
elseif ($null -ne $data.connections) { $items = @($data.connections) }
elseif ($null -ne $data.data) { $items = @($data.data) }
Write-Host "[smoke] connections found: $($items.Count)"
foreach ($c in $items) { Write-Host "[smoke]   - $(if ($c.name) { $c.name } else { $c.id })" }
if ($RequireDemo -and $items.Count -lt 1) {
    Fail 'no connections registered - did you run: docker compose --profile demo run --rm seed ?'
}

Write-Host '[smoke] ALL CHECKS PASSED'
