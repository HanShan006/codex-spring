@echo off
setlocal
set HERE=%~dp0
set ROOT=%HERE%..
set PYTHONPATH=%ROOT%;%PYTHONPATH%

python -c "import webview" >nul 2>&1
if errorlevel 1 (
  echo [ERROR] pywebview is not installed in the current Python.
  echo Please run:  python -m pip install pywebview
  exit /b 1
)

python -m proxy_ui.main %*
endlocal
