# SaudaSetu — Windows

This folder belongs at **D:\SaudaSetu_windows**.

## Build and run — ONE line in PowerShell
```powershell
powershell -ExecutionPolicy Bypass -File D:\SaudaSetu_windows\build.ps1
```

It stops a running SaudaSetu, **keeps all live state** (WhatsApp login,
open requests and tap cards, history, data folder, report numbers and the
contacts workbook beside the exe), installs packages, builds, restores that
state and starts the app. No QR scan needed after a rebuild.

Result: **D:\SaudaSetu_windows\dist\SaudaSetu\SaudaSetu.exe**

Everyday running is just that exe — no rebuild unless a `.py` changes.

## Needs
* Node.js 24 LTS (22.12 or newer; `node --version` must work)
* Python 3.12 or 3.13 with `pip` on PATH
* `.env` beside `master_launcher.py`

## First start
1. The QR window opens by itself — WhatsApp -> Settings -> Linked devices.
2. `contacts check` — confirms WHICH workbook it is reading.
3. `schedule test` — proves the Management report goes out.

`Sauda_Contacts.xlsx`, `data\` and `.env` live beside the exe and stay
editable: change a broker, a role or a master file with no rebuild.
