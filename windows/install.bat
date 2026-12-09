@echo off
setlocal
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0install.ps1" %*
if errorlevel 1 (
  echo.
  echo [ERROR] Installation failed.
  pause
  exit /b 1
)
echo.
echo Done!
timeout /t 2 /nobreak >nul
