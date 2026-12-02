@echo off
cd /d "%~dp0"
where py >nul 2>nul && (set PY=py -3) || (set PY=python)
if not exist ".venv\Scripts\python.exe" (
  echo Creating a private Python environment...
  %PY% -m venv .venv || goto :nopython
)
echo Installing requirements (first run only)...
".venv\Scripts\python.exe" -m pip install --upgrade pip >nul
".venv\Scripts\python.exe" -m pip install -r requirements.txt || goto :fail
echo Installing sensor libraries (CPU temp, fans, GPU)...
".venv\Scripts\python.exe" -m pip install -r requirements-sensors.txt || echo [warning] sensor libraries failed - temperatures and fans will show --
echo Starting TurzxDash...
start "" ".venv\Scripts\pythonw.exe" main.py
exit /b 0
:nopython
echo Python 3.10+ was not found. Install it from python.org (tick "Add python.exe to PATH") and run this again.
pause
exit /b 1
:fail
echo Package install failed - check your internet connection and run this again.
pause
exit /b 1
