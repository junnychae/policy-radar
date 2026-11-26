@echo off
REM ===================================================================
REM  Policy Radar - daily run
REM    1) collect.py  collect new posts  -> data\
REM       fetch_feedback.py  my judgments from GitHub issues -> data\feedback.json
REM       audit.py           weekly random audit (5 from must-not-see)
REM    2) build.py    make the page      -> docs\index.html
REM    3) notify.py   Telegram alert (new must-see posts / 2 failures in a row)
REM    4) git         commit data\ and docs\ if changed, push to GitHub
REM  Uses radar.lock (lock.py) so it never overlaps the AI judging task.
REM  Run by Windows Task Scheduler once a day. Double-click also works.
REM  Output is appended to logs\run.log
REM
REM  run.bat              collect + build + publish
REM  run.bat --build-only build page only (no site access, no alert, no publish)
REM  run.bat --after-ai   after AI judging: build + alert (new must-see only) + publish
REM ===================================================================
setlocal
cd /d "%~dp0"
set PYTHONUTF8=1
set PYTHONIOENCODING=utf-8

set "PY=%LOCALAPPDATA%\Programs\Python\Python313\python.exe"
if not exist "%PY%" set "PY=python"
set "GIT=%ProgramFiles%\Git\cmd\git.exe"
if not exist "%GIT%" set "GIT=git"

if not exist logs mkdir logs
echo.>> logs\run.log
echo ===== %date% %time% =====>> logs\run.log

REM ---- lock: do not run at the same time as the AI judging task (waits up to 30 min)
"%PY%" lock.py acquire run 1800 >> logs\run.log 2>&1
if errorlevel 1 (
  echo [lock] another task is still running - skipped this run>> logs\run.log
  exit /b 4
)

set COLLECT_RESULT=0
set "COMMIT_MSG=auto: daily collect %date%"
if /i "%~1"=="--after-ai" set "COMMIT_MSG=auto: AI judgments %date%"
if /i "%~1"=="--build-only" goto build
if /i "%~1"=="--after-ai" goto build

"%PY%" collect.py >> logs\run.log 2>&1
set COLLECT_RESULT=%errorlevel%

REM ---- my judgments from GitHub issues ([radar-feedback], mine only) + weekly audit pick
"%PY%" fetch_feedback.py >> logs\run.log 2>&1
"%PY%" audit.py >> logs\run.log 2>&1

:build
"%PY%" build.py >> logs\run.log 2>&1
set BUILD_RESULT=%errorlevel%

if /i "%~1"=="--build-only" goto done

REM ---- alert (a failure here does not stop publishing)
"%PY%" notify.py >> logs\run.log 2>&1

if not "%BUILD_RESULT%"=="0" goto done

REM ---- publish: only data\ and docs\ are committed automatically
"%GIT%" add -- data docs >> logs\run.log 2>&1
"%GIT%" diff --cached --quiet -- data docs
if errorlevel 1 (
  "%GIT%" commit -q -m "%COMMIT_MSG%" -- data docs >> logs\run.log 2>&1
  echo [publish] committed changes in data/docs>> logs\run.log
) else (
  echo [publish] no changes to commit>> logs\run.log
)
"%GIT%" push -q origin main >> logs\run.log 2>&1
if errorlevel 1 (
  echo [publish] PUSH FAILED - page on GitHub not updated. Will retry next run.>> logs\run.log
  set PUSH_RESULT=1
) else (
  echo [publish] pushed to GitHub>> logs\run.log
)

:done
"%PY%" lock.py release run >> logs\run.log 2>&1
if "%COLLECT_RESULT%"=="1" exit /b 1
if "%PUSH_RESULT%"=="1" exit /b 2
exit /b %BUILD_RESULT%
