@echo off
:: AI Blogger Bot — Windows Runner
::
:: Interactive mode (double-click):  run_bot.bat
:: Scheduled mode (Task Scheduler):  run_bot.bat --scheduled
::   -> window closes automatically, no browser popup, auth errors logged clearly

cd /d "%~dp0"
python blogger_bot.py %*

:: Keep window open only in interactive mode
if /I NOT "%1"=="--scheduled" pause
