# SaudaSetu — Quick Guide

Brokers send the request to the bot. The Head approves it. The sauda goes
into SAP and both get the slip.

---

## For the purchaser (Head)

**Booking — just tap**

1. A broker sends the format. You get a *Sauda Request* card.
2. Tap **✅ OK** or **❌ NO** under it.
3. OK: sauda created in SAP, slip to you and the broker.
   NO: the broker gets a short denial.

Every request stays open **24 hours** from when it arrived, then it is
auto-denied and the broker is told. A tap after that says
"Expired — already denied (24 hrs passed)".

If a tap is ever not read, swipe-reply `ok` or `no` on the card
(`no rate too high` sends the reason to the broker).

`all` — every request nobody has answered yet (within its 24 hours): a list with the time left, then each card again to tap.
`pending` — the same list as text · `requests` — today's list.

**If SAP does not answer** the bot says so. Check SAP; if the sauda is not
there, tap ✅ OK again. A repeat tap never books twice.

You can also send the format yourself; it becomes a request like any other.

**Every request is separate.** Each message is its own request, even with
the same figures. The format pasted several times in one message gives one
card per block — values are never added together.

**Brokers sheet decides who may send.** One number = one broker. A broker
can send requests only for themselves; a request naming another broker is
refused at the broker's end.

**Wrong details never reach you.** Every request is checked against SAP
master data first. The broker gets the exact reason and fixes it: broker
not in SAP, unknown Area/Mukam, grade not in SAP (or not for that mukam),
unreadable or past delivery date, impossible numbers.

**Area/Mukam** accepts a mukam (from SAP) or an area: South Bengal,
Semi Northern, Lower Assam, Bihar, Northern — or SB, SN, LA, BR, NR, or
plain words like Bengal / Assam.

## Keeping it running 24x7

Run `install_autostart.bat` once (beside SaudaSetu.exe). SaudaSetu then
starts at logon, restarts itself within 5 minutes if closed, and the PC
will not sleep. Inside the app the WhatsApp bot and the service are
watched and restarted automatically. If the phone ever unlinks the bot,
a new QR appears in the app — scan it.

Also on that PC: Windows Update *active hours* covering working time,
and auto-login enabled so a power cut does not leave it at the login
screen.

## For brokers

| Type | You get |
|---|---|
| `sample` | the format, with your name already filled in |
| `slip` | your latest sauda slip |
| `prev` / `next` | older / newer slips |
| `sauda 2627006789` | that slip |
| `slip 08-09-26` | that day's slip (also `today`, `yesterday`) |

The slip arrives automatically as soon as the purchaser books.

---

## The message format

```
---MANDATORY---
1. Broker Name:
2. Basis Price:
3. Quantity (in QTL):
4. No. of Lorries:
---OPTIONAL---
5. Area/Mukam:
6. Grade:
7. Delivery Date:
8. Premium:
```

Small mistakes are fine — `Rs. 13,560/-`, `1 300`, `ten` lorries and
misspelt labels are all understood. The **sauda date is the moment you
forward it**, so there is no date line to fill.

Delivery date must be today or later.

---

## Adding people — Sauda_Contacts.xlsx

The workbook sits **next to the exe**. Save it and the bot picks up the
change in seconds — no restart.

**Users sheet** — Role must be exactly one of:

| Role | Can do |
|---|---|
| `Head` | book saudas, all reports, everything |
| `Viewer` | view reports only |
| `Broker` | own slips only |

Anything else in that column means **no access**.

**Brokers sheet** — name as it appears in SAP, plus a phone number. Slips
are sent here on booking. **Send Slip = N switches that broker off
completely** — no slip and no access at all.

**Management sheet** — name, number and a time like `18:30`. They get the
day's report automatically at that time.

Put the **phone number** in wherever you can. A `@lid` alone works only
for someone who has already messaged the bot.

---

## When a new number messages

They get:

> Welcome to SaudaSetu 🙏
> Contact Mundhra Ji for registering your *…@lid* number

and every Head gets their id, ready to paste into the Users sheet. Once
per number, ever.

You can also press **LID Extractor** in the app window: everyone who has
messaged appears there live, with an *Add to Users sheet* button.

---

## The web panel

Double-click `start_web.bat`. The panel opens at
**http://saudasetu.localhost:8090** and does everything the window below does,
and more: bookings, contacts, settings, and the code itself. After a change,
press **Restart now**. There is nothing to build.

Run either the web panel or the exe, never both: they share one WhatsApp login.

---

## The app window (exe version)

| Button | What it does |
|---|---|
| Show WhatsApp QR | link the phone (opens by itself when needed) |
| View Logs | what the bot is doing right now |
| Contacts (Excel) | open Sauda_Contacts.xlsx |
| LID Extractor | live @lid / phone capture |
| Report recipients | who gets the report on `send` |
| Re-link WhatsApp | start pairing again |

Keep the window open while the mill is working. The PC will not sleep
while it runs.

---

## If something looks wrong

**Send `contacts check`.** It shows which workbook the bot is reading,
when it was last saved, and everyone in it. Most problems are a second
copy of the workbook being edited by mistake.

**Send `status`.** Tells you whether SAP is reachable.

**Send `schedule test`.** Sends today's report to the Management sheet
straight away, instead of waiting for the clock.

Nothing reaches SAP until you reply **OK**. If SAP refuses, the bot says
so and the draft is kept — nothing is half-created.

---

**Support role:** Viewer rights, plus every issue message (SAP refusals,
unknown numbers, report failures) instead of the Heads, and **Sauda Format**
in the menu (or type `format`) to check the format brokers get is the current one.

## Neon backup (when SQL Server is down)

If the central SQL Server (your-sql-server) is down or not reachable, every
sauda, event, WhatsApp request and app working file is ALSO saved in Neon
(cloud PostgreSQL, project "Saudasetu"), as well as on this PC. Brokers and
Heads notice nothing -- booking goes on as normal.

While Neon holds anything, the app checks SQL every minute. As soon as SQL
answers, everything is copied from Neon into SQL (a newer record already in
SQL is never overwritten), each record is checked in SQL, and only then is it
removed from Neon. Neon is empty again when everything is in SQL.

Setup: in `.env` put the connection string from Neon -> Connect:
`NEON_URL=postgresql://neondb_owner:...@ep-....neon.tech/neondb?sslmode=require`
(blank = Neon not used). `status` on WhatsApp shows a "Backup (Neon)" line:
ready/empty, or how many records it holds.

## Two things to keep safe

`.env` holds the SAP and SQL passwords. It ships with the package and sits
beside the exe. Keep the package itself internal.

`Sauda_Contacts.xlsx` is your access list. Back it up with the `.env`.


## Broker reports from SAP (live)

Brokers type:

| Message | Gets |
|---|---|
| `pending` | PDF of ALL pending POs (one line per PO, grades with rates, balance lorries / bales / Qtl, per company) |
| `pending 01-04-25 to 24-09-26` | Pending POs with PO date in that range |
| `arrival` | PDF of the latest 3 days that had arrivals |
| `arrival 24-09-26` / `arrival yesterday` | That day |
| `arrival 01-09-26 to 24-09-26` | That range (up to 1 year) |

**Dates in any common form:** `24-09-26`, `24/9/2026`, `24.09.26`,
`240926`, `24 sep`, `Sep 24, 2026`, `24-sep-26`, `last 15 days`,
`past 100 days`, `last 3 weeks`, `last 2 months`, `this week`,
`last month`, `sep`, `since 1 sep`, `1 to 24 sep`,
`from 1/9/26 till 24/9/26`, `between 1 sep and 24 sep`.

**Heads can see any broker:** add the name, any part of it
(`pending ram`, `arrival ram kumar last 10 days`, `arrival 20000001`).
If the name fits several brokers, the bot lists them to choose from.
Bare `pending` for a Head still lists the waiting sauda requests.

The broker is identified by the number he writes from (Brokers sheet).
His SAP vendor code is looked up from his **Broker Name** in the SAP vendor
master (ZRAWJUTE_SRV_SRV) -- so write names in the sheet exactly as in SAP.
Only an exact, unambiguous match is used; otherwise he is told to contact the
purchase desk and the Heads get one alert per day.

## Viewer and Master Broker

**Viewer** (Users sheet, Role = Viewer, or anyone in the Management sheet): sees
everything and decides nothing -- `requests` (today grouped: waiting / booked /
denied / expired), `all` (what still waits), `pending <broker>`,
`arrival <broker>`, `sauda <no>`, `report …`.

**Master Broker** (Users sheet, Role = Master Broker): sends the sauda format
for ANY broker in SAP. The bot checks it against SAP and shows him a CONFIRM
card with the SAP details (broker name + code, mukam/area, grade). Only his
✅ OK sends it to the Heads; ❌ NO or 30 minutes without an answer cancels it.
The Head card then shows "Requested by: <master broker>". The slip goes to
the Master Broker, and to the broker himself if he is in the Brokers sheet.


## Menu and the daily arrival report

`menu` shows a tap menu: 1. Slip · 2. Pending Requests · 3. Pending POs ·
4. Arrival Report · 5. Sample. A broker gets his own at once. A Head or
Viewer is asked the broker (name, part of it, or vendor code) and then the
date (any format, `today`, `prev`, `all` for pending POs, `latest` for
arrivals). `cancel` stops.

`ARRIVAL_SCHEDULE=15:00` in `.env`: every day at that time each broker in
the Brokers sheet (Send Slip = Y) gets his own arrivals of the day, mill-wise.
`ARRIVAL_SCHEDULE=none` switches it off. Pending PO and arrival PDFs are
grouped mill-wise (SHJM Hastings, SSKT Shaktigarh, SGJM Gondalpara, HMPL
Shaktigarh Trading, MIJM India Jute).


## Head / Viewer menu (current)

1. Sauda Details — last 24 hrs: accepted, rejected, ignored
2. Pending Saudas — waiting requests again as cards
3. Default Pending PO — broker → PENDING_PO_START_DATE to today
4. Range Pending PO — broker → dates
5. Today's Arrival Report — broker → today
6. Range Arrival Report — broker → dates
7. Today's Sauda Report — at once
8. Range Sauda Report — dates
9. Sauda Slip — broker → date
10. Sauda Format
