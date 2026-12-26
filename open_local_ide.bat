@echo off
cd /d "%~dp0"
python -m local_ide.server %*
if errorlevel 1 pause
