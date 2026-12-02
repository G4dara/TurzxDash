@echo off
setlocal
cd /d "%~dp0"
title Building TurzxDash
echo ============================================================
echo   Building TurzxDash.exe  (first run downloads packages, ~3-6 minutes)
echo ============================================================

rem Prefer Python 3.12 (best support for the sensor libraries), else whatever "py -3" / "python" is.
set PY=
py -3.12 --version >nul 2>nul && set PY=py -3.12
if "%PY%"=="" py -3 --version >nul 2>nul && set PY=py -3
if "%PY%"=="" python --version >nul 2>nul && set PY=python
if "%PY%"=="" goto :nopython

if not exist ".venv-build\Scripts\python.exe" (
  echo Creating build environment...
  %PY% -m venv .venv-build || goto :fail
)
set VPY=.venv-build\Scripts\python.exe
%VPY% -m pip install --upgrade pip >nul

echo Installing app requirements...
%VPY% -m pip install -r requirements.txt || goto :fail
echo Installing sensor libraries (optional)...
%VPY% -m pip install -r requirements-sensors.txt || echo [warning] sensor libraries failed - the exe will still work but temperatures/fans will show --
%VPY% -m pip install "pyinstaller>=6.6" || goto :fail

echo Checking the code...
%VPY% tests\test_core.py >nul 2>&1 || echo [warning] some unit tests failed - see "python tests\test_core.py"

echo Creating the icon...
if not exist assets\icon.ico %VPY% tools\make_icon.py

echo Packaging...
%VPY% -m PyInstaller TurzxDash.spec --noconfirm --clean || goto :fail

echo.
echo Done:  dist\TurzxDash\TurzxDash.exe
echo.

rem Optional installer + portable zip
for /f %%v in ('%VPY% -c "import sys; sys.path.insert(0,'.'); from dash import __version__; print(__version__)"') do set VER=%%v
powershell -NoProfile -Command "Compress-Archive -Path 'dist\TurzxDash' -DestinationPath 'dist\TurzxDash-%VER%-portable.zip' -Force" >nul 2>nul && echo Portable zip: dist\TurzxDash-%VER%-portable.zip
set ISCC=
if exist "%ProgramFiles(x86)%\Inno Setup 6\ISCC.exe" set ISCC=%ProgramFiles(x86)%\Inno Setup 6\ISCC.exe
if exist "%ProgramFiles%\Inno Setup 6\ISCC.exe" set ISCC=%ProgramFiles%\Inno Setup 6\ISCC.exe
if not "%ISCC%"=="" (
  "%ISCC%" /DMyAppVersion=%VER% installer.iss && echo Installer: installer_out\TurzxDash-Setup-%VER%.exe
) else (
  echo ^(Install "Inno Setup 6" from jrsoftware.org and run this again to also get a Setup.exe installer.^)
)
echo.
pause
exit /b 0

:nopython
echo Python 3.10+ was not found. Install it from python.org ^(tick "Add python.exe to PATH"^) and run this again.
pause
exit /b 1
:fail
echo.
echo Build failed - scroll up for the error. You can send me the last 30 lines.
pause
exit /b 1
