@echo off
setlocal
cd /d "%~dp0"
if not exist ".env" (
  echo Missing .env. Run setup.bat first to create your administrator credentials.
  exit /b 1
)
if exist "venv\Scripts\activate.bat" call "venv\Scripts\activate.bat"
python -m uvicorn backend.main:app --host 0.0.0.0 --port 8000
