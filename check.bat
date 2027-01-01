@echo off
setlocal EnableDelayedExpansion
chcp 65001 >nul 2>nul
cd /d "%~dp0"

where uv >nul 2>nul
if errorlevel 1 (
    echo [cosmagz] uv not found in PATH. Run setup.bat first.
    pause
    exit /b 1
)

if not exist ".venv" (
    echo [cosmagz] .venv not found. Run setup.bat first.
    pause
    exit /b 1
)

echo [cosmagz] Running setup check...
uv run python -X utf8 scripts\check_setup.py
set EC=%ERRORLEVEL%
pause
exit /b %EC%