<p align="center">
  <img src="docs/images/banner.svg" alt="SaudaSetu: from a WhatsApp message to a sauda in SAP" width="100%">
</p>

<p align="center">
  <img alt="Python 3.12+" src="https://img.shields.io/badge/Python-3.12%2B-3776AB?logo=python&logoColor=white">
  <img alt="Node.js 22.12+" src="https://img.shields.io/badge/Node.js-22.12%2B-5FA04E?logo=nodedotjs&logoColor=white">
  <img alt="Flask" src="https://img.shields.io/badge/Flask-3.1-000000?logo=flask&logoColor=white">
  <img alt="SAP OData" src="https://img.shields.io/badge/SAP-OData-0FAAFF?logo=sap&logoColor=white">
  <img alt="Windows" src="https://img.shields.io/badge/Windows-10%20%2F%2011-0078D4">
  <img alt="No build step" src="https://img.shields.io/badge/build%20step-none-9b1230">
</p>

<p align="center">
  <a href="#quick-start">Quick start</a> ·
  <a href="#how-it-works">How it works</a> ·
  <a href="#the-web-panel">Web panel</a> ·
  <a href="#change-anything">Change anything</a> ·
  <a href="#settings">Settings</a> ·
  <a href="#troubleshooting">Troubleshooting</a>
</p>

**SaudaSetu** books jute purchase deals (*saudas*) in SAP from ordinary WhatsApp messages. A broker sends the deal, a Head taps OK, and SAP creates the sauda. Both sides get a branded slip within seconds. *Setu* means *bridge*.

Everything is managed from a web panel that runs on your own PC, at a free local address. **You never rebuild an exe to change something:** edit, press *Restart now*, and the change is live a few seconds later.

![The dashboard](docs/images/dashboard.jpg)

<sub>All names, numbers and figures in these screenshots are made up.</sub>

## What it does

| | |
|---|---|
| **Reads real messages** | Copes with misspelt labels, `Rs. 13,560/-`, `ten` lorries and most date formats. |
| **Checks before anyone sees it** | Broker, mukam and grade are matched against SAP master data. A wrong one is refused with the reason. |
| **Never books twice** | A second tap on OK, or a resent message, returns the same sauda. If SAP does not answer, the app asks you to check SAP first. |
| **Sends the slip** | A branded image goes to the broker and the purchaser as soon as SAP confirms. |
| **Reports on demand and on time** | Sauda, pending PO, arrival and MR reports as PDFs, plus a daily report to management. |
| **Survives outages** | If SQL Server is down, records are kept on the PC, and in Neon if you set it up, then copied back. |
| **Looks after itself** | The bot and the service are watched and restarted if they stop. |

## How it works

```mermaid
flowchart LR
    B([Broker]) -- sauda message --> W[WhatsApp bot<br/>Node.js]
    H([Head]) -- OK or NO --> W
    W <--> S[SaudaSetu service<br/>Python and Flask]
    P[Web panel<br/>saudasetu.localhost] <--> S
    S <-- master data, bookings, reports --> SAP[(SAP OData)]
    S --> SQL[(SQL Server)]
    S -. while SQL is down .-> N[(Neon standby)]
    S -- slip and PDFs --> W
```

What happens to one message:

```mermaid
sequenceDiagram
    actor Broker
    participant App as SaudaSetu
    actor Head
    participant SAP
    Broker->>App: Sends the sauda format
    App->>App: Reads it and checks SAP master data
    alt Something is wrong
        App-->>Broker: The exact reason, to fix and resend
    else All correct
        App->>Head: Request card with OK and NO
        Head->>App: OK
        App->>SAP: Create sauda
        SAP-->>App: Sauda number
        App-->>Head: Number and slip
        App-->>Broker: Slip
    end
```

## Quick start

**You need** Windows 10 or 11, [Python 3.12 or newer](https://www.python.org/downloads/) (tick *Add to PATH*), [Node.js 24 LTS](https://nodejs.org/), and access to your SAP OData services.

```powershell
git clone https://github.com/Akashdipsaha/SaudaSetu.git
cd SaudaSetu
copy .env.example .env
.\start_web.bat
```

The first start installs the Python packages, which takes a few minutes. The panel then opens at:

### http://saudasetu.localhost:8090

Then, in the panel:

1. **Settings:** enter the SAP and SQL details. Choose **DEV** as the target system while you try things out. Save, then restart.
2. **Settings → Test connection:** confirm that SAP and SQL answer.
3. **Contacts:** add yourself as a *Head*, then add your brokers.
4. **WhatsApp:** scan the QR code with the phone that will be the bot.
5. **Dashboard:** when every step shows green, you are ready.

To keep it running all day, run `install_web_autostart.bat` once. SaudaSetu then starts when you log in, and starts again within 5 minutes if it is closed.

> [!IMPORTANT]
> With the target system set to **PRD**, every confirmed sauda is real.

### Run it on a server with Docker

To run SaudaSetu on a Windows server with [Docker Desktop](https://www.docker.com/products/docker-desktop/):

1. Copy the [`server`](server) folder to the server.
2. Put your `.env` and `Sauda_Contacts.xlsx` into `server/my-data`.
3. Stop SaudaSetu everywhere else. Two running copies would both answer brokers.
4. Double-click **`CLICK ME on the server.cmd`** and answer its questions.

It starts Docker, builds everything, opens the firewall, sets the panel password and checks that the server can reach SAP and SQL. The panel is then at `https://<server address>:6969`. The certificate is the server's own, so the browser warns the first time.

- Settings, contacts and the WhatsApp login live in a Docker volume and survive restarts and updates.
- Use **Update** in the panel for new versions. Click the file again only when the `server` folder itself changed.
- To use another port or address, edit `server/.env` and click the file again.
- Docker Desktop starts after someone signs in to Windows. Turn on *Start Docker Desktop when you sign in* in its settings.

### Why the address is free

Browsers always send names ending in `.localhost` to the PC you are sitting at. There is no domain to buy, no DNS to set up and no hosting bill, and nothing is exposed to the internet. Change the name in **Settings → Web panel address**. With port `80` the address is simply `http://saudasetu.localhost`.

## The web panel

| Page | What you do there |
|---|---|
| **Dashboard** | See whether every link in the chain works, today's figures and the trend |
| **New sauda** | Book from a form or a pasted message, checked by the same rules as WhatsApp |
| **Saudas** | Search, filter, open slips, delete, restore, export to Excel |
| **Requests** | Follow what brokers sent: waiting, booked, denied or expired |
| **Reports** | Make any PDF for any broker and period, and choose who gets the daily report |
| **Contacts** | Manage users, brokers and management. Saved straight into the Excel workbook |
| **WhatsApp** | Link the phone, start or stop the bot, give new people access |
| **Schedule** | See what is sent automatically, and what went out today |
| **Activity** | See who did what, and when |
| **Settings** | Change every option in `.env`, with explanations and connection tests |
| **Customize** | Colours, theme, text size, menu order, names, logos, your own CSS |
| **Files** | Edit the app's own code, with error checks and earlier versions |
| **Logs** | Watch what the app is doing right now |
| **System** | Restart, update from GitHub in one press, set a password, download a backup |

<table>
  <tr>
    <td width="50%"><img src="docs/images/new-sauda.jpg" alt="Booking a sauda, checked and ready to confirm"><br><b>New sauda.</b> Nothing reaches SAP until you confirm.</td>
    <td width="50%"><img src="docs/images/saudas-dark.jpg" alt="The list of saudas in dark mode"><br><b>Saudas,</b> in dark mode.</td>
  </tr>
  <tr>
    <td><img src="docs/images/customize.jpg" alt="The Customize page"><br><b>Customize.</b> You see changes as you make them.</td>
    <td><img src="docs/images/files.jpg" alt="The built-in code editor"><br><b>Files.</b> Edit the app from inside the app.</td>
  </tr>
</table>

<p align="center"><img src="docs/images/phone.jpg" alt="The dashboard on a phone-sized screen" width="260"><br><sub>It fits small screens too.</sub></p>

## Change anything

| I want to change… | Go to | Restart? |
|---|---|:---:|
| Colours, theme, text size, menu, names, logo | **Customize** | No |
| People, roles, brokers, report times | **Contacts** | No |
| SAP, SQL, schedules, company name, address | **Settings** | Yes |
| The panel's pages and styles | **Files** → `webapp/static/` | No, reload the page |
| Reading messages, slips, reports, bot replies | **Files** | Yes |

A restart takes a few seconds, and you can undo a change:

- A file with a syntax error **is not saved**. You are told the line.
- The last 30 versions of every file you edit are kept. Open **Earlier versions** to go back.
- If a change still stops the app from starting, the panel opens in **safe mode**, shows the reason, and lets you repair the file there.

<details>
<summary><b>Which file does what?</b></summary>

| File | Purpose |
|---|---|
| `sauda_parser.py` | Reads the broker's message: labels, numbers, dates |
| `mapper.py` | Matches brokers, mukams and grades to SAP |
| `sauda_push.py` | Creates the sauda in SAP |
| `slip_gen.py` | Draws the slip image |
| `report_gen.py` | Daily sauda report PDF |
| `pending_report.py`, `arrival_report.py`, `mr_report.py`, `pending_mr_report.py` | Broker reports |
| `contacts.py` | Reads the contacts workbook and decides who may do what |
| `sauda_store.py`, `neon_standby.py`, `state_mirror.py` | Saves to SQL Server, Neon and local files |
| `scheduler.py` | Sends the daily report |
| `service.py` | Local service the bot talks to |
| `whatsapp_bot/bot.js` | The WhatsApp conversation |
| `web_launcher.py` | Starts everything, restarts it, provides safe mode |
| `webapp/server.py` | The panel's server side |
| `webapp/static/js/pages/` | One small file per group of panel pages |
| `config.py` | Reads `.env` |

The panel is plain HTML, CSS and JavaScript modules. There is no framework, bundler or CDN, so what you edit is what runs.

</details>

### Getting updates

Push changes to this repository, then press **Update** at the bottom of the menu. That one press downloads the new version, installs new packages, restarts SaudaSetu and reloads the page. The panel checks GitHub every half hour and marks the button **New** when something is waiting.

If you edited a file that the update also changes, SaudaSetu asks first. Your version is kept under **Files → Earlier versions**.

## The message brokers send

```text
---MANDATORY---
1. Broker Name: RAM KUMAR TRADERS
2. Basis Price: 13560
3. Quantity (in QTL): 300
4. No. of Lorries: 3
---OPTIONAL---
5. Area/Mukam:
6. Grade:
7. Delivery Date:
8. Premium:
```

A broker can type `sample` to the bot to get this with their own name filled in.

## Who can do what

| Role | Can |
|---|---|
| **Head** | Approve or deny requests, book saudas, see and send every report |
| **Viewer** | See requests and reports, but decide nothing |
| **Master Broker** | Send requests for any broker, after confirming the details |
| **Support** | Same as Viewer, and also receives problem alerts |
| **Broker** | Send requests, and see their own slips and reports |

Anyone who is not in the contacts workbook is refused. All WhatsApp commands are in the [guide](docs/GUIDE.md).

## Settings

Settings live in a file named `.env` beside the app. Use the **Settings** page rather than editing it by hand. The important ones:

| Setting | Meaning | Default |
|---|---|---|
| `SAP_TARGET` | `PRD` creates real saudas, `DEV` is the test system | `PRD` |
| `SAP_PRD_*`, `SAP_DEV_*` | Host, IP, user and password of each SAP system | |
| `SAUDA_DB_*` | SQL Server connection | |
| `NEON_URL` | Optional standby database | |
| `ARRIVAL_SCHEDULE` | Time of the daily arrival report, or `none` | `15:00` |
| `WEB_DOMAIN`, `WEB_PORT` | Address of the panel | `saudasetu.localhost`, `8090` |
| `WEB_HOST` | `127.0.0.1` for this PC only, `0.0.0.0` for the network | `127.0.0.1` |

[`.env.example`](.env.example) describes more of them.

## Security

- The panel **listens only on your own PC** unless you change `WEB_HOST`. It refuses to open to the network until a password is set.
- The Docker setup always uses HTTPS and stays locked until a password is set.
- Without Docker, traffic to the panel is plain HTTP. On a network, use it only where you trust everyone, or put it behind an HTTPS proxy.
- Anyone who can open the panel can change settings and code. **Set a password** if other people use the PC (**System → Panel password**).
- Saved passwords are never sent to the browser. The Settings page can replace them, not show them.
- `.env`, the contacts workbook, the WhatsApp login, logs and working data are listed in `.gitignore`. **Never commit them.**

## Troubleshooting

| You see | Do this |
|---|---|
| The page does not open | Run `start_web.bat` and read its window. The address needs the port, `:8090` |
| *SaudaSetu is already running* | One copy runs at a time. Close the older one, including the exe version |
| *Port 8090 is not available* | Set another `WEB_PORT` in `.env` |
| *Safe mode* | Read the reason at the top, repair the file in **Files**, then restart |
| WhatsApp asks for a QR code again | The phone unlinked the bot. Scan the code on the **WhatsApp** page |
| A broker gets no answer | **Contacts → Check for problems** |
| *SAP did not answer* | Look for the sauda in SAP first. Book again only if it is not there |
| Contacts cannot be saved | Close the workbook in Excel |
| Forgotten panel password | Delete `data/web_auth.json`, then restart. With Docker, click the setup file again and enter a new one |

## Project structure

```text
SaudaSetu/
├── start_web.bat              Start the web panel
├── install_web_autostart.bat  Keep it running
├── web_launcher.py            Starts, restarts and guards the app
├── webapp/                    The web panel
│   ├── server.py              Panel API
│   ├── envfile.py             Settings page: fields and checks
│   ├── sheets.py              Contacts page: writes the workbook
│   ├── codefiles.py           Files page: checks and earlier versions
│   └── static/                HTML, CSS and JavaScript
├── server/                    Docker setup for a server, with the click-me file
├── whatsapp_bot/              The WhatsApp bot (Node.js)
├── service.py, sauda_*.py …   Booking, SAP, SQL and reports
├── master_launcher.py         Background engine and the desktop window
├── docs/                      Guides
└── .env.example               Settings template
```

## More documentation

- [Guide](docs/GUIDE.md): daily use and all WhatsApp commands
- [Reference](docs/REFERENCE.md): rules and behaviour in detail
- [SAP OData setup](docs/SAUDA_ODATA_SETUP.md): the SAP side
- [Building the exe](docs/BUILD_WINDOWS.md): optional, for the desktop version
