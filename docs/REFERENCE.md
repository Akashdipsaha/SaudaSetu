# SaudaSetu reference

No OCR, no Gemini: brokers send text; the bot parses it, matches SAP masters, and posts to SAP.

Brokers send their sauda in one agreed WhatsApp format. The purchaser
**forwards** the message to this bot; the bot reads it, matches the
broker and mukam against the SAP masters, shows a draft for approval,
then creates the sauda in SAP and returns **the Sauda number plus a
branded slip image** the purchaser forwards back to the broker.

## The format brokers use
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
Type `template` in the bot to get this text to forward to brokers.

Forwarded messages are read tolerantly: WhatsApp `>` quote markers,
*bold* asterisks, invisible characters (the agreed template itself
contains a word-joiner before "Grade"), `Rs.`/commas/`/-`, units typed
into values, reworded labels ("Basis Rate", "Qty", "Lorry"), missing
numbering, and dates as `14/08/2026`, `14-08-26`, `14.08.2026` or
`14 Aug 26`. A missing mandatory field is named exactly, never guessed.

## Who can do what — set in the Users sheet's *Role* column
| Role | Typed as | Can |
|---|---|---|
| **Head** | type exactly `Head` (dropdown) | forward a broker message → draft → **OK** → SAP; `report` for any date or range, then **OK** to distribute; `send`; `slip <no>`; `template`; `status` |
| **Viewer** | type exactly `Viewer` (dropdown) | `report` for any date or range — view only, cannot book or distribute |
| **Broker** | `Broker` — or simply list them in the Brokers sheet | `slip` — their most recent sauda; `prev` — the one before (repeat to go back); `next`; `slip <no>` for one of theirs |
| *(blank / unknown)* | — | nothing but `help` / `status`; told to ask the admin |

Everyone in the **Brokers** sheet is a broker automatically — enter them
once. A person not in either sheet is refused outright.

## Head: booking a sauda
Forward the broker's message → the bot shows a draft with any ⚠ warnings →
type **OK** → the sauda is created in SAP and you receive the number and
the slip image. The broker receives the slip too (Brokers sheet).
Corrections, one per message: `broker …` `price …` `qty …` `lorries …`
`mukam …` `grade …` `delivery …` · `show` · `cancel`.

**The sauda date is the moment you forward the message** (system clock,
to the second). The date the broker typed is kept as *Broker's date* on
the slip, report and database, but SAP gets the forward date.

## Reports — by date or range
`report` → the bot asks which date. Or say it inline:
`report today` · `report yesterday` · `report 02-09-26` · `report 2 Sep` ·
`report 01-09-26 to 03-09-26` · `report last 7 days` · `report this month`.
The PDF lists every sauda booked in that period with the **exact booking
time and who booked it**, totals, and broker/area summaries. The Head then
types **OK** to distribute it to `report.txt` / `report_send.txt`.

## Report → check → OK → distribute
`report` builds today's PDF and sends it into the purchaser's chat with a
summary line. A bare **OK** within 30 minutes distributes it to every
number in `report.txt` and every `@lid` in `report_send.txt`. `send`
skips the review. The PDF is deliberately simple — **one landscape page**: a five-number
band (saudas, brokers, lorries, Qtl, MT), then ONE table with a row per
sauda (number, broker, code, quantity in Qtl and MT, lorries, mukam,
area, grade, delivery date) and a TOTAL row, then short BROKER-wise and
AREA-wise summaries side by side, then REMARKS lines and an Authorised
Signatory block.

## Where each field goes
| Field | SAP (OData) | SQL Server |
|---|---|---|
| Broker Name / Code | ✅ `BrokerName`, `BrokerCode` | ✅ + `broker_text` (as written) |
| Date | ✅ `SaudaDate` | ✅ `sheet_date` |
| Basis Price | ✅ `Basic` | ✅ `price_basis` |
| Quantity (QTL) | ✅ `Totalbales` | ✅ `total_qty_qtl` |
| No. of Lorries | ✅ `NoOfLorry` | ✅ `total_lorries` |
| Mukam / Area | ✅ `Mukam`, `Area` | ✅ `mukam`, `area_code` |
| Delivery Date | ✅ `DeliveryDate` (YYYYMMDD) | ✅ `delivery_date` (DATE) |
| **Grade** | ❌ **not pushed — SQL only, as instructed** | ✅ `grade` |

## Masters and push
* **Masters (brokers, mukam/area):** the same OData the challan system
  uses — `ZRAWJUTE_SRV_SRV` on `sap-prd.example.com:44300`, client 100.
  Cached locally so a SAP outage never stops the bot.
* **Push:** `ZSAUDA_WPSRV_SRV` on `sap-dev.example.com:44300`, client 120,
  number range `ZSAUDA_NO`. `OK` preflights the connection, so a dead
  link gives one clear message and nothing is lost.
* **Broker matching:** 90% threshold, punctuation/case/spacing ignored,
  `Kr → KUMAR`-style abbreviations resolved, ~45 handwriting/typing
  aliases. If no master name reaches 90% the row shows ⚠ and is refused
  until corrected — a wrong broker is never pushed.

## Database
SQL Server **Sauda_OCR** on `your-sql-server,1433` (tables and columns
created/upgraded automatically). Lookup for other apps:
```
GET http://<sauda-pc>:5095/sauda/lookup?no=2627000091
```
or
```sql
SELECT sauda_no, broker_name, sheet_date, price_basis, total_qty_qtl,
       total_lorries, mukam, area_code, grade, delivery_date
FROM Sauda_OCR.dbo.sauda_sheets WHERE sauda_no = '2627000091';
```
If the server is unreachable the bot keeps working and writes to
`data\sauda_log\*.json`.


## Sauda_Contacts.xlsx — the two permission lists
One workbook beside the exe, two sheets. Click **Contacts (Excel)** in the
app window to create it the first time and to open it afterwards.

### Sheet "Users" — who may use the bot
| Name | Phone Number (with country code) | WhatsApp @lid | Role | Active (Y/N) |
|---|---|---|---|---|
| Ramesh Kumar | 919748912345 | 10000000000001@lid | Purchaser | Y |

Fill in the name and **at least one** of phone / @lid — give both when you
know both, because WhatsApp presents one or the other depending on the
contact. `Active = N` blocks someone without deleting the row.

**There is no `allowed_numbers.txt`.** The bot reads this sheet through
the local service, so the workbook is the only place permissions live and
nothing can drift out of step with it. Saving the file takes effect within
seconds — no restart. `allow <id>` from WhatsApp adds a row here;
`remove <id>` sets Active = N (the row is kept, so you keep the history).

### Sheet "Brokers" — where each slip is sent
| Broker Name (as in SAP) | Phone Number | WhatsApp @lid | Send Slip (Y/N) | Remarks |
|---|---|---|---|---|
| EXAMPLE KUMAR TRADERS | 919812345678 | | Y | |

When a sauda is booked, the bot looks the broker up **by name** and sends
the slip image straight to them; the purchaser gets it too, with a line
confirming where it went. Name matching tolerates case, punctuation,
`&`/`and`, `M/S` prefixes and small typos (90% bar) — so the sheet need
not be a byte-perfect copy of the SAP master, but a *different* firm is
never matched.

**Prefer a phone number here.** An outgoing message needs a real number;
a `@lid` only works if that contact has messaged this bot before. Leave
the number blank, or set `Send Slip = N`, and the bot simply hands the
slip to the purchaser to forward by hand — and says so.

Set `SLIP_AUTOSEND=0` in `.env` to disable automatic sending entirely.


## Mistakes are caught, not guessed at
The purchaser confirms every sauda with **OK**, so the bot's job is to
read a hand-typed message generously and then point out anything that
looks wrong.

**Any date format works** — `14/08/2026`, `14-08-26`, `14.8.26`,
`2026-08-14`, `14 Aug 2026`, `14th August 26`, `Aug 14 2026`,
`14082026`, `140826`. American order (`08/14/2026`) is detected because
14 cannot be a month. When a date is genuinely ambiguous (`05/06/26`)
the draft says how it was read.

**Mistyped field labels are resolved** — `Boker Name`, `Dat`,
`Basis Pric`, `Quantiy (in QTL)`, `No. of Lorrys`, `Mukham`, `Grde` all
reach the right field (82% bar, so a label never lands on the wrong one).

**Messy values are cleaned** — `Rs. 13,560/-`, `1,200.50 QTL`,
`1 200`, `100 nos`, `13560=`, and even `ten` for a lorry count.

**Suspicious values are flagged with ⚠ on the draft**, never silently
accepted: lorries greater than quantity ("are these two swapped?"), a
basis price under 100 or over 200000, more than 500 lorries, a sauda
date in the future or over a year old, a delivery date before the sauda
date, or an over-long grade. The draft still shows so you can correct
one field and confirm.


## Sauda Audit (separate app, any PC)
`D:\Sauda Audit\SaudaAudit.exe` shows everything the bot did, from the
same SQL database: every forwarded message (with the raw text and the
warnings shown), every correction (old → new), every booking with its
exact time and booker, every slip sent to a broker (or why it wasn't),
every report viewed or distributed and to whom, every broker slip lookup,
every refused sender and every admin change — filterable by date range,
kind and person, with per-person totals and Excel export.


## Management sheet — the daily report, automatically
Third sheet in `Sauda_Contacts.xlsx`:

| Name | Phone Number | WhatsApp @lid | Report Time (HH:MM) | Active (Y/N) |
|---|---|---|---|---|
| Managing Director | 919800000001 | | 18:30 | Y |

Each row has its own time. At that time the bot sends **that day's report**
to that person automatically — no one has to type anything. Rules:

* **Once per recipient per day**, guaranteed by a durable ledger
  (`data\scheduled_reports.json`). Restarts, sheet edits, or two bot
  instances cannot cause a second copy.
* **Catch-up:** if the bot was off at 18:30 and comes back at 19:10, the
  report goes out at 19:10. Never carried to the next day.
* **Retries:** a failed send (number not on WhatsApp, connection blip) is
  retried every minute for 8 minutes, then recorded as failed for the day
  — visible in the window's *Daily report* row and in the Audit app.
* Times may be written `18:30`, `18.30`, `1830`, `6:30 pm` or as an Excel
  time cell. A row with an unreadable time or no contact is skipped and
  named in the log.
* Management members may also type `report` themselves (viewer access).


## Running 24/7 on a laptop
The app is built to sit open indefinitely:

* **One copy only.** A second launch is refused with a message and closes
  itself — two copies would fight over the single WhatsApp session. The
  lock releases automatically on exit (even a crash), so there is nothing
  to clean up.
* **The PC stays awake.** While the window is open, Windows will not sleep
  or turn off — WhatsApp cannot drop overnight from a lidclosed setting.
  Closing the window (Exit) restores normal power behaviour.
* **Self-healing.** A dropped connection reconnects automatically with
  backoff; a crashed bot process is restarted by the window; a stray
  error is logged and the bot keeps serving rather than dying.
* **No double bookings.** Typing OK twice, or a shaky line re-delivering
  an OK, creates the sauda only once.
* **Nothing accumulates.** Sessions and caches are swept every few
  minutes; a draft left half-finished expires after an hour; the log file
  rotates at 5 MB.
* **A log on disk.** `logs\saudasetu.log` beside the exe records
  everything with dates, so a night-time issue can be reviewed the next
  morning even if the window was never watched.

Leave the window open (minimised is fine). If you must restart it, use
**Exit** so the lock and keep-awake are released cleanly.


## Slip and report delivery — how it stays reliable
The slip is rendered ONCE, at the moment SAP confirms the sauda, and is
returned in that same response — there is no separate lookup afterwards
that could race a slow database write. Sending to the broker retries up
to 3 times before giving up, and the purchaser always gets an explicit
outcome message (sent, or exactly why not) — never silence.

`schedule status` (Head) shows every Management recipient's state today
— sent, pending, retrying, or gave up — without waiting for the clock.
`schedule test` sends today's report to all of them immediately, so a new
setup can be verified in seconds. If a scheduled send exhausts its
retries for the day, every Head is notified directly over WhatsApp the
moment it happens — never just a line in a log nobody is watching.


## Why a slip or report may not arrive — and how to check
Brokers and management **never message the bot**, so their outbound
address has to be resolved with WhatsApp before sending. A hand-built
`<number>@s.whatsapp.net` is not reliable for such a contact, which is why
sends to them could disappear silently. Every outbound message now asks
WhatsApp for the real routable id first (`onWhatsApp`), honours whatever
the server returns, and reports a number that is not on WhatsApp instead
of failing quietly.

Type **`contacts check`** (Head) and the bot lists exactly what it can see
in `Sauda_Contacts.xlsx`: every user with their role, every broker with
their number and whether slips are enabled, and every management
recipient with their scheduled time — plus a warning if a sheet is
missing altogether. That answers "why didn't it arrive?" in one message.

A broker or manager needs a **phone number** in their sheet; a `@lid`
only works for someone who has messaged this bot before.


## Several ids for one person
A person may message from more than one number or device. Both layouts
work:

* **One cell, several ids** — separate them with a comma or put one per
  line: `10000000000001@lid, 12345678901234@lid`
* **Separate rows** — repeat the name with a different id

Every id is honoured, for Users, Brokers and Management alike. Previously
a cell holding two ids parsed as empty and the whole row was ignored, so
that person silently lost access; two phone numbers in a cell were
concatenated into one unusable number.


## The draft is deliberately bare
Figures, then one action line: **OK** to create, **no** to discard. The
routine notes that used to sit there (the field-edit list, "this date is
ambiguous", the repeated footer) buried the two words that matter.

Corrections still work exactly as before -- `broker …` `price …` `qty …`
`lorries …` `mukam …` `grade …` `delivery …` -- they are just no longer
printed on every draft.

Two things DO still interrupt, because OK would otherwise book something
wrong: a broker that is not in the SAP master, and a figure that looks
mistaken (quantity and lorries swapped, an implausible price). Everything
else is recorded in the audit trail rather than shown.


## Broker Code, shared numbers and several numbers (Brokers sheet)
Columns are read **by their header**, so they may be in any order:
`Broker Code | Broker Name (as in SAP) | Phone Number | WhatsApp @lid |
Send Slip (Y/N) | Multiple Brokers Code with Comma | Multiple @lid with comma |
Multiple ph nos with comma | Remarks`.

* **Broker Code** is the SAP vendor number and is used as it is for slips,
  "is this sauda mine?" checks and the pending / arrival reports. It is
  verified against the SAP vendor master: a code SAP does not know, or whose
  SAP name does not resemble the Broker Name, is refused (and listed in
  `contacts check`) — a typo can never show one broker another's POs.
  A row without a code falls back to the old name lookup.
* **One number, several brokers** — other codes in *Multiple Brokers Code*
  (comma), or separate rows with the same number. That number may send
  requests for any of them (and no one else); `sample` returns one filled
  format per broker, one message each; every report (pending, arrival,
  sauda details, slips by date, the daily arrival PDF) is ONE combined
  report with a broker-wise summary and each broker in his own section.
* **One broker, several numbers** — *Multiple ph nos* (comma), commas in the
  Phone cell, or the code repeated on another row. The slip goes to every
  number, once per person.
* `contacts check` lists codes, shared numbers, bad/duplicate codes, rows
  without a number, and any Head/Viewer locked out by a Send Slip = N row.
