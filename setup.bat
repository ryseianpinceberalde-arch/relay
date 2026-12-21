@echo off
setlocal
cd /d "%~dp0"
where py >nul 2>nul
if errorlevel 1 (
  set "PYTHON=python"
) else (
  py -3.12 --version >nul 2>nul
  if errorlevel 1 (set "PYTHON=python") else set "PYTHON=py -3.12"
)
%PYTHON% --version
if errorlevel 1 goto :failed
if not exist "venv\Scripts\python.exe" %PYTHON% -m venv venv
if errorlevel 1 goto :failed
call "venv\Scripts\activate.bat"
python -m pip install --upgrade pip
if errorlevel 1 goto :failed
python -m pip install -r requirements.txt
if errorlevel 1 goto :failed
python -m backend.bootstrap
if errorlevel 1 goto :failed
echo Setup complete. Start the app with run.bat.
exit /b 0
:failed
echo Setup failed. Read the error above and retry.
exit /b 1
