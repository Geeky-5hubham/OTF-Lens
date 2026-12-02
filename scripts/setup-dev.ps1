<#
.SYNOPSIS
  One-command developer setup for OTF Lens: from a fresh clone to a running app.

.DESCRIPTION
  1. Checks Python >= 3.12 and Node >= 20.
  2. Creates .venv and installs the backend with dev tools (pip install -e backend[dev]).
  3. Installs frontend dependencies (npm ci from the lockfile).
  4. Prepares private demo data in .demo\ (git-ignored) so you have real Iceberg tables to work with.
  5. Optionally runs the quality gates (-Check) or starts the app (-Run).

  Every developer gets their own database and secrets in .demo\ - nothing there is shared or committed.
  Demo login after -Run:  admin / admin-dev-pass-1  (development only).

.PARAMETER Check  Run the same gates as CI: ruff, mypy, pytest, frontend lint/typecheck/test.
.PARAMETER Run    Start the API (:8000) and the UI (:5173) when setup is done.
#>
[CmdletBinding()]
param([switch]$Check, [switch]$Run)
$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot
Set-Location $root

function Fail($msg) { Write-Host "ERROR: $msg" -ForegroundColor Red; exit 1 }
function Step($msg) { Write-Host "`n==> $msg" -ForegroundColor Cyan }

Step "Checking tools"
$pyCmd = (Get-Command python -ErrorAction SilentlyContinue)
if (-not $pyCmd) { Fail "Python 3.12+ was not found. Install it from https://www.python.org/downloads/ (tick 'Add to PATH') and run this again." }
$pyVer = [version]((& python -c "import sys; print('%d.%d' % sys.version_info[:2])").Trim())
if ($pyVer -lt [version]"3.12") { Fail "Python $pyVer found; 3.12 or newer is required." }
if (-not (Get-Command node -ErrorAction SilentlyContinue)) { Fail "Node.js 20+ was not found. Install it from https://nodejs.org/ and run this again." }
$nodeMajor = [int]((& node --version).TrimStart("v").Split(".")[0])
if ($nodeMajor -lt 20) { Fail "Node $nodeMajor found; 20 or newer is required." }
Write-Host "Python $pyVer, Node $nodeMajor"

Step "Backend: virtualenv and dependencies"
$venvPy = Join-Path $root ".venv\Scripts\python.exe"
if (-not (Test-Path $venvPy)) { & python -m venv .venv; if ($LASTEXITCODE -ne 0) { Fail "Could not create .venv" } }
& $venvPy -m pip install --disable-pip-version-check -q -e "backend[dev]"
if ($LASTEXITCODE -ne 0) { Fail "pip install failed (see output above)." }

Step "Frontend: dependencies"
Push-Location (Join-Path $root "frontend")
npm.cmd ci --no-audit --no-fund
if ($LASTEXITCODE -ne 0) { Pop-Location; Fail "npm ci failed (see output above)." }
Pop-Location

Step "Demo data (private to your machine)"
$data = Join-Path $root ".demo"
New-Item -ItemType Directory -Force $data | Out-Null
$env:OTFLENS_DEMO_MODE = "true"
$env:OTFLENS_DEMO_WAREHOUSE = Join-Path $data "warehouse"
$env:OTFLENS_DATABASE_URL = "sqlite:///" + ((Join-Path $data "app.db") -replace '\\', '/')
$env:OTFLENS_CACHE_DIR = Join-Path $data "cache"
& $venvPy -m otflens.demo.seed | Out-Null
if ($LASTEXITCODE -ne 0) { Fail "Demo data generation failed." }

if ($Check) {
  Step "Quality gates (same as CI)"
  Push-Location (Join-Path $root "backend")
  & $venvPy -m ruff check otflens tests;  if ($LASTEXITCODE -ne 0) { Pop-Location; Fail "ruff reported problems." }
  & $venvPy -m mypy otflens;              if ($LASTEXITCODE -ne 0) { Pop-Location; Fail "mypy reported problems." }
  & $venvPy -m pytest -q -p no:cacheprovider; if ($LASTEXITCODE -ne 0) { Pop-Location; Fail "backend tests failed." }
  Pop-Location
  Push-Location (Join-Path $root "frontend")
  foreach ($t in "lint", "typecheck") { npm.cmd run $t; if ($LASTEXITCODE -ne 0) { Pop-Location; Fail "frontend $t failed." } }
  npm.cmd test -- --run; if ($LASTEXITCODE -ne 0) { Pop-Location; Fail "frontend tests failed." }
  Pop-Location
  Write-Host "All gates passed." -ForegroundColor Green
}

Write-Host "`nSetup complete." -ForegroundColor Green
if ($Run) {
  & (Join-Path $PSScriptRoot "dev-demo.ps1")
} else {
  Write-Host "Start the app:  .\scripts\dev-demo.ps1     (then open http://localhost:5173, login admin / admin-dev-pass-1)"
  Write-Host "Run the checks: .\scripts\setup-dev.ps1 -Check"
}
