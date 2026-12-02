@echo off
rem Double-click this file to start SilentPods.
rem The first start installs what it needs into %LOCALAPPDATA%\SilentPods (about a minute).
cd /d "%~dp0"
setlocal
set "VENV=%LOCALAPPDATA%\SilentPods\venv"

if exist "%VENV%\.ready-2" goto run

echo Setting up SilentPods for the first time. This takes about a minute...
set "PY="
where py >nul 2>nul && set "PY=py -3"
if not defined PY (
  where python >nul 2>nul && set "PY=python"
)
if not defined PY (
  echo.
  echo Python is not installed. Get it from https://www.python.org/downloads/
  echo During setup, tick "Add python.exe to PATH". Then double-click this file again.
  start "" https://www.python.org/downloads/
  pause
  exit /b 1
)
if exist "%VENV%" rmdir /s /q "%VENV%"
%PY% -m venv "%VENV%" || goto fail
"%VENV%\Scripts\python.exe" -m pip install --disable-pip-version-check -q -r requirements.txt || goto fail
echo ok> "%VENV%\.ready-2"

:run
if "%SILENTPODS_SETUP_ONLY%"=="1" exit /b 0
start "" "%VENV%\Scripts\pythonw.exe" -m silentpods
exit /b 0

:fail
echo.
echo Setup failed. Scroll up for the error and try again.
pause
exit /b 1
