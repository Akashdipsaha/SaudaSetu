@echo off
REM ============================================================
REM  SaudaSetu - keep it running 24x7
REM  Run ONCE (right-click > Run as administrator not required).
REM  - starts SaudaSetu when you log in
REM  - every 5 minutes: starts it again if it was closed or crashed
REM    (if it is already running, nothing happens)
REM ============================================================
set EXE=%~dp0SaudaSetu.exe
if not exist "%EXE%" (
  echo SaudaSetu.exe not found beside this file.
  pause
  exit /b 1
)
schtasks /Create /F /TN "SaudaSetu Logon" /SC ONLOGON /TR "\"%EXE%\" --quiet" >nul
schtasks /Create /F /TN "SaudaSetu Keepalive" /SC MINUTE /MO 5 /TR "\"%EXE%\" --quiet" >nul
REM never sleep / hibernate on mains power
powercfg /change standby-timeout-ac 0 >nul
powercfg /change hibernate-timeout-ac 0 >nul
echo Done. SaudaSetu will start at logon and restart itself if closed.
pause
