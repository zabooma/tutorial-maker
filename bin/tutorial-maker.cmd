@echo off
rem Tutorial Maker launcher for Windows.  tutorial-maker [serve --open | mcp]
setlocal
for %%I in ("%~dp0..") do set "DIR=%%~fI"
set "PY=%DIR%\.venv\Scripts\python.exe"
if not exist "%PY%" (
  echo Run setup first: powershell -ExecutionPolicy Bypass -File "%DIR%\setup.ps1" 1>&2
  exit /b 1
)
set "PYTHONUTF8=1"
if defined PYTHONPATH (set "PYTHONPATH=%DIR%;%PYTHONPATH%") else (set "PYTHONPATH=%DIR%")
"%PY%" -m tutorialmaker %*
exit /b %ERRORLEVEL%
