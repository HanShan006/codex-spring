@echo off
setlocal
set HERE=%~dp0
set ROOT=%HERE%..
set PYTHONPATH=%ROOT%;%PYTHONPATH%

python -c "import sys; sys.exit(0 if sys.version_info >= (3,9) else 1)"
if errorlevel 1 (
  echo [ERROR] Python 3.9+ is required for the browser console.
  echo The browser console uses only the standard library; no pywebview needed.
  exit /b 1
)

echo Browser console: python
python -m proxy_ui.http_host %*
endlocal
