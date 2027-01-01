@echo off
setlocal EnableDelayedExpansion
chcp 65001 >nul 2>nul
cd /d "%~dp0"

where uv >nul 2>nul
if errorlevel 1 (
    echo [cosmagz] uv not found in PATH. Running setup...
    set COSMAGZ_AUTO_SETUP=1
    call setup.bat
    if errorlevel 1 (
        echo [cosmagz] Setup failed. Aborting.
        pause
        exit /b 1
    )
)

if not exist ".venv" (
    echo [cosmagz] Virtual environment not found. Running setup...
    set COSMAGZ_AUTO_SETUP=1
    call setup.bat
    if errorlevel 1 (
        echo [cosmagz] Setup failed. Aborting.
        pause
        exit /b 1
    )
)

if not exist ".env" (
    if exist ".env.example" (
        copy ".env.example" ".env" >nul
        echo [cosmagz] Created .env from .env.example.
        echo [cosmagz] Please edit .env with your TELEGRAM_BOT_TOKEN before running.
        pause
        exit /b 1
    ) else (
        echo [cosmagz] ERROR: .env file not found.
        pause
        exit /b 1
    )
)

if not exist "data" mkdir data
if not exist "logs" mkdir logs

echo [cosmagz] Running preflight check...
uv run python -X utf8 scripts\check_setup.py
if errorlevel 1 (
    echo [cosmagz] Preflight check failed. Please review errors above.
    pause
    exit /b 1
)

echo [cosmagz] Starting bot...
uv run python -X utf8 -m app.main
set EC=%ERRORLEVEL%
if %EC% neq 0 (
    echo.
    echo [cosmagz] Bot exited with code %EC%
    pause
)
exit /b %EC%