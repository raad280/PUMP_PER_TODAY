@echo off
setlocal
REM ============================================================
REM  One-click update. STOP the bot first, then drag the new
REM  pump-alert-bot.zip onto this file.
REM ============================================================
if "%~1"=="" (
  echo Usage: STOP the bot first, then drag the new pump-alert-bot.zip onto this file.
  pause
  exit /b 1
)
set "BOT=%~dp0"
set "TMPD=%TEMP%\pump-update"
set "KEEP=%TEMP%\pump-keep"
if exist "%TMPD%" rmdir /S /Q "%TMPD%"
if exist "%KEEP%" rmdir /S /Q "%KEEP%"
mkdir "%KEEP%" 2>nul
powershell -NoProfile -Command "Expand-Archive -Path '%~1' -DestinationPath '%TMPD%' -Force"
if not exist "%TMPD%\pump-alert-bot\src" (
  echo [ERROR] the zip does not contain the pump-alert-bot folder.
  pause & exit /b 1
)
REM ---- keep your own files (token, blacklist, history) ----
if exist "%BOT%config.json"    copy /Y "%BOT%config.json" "%KEEP%\" >NUL
if exist "%BOT%blacklist.json" copy /Y "%BOT%blacklist.json" "%KEEP%\" >NUL
if exist "%BOT%.env"           copy /Y "%BOT%.env" "%KEEP%\" >NUL
if exist "%BOT%data"           xcopy /E /Y /I /Q "%BOT%data" "%KEEP%\data" >NUL
REM ---- copy the new code over ----
xcopy /E /Y /I /Q "%TMPD%\pump-alert-bot\*" "%BOT%" >NUL
REM ---- put your files back ----
if exist "%KEEP%\config.json"    copy /Y "%KEEP%\config.json" "%BOT%" >NUL
if exist "%KEEP%\blacklist.json" copy /Y "%KEEP%\blacklist.json" "%BOT%" >NUL
if exist "%KEEP%\.env"           copy /Y "%KEEP%\.env" "%BOT%" >NUL
if exist "%KEEP%\data"           xcopy /E /Y /I /Q "%KEEP%\data" "%BOT%data" >NUL
rmdir /S /Q "%TMPD%" 2>nul
rmdir /S /Q "%KEEP%" 2>nul
echo.
echo Updated. Your config, token, blacklist and data were preserved.
echo Starting bot...
call "%BOT%start.bat"
