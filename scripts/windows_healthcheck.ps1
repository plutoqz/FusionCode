param(
    [string]$ProjectRoot = "",
    [string]$CondaEnv = "pk_gis"
)

$ErrorActionPreference = "Continue"

function OK($m) { Write-Host "[OK] $m" -ForegroundColor Green }
function NG($m) { Write-Host "[FAIL] $m" -ForegroundColor Red }
function INF($m) { Write-Host "[INFO] $m" -ForegroundColor Cyan }

function Find-Conda {
    $candidates = @(
        "D:\miniconda3\Scripts\conda.exe",
        "D:\anaconda3\Scripts\conda.exe",
        "$env:USERPROFILE\miniconda3\Scripts\conda.exe",
        "$env:USERPROFILE\anaconda3\Scripts\conda.exe",
        "$env:ProgramData\miniconda3\Scripts\conda.exe",
        "$env:ProgramData\anaconda3\Scripts\conda.exe"
    )
    foreach ($c in $candidates) { if (Test-Path $c) { return $c } }
    $cmd = Get-Command conda -ErrorAction SilentlyContinue
    if ($cmd) { return $cmd.Source }
    return $null
}

if ([string]::IsNullOrWhiteSpace($ProjectRoot)) {
    $ProjectRoot = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
} else {
    $ProjectRoot = (Resolve-Path $ProjectRoot).Path
}

INF "ProjectRoot: $ProjectRoot"

$backend = Join-Path $ProjectRoot "backend\app\main.py"
if (Test-Path $backend) { OK "backend exists" } else { NG "backend missing: $backend" }

$cppCandidates = @(
    (Join-Path $ProjectRoot "external_repos\TreeConstrPolyMatching_opt_idexport_transfer\TCPolygonMatching.exe"),
    (Join-Path $ProjectRoot "external_repos\TreeConstrPolyMatching_opt_idexport_transfer\build_idexport\Release\TCPolygonMatching.exe"),
    (Join-Path $ProjectRoot "external_repos\TreeConstrPolyMatching_opt_idexport_transfer\build_vs2019\Release\TCPolygonMatching.exe"),
    (Join-Path $ProjectRoot "external_repos\TreeConstrPolyMatching_opt_idexport\TCPolygonMatching.exe"),
    (Join-Path $ProjectRoot "external_repos\TreeConstrPolyMatching_opt_idexport\build_idexport\Release\TCPolygonMatching.exe"),
    (Join-Path $ProjectRoot "external_repos\TreeConstrPolyMatching_opt_idexport\build_vs2019\Release\TCPolygonMatching.exe")
)
$cppFound = $null
foreach ($c in $cppCandidates) { if (Test-Path $c) { $cppFound = $c; break } }
if ($cppFound) { OK "C++ exe found: $cppFound" } else { NG "C++ exe not found" }

$qgisCandidates = @(
    "C:\Program Files\QGIS 3.40.8\bin\python-qgis-ltr.bat",
    "C:\Program Files\QGIS 3.34.0\bin\python-qgis-ltr.bat",
    "C:\Program Files\QGIS 3.28.0\bin\python-qgis-ltr.bat",
    "C:\OSGeo4W\bin\python-qgis.bat"
)
$qgis = $qgisCandidates | Where-Object { Test-Path $_ } | Select-Object -First 1
if ($qgis) { OK "QGIS launcher found: $qgis" } else { NG "QGIS launcher not found" }

$condaPy = $null
$condaExe = Find-Conda
if ($condaExe) {
    try {
        $out = & $condaExe run -n $CondaEnv python -c "import sys; print(sys.executable)" 2>$null
        if ($LASTEXITCODE -eq 0) {
            $condaPy = ($out | Select-Object -Last 1).Trim()
        }
    } catch {}
}
if (Test-Path $condaPy) {
    OK "Conda env python found: $condaPy"
    & $condaPy -c "import fastapi,uvicorn,psycopg2,geopandas,shapely,rasterio,scipy,numpy,pandas; print('PY_PKGS_OK')" 2>$null
    if ($LASTEXITCODE -eq 0) { OK "Python packages OK" } else { NG "Python packages missing (run windows_bootstrap.ps1)" }
} else {
    NG "Conda env python not found: $CondaEnv"
}

$gurobi = "C:\gurobi1301\win64\bin\gurobi_cl.exe"
if (Test-Path $gurobi) { OK "gurobi_cl found" } else { NG "gurobi_cl not found at $gurobi" }

try {
    $resp = Invoke-WebRequest -UseBasicParsing -Uri "http://127.0.0.1:8000/api/system/health" -TimeoutSec 5
    if ($resp.StatusCode -eq 200) {
        OK "Backend health 200"
    } else {
        NG "Backend health status: $($resp.StatusCode)"
    }
} catch {
    NG "Backend not running on 127.0.0.1:8000"
}

INF "Check complete."
