@echo off
REM ===================================================================
REM  Policy Radar - daily run: collect.py (collect) then build.py (page)
REM  Run by Windows Task Scheduler once a day. Double-click also works.
REM  Output is appended to logs\run.log
REM
REM  run.bat              collect + build page
REM  run.bat --build-only build page only (no site access)
REM ===================================================================
setlocal
cd /d "%~dp0"
set PYTHONUTF8=1
set PYTHONIOENCODING=utf-8

set "PY=%LOCALAPPDATA%\Programs\Python\Python313\python.exe"
if not exist "%PY%" set "PY=python"

if not exist logs mkdir logs
echo.>> logs\run.log
echo ===== %date% %time% =====>> logs\run.log

if /i "%~1"=="--build-only" goto build

"%PY%" collect.py >> logs\run.log 2>&1
set COLLECT_RESULT=%errorlevel%

:build
"%PY%" build.py >> logs\run.log 2>&1
set BUILD_RESULT=%errorlevel%

if "%COLLECT_RESULT%"=="1" exit /b 1
exit /b %BUILD_RESULT%
