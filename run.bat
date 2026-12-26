@echo off
setlocal
cd /d "%~dp0"
if not exist ".venv\Scripts\python.exe" (
  powershell -NoProfile -ExecutionPolicy Bypass -File setup.ps1
  if errorlevel 1 exit /b 1
)
if not exist "src\python\usb_turbo\_wpd_backend.cp311-win_amd64.pyd" (
  echo Native WPD backend is not built. Open an x64 Visual Studio 2022 developer prompt and run build.bat.
  exit /b 1
)
set "PATH=%CD%\.venv\Scripts;%PATH%"
set "PYTHONPATH=%CD%\src\python"
".venv\Scripts\python.exe" -m usb_turbo.main
