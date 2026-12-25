@echo off
REM ============================================================
REM  SaudaSetu in the browser. Double-click to start.
REM  The first run prepares its own Python environment (.venv).
REM ============================================================
cd /d "%~dp0"
set PY=.venv\Scripts\python.exe
if not exist "%PY%" (
  echo Preparing SaudaSetu for the first time. This takes a few minutes...
  python -m venv .venv
  if errorlevel 1 goto nopython
)
if not exist ".venv\saudasetu_ready.txt" (
  "%PY%" -m pip install --disable-pip-version-check -r requirements.txt
  if errorlevel 1 goto nopackages
  echo ready> ".venv\saudasetu_ready.txt"
)
"%PY%" web_launcher.py %*
if errorlevel 1 pause
exit /b
:nopython
echo Python was not found. Install Python 3.12 or 3.13 from python.org and tick "Add to PATH".
pause
exit /b 1
:nopackages
echo The Python packages could not be installed. Check the internet connection, then try again.
pause
exit /b 1
