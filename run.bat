@echo off
cd /d "%~dp0"
if not exist ".venv\Scripts\python.exe" (
  echo First start: setting the app up. This needs an internet connection and takes a few minutes.
  python -m venv .venv
  if errorlevel 1 (
    echo.
    echo Python 3.12 or newer is needed. Install it from https://www.python.org/downloads/ and tick "Add python.exe to PATH", then run this file again.
    pause
    exit /b 1
  )
  .venv\Scripts\python.exe -m pip install --disable-pip-version-check -r requirements.txt
  if errorlevel 1 (
    echo.
    echo Setting up failed. Check the internet connection, then run this file again.
    pause
    exit /b 1
  )
)
set PY=.venv\Scripts\python.exe
if not exist "frontend\dist\index.html" (
  echo Building the interface for the first time...
  pushd frontend
  call npm install --no-audit --no-fund && call npm run build
  popd
)
%PY% run.py
if errorlevel 1 pause
