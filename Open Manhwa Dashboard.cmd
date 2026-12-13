@echo off
cd /d "%~dp0"
powershell.exe -NoLogo -NoProfile -ExecutionPolicy Bypass -File "%~dp0start-recap.ps1" -Dashboard
if errorlevel 1 pause
