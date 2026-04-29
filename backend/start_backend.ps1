$backendRoot = $PSScriptRoot
$desktopRoot = Split-Path -Parent $backendRoot

$env:WEBGIS_RUNTIME_ROOT = Join-Path $desktopRoot "runtime"
$env:FUSION_ALGORITHM_ROOT = Join-Path $desktopRoot "algorithm_core"

Set-Location $backendRoot
python -m uvicorn app.main:app --host 127.0.0.1 --port 8000
