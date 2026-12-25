# Building ZSAUDA_WPSRV_SRV — the Sauda OData service (DS4 / client 120)

**Project name: `ZSAUDA_WPSRV`  →  external service `ZSAUDA_WPSRV_SRV`.**
A refresh overwrites the dev system with a copy of production. Anything
that lived **only** in dev is gone; anything that had been transported to
production survives. So do the 4 quick checks in Step 0 first — you may
not need every later step.

⚠ **Two refresh-specific traps, read these before you start:**

1. **The number range status may now point BELOW numbers already used.**
   After a refresh, `ZSAUDA_MASTER` holds production rows while
   `ZSAUDA_NO`'s current number may have been reset. If the next number
   collides with an existing row you get insert failures. **Step 2 fixes
   this explicitly — do not skip it.**
2. **Passwords were refreshed too.** `SAP_USER` on DS4 now has the
   *production* password, and old failed attempts may have left it
   **locked**. That is why the app may show 401 even though nothing in
   your `.env` changed. Step 8 covers it.

---

## Step 0 — What survived? (4 checks, ~3 minutes)

| # | T-code | Enter | If it EXISTS | If it is GONE |
|---|---|---|---|---|
| 0a | **SE11** | `ZSAUDA_MASTER` → Display | good, skip Step 1 | you must re-import/transport the table first — stop and tell me |
| 0b | **SNRO** | `ZSAUDA_NO` → Display | do Step 2 (status check) | do Step 2 (create) |
| 0c | **SEGW** | `ZSAUDA_WPSRV` → open | skip to Step 5 | do Steps 3–4 |
| 0d | **/IWFND/MAINT_SERVICE** | filter `ZSAUDA*` | just re-activate ICF (Step 5) | do Step 5 fully |

Write down which ones exist, then jump to the first step you need.

---

## Step 1 — The table (SE11) — usually survives

**SE11** → *Database table* `ZSAUDA_MASTER` → **Display** → confirm
**Active** and these columns:
`MANDT, SAUDA_NO, GJAHR, BROKER_CODE, BROKER_NAME, SAUDA_DATE, BASIC,
CURRENCY, NO_OF_LORRY, UNIT, TOTALBALES, AREA, MUKAM`
Keys: **MANDT + SAUDA_NO + GJAHR**. Change nothing.

---

## Step 2 — Number range `ZSAUDA_NO` (SNRO) — **do the status check**

### 2a. Find the highest number already used
**SE16** → `ZSAUDA_MASTER` → Execute → sort **SAUDA_NO descending** →
note the largest value (e.g. `2627000085`).

### 2b. Open the object
**SNRO** → *Object* `ZSAUDA_NO` → **Display**.

*If it does not exist:* **Create** → Short text `Sauda Number`,
Long text `Sauda Number`, **Number length domain `NUMC10`**,
% Warning `5.0` → Save → package `ZMM` (or Local Object).

### 2c. Interval + current number
Click **Number Ranges** → **Change Intervals**:

- If interval `01` is missing → **Insert Line**:
  `No 01` · `From 2627000000` · `To 2627999999` · **External unticked**
- **NR Status must be ≥ the number from 2a.** If 2a showed
  `2627000085`, the status must be `2627000085` or higher. If it is
  lower (or 0), set it to the 2a value — otherwise SAP will hand out a
  number that already exists and the insert fails.

**Save.**

✅ **Check:** interval `01`, From `2627000000`, To `2627999999`,
NR Status ≥ your highest existing sauda, External unticked.

---

## Step 3 — Recreate the SEGW project

1. **SEGW** → **Create Project** (white-page icon)
   - Project: **`ZSAUDA_WPSRV`**
   - Description: `Sauda creation`
   - Package: **`ZMM`** (not `$TMP` — it must be transportable this time)
2. Expand the project → right-click **Data Model** →
   **Import → DDIC Structure**
   - Name: **`Sauda`** · ABAP Structure: **`ZSAUDA_MASTER`**
   - Usage: **Entity Type** → **Next**
3. Tick **exactly these 13 fields** → **Next**:
   `SAUDA_NO, GJAHR, BROKER_CODE, BROKER_NAME, SAUDA_DATE, BASIC,
   CURRENCY, NO_OF_LORRY, UNIT, TOTALBALES, AREA, MUKAM, DELIVERY_DATE`
4. Tick **`SAUDA_NO`** and **`GJAHR`** as **key fields** → **Finish**
5. Open *Data Model → Entity Types → Sauda → Properties* and confirm the
   names are CamelCase — the apps send exactly these:
   `SaudaNo, Gjahr, BrokerCode, BrokerName, SaudaDate, Basic, Currency,
   NoOfLorry, Unit, Totalbales, Area, Mukam, DeliveryDate`
6. Right-click **Entity Sets → Create**: name **`SaudaSet`**,
   Entity Type `Sauda`, tick **Creatable** only.
7. Click **Generate Runtime Objects** → accept the class names → ✔

✅ **Check:** classes `ZCL_ZSAUDA_WPSRV_MPC(_EXT)` and
`ZCL_ZSAUDA_WPSRV_DPC(_EXT)` exist and generation finished green.

---

## Step 4 — The ABAP (SE24)

**SE24** → `ZCL_ZSAUDA_WPSRV_DPC_EXT` → **Change** → *Methods* →
`SAUDASET_CREATE_ENTITY` → **Redefine** → paste this whole body:

```abap
METHOD saudaset_create_entity.

  DATA: ls_data TYPE zcl_zsauda_wpsrv_mpc=>ts_sauda,
        ls_db   TYPE zsauda_master,
        lv_num  TYPE n LENGTH 10.

  io_data_provider->read_entry_data( IMPORTING es_data = ls_data ).

*---- validations -----------------------------------------------------
  IF ls_data-broker_code IS INITIAL.
    RAISE EXCEPTION TYPE /iwbep/cx_mgw_busi_exception
      EXPORTING textid  = /iwbep/cx_mgw_busi_exception=>business_error
                message = 'Broker code is mandatory'.
  ENDIF.

  IF ls_data-unit IS INITIAL.
    ls_data-unit = 'QTL'.
  ELSEIF ls_data-unit <> 'QTL'.
    RAISE EXCEPTION TYPE /iwbep/cx_mgw_busi_exception
      EXPORTING textid  = /iwbep/cx_mgw_busi_exception=>business_error
                message = 'Unit must be QTL'.
  ENDIF.

* broker must exist in LFA1 (tolerates unpadded 10000001)
  DATA(lv_lifnr) = CONV lifnr( |{ ls_data-broker_code ALPHA = IN }| ).
  SELECT SINGLE lifnr FROM lfa1 INTO @DATA(lv_found)
    WHERE lifnr = @lv_lifnr.
  IF sy-subrc <> 0.
    RAISE EXCEPTION TYPE /iwbep/cx_mgw_busi_exception
      EXPORTING textid  = /iwbep/cx_mgw_busi_exception=>business_error
                message = |Broker { ls_data-broker_code } not found in LFA1|.
  ENDIF.

*---- fiscal year (April-March, labelled by the starting year) ---------
  IF ls_data-gjahr IS INITIAL.
    DATA(lv_date) = COND dats( WHEN ls_data-sauda_date IS NOT INITIAL
                               THEN ls_data-sauda_date
                               ELSE sy-datum ).
    IF lv_date+4(2) >= '04'.
      ls_data-gjahr = lv_date(4).
    ELSE.
      ls_data-gjahr = lv_date(4) - 1.
    ENDIF.
  ENDIF.

*---- next sauda number -----------------------------------------------
* OBJECT IS 'ZSAUDA_NO' -- not 'ZSAUDA'.
  CALL FUNCTION 'NUMBER_GET_NEXT'
    EXPORTING  nr_range_nr             = '01'
               object                  = 'ZSAUDA_NO'
    IMPORTING  number                  = lv_num
    EXCEPTIONS interval_not_found      = 1
               number_range_not_intern = 2
               object_not_found        = 3
               quantity_is_0           = 4
               quantity_is_not_1       = 5
               interval_overflow       = 6
               buffer_overflow         = 7
               OTHERS                  = 8.
  IF sy-subrc <> 0.
    DATA(lv_msg) = SWITCH string( sy-subrc
      WHEN 1 THEN 'SNRO object ZSAUDA_NO exists but interval 01 is missing'
      WHEN 2 THEN 'SNRO interval 01 is marked External - untick it'
      WHEN 3 THEN 'SNRO object ZSAUDA_NO does not exist'
      WHEN 6 THEN 'Number range ZSAUDA_NO 01 is exhausted'
      ELSE        |Number range error (NUMBER_GET_NEXT subrc { sy-subrc })| ).
    RAISE EXCEPTION TYPE /iwbep/cx_mgw_busi_exception
      EXPORTING textid  = /iwbep/cx_mgw_busi_exception=>business_error
                message = CONV bapi_msg( lv_msg ).
  ENDIF.

*---- insert ----------------------------------------------------------
  ls_db-mandt       = sy-mandt.
  ls_db-sauda_no    = lv_num.
  ls_db-gjahr       = ls_data-gjahr.
  ls_db-broker_code = lv_lifnr.
  ls_db-broker_name = ls_data-broker_name.
  ls_db-sauda_date  = ls_data-sauda_date.
  ls_db-basic       = ls_data-basic.
  ls_db-currency    = COND #( WHEN ls_data-currency IS INITIAL
                              THEN 'INR' ELSE ls_data-currency ).
  ls_db-no_of_lorry = ls_data-no_of_lorry.
  ls_db-unit        = ls_data-unit.
  ls_db-totalbales  = ls_data-totalbales.
  ls_db-area        = ls_data-area.
  ls_db-mukam       = ls_data-mukam.
* DeliveryDate is CHAR8 ("YYYYMMDD") in the service, not a DATS/DateTime
  ls_db-delivery_date = ls_data-delivery_date.

  INSERT zsauda_master FROM ls_db.
  IF sy-subrc <> 0.
    RAISE EXCEPTION TYPE /iwbep/cx_mgw_busi_exception
      EXPORTING textid  = /iwbep/cx_mgw_busi_exception=>business_error
                message = |Sauda { lv_num } already exists - check the SNRO |
                       && |status against SE16 (guide step 2c)|.
  ENDIF.
  COMMIT WORK AND WAIT.

*---- echo the generated number back to the caller --------------------
* er_entity is a TYPED structure in a redefined CREATE_ENTITY (not
* REF TO data), so fill it by assignment. copy_data_to_ref() belongs to
* the generic base methods only and fails activation here with
* "type ... is not compatible with REF TO DATA".
* ls_db is exactly what went into the table, so the response always
* matches the stored row -- and carries SaudaNo, which the apps read.
  MOVE-CORRESPONDING ls_db TO er_entity.

ENDMETHOD.
```

**Activate** (Ctrl+F3) — the class and everything the popup lists.

✅ **Check:** "Object(s) activated", no syntax errors.

> The date needs no ABAP conversion: Gateway converts the incoming
> `/Date(ms)/` into the DATS field because the property came from DDIC.

---

## Step 5 — Register + activate the service (/IWFND/MAINT_SERVICE)

1. **/IWFND/MAINT_SERVICE** → **Add Service**
2. System Alias **`LOCAL`** → Technical Service Name **`ZSAUDA_WPSRV`** →
   Enter
3. Select the row → **Add Selected Services**
4. Popup: Package `ZMM` (or **Local Object**), ICF Node
   **SAP Gateway OData V2** → ✔
5. Select the service in the list → **ICF Node → Activate** if not green

> Gateway registers it under the EXTERNAL name **`ZSAUDA_WPSRV_SRV`**
> (project + `_SRV`). Every URL uses that name.

✅ **Check:** open in a browser —
`https://sap-dev.example.com:44300/sap/opu/odata/sap/ZSAUDA_WPSRV_SRV/$metadata?sap-client=120`
→ XML listing the `Sauda` entity and its 12 properties.

---

## Step 6 — Test by hand (/IWFND/GW_CLIENT)

**6.1 metadata:** URI
`/sap/opu/odata/sap/ZSAUDA_WPSRV_SRV/$metadata` → **GET** → **200**

**6.2 create:**
- URI: `/sap/opu/odata/sap/ZSAUDA_WPSRV_SRV/SaudaSet`
- Method **POST** · *Add Header* `Content-Type` = `application/json`
- Body:

```json
{"Gjahr":"2026",
 "BrokerCode":"10000001",
 "BrokerName":"EXAMPLE & SONS (HUF)",
 "SaudaDate":"\/Date(1784678400000)\/",
 "Basic":"7150.00",
 "Currency":"INR",
 "NoOfLorry":4,
 "Unit":"QTL",
 "Totalbales":481,
 "Area":"SB007",
 "Mukam":"CHAPADANGA",
 "DeliveryDate":"20260820"}
```

→ **201 Created** with `"SaudaNo": "26270000xx"`.

✅ **Check:** SE16 → `ZSAUDA_MASTER` → the row exists.

> **Type rules** (they caused three separate 400s during the first
> build): `SaudaDate` MUST be `/Date(ms)/`; `NoOfLorry` and
> `Totalbales` are unquoted numbers; `Basic` is a quoted decimal.
> **A GET on `/SaudaSet` returns 501 — that is NORMAL** (create-only
> service). The apps take their CSRF token from the service root.

---

## Step 7 — Authorisation for the bot user (PFCG)

GW_CLIENT runs as *your* user, so the bot can still get 403.

1. **PFCG** → role `Z_SAUDA_BOT` (create if needed) → **Change**
2. **Menu** tab → *Add → Authorisation Default* → **TADIR Service** →
   object type **IWSG** → object **`ZSAUDA_WPSRV_SRV_0001`**
3. **Authorisations** tab → Change Authorisation Data → generate → Save
4. **User** tab → add the bot user (`SAP_USER`) → **User Comparison**

✅ **Check:** GW_CLIENT → **Switch User** → log in as the bot user →
repeat 6.2 → still **201**.

---

## Step 8 — Credentials after the refresh (SU01) — **usually needed**

The refresh reset user data, so:

1. **SU01** → `SAP_USER` (client 120) → does it exist?
   - **Locked?** unlock it and reset the failed-logon counter
   - **Password:** set a known one (Logon Data → new password), then log
     in via SAP GUI **once** to clear the "change on first logon" prompt
     — a password in "initial" state fails basic authentication
2. Put that password in **both** apps' `.env`:

```dotenv
SAUDA_PUSH_BASE_URL=https://sap-dev.example.com:44300/sap/opu/odata/sap/ZSAUDA_WPSRV_SRV/
SAUDA_PUSH_CLIENT=120
SAUDA_PUSH_USER=SAP_USER
SAUDA_PUSH_PASSWORD=<the new DS4 password>
```

3. Restart the app so it re-reads `.env`, then verify:

```powershell
dist\SaudaMaster\SaudaMaster.exe --selftest
Invoke-RestMethod http://127.0.0.1:5095/push/ping
```

Expect *"push path is WORKING (CSRF token obtained)"*, and in WhatsApp
`status` shows **✅ Sauda push**.

---

## Step 9 — Transport it this time

So the next refresh costs you nothing:

1. Everything was created in package **`ZMM`**, so it is transportable.
2. **SE10** → your transport → confirm it contains the SEGW project and
   both classes → **Release**.
3. **STMS** → import into production when you are ready.
4. Keep the transport number written down — after any future refresh you
   simply re-import instead of redoing Steps 3–5.

*(The service registration in /IWFND/MAINT_SERVICE and the SNRO interval
are per-system; they are always redone by hand.)*

---

## Troubleshooting

| Symptom | Cause | Fix |
|---|---|---|
| 400 `CX_SY_CONVERSION_NO_DATE_TIME` | date not `/Date(ms)/` | Step 6.2 |
| 400 `Number range ZSAUDA … missing` | ABAP used `ZSAUDA` | it is `ZSAUDA_NO` — Step 4 |
| 400 `Sauda … already exists` | SNRO status below existing rows | Step 2c |
| 401 with unchanged .env | refresh reset/locked the user | Step 8 |
| 403 | missing service authorisation | Step 7 |
| 404 | service not added / ICF inactive | Step 5 |
| 501 on GET `/SaudaSet` | create-only service | **normal**, ignore |
| Activation error: `ER_ENTITY` not compatible with `REF TO DATA` | `copy_data_to_ref()` used in a redefined CREATE_ENTITY | use `MOVE-CORRESPONDING ls_db TO er_entity` — Step 4 |
| 500 | ABAP dump | ST22 + /IWFND/ERROR_LOG |

---

## At a glance

| Item | Value |
|---|---|
| Table | `ZSAUDA_MASTER` (existing) |
| Number range | `ZSAUDA_NO`, interval `01` = 2627000000–2627999999 |
| SEGW project | `ZSAUDA_WPSRV`, package `ZMM` |
| **External service** | **`ZSAUDA_WPSRV_SRV`** |
| Entity / set | `Sauda` / `SaudaSet` (Creatable only) |
| Method | `SAUDASET_CREATE_ENTITY` |
| Endpoint | `https://sap-dev.example.com:44300/sap/opu/odata/sap/ZSAUDA_WPSRV_SRV/` client 120 |
| PFCG | `R3TR IWSG ZSAUDA_WPSRV_SRV_0001` |
