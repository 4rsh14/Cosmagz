@echo off
setlocal EnableDelayedExpansion
chcp 65001 >nul 2>nul
cd /d "%~dp0"

echo [cosmagz] Setting up environment with uv...

where uv >nul 2>nul
if errorlevel 1 (
    echo [cosmagz] uv not found in PATH.
    echo [cosmagz] Attempting to install uv using PowerShell...
    powershell -ExecutionPolicy ByPass -Command "irm https://astral.sh/uv/install.ps1 | iex"
    set "PATH=%USERPROFILE%\.cargo\bin;%USERPROFILE%\.local\bin;%LOCALAPPDATA%\bin;%PATH%"
    where uv >nul 2>nul
    if errorlevel 1 (
        echo [cosmagz] ERROR: uv installation failed or not found in PATH.
        echo [cosmagz] Please install uv manually: https://github.com/astral-sh/uv
        pause
        exit /b 1
    )
)

echo [cosmagz] Syncing dependencies with uv...
uv sync --extra dev
if errorlevel 1 (
    echo [cosmagz] ERROR: uv sync failed.
    pause
    exit /b 1
)

if not exist "data" mkdir data
if not exist "logs" mkdir logs

if not exist ".env" (
    if exist ".env.example" (
        copy ".env.example" ".env" >nul
        echo [cosmagz] Created .env from .env.example
    )
)

echo.
echo [cosmagz] Setup complete.
if "%COSMAGZ_AUTO_SETUP%"=="1" exit /b 0

echo [cosmagz] Next: edit .env (set TELEGRAM_BOT_TOKEN, ADMIN_TELEGRAM_ID), then run: run.bat
pause
exit /b 0