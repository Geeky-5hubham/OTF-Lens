# Starts the OTF Lens demo without Docker: seeds demo data, then runs the API (:8000) and the Vite UI (:5173).
# Login: admin / admin-dev-pass-1   (dev-only credentials)
$root = Split-Path -Parent $PSScriptRoot
$data = Join-Path $root ".demo"
New-Item -ItemType Directory -Force $data | Out-Null
$env:OTFLENS_DEMO_MODE = "true"
$env:OTFLENS_DEMO_WAREHOUSE = Join-Path $data "warehouse"
$env:OTFLENS_DATABASE_URL = "sqlite:///" + ((Join-Path $data "app.db") -replace '\\', '/')
$env:OTFLENS_CACHE_DIR = Join-Path $data "cache"
$env:OTFLENS_BOOTSTRAP_ADMIN_PASSWORD = "admin-dev-pass-1"
$env:OTFLENS_SECRET_KEY = "dev-only-secret-key-change-me-0123456789abcdef"
$py = Join-Path $root ".venv\Scripts\python.exe"
& $py -m otflens.demo.seed
Start-Process -FilePath $py -ArgumentList "-m", "uvicorn", "otflens.api.app:app", "--port", "8000" -WorkingDirectory (Join-Path $root "backend") -WindowStyle Hidden
Start-Process -FilePath "npm.cmd" -ArgumentList "run", "dev" -WorkingDirectory (Join-Path $root "frontend") -WindowStyle Hidden
Write-Host "Open http://localhost:5173  -  user: admin   password: admin-dev-pass-1"
