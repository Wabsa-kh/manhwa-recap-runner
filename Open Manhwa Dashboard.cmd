@echo off
cd /d "%~dp0"
if exist ".venv\Scripts\python.exe" (
    ".venv\Scripts\python.exe" -m recap.desktop
) else (
    python -m recap.desktop
)
if errorlevel 1 pause
