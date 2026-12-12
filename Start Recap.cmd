@echo off
setlocal
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0start-recap.ps1" %*
set "recapExit=%errorlevel%"
if "%~1"=="" pause
exit /b %recapExit%
