@echo off
title SaudaSetu
fltmc >nul 2>&1
if not errorlevel 1 (
  powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0setup.ps1"
  pause
  exit /b
)
set "SAUDASETU_SETUP=%~f0"
powershell -NoProfile -Command "try { Start-Process $env:SAUDASETU_SETUP -Verb RunAs } catch { exit 1 }"
if errorlevel 1 pause
