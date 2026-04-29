param(
    [string]$ProjectRoot = "",
    [string]$CondaEnv = "pk_gis",
    [switch]$InstallBaseApps
)

$ErrorActionPreference = "Stop"

function Write-Step($msg) {
    Write-Host ""
    Write-Host "==> $msg" -ForegroundColor Cyan
}

function Find-Conda {
    $candidates = @(
        "D:\miniconda3\Scripts\conda.exe",
        "D:\anaconda3\Scripts\conda.exe",
        "$env:USERPROFILE\miniconda3\Scripts\conda.exe",
        "$env:USERPROFILE\anaconda3\Scripts\conda.exe",
        "$env:ProgramData\miniconda3\Scripts\conda.exe",
        "$env:ProgramData\anaconda3\Scripts\conda.exe"
    )
    foreach ($c in $candidates) {
        if (Test-Path $c) { return $c }
    }
    $cmd = Get-Command conda -ErrorAction SilentlyContinue
    if ($cmd) { return $cmd.Source }
    return $null
}

function Resolve-CondaEnvPython {
    param(
        [Parameter(Mandatory = $true)][string]$CondaExe,
        [Parameter(Mandatory = $true)][string]$EnvName
    )
    try {
        $out = & $CondaExe run -n $EnvName python -c "import sys; print(sys.executable)" 2>$null
        if ($LASTEXITCODE -eq 0) {
            $p = ($out | Select-Object -Last 1).Trim()
            if ($p -and (Test-Path $p)) { return $p }
        }
    } catch {}

    $condaRoot = Split-Path (Split-Path $CondaExe -Parent) -Parent
    $fallback = Join-Path $condaRoot "envs\$EnvName\python.exe"
    if (Test-Path $fallback) { return $fallback }
    return $null
}

function Ensure-ProjectRoot {
    param([string]$InputPath)
    if (-not [string]::IsNullOrWhiteSpace($InputPath)) {
        return (Resolve-Path $InputPath).Path
    }
    return (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
}

$root = Ensure-ProjectRoot -InputPath $ProjectRoot
$backendDir = Join-Path $root "backend"
$algoDir = Join-Path $root "algorithm_core"
$runtimeDir = Join-Path $root "runtime"
$settingsPath = Join-Path $root "config\desktop_settings.json"

Write-Step "Project root: $root"

if ($InstallBaseApps) {
    Write-Step "Installing base apps via winget (QGIS LTR, PostgreSQL)"
    winget install --id QGIS.QGISLTR -e --accept-package-agreements --accept-source-agreements --silent
    winget install --id PostgreSQL.PostgreSQL.16 -e --accept-package-agreements --accept-source-agreements --silent
}

$condaExe = Find-Conda
if (-not $condaExe) {
    throw "Conda not found. Please install Miniconda first, then rerun this script."
}
Write-Step "Conda found: $condaExe"

Write-Step "Ensuring conda env: $CondaEnv"
$envListJson = & $condaExe env list --json | Out-String
$envList = ($envListJson | ConvertFrom-Json).envs
$envExists = $false
foreach ($e in $envList) {
    if ((Split-Path $e -Leaf) -eq $CondaEnv) {
        $envExists = $true
        break
    }
}
if (-not $envExists) {
    & $condaExe create -n $CondaEnv -y python=3.11
}

$pyExe = Resolve-CondaEnvPython -CondaExe $condaExe -EnvName $CondaEnv
if (-not (Test-Path $pyExe)) {
    throw "Python for env '$CondaEnv' not found after conda create."
}
Write-Step "Env python: $pyExe"

Write-Step "Installing Python packages"
& $pyExe -m pip install -U pip
& $pyExe -m pip install -U fastapi uvicorn python-multipart psycopg2-binary geopandas shapely rasterio scipy numpy pandas rtree

Write-Step "Writing backend .env.windows"
$envWinPath = Join-Path $backendDir ".env.windows"
$envWin = @"
GIS_DB_HOST=127.0.0.1
GIS_DB_PORT=6543
GIS_DB_NAME=pk_building
GIS_DB_USER=pk_user
GIS_DB_PASSWORD=123456
GIS_DB_SCHEMA=public
FUSION_ALGORITHM_ROOT=$algoDir
WEBGIS_RUNTIME_ROOT=$runtimeDir
FUSION_PYTHON=$pyExe
OGR2OGR_PATH=ogr2ogr
FUSION_SERVER_ALGO_MODE=drs4br_cpp_z1r3
DRS4BR_MATCH_ENGINE=cpp
"@
$envWin | Set-Content -Path $envWinPath -Encoding UTF8
Write-Host "Wrote: $envWinPath"

Write-Step "Checking C++ matcher path"
$cppCandidates = @(
    (Join-Path $root "external_repos\TreeConstrPolyMatching_opt_idexport_transfer\TCPolygonMatching.exe"),
    (Join-Path $root "external_repos\TreeConstrPolyMatching_opt_idexport_transfer\build_idexport\Release\TCPolygonMatching.exe"),
    (Join-Path $root "external_repos\TreeConstrPolyMatching_opt_idexport_transfer\build_vs2019\Release\TCPolygonMatching.exe"),
    (Join-Path $root "external_repos\TreeConstrPolyMatching_opt_idexport\TCPolygonMatching.exe"),
    (Join-Path $root "external_repos\TreeConstrPolyMatching_opt_idexport\build_idexport\Release\TCPolygonMatching.exe"),
    (Join-Path $root "external_repos\TreeConstrPolyMatching_opt_idexport\build_vs2019\Release\TCPolygonMatching.exe")
)
$cppFound = $null
foreach ($c in $cppCandidates) {
    if (Test-Path $c) { $cppFound = $c; break }
}
if ($cppFound) {
    Add-Content -Path $envWinPath -Value ("DRS4BR_CPP_EXE=" + $cppFound)
    Write-Host "C++ matcher found: $cppFound" -ForegroundColor Green
} else {
    Write-Warning "C++ matcher exe not found. You can still run V8 fallback."
}

Write-Step "Updating desktop default db settings (best effort)"
if (Test-Path $settingsPath) {
    $json = Get-Content $settingsPath -Raw | ConvertFrom-Json
    $json.db_host = "127.0.0.1"
    $json.db_port = "6543"
    $json.db_name = "pk_building"
    $json.db_user = "pk_user"
    $json.db_schema = "public"
    if (-not $json.PSObject.Properties.Name.Contains("task_service_url")) {
        $json | Add-Member -NotePropertyName task_service_url -NotePropertyValue "http://127.0.0.1:8000"
    } else {
        $json.task_service_url = "http://127.0.0.1:8000"
    }
    ($json | ConvertTo-Json -Depth 8) | Set-Content -Path $settingsPath -Encoding UTF8
    Write-Host "Updated: $settingsPath"
}

Write-Step "Done"
Write-Host "Next:"
Write-Host "1) Start backend: start_backend_local.bat"
Write-Host "2) Health check : http://127.0.0.1:8000/api/system/health"
Write-Host "3) Start desktop: start_desktop_system.bat"
