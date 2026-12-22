@echo off
cd /d "%~dp0"
python -X utf8 scripts\testing_portal.py --open
if errorlevel 1 pause
