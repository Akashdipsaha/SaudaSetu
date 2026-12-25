@echo off
REM ============================================================
REM  Keep the SaudaSetu web panel running 24x7. Run ONCE,
REM  after start_web.bat has worked at least one time.
REM  - starts it when you log in
REM  - every 5 minutes: starts it again if it was closed
REM  To undo:  schtasks /Delete /F /TN "SaudaSetu Web Logon"
REM            schtasks /Delete /F /TN "SaudaSetu Web Keepalive"
REM ============================================================
set PYW=%~dp0.venv\Scripts\pythonw.exe
if not exist "%PYW%" (
  echo Run start_web.bat once first.
  pause
  exit /b 1
)
schtasks /Create /F /TN "SaudaSetu Web Logon" /SC ONLOGON /TR "\"%PYW%\" \"%~dp0web_launcher.py\" --quiet" >nul
if errorlevel 1 goto failed
schtasks /Create /F /TN "SaudaSetu Web Keepalive" /SC MINUTE /MO 5 /TR "\"%PYW%\" \"%~dp0web_launcher.py\" --quiet" >nul
if errorlevel 1 goto failed
powercfg /change standby-timeout-ac 0 >nul
powercfg /change hibernate-timeout-ac 0 >nul
echo Done. SaudaSetu starts at logon and restarts itself if closed.
pause
exit /b 0
:failed
echo Windows did not allow the task to be created. Right-click this file and choose "Run as administrator".
pause
exit /b 1
