@echo off
rem KnowMCP quick start (double-click to run)
setlocal
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0start.ps1" %*
echo.
echo KnowMCP stopped.
pause
