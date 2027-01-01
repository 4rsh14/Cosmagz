@echo off
setlocal
echo [cosmagz] Stopping running cosmagz processes...
taskkill /F /FI "WINDOWTITLE eq cosmagz*" /T >nul 2>nul
taskkill /F /IM python.exe /FI "IMAGENAME eq python.exe" /FI "MEMUSAGE gt 10000" >nul 2>nul
echo [cosmagz] Stop command completed.
exit /b 0