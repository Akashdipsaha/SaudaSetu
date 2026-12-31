# Sets SaudaSetu up in Docker on this server. Safe to run again: settings, contacts and the WhatsApp login stay.
$ErrorActionPreference = 'Stop'
Set-Location $PSScriptRoot

function Invoke-Docker { # stderr of docker is progress, not failure
  $ErrorActionPreference = 'Continue'
  & docker @args
  if ($LASTEXITCODE) { throw "This did not work: docker $args" }
}
function Test-Docker { $ErrorActionPreference = 'SilentlyContinue'; & docker @args *> $null; $LASTEXITCODE -eq 0 }
function Get-Value($name) {
  $m = Select-String -Path .env -Pattern "^$name=(.*)$"
  if ($m) { $m.Matches[0].Groups[1].Value.Trim() }
}
function Read-Password($ask) {
  $p = [Runtime.InteropServices.Marshal]::SecureStringToBSTR((Read-Host $ask -AsSecureString))
  try { [Runtime.InteropServices.Marshal]::PtrToStringBSTR($p) } finally { [Runtime.InteropServices.Marshal]::ZeroFreeBSTR($p) }
}

try {
  Write-Host 'Setting up SaudaSetu on this server.' -ForegroundColor Cyan

  # ---- Docker ----
  if (-not (Get-Command docker -ErrorAction SilentlyContinue)) {
    throw 'Docker is not installed on this computer. Install Docker Desktop from docker.com, start it once, then click this file again.'
  }
  if (-not (Test-Docker info)) {
    $desktop = "$env:ProgramFiles\Docker\Docker\Docker Desktop.exe"
    if (Test-Path $desktop) { Write-Host 'Starting Docker Desktop ' -NoNewline; Start-Process $desktop }
    for ($n = 0; -not (Test-Docker info); $n++) {
      if ($n -ge 60) { throw 'Docker does not answer. Open Docker Desktop, wait until it says that it is running, then click this file again.' }
      Write-Host '.' -NoNewline; Start-Sleep 3
    }
    Write-Host ''
  }
  if ((& docker info --format '{{.OSType}}') -ne 'linux') { throw 'Docker is set to Windows containers. Right-click its sign beside the clock and choose "Switch to Linux containers".' }

  # ---- address ----
  if (-not (Test-Path .env)) { Copy-Item .env.example .env }
  if (-not (Get-Value SAUDASETU_HOST)) {
    $guess = (Get-NetIPConfiguration | Where-Object { $_.IPv4DefaultGateway } | Select-Object -First 1).IPv4Address.IPAddress
    $address = Read-Host "Address of this server, as people type it into the browser [$guess]"
    if (-not $address) { $address = $guess }
    if ($address -notmatch '^[A-Za-z0-9.-]+$') { throw "This is not an address: `"$address`". Enter only the number or the name, for example 192.0.2.10." }
    $text = [IO.File]::ReadAllText("$PSScriptRoot\.env") -replace '(?m)^SAUDASETU_HOST=.*$', "SAUDASETU_HOST=$address"
    [IO.File]::WriteAllText("$PSScriptRoot\.env", $text, (New-Object Text.UTF8Encoding $false))
  }
  $name = Get-Value SAUDASETU_HOST
  $port = Get-Value SAUDASETU_PORT; if (-not $port) { $port = '6969' }

  # ---- questions first, so the rest can run alone ----
  $first = -not (Test-Path .setup-done)
  if (-not (Test-Docker volume inspect saudasetu_data)) {
    $first = $true
    foreach ($f in '.env', 'Sauda_Contacts.xlsx') {
      if (-not (Test-Path "my-data\$f")) { throw "The file $f is missing in the folder my-data. Copy it there, then click this file again." }
    }
    Write-Host "`nIMPORTANT: stop SaudaSetu on every other PC first. Two running copies would both" -ForegroundColor Yellow
    Write-Host 'answer brokers and send every scheduled report twice.' -ForegroundColor Yellow
    if ((Read-Host 'Is it stopped everywhere else? Type YES to go on') -ne 'YES') { throw 'Nothing was started. Stop the other copy, then click this file again.' }
  }
  $ask = if ($first) { 'Choose a password for the panel (at least 10 characters)' } else { 'New panel password, or just Enter to keep the present one' }
  while ($true) {
    $password = Read-Password $ask
    if (-not $password -and -not $first) { break }
    if ($password.Length -lt 10) { Write-Host 'Please use at least 10 characters.' -ForegroundColor Yellow; continue }
    if ((Read-Password 'The same password again') -ceq $password) { break }
    Write-Host 'The two were not the same.' -ForegroundColor Yellow
  }

  # ---- firewall ----
  if ((Get-Value SAUDASETU_BIND) -ne '127.0.0.1') {
    try {
      if (-not (Get-NetFirewallRule -DisplayName "SaudaSetu $port" -ErrorAction SilentlyContinue)) {
        New-NetFirewallRule -DisplayName "SaudaSetu $port" -Direction Inbound -Protocol TCP -LocalPort $port -Action Allow | Out-Null
      }
      Write-Host "Firewall: port $port is open."
    } catch { Write-Host "Firewall: $($_.Exception.Message)" -ForegroundColor Yellow }
  }

  # ---- build and start ----
  Write-Host "`nPreparing. The first time takes about ten minutes. Please leave this window open." -ForegroundColor Cyan
  Invoke-Docker compose build
  if (Test-Path my-data\.env) { Invoke-Docker compose run --rm --no-deps -T -v "${PSScriptRoot}\my-data:/seed:ro" app seed }
  Invoke-Docker compose up -d
  # a changed address or port is read only at a start
  Invoke-Docker compose restart web

  Write-Host "`nStarting " -NoNewline
  for ($n = 0; -not (Test-Docker compose exec -T app curl -fsS http://127.0.0.1:8090/api/session); $n++) {
    if ($n -ge 400) { throw 'SaudaSetu did not start. The reason is in: docker compose logs app' }
    Write-Host '.' -NoNewline; Start-Sleep 3
  }
  Write-Host ''
  if ($password) {
    # as base64, so that no sign is changed on the way
    [Convert]::ToBase64String([Text.Encoding]::UTF8.GetBytes($password)) | & docker compose exec -T -w /data/app app python -m webapp.tools password
    if ($LASTEXITCODE) { throw 'The panel password could not be set.' }
  }
  Write-Host "`nCan this server reach the other systems?"
  Invoke-Docker compose exec -T -w /data/app app python -m webapp.tools check

  Set-Content .setup-done 'SaudaSetu has been set up from this folder.'
  Write-Host "`nDONE. SaudaSetu runs on this server." -ForegroundColor Green
  Write-Host "Open  https://${name}:$port  on your own PC. The browser warns about the certificate the first time:"
  Write-Host 'choose Advanced, then Continue. Then open the WhatsApp page and scan the code with the bot phone.'
  if (Test-Path my-data\.env) { Write-Host "`nDelete .env and Sauda_Contacts.xlsx from the folder my-data now. SaudaSetu has its own copy." -ForegroundColor Yellow }
  if (-not $env:SAUDASETU_TEST) { Start-Process "https://127.0.0.1:$port" }
}
catch { Write-Host "`nNOT FINISHED. $($_.Exception.Message)" -ForegroundColor Red; exit 1 }
