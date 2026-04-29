@echo off
setlocal

set "DESKTOP_DIR=%~dp0"
if "%DESKTOP_DIR:~-1%"=="\" set "DESKTOP_DIR=%DESKTOP_DIR:~0,-1%"
set "BACKEND_STARTER=%DESKTOP_DIR%\start_backend_local.bat"
set "ENV_FILE=%DESKTOP_DIR%\backend\.env.windows"

if exist "%ENV_FILE%" (
    for /f "usebackq eol=# tokens=1,* delims==" %%A in ("%ENV_FILE%") do (
        if not "%%~A"=="" set "%%~A=%%~B"
    )
)

set "QGIS_PYTHON="
for /f "delims=" %%D in ('dir /b /ad "C:\Program Files\QGIS *" 2^>nul ^| sort /r') do (
    if not defined QGIS_PYTHON if exist "C:\Program Files\%%D\bin\python-qgis-ltr.bat" set "QGIS_PYTHON=C:\Program Files\%%D\bin\python-qgis-ltr.bat"
)

if not defined QGIS_PYTHON if exist "C:\OSGeo4W\bin\python-qgis.bat" set "QGIS_PYTHON=C:\OSGeo4W\bin\python-qgis.bat"

:qgis_found
if not defined QGIS_PYTHON (
    echo [ERROR] QGIS python launcher not found.
    echo Install QGIS LTR then retry, or edit this file to set QGIS_PYTHON.
    exit /b 1
)

if /i not "%QGIS_PYTHON%"=="C:\OSGeo4W\bin\python-qgis.bat" (
    for %%P in ("%QGIS_PYTHON%") do set "QGIS_BIN=%%~dpP"
    for %%D in ("%QGIS_BIN%..") do set "QGIS_ROOT=%%~fD"
    if exist "%QGIS_ROOT%\apps\qgis-ltr" set "QGIS_PREFIX_PATH=%QGIS_ROOT%\apps\qgis-ltr"
)

if exist "%BACKEND_STARTER%" (
    echo Starting backend task service...
    start "Building Fusion Backend Service" cmd /k call "%BACKEND_STARTER%"
) else (
    echo [WARN] backend starter not found: %BACKEND_STARTER%
)

echo Waiting for backend service...
timeout /t 3 /nobreak >nul

echo Starting Qt desktop client...
cd /d "%DESKTOP_DIR%"
call "%QGIS_PYTHON%" "%DESKTOP_DIR%\main.py"

endlocal
