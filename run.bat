@echo off
rem Launch PDF Tool without a console window (pythonw.exe).
rem Close the app window to terminate the process.

set "PROJECT_DIR=%~dp0"
cd /d "%PROJECT_DIR%"

set "VenvPythonW=%PROJECT_DIR%.venv\Scripts\pythonw.exe"

if not exist "%VenvPythonW%" (
    echo [ERROR] Virtual environment not found at:
    echo     %VenvPythonW%
    echo Create it first with: python -m venv .venv
    pause
    exit /b 1
)

start "" "%VenvPythonW%" main.py