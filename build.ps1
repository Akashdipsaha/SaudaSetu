# ============================================================================
#  SaudaSetu - build (Windows).  Run from anywhere:
#     powershell -ExecutionPolicy Bypass -File D:\SaudaSetu_windows\build.ps1
#
#  A rebuild must never lose live state. Everything the running app keeps
#  beside the exe is saved first and put back after the build:
#    WhatsApp login (.wwebjs_auth), open requests (requests.json + .bak),
#    tap cards (polls.json), requests_history\, told_admin.txt, the data\
#    folder (booking ledger, saudas, slips, reports), report.txt /
#    report_send.txt and the contacts workbook you edit beside the exe.
# ============================================================================
#
#  Build only (do NOT start it -- e.g. to copy to another PC), and make a zip:
#     powershell -ExecutionPolicy Bypass -File D:\SaudaSetu_windows\build.ps1 -NoStart -Pack
# ============================================================================
param([switch]$NoStart, [switch]$Pack)
$ErrorActionPreference = 'Stop'
$Root = $PSScriptRoot
Set-Location $Root
$Dist = Join-Path $Root 'dist\SaudaSetu'
$Keep = Join-Path $env:TEMP 'saudasetu_keep'

Write-Host '== 1/6  Stopping a running SaudaSetu (if any)' -ForegroundColor Cyan
Get-Process SaudaSetu -ErrorAction SilentlyContinue | Stop-Process -Force
Get-CimInstance Win32_Process -Filter "Name='node.exe'" -ErrorAction SilentlyContinue |
  Where-Object { $_.CommandLine -like '*bot.js*' } |
  ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }
# ...and its hidden WhatsApp Web Chrome (it holds the login folder open)
Get-CimInstance Win32_Process -Filter "Name='chrome.exe' OR Name='chrome-headless-shell.exe'" -ErrorAction SilentlyContinue |
  Where-Object { $_.CommandLine -like ('*' + $Dist + '*wwebjs_auth*') } |
  ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }
Start-Sleep -Seconds 2

Write-Host '== 2/6  Saving live state' -ForegroundColor Cyan
Remove-Item -Recurse -Force $Keep -ErrorAction SilentlyContinue
New-Item -ItemType Directory $Keep | Out-Null
if (Test-Path $Dist) {
  $bot = Join-Path $Dist 'whatsapp_bot'
  if (Test-Path $bot) {
    New-Item -ItemType Directory (Join-Path $Keep 'bot') | Out-Null
    foreach ($n in '.wwebjs_auth','.wwebjs_cache','polls_options.json','.last_seen',
                   'requests.json','requests.json.bak','polls.json',
                   'requests_history','told_admin.txt','seen_users.txt',
                   'arrival_sched.txt','audit_outbox.jsonl') {
      $p = Join-Path $bot $n
      if (Test-Path $p) { Copy-Item -Recurse -Force $p (Join-Path $Keep 'bot') }
    }
  }
  foreach ($n in 'data','report.txt','report_send.txt','Sauda_Contacts.xlsx') {
    $p = Join-Path $Dist $n
    if (Test-Path $p) { Copy-Item -Recurse -Force $p $Keep }
  }
}

Write-Host '== 3/6  Python + Node packages' -ForegroundColor Cyan
# ---- Node.js 22.12+ (24 LTS recommended) and Python 3.12+ ----------------
$nv = $null
try { $nv = (& node --version) 2>$null } catch { }
if (-not $nv) { throw 'Node.js not found - install Node.js 24 LTS from https://nodejs.org, then open a NEW PowerShell window' }
$np = $nv.TrimStart('v').Split('.')
if ([int]$np[0] -lt 22 -or ([int]$np[0] -eq 22 -and [int]$np[1] -lt 12)) {
  throw "Node.js $nv is too old - install Node.js 24 LTS from https://nodejs.org"
}
$pv = $null
try { $pv = (& python -c "import sys;print('%d.%d' % sys.version_info[:2])") 2>$null } catch { }
if (-not $pv) { throw 'Python not found - install Python 3.12 or 3.13 from https://python.org (tick "Add to PATH")' }
$pp = $pv.Split('.')
if ([int]$pp[0] -ne 3 -or [int]$pp[1] -lt 12) { throw "Python $pv is too old - install Python 3.12 or 3.13" }
Write-Host "   Node.js $nv  |  Python $pv" -ForegroundColor DarkGray
# SaudaSetu's OWN Python environment (.venv in this folder): its libraries
# never touch the PC's main Python, so other apps there (Rukka OCR, PyMuPDF,
# ...) keep their versions and pip shows no "dependency conflicts".
$Venv = Join-Path $Root '.venv'
$Py = Join-Path $Venv 'Scripts\python.exe'
if (-not (Test-Path $Py)) {
  python -m venv $Venv
  if ($LASTEXITCODE -ne 0 -or -not (Test-Path $Py)) { throw 'could not create the Python environment (.venv)' }
}
& $Py -m pip install --upgrade pip --quiet --disable-pip-version-check
& $Py -m pip install -r requirements.txt --disable-pip-version-check
if ($LASTEXITCODE -ne 0) { throw 'pip install failed -- check the internet / proxy' }
& $Py -m pip check
if ($LASTEXITCODE -ne 0) { throw 'library check failed -- delete the .venv folder and build again' }
Push-Location whatsapp_bot
# safe library versions are pinned in package.json. npm install also fetches
# the Chrome that WhatsApp Web runs in, into whatsapp_bot\.cache (one time).
# clean install exactly from package-lock.json (old, unsafe packages can never linger)
npm.cmd ci --no-fund --loglevel=error
if ($LASTEXITCODE -ne 0) { throw 'npm install failed -- check the internet / proxy' }
# the exact Chrome this puppeteer version needs (skipped if already there)
npx.cmd --yes puppeteer browsers install chrome
if ($LASTEXITCODE -ne 0) { throw 'Chrome download failed -- check the internet / proxy' }
npm.cmd audit
Pop-Location

Write-Host '== 4/6  Building the exe' -ForegroundColor Cyan
Remove-Item -Recurse -Force dist, build -ErrorAction SilentlyContinue
& $Py -m PyInstaller --noconfirm saudasetu.spec
if ($LASTEXITCODE -ne 0) { throw 'building the exe failed' }

Write-Host '== 5/6  Copying bot, data and settings' -ForegroundColor Cyan
Copy-Item .env (Join-Path $Dist '.env') -Force
Copy-Item -Recurse whatsapp_bot (Join-Path $Dist 'whatsapp_bot') -Force
Copy-Item -Recurse data (Join-Path $Dist 'data') -Force
Copy-Item install_autostart.bat $Dist -Force -ErrorAction SilentlyContinue
Copy-Item Sauda_Contacts.xlsx $Dist -Force -ErrorAction SilentlyContinue

Write-Host '== 6/6  Restoring live state' -ForegroundColor Cyan
if (Test-Path (Join-Path $Keep 'bot')) {
  Get-ChildItem -Force (Join-Path $Keep 'bot') |
    Copy-Item -Destination (Join-Path $Dist 'whatsapp_bot') -Recurse -Force
}
if (Test-Path (Join-Path $Keep 'data')) {
  Copy-Item -Recurse -Force (Join-Path $Keep 'data\*') (Join-Path $Dist 'data')
}
foreach ($n in 'report.txt','report_send.txt','Sauda_Contacts.xlsx') {
  $p = Join-Path $Keep $n
  if (Test-Path $p) { Copy-Item -Force $p $Dist }   # the copy you edited wins
}

Write-Host ''
Write-Host "Built: $Dist\SaudaSetu.exe" -ForegroundColor Green
if ($Pack) {
  $stamp = Get-Date -Format 'yyyy-MM-dd_HHmm'
  $zipApp = Join-Path $Root ("SaudaSetu_App_" + $stamp + ".zip")
  Remove-Item $zipApp -ErrorAction SilentlyContinue
  Compress-Archive -Path $Dist -DestinationPath $zipApp -CompressionLevel Optimal
  Write-Host "App zip (launch on the bot PC): $zipApp" -ForegroundColor Green
}
if ($NoStart) {
  Write-Host 'Not started (-NoStart). Copy the SaudaSetu folder to the other PC and start SaudaSetu.exe there.' -ForegroundColor Yellow
} else {
  Start-Process (Join-Path $Dist 'SaudaSetu.exe')
}
