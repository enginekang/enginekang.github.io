@echo off
cd /d "%~dp0" || exit /b 1
python -X utf8 gen_resources.py || exit /b 1
pause