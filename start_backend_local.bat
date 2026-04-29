@echo off
setlocal

set "ROOT=%~dp0"
if "%ROOT:~-1%"=="\" set "ROOT=%ROOT:~0,-1%"

set "BACKEND_DIR=%ROOT%\backend"
set "ALGORITHM_DIR=%ROOT%\algorithm_core"
set "RUNTIME_DIR=%ROOT%\runtime"
set "ENV_FILE=%BACKEND_DIR%\.env.windows"

if exist "%ENV_FILE%" (
    for /f "usebackq eol=# tokens=1,* delims==" %%A in ("%ENV_FILE%") do (
        if not "%%~A"=="" set "%%~A=%%~B"
    )
)

if not exist "%BACKEND_DIR%\app\main.py" (
    echo [ERROR] backend not found: %BACKEND_DIR%
    exit /b 1
)

if not exist "%ALGORITHM_DIR%\run_gb_from_postgis.py" (
    echo [WARN] algorithm_core not found or incomplete: %ALGORITHM_DIR%
)

if not defined FUSION_PYTHON (
    if exist "%USERPROFILE%\miniconda3\envs\pk_gis\python.exe" (
        set "FUSION_PYTHON=%USERPROFILE%\miniconda3\envs\pk_gis\python.exe"
    ) else if exist "%USERPROFILE%\anaconda3\envs\pk_gis\python.exe" (
        set "FUSION_PYTHON=%USERPROFILE%\anaconda3\envs\pk_gis\python.exe"
    ) else (
        set "FUSION_PYTHON=python"
    )
)

set "WEBGIS_RUNTIME_ROOT=%RUNTIME_DIR%"
set "FUSION_ALGORITHM_ROOT=%ALGORITHM_DIR%"

if not defined GIS_DB_HOST set "GIS_DB_HOST=127.0.0.1"
if not defined GIS_DB_PORT set "GIS_DB_PORT=6543"
if not defined GIS_DB_NAME set "GIS_DB_NAME=pk_building"
if not defined GIS_DB_USER set "GIS_DB_USER=pk_user"
if not defined GIS_DB_SCHEMA set "GIS_DB_SCHEMA=public"

if not defined FUSION_SERVER_ALGO_MODE set "FUSION_SERVER_ALGO_MODE=drs4br_cpp_z1r3"
if not defined DRS4BR_MATCH_ENGINE set "DRS4BR_MATCH_ENGINE=cpp"

if not defined DRS4BR_CPP_REPO (
    if exist "%ROOT%\external_repos\TreeConstrPolyMatching_opt_idexport_transfer" (
        set "DRS4BR_CPP_REPO=%ROOT%\external_repos\TreeConstrPolyMatching_opt_idexport_transfer"
    ) else if exist "%ROOT%\external_repos\TreeConstrPolyMatching_opt_idexport" (
        set "DRS4BR_CPP_REPO=%ROOT%\external_repos\TreeConstrPolyMatching_opt_idexport"
    )
)

if not defined DRS4BR_CPP_EXE (
    if defined DRS4BR_CPP_REPO (
        if exist "%DRS4BR_CPP_REPO%\build_idexport\Release\TCPolygonMatching.exe" (
            set "DRS4BR_CPP_EXE=%DRS4BR_CPP_REPO%\build_idexport\Release\TCPolygonMatching.exe"
        ) else if exist "%DRS4BR_CPP_REPO%\build_vs2019\Release\TCPolygonMatching.exe" (
            set "DRS4BR_CPP_EXE=%DRS4BR_CPP_REPO%\build_vs2019\Release\TCPolygonMatching.exe"
        ) else if exist "%DRS4BR_CPP_REPO%\build\TCPolygonMatching.exe" (
            set "DRS4BR_CPP_EXE=%DRS4BR_CPP_REPO%\build\TCPolygonMatching.exe"
        ) else if exist "%DRS4BR_CPP_REPO%\TCPolygonMatching.exe" (
            set "DRS4BR_CPP_EXE=%DRS4BR_CPP_REPO%\TCPolygonMatching.exe"
        )
    )
)

if exist "C:\gurobi1301\win64\bin\gurobi_cl.exe" (
    set "GUROBI_HOME=C:\gurobi1301\win64"
    set "PATH=%GUROBI_HOME%\bin;%PATH%"
)

echo WEBGIS_RUNTIME_ROOT=%WEBGIS_RUNTIME_ROOT%
echo FUSION_ALGORITHM_ROOT=%FUSION_ALGORITHM_ROOT%
echo FUSION_PYTHON=%FUSION_PYTHON%
echo GIS_DB_HOST=%GIS_DB_HOST%
echo GIS_DB_PORT=%GIS_DB_PORT%
echo GIS_DB_NAME=%GIS_DB_NAME%
echo GIS_DB_USER=%GIS_DB_USER%
echo DRS4BR_CPP_REPO=%DRS4BR_CPP_REPO%
echo DRS4BR_CPP_EXE=%DRS4BR_CPP_EXE%

cd /d "%BACKEND_DIR%"
"%FUSION_PYTHON%" -m uvicorn app.main:app --host 127.0.0.1 --port 8000

endlocal
