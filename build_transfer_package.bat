@echo off
setlocal

set "ROOT=%~dp0"
if "%ROOT:~-1%"=="\" set "ROOT=%ROOT:~0,-1%"

echo [INFO] Building portable package...
powershell -ExecutionPolicy Bypass -File "%ROOT%\scripts\package_portable.ps1" -ProjectRoot "%ROOT%"
if errorlevel 1 (
    echo [ERROR] Package build failed.
    exit /b 1
)

echo [OK] Package created under "%ROOT%\dist"
endlocal
