@echo off
setlocal
cd /d "%~dp0"
if not exist ".env" (
  echo Missing .env. Run setup.bat and deploy-firebase.ps1 first.
  exit /b 1
)
if not exist "venv\Scripts\activate.bat" (
  echo Missing virtual environment. Run setup.bat first.
  exit /b 1
)
call "venv\Scripts\activate.bat"
python -m backend.firebase_agent
