@echo off
setlocal
set "ROOT=%~dp0"
if "%ROOT:~-1%"=="\" set "ROOT=%ROOT:~0,-1%"

echo [INFO] Running automatic Windows bootstrap...
powershell -ExecutionPolicy Bypass -File "%ROOT%\scripts\windows_bootstrap.ps1" -ProjectRoot "%ROOT%"
if errorlevel 1 (
  echo [ERROR] Bootstrap failed.
  exit /b 1
)

echo [INFO] Running health check...
powershell -ExecutionPolicy Bypass -File "%ROOT%\scripts\windows_healthcheck.ps1" -ProjectRoot "%ROOT%"
echo [DONE]
endlocal
