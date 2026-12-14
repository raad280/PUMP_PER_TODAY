@echo off
REM ============================================================
REM  Pump alert clone - Windows launcher
REM  Double-click this file, or run:  start.bat
REM ============================================================
cd /d "%~dp0"

where py >nul 2>nul
if %errorlevel%==0 (set "PY=py -3") else (set "PY=python")

%PY% --version >nul 2>nul
if errorlevel 1 (
    echo [ERROR] Python 3 was not found. Install it from https://python.org
    echo         and tick "Add python.exe to PATH" during setup.
    pause
    exit /b 1
)

if not exist config.json (
    echo [setup] creating config.json from the template...
    copy /Y config.example.json config.json >nul
    echo [setup] EDIT config.json now: set bot_token and chat_ids,
    echo         then run:  %PY% -m src.main --test-telegram
    notepad config.json
    pause
    exit /b 0
)

echo [setup] checking dependencies...
%PY% -c "import requests, bs4, lxml" >nul 2>nul
if errorlevel 1 %PY% -m pip install -r requirements.txt

echo.
echo ============================================================
echo  Starting scanner.  Ctrl+C to stop.
echo  Logs: data\bot.log     State: data\state.json
echo ============================================================
echo.
%PY% -m src.main --config config.json
pause
