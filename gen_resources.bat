@echo off
setlocal
cd /d "%~dp0" || exit /b 1
python -X utf8 gen_resources.py
set "result=%errorlevel%"
if /I not "%~1"=="--no-pause" pause
exit /b %result%
