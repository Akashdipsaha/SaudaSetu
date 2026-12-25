"""SQL Server store for PC4/PC5 -- the Sauda day log lives in the central
STIL database so ANY machine (PC4, PC5, or a future dashboard) sees the
same data.

    Server   : SAUDA_DB_SERVER, SAUDA_DB_PORT      (.env)
    Login    : SAUDA_DB_USER / SAUDA_DB_PASSWORD   (.env)
    Database : Sauda_OCR              (created automatically if absent)

Tables (auto-created):
    dbo.sauda_sheets  one row per photographed sheet (uid is the key);
                      summary + audit stored as JSON text, plus flattened
                      columns for cheap querying in SSMS
    dbo.sauda_events  report_generated / report_sent / sauda_pushed etc.

DESIGN: SQL-PRIMARY, NEON STANDBY + FILE-FALLBACK. While SQL is down every
write ALSO goes to Neon (neon_standby.py, when NEON_URL is set) and is
copied back into SQL -- then removed from Neon -- as soon as SQL answers.
Older notes: Every write goes to SQL Server; if it
is unreachable (network cut at the gate) the write lands in the local
JSON day file instead, and a warning is printed -- the bot NEVER stops.
Reads prefer SQL and fall back to the files, so old local data remains
visible even before it existed in SQL.
"""
from __future__ import annotations
import json
import re
from datetime import datetime, date

import config

_DISABLED_UNTIL = 0.0        # simple circuit breaker after a failure


def _conn(database: str | None = None):
    import pymssql
    return pymssql.connect(
        server=config.SAUDA_DB_SERVER, port=int(config.SAUDA_DB_PORT),
        user=config.SAUDA_DB_USER, password=config.SAUDA_DB_PASSWORD,
        database=database or "master", autocommit=True,
        login_timeout=8, timeout=15, charset="UTF-8")


def _available() -> bool:
    import time
    # A blank server or user means SQL was never configured -- treat that
    # as "off" rather than attempting a connection that must fail. Records
    # go to local files, which is the designed fallback.
    if not (str(config.SAUDA_DB_SERVER or "").strip()
            and str(config.SAUDA_DB_USER or "").strip()):
        return False
    return config.SAUDA_DB_ENABLED and time.time() >= _DISABLED_UNTIL


LAST_ERROR = {"at": "", "text": ""}


def _sql_configured() -> bool:
    return bool(str(config.SAUDA_DB_SERVER or "").strip()
                and str(config.SAUDA_DB_USER or "").strip() and config.SAUDA_DB_ENABLED)


def _nb():
    """The Neon standby (neon_standby.py) when NEON_URL is set, else None.
    Used ONLY while SQL Server is down."""
    if not _sql_configured():
        return None
    try:
        import neon_standby as nb
    except Exception:
        return None
    return nb if nb.configured() else None


def _sql_down() -> bool:
    return not _available() or not _SCHEMA_DONE

_CONN_WORDS = ("unable to connect", "adaptive server is unavailable", "adaptive server connection",
               "connection", "timed out", "timeout", "login failed", "network", "socket",
               "dbprocess is dead", "20009", "20002", "20003", "20004", "20006", "20047",
               "server is not found", "no such host", "refused")


def _is_conn_error(e: Exception) -> bool:
    """True only when the SERVER cannot be reached / logged into. A statement
    SQL refuses (an index that exists, a permission, a too-long value) is
    NOT a reason to stop using SQL."""
    t = f"{type(e).__name__} {e}".lower()
    return any(w in t for w in _CONN_WORDS)


def probe(force: bool = False) -> dict:
    """A REAL test: connect, make sure the tables exist, count the saudas.
    Returns {"ok", "saudas", "error"} -- the error text says exactly why.
    While SQL is known to be down (the 60 s pause after a failure) it answers
    at once from the last error -- unless force=True (status, the Neon watch):
    a hanging server must not make every message wait ~20 s."""
    global _DISABLED_UNTIL, _SCHEMA_DONE
    if not (str(config.SAUDA_DB_SERVER or "").strip() and str(config.SAUDA_DB_USER or "").strip()):
        return {"ok": False, "saudas": None, "error": "SAUDA_DB_SERVER / SAUDA_DB_USER not set in .env"}
    if not config.SAUDA_DB_ENABLED:
        return {"ok": False, "saudas": None, "error": "SAUDA_DB_ENABLED=0 in .env"}
    import time
    if not force and time.time() < _DISABLED_UNTIL:
        return {"ok": False, "saudas": None,
                "error": (LAST_ERROR.get("text") or "not reachable") + " (checked again within a minute)"}
    try:
        c = _conn(config.SAUDA_DB_NAME)
        cur = c.cursor()
        cur.execute("SELECT COUNT(*) FROM dbo.sauda_sheets WHERE ISNULL(is_deleted,0)=0")
        n = int(cur.fetchone()[0])
        c.close()
        _DISABLED_UNTIL = 0.0                  # it works: close the circuit at once
        if not _SCHEMA_DONE:
            ensure_schema()
        return {"ok": True, "saudas": n, "error": ""}
    except Exception as e:
        _trip(e)
        return {"ok": False, "saudas": None, "error": f"{type(e).__name__}: {str(e)[:300]}"}


def _trip(e: Exception) -> None:
    """Open the circuit for 60s so a dead network doesn't add an 8s stall
    to every message."""
    global _DISABLED_UNTIL
    from datetime import datetime as _dt
    LAST_ERROR.update(at=_dt.now().isoformat(timespec="seconds"), text=f"{type(e).__name__}: {str(e)[:300]}")
    try:
        print(f"[sql] ERROR {LAST_ERROR['text']}", flush=True)
    except Exception:
        pass
    if not _is_conn_error(e):
        return              # a refused STATEMENT: logged, but SQL stays ON for everything else
    import time
    _DISABLED_UNTIL = time.time() + 60
    print(f"[sauda-db] SQL unavailable ({type(e).__name__}: {e}) -- "
          f"using local files for 60s")


def _fail(e: Exception, what: str = "") -> None:
    """A write failed. If the server still answers, the ROW was refused
    (bad value) -- report it, but do NOT switch SQL off for everyone and
    do not block the records behind it. Otherwise SQL is down: trip."""
    if _is_conn_error(e):
        _trip(e)              # plainly a connection failure: no second ~20 s attempt
        return
    try:
        c = _conn(config.SAUDA_DB_NAME)
        cur = c.cursor()
        cur.execute("SELECT 1")
        cur.fetchone()
        c.close()
    except Exception:
        _trip(e)
        return
    print(f"[sauda-db] {what or 'a record'} refused by SQL ({type(e).__name__}: "
          f"{str(e)[:300]})", flush=True)


def _ts(v) -> str | None:
    """Any time we hold -> 'YYYY-MM-DDTHH:MM:SS' (local), or None."""
    t = str(v or "").strip()
    if not t:
        return None
    try:
        d = datetime.fromisoformat(t.replace("Z", "+00:00"))
        if d.tzinfo:
            d = d.astimezone().replace(tzinfo=None)
        return d.isoformat(timespec="seconds")
    except ValueError:
        pass
    for f in ("%d-%m-%Y %H:%M:%S", "%d-%m-%Y %H:%M", "%d-%m-%Y"):
        try:
            return datetime.strptime(t, f).isoformat(timespec="seconds")
        except ValueError:
            continue
    return None


def _day_ok(v) -> str | None:
    t = str(v or "").strip()[:10]
    try:
        return datetime.strptime(t, "%Y-%m-%d").date().isoformat()
    except ValueError:
        return None


def _int(v) -> int | None:
    try:
        return int(float(str(v).replace(",", "").strip()))
    except Exception:
        return None


def _cut(v, n: int):
    t = "" if v is None else str(v)
    return t[:n] if t else None


_SCHEMA_DONE = False


class _TolerantCursor:
    """Schema statements run ONE BY ONE: a statement SQL refuses (an index
    that already exists, a missing permission, two threads at start-up) is
    noted and skipped -- it can no longer leave the whole app without SQL."""

    def __init__(self, cur, notes):
        self._cur, self._notes = cur, notes

    def execute(self, sql, args=None):
        try:
            return self._cur.execute(sql, args) if args is not None else self._cur.execute(sql)
        except Exception as e:
            if _is_conn_error(e):
                raise
            self._notes.append(str(e).splitlines()[0][:160])

    def __getattr__(self, k):
        return getattr(self._cur, k)


_SCHEMA_LOCK = __import__("threading").Lock()


def ensure_schema() -> None:
    """Create DB + tables once per process. Never raises."""
    global _SCHEMA_DONE
    if _SCHEMA_DONE or not _available():
        return
    with _SCHEMA_LOCK:
        if _SCHEMA_DONE:
            return
        _ensure_schema()


def _ensure_schema() -> None:
    global _SCHEMA_DONE
    notes: list = []
    try:
        try:
            c = _conn("master")
            cur = _TolerantCursor(c.cursor(), notes)
            cur.execute(f"IF DB_ID(%s) IS NULL CREATE DATABASE [{config.SAUDA_DB_NAME}]",
                        (config.SAUDA_DB_NAME,))
            c.close()
        except Exception as e:
            if _is_conn_error(e) and "master" not in str(e).lower():
                raise
            notes.append(f"master: {str(e)[:120]}")     # no rights on master: the DB exists anyway
        c = _conn(config.SAUDA_DB_NAME)
        cur = _TolerantCursor(c.cursor(), notes)
        cur.execute("""
IF OBJECT_ID('dbo.sauda_sheets','U') IS NULL
CREATE TABLE dbo.sauda_sheets (
    uid          NVARCHAR(64)  NOT NULL PRIMARY KEY,
    day          DATE          NOT NULL,
    chat         NVARCHAR(80)  NULL,
    status       NVARCHAR(32)  NULL,
    created_at   DATETIME2(0)  NULL,
    updated_at   DATETIME2(0)  NULL,
    price_basis  DECIMAL(12,2) NULL,
    sheet_date   NVARCHAR(16)  NULL,
    row_count    INT           NULL,
    total_lorries INT          NULL,
    total_qty_qtl DECIMAL(12,2) NULL,
    pushed_rows  INT           NULL,
    sauda_nos    NVARCHAR(400) NULL,
    summary_json NVARCHAR(MAX) NULL,
    audit_json   NVARCHAR(MAX) NULL)""")
        # ---- additive migration -------------------------------------
        # Real columns for the sauda fields so other apps can query them
        # with a plain SELECT (and index them) instead of JSON_VALUE.
        # ALTER-if-absent, so an existing Sauda_OCR created by PC4 is
        # upgraded in place and older rows simply carry NULLs.
        for col, ddl in (
            ("broker_name",   "NVARCHAR(120) NULL"),
            ("broker_code",   "NVARCHAR(20)  NULL"),
            ("broker_text",   "NVARCHAR(120) NULL"),
            ("mukam",         "NVARCHAR(60)  NULL"),
            ("area_code",     "NVARCHAR(20)  NULL"),
            ("grade",         "NVARCHAR(40)  NULL"),
            ("premium",       "DECIMAL(12,2) NULL"),
            ("delivery_date", "DATE          NULL"),
            ("delivery_text", "NVARCHAR(30)  NULL"),
            ("sauda_no",      "NVARCHAR(20)  NULL"),
        ):
            cur.execute(
                f"IF COL_LENGTH('dbo.sauda_sheets', '{col}') IS NULL "
                f"ALTER TABLE dbo.sauda_sheets ADD {col} {ddl}")
        # A single sauda number is THE lookup key other applications will
        # use (e.g. "what is the delivery date for 2627000091?"), so it
        # gets its own unique-ish index.
        cur.execute("""
IF NOT EXISTS (SELECT 1 FROM sys.indexes
               WHERE name='ix_sauda_sheets_sauda_no')
CREATE INDEX ix_sauda_sheets_sauda_no ON dbo.sauda_sheets(sauda_no)""")
        cur.execute("""
IF NOT EXISTS (SELECT 1 FROM sys.indexes
               WHERE name='ix_sauda_sheets_delivery')
CREATE INDEX ix_sauda_sheets_delivery
    ON dbo.sauda_sheets(delivery_date)""")
        cur.execute("""
IF OBJECT_ID('dbo.sauda_events','U') IS NULL
CREATE TABLE dbo.sauda_events (
    id        BIGINT IDENTITY PRIMARY KEY,
    ts        DATETIME2(0)  NULL,
    day       DATE          NOT NULL,
    kind      NVARCHAR(40)  NULL,
    by_user   NVARCHAR(80)  NULL,
    file_name NVARCHAR(200) NULL,
    delivered NVARCHAR(MAX) NULL,
    failed    NVARCHAR(MAX) NULL,
    stats_json NVARCHAR(MAX) NULL)""")
        cur.execute("""
IF NOT EXISTS (SELECT 1 FROM sys.indexes
               WHERE name='ix_sauda_sheets_day')
CREATE INDEX ix_sauda_sheets_day ON dbo.sauda_sheets(day)""")
        # ---- audit columns on the events table (additive) ----
        # Every action anyone takes with the bot is a row here: who (id,
        # name, role), what (kind), about which sauda, with full detail.
        for col, ddl in (
            ("actor_id",   "NVARCHAR(80)  NULL"),
            ("actor_name", "NVARCHAR(120) NULL"),
            ("actor_role", "NVARCHAR(20)  NULL"),
            ("sauda_no",   "NVARCHAR(20)  NULL"),
            ("outcome",    "NVARCHAR(20)  NULL"),
            ("duration_ms", "INT          NULL"),
            ("detail_json", "NVARCHAR(MAX) NULL"),
            # one id per event, so a re-sent event is never stored twice
            ("eid",        "NVARCHAR(40)  NULL"),
        ):
            cur.execute(
                f"IF COL_LENGTH('dbo.sauda_events', '{col}') IS NULL "
                f"ALTER TABLE dbo.sauda_events ADD {col} {ddl}")
        cur.execute("""
IF NOT EXISTS (SELECT 1 FROM sys.indexes
               WHERE name='ix_sauda_events_day')
CREATE INDEX ix_sauda_events_day ON dbo.sauda_events(day, ts)""")
        cur.execute("""
IF NOT EXISTS (SELECT 1 FROM sys.indexes
               WHERE name='ix_sauda_events_eid')
CREATE INDEX ix_sauda_events_eid ON dbo.sauda_events(eid)""")
        cur.execute("""
IF NOT EXISTS (SELECT 1 FROM sys.indexes
               WHERE name='ix_sauda_events_actor')
CREATE INDEX ix_sauda_events_actor ON dbo.sauda_events(actor_id)""")
        # ---- NOTHING IS EVER DELETED: a sauda is only MARKED deleted ----
        # (with when / by whom / who asked / why) and can be restored.
        # Marked rows never reach reports, slips or lookups.
        for col, ddl in (
            ("is_deleted",          "BIT NOT NULL CONSTRAINT df_sauda_sheets_is_deleted DEFAULT 0"),
            ("deleted_at",          "DATETIME2(0)  NULL"),
            ("deleted_by",          "NVARCHAR(120) NULL"),
            ("delete_requested_by", "NVARCHAR(120) NULL"),
            ("delete_reason",       "NVARCHAR(400) NULL"),
            ("restored_at",         "DATETIME2(0)  NULL"),
            ("restored_by",         "NVARCHAR(120) NULL"),
            # where the row came from: bot | upload (an old slip entered
            # by hand) | import (an old SaudaSetu data folder)
            ("source",              "NVARCHAR(20)  NULL"),
            ("slip_image",          "VARBINARY(MAX) NULL"),
            ("slip_mime",           "NVARCHAR(40)  NULL"),
            ("entered_by",          "NVARCHAR(120) NULL"),
        ):
            cur.execute(
                f"IF COL_LENGTH('dbo.sauda_sheets', '{col}') IS NULL "
                f"ALTER TABLE dbo.sauda_sheets ADD {col} {ddl}")
        # ---- the WhatsApp requests (booked / denied / expired / waiting) --
        # kept in SQL, so a rebuilt or moved app still shows them
        cur.execute("""
IF OBJECT_ID('dbo.sauda_requests','U') IS NULL
CREATE TABLE dbo.sauda_requests (
    req_key      NVARCHAR(40)  NOT NULL PRIMARY KEY,
    day          DATE          NULL,
    req_no       INT           NULL,
    status       NVARCHAR(20)  NULL,
    received_at  DATETIME2(0)  NULL,
    decided_at   DATETIME2(0)  NULL,
    broker_name  NVARCHAR(120) NULL,
    requested_by NVARCHAR(120) NULL,
    decided_by   NVARCHAR(120) NULL,
    sauda_no     NVARCHAR(20)  NULL,
    item_json    NVARCHAR(MAX) NULL,
    synced_at    DATETIME2(0)  NULL)""")
        cur.execute("""
IF NOT EXISTS (SELECT 1 FROM sys.indexes WHERE name='ix_sauda_requests_day')
CREATE INDEX ix_sauda_requests_day ON dbo.sauda_requests(day)""")
        # ---- the app's small working files (open requests, tap cards,
        # what was already sent, the contacts workbook ...), mirrored so a
        # fresh install / new PC picks up exactly where the old one stopped
        cur.execute("""
IF OBJECT_ID('dbo.saudasetu_state','U') IS NULL
CREATE TABLE dbo.saudasetu_state (
    instance    NVARCHAR(40)   NOT NULL,
    name        NVARCHAR(200)  NOT NULL,
    body        VARBINARY(MAX) NULL,
    size_bytes  INT            NULL,
    sha1        NVARCHAR(40)   NULL,
    updated_at  DATETIME2(0)   NULL,
    host        NVARCHAR(80)   NULL,
    CONSTRAINT pk_saudasetu_state PRIMARY KEY (instance, name))""")
        # permanently deleted records: who / when / why + a copy of the row,
        # so the number can never come back (local files, sync, new install)
        cur.execute("""
IF OBJECT_ID('dbo.sauda_purged','U') IS NULL
CREATE TABLE dbo.sauda_purged (
    uid         NVARCHAR(64)   NOT NULL PRIMARY KEY,
    sauda_no    NVARCHAR(20)   NULL,
    purged_at   DATETIME2(0)   NULL,
    purged_by   NVARCHAR(120)  NULL,
    asked_by    NVARCHAR(120)  NULL,
    reason      NVARCHAR(400)  NULL,
    row_json    NVARCHAR(MAX)  NULL)""")
        # ready when the tables the app needs are there (whatever was skipped)
        chk = c.cursor()
        chk.execute("SELECT OBJECT_ID('dbo.sauda_sheets','U'), OBJECT_ID('dbo.sauda_events','U')")
        ok_sheets, ok_events = chk.fetchone()
        c.close()
        if ok_sheets and ok_events:
            _SCHEMA_DONE = True
            print(f"[sauda-db] connected -- DB {config.SAUDA_DB_NAME} on "
                  f"{config.SAUDA_DB_SERVER},{config.SAUDA_DB_PORT}", flush=True)
        else:
            LAST_ERROR.update(at=datetime.now().isoformat(timespec="seconds"),
                              text="tables missing in the database: " + "; ".join(notes[:3]))
        for n in notes[:8]:
            print(f"[sauda-db] note (skipped): {n}", flush=True)
    except Exception as e:
        _trip(e)


def _iso_date(v):
    """'20-08-26' / '20-08-2026' / '2026-08-20' -> 'YYYY-MM-DD' for the
    DATE column. Free-form text ('after puja') returns None -- it is kept
    verbatim in delivery_text instead, never guessed at."""
    raw = str(v or "").strip()
    if not raw:
        return None
    t = raw.replace("/", "-").replace(".", "-")
    for f in ("%d-%m-%Y", "%d-%m-%y", "%Y-%m-%d", "%d %b %Y", "%d %b %y"):
        try:
            d = datetime.strptime(t, f)
            if d.year < 100:
                d = d.replace(year=2000 + d.year)
            return d.strftime("%Y-%m-%d")
        except ValueError:
            continue
    return None


def _flatten(summary: dict) -> dict:
    rows = [r for r in (summary.get("rows") or []) if isinstance(r, dict)]
    nos = [str(r.get("sauda_no")) for r in rows if r.get("sauda_no")]
    def _num(v):
        try:
            x = float(str(v).replace(",", "").strip())
            return x if abs(x) < 1e10 else None          # fits DECIMAL(12,2)
        except Exception:
            return None
    first = rows[0] if rows else {}
    return {
        "price_basis": _num(summary.get("price_basis")),
        "sheet_date": str(summary.get("date") or "")[:16] or None,
        "row_count": len(rows),
        "total_lorries": _int(summary.get("total_lorries")) or 0,
        "total_qty_qtl": _num(summary.get("total_qty_qtl")) or 0,
        "pushed_rows": len(nos),
        "sauda_nos": ", ".join(nos)[:400] or None,
        # ---- sauda fields as first-class columns (cut to the column size) ----
        "sauda_no": _cut(summary.get("sauda_no")
                         or (nos[0] if len(nos) == 1 else None), 20),
        "broker_name": _cut(summary.get("broker_name")
                            or first.get("broker_name"), 120),
        "broker_code": _cut(summary.get("broker_code")
                            or first.get("broker_code"), 20),
        "broker_text": _cut(summary.get("broker_text"), 120),
        "mukam": _cut(summary.get("mukam") or first.get("area_name"), 60),
        "area_code": _cut(summary.get("area_code")
                          or first.get("area_code"), 20),
        "grade": _cut(summary.get("grade") or first.get("grade"), 40),
        "premium": (_num(summary.get("premium")) if summary.get("premium")
                    not in (None, "") else None),
        # DATE column for real date arithmetic ("deliveries due this week")
        # plus the text exactly as written, in case it was free-form.
        "delivery_date": _iso_date(summary.get("delivery_date")),
        "delivery_text": (str(summary.get("delivery_date"))[:30]
                          if summary.get("delivery_date") else None),
    }


def upsert_sheet(uid: str, chat: str, summary: dict, status: str,
                 audit: list, created_at: str, updated_at: str,
                 day: str | None = None, standby: bool = True) -> bool:
    """True = stored in SQL; False = caller must use the file fallback.
    While SQL is down the record is ALSO put in the Neon standby."""
    ok = _upsert_sheet_sql(uid, chat, summary, status, audit, created_at, updated_at, day)
    if not ok and standby and _sql_down():
        nb = _nb()
        if nb:
            nb.put_sheet(uid, chat, summary, status, audit, created_at, updated_at, day)
    return ok


def _upsert_sheet_sql(uid, chat, summary, status, audit, created_at, updated_at, day) -> bool:
    if not _available():
        return False
    ensure_schema()
    if not _SCHEMA_DONE:
        return False
    if is_purged_uid(uid):
        return True          # PERMANENTLY deleted: never written back (counts as done for the sync)
    try:
        f = _flatten(summary)
        updated_at = _ts(updated_at) or datetime.now().isoformat(timespec="seconds")
        created_at = _ts(created_at) or updated_at
        day = _day_ok(day) or created_at[:10]
        uid = str(uid)[:64]
        chat = str(chat or "")[:80]
        status = str(status or "")[:32]
        c = _conn(config.SAUDA_DB_NAME)
        cur = c.cursor()
        sj = json.dumps(summary, ensure_ascii=False, default=str)
        aj = json.dumps(audit or [], ensure_ascii=False, default=str)
        cur.execute("""
MERGE dbo.sauda_sheets AS t
USING (SELECT %s AS uid) AS s ON t.uid = s.uid
WHEN MATCHED THEN UPDATE SET
    status=%s, updated_at=%s, price_basis=%s, sheet_date=%s,
    row_count=%s, total_lorries=%s, total_qty_qtl=%s, pushed_rows=%s,
    sauda_nos=%s, sauda_no=%s, broker_name=%s, broker_code=%s,
    broker_text=%s, mukam=%s, area_code=%s, grade=%s, premium=%s,
    delivery_date=%s, delivery_text=%s,
    summary_json=%s, audit_json=%s
WHEN NOT MATCHED THEN INSERT
    (uid, day, chat, status, created_at, updated_at, price_basis,
     sheet_date, row_count, total_lorries, total_qty_qtl, pushed_rows,
     sauda_nos, sauda_no, broker_name, broker_code, broker_text, mukam,
     area_code, grade, premium, delivery_date, delivery_text,
     summary_json, audit_json)
    VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s,
            %s, %s, %s, %s, %s, %s, %s, %s, %s, %s);""",
            (uid,
             status, updated_at, f["price_basis"], f["sheet_date"],
             f["row_count"], f["total_lorries"], f["total_qty_qtl"],
             f["pushed_rows"], f["sauda_nos"], f["sauda_no"],
             f["broker_name"], f["broker_code"], f["broker_text"],
             f["mukam"], f["area_code"], f["grade"], f["premium"],
             f["delivery_date"], f["delivery_text"], sj, aj,
             uid, day, chat, status, created_at,
             updated_at, f["price_basis"], f["sheet_date"], f["row_count"],
             f["total_lorries"], f["total_qty_qtl"], f["pushed_rows"],
             f["sauda_nos"], f["sauda_no"], f["broker_name"],
             f["broker_code"], f["broker_text"], f["mukam"],
             f["area_code"], f["grade"], f["premium"], f["delivery_date"],
             f["delivery_text"], sj, aj))
        c.close()
        return True
    except Exception as e:
        _fail(e, f"sauda record {uid}")
        return False


def load_day(day: str) -> list | None:
    """Entries for a day in the JSON-file shape, or None on SQL failure."""
    if not _available():
        return None
    ensure_schema()
    if not _SCHEMA_DONE:
        return None
    try:
        c = _conn(config.SAUDA_DB_NAME)
        cur = c.cursor(as_dict=True)
        cur.execute("SELECT * FROM dbo.sauda_sheets WHERE day=%s AND ISNULL(is_deleted,0)=0 "
                    "ORDER BY created_at", (day,))
        out = []
        for r in cur.fetchall():
            try:
                summary = json.loads(r.get("summary_json") or "{}")
            except Exception:
                summary = {}
            try:
                audit = json.loads(r.get("audit_json") or "[]")
            except Exception:
                audit = []
            out.append({"uid": r["uid"], "chat": r.get("chat") or "",
                        "status": r.get("status") or "",
                        "created_at": str(r.get("created_at") or ""),
                        "updated_at": str(r.get("updated_at") or ""),
                        "summary": summary, "audit": audit})
        c.close()
        return out
    except Exception as e:
        _trip(e)
        return None


def log_event(kind: str, payload: dict, standby: bool = True) -> bool:
    ok = _log_event_sql(kind, payload)
    if not ok and standby and _sql_down():
        nb = _nb()
        if nb and (payload or {}).get("eid"):
            nb.put_event(kind, payload)
    return ok


def _log_event_sql(kind: str, payload: dict) -> bool:
    if not _available():
        return False
    ensure_schema()
    if not _SCHEMA_DONE:
        return False
    try:
        stats = payload.get("stats") or {}
        if not isinstance(stats, dict):
            stats = {"value": stats}
        c = _conn(config.SAUDA_DB_NAME)
        cur = c.cursor()
        ts = _ts(payload.get("ts")) or datetime.now().isoformat(timespec="seconds")
        detail = {k: v for k, v in payload.items()
                  if k not in ("ts", "by", "file", "delivered", "failed",
                               "stats", "actor_name", "actor_role",
                               "sauda_no", "outcome", "duration_ms", "eid")}
        import uuid
        eid = str(payload.get("eid") or uuid.uuid4().hex)[:40]
        cur.execute("""
IF NOT EXISTS (SELECT 1 FROM dbo.sauda_events WHERE eid = %s)
INSERT INTO dbo.sauda_events
    (eid, ts, day, kind, by_user, file_name, delivered, failed, stats_json,
     actor_id, actor_name, actor_role, sauda_no, outcome, duration_ms,
     detail_json)
VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)""",
            (eid, eid, ts, ts[:10], str(kind or "event")[:40],
             str(payload.get("by") or "")[:80],
             str(payload.get("file") or stats.get("file") or "")[:200],
             ", ".join(str(x) for x in (payload.get("delivered") or [])
                       if x is not None) if isinstance(payload.get("delivered"), (list, tuple))
             else str(payload.get("delivered") or ""),
             ", ".join(str(x) for x in (payload.get("failed") or [])
                       if x is not None) if isinstance(payload.get("failed"), (list, tuple))
             else str(payload.get("failed") or ""),
             json.dumps(stats, ensure_ascii=False, default=str),
             str(payload.get("by") or "")[:80],
             str(payload.get("actor_name") or "")[:120],
             str(payload.get("actor_role") or "")[:20],
             (str(payload.get("sauda_no"))[:20]
              if payload.get("sauda_no") else None),
             str(payload.get("outcome") or "")[:20] or None,
             _int(payload.get("duration_ms")),
             json.dumps(detail, ensure_ascii=False, default=str)))
        c.close()
        return True
    except Exception as e:
        _fail(e, f"event {kind}")
        return False


def fetch_events(day: str) -> list | None:
    if not _available():
        return None
    ensure_schema()
    if not _SCHEMA_DONE:
        return None
    try:
        c = _conn(config.SAUDA_DB_NAME)
        cur = c.cursor(as_dict=True)
        cur.execute("SELECT * FROM dbo.sauda_events WHERE day=%s "
                    "ORDER BY ts", (day,))
        out = []
        for r in cur.fetchall():
            try:
                stats = json.loads(r.get("stats_json") or "{}")
            except Exception:
                stats = {}
            try:
                detail = json.loads(r.get("detail_json") or "{}")
            except Exception:
                detail = {}
            out.append({"ts": str(r.get("ts") or ""),
                        "kind": r.get("kind") or "",
                        "by": r.get("by_user") or "",
                        "actor_name": r.get("actor_name") or "",
                        "actor_role": r.get("actor_role") or "",
                        "sauda_no": r.get("sauda_no") or "",
                        "outcome": r.get("outcome") or "",
                        "duration_ms": r.get("duration_ms"),
                        "file": r.get("file_name") or "",
                        "delivered": [x for x in
                                      (r.get("delivered") or "").split(", ")
                                      if x],
                        "failed": [x for x in
                                   (r.get("failed") or "").split(", ") if x],
                        "stats": stats, "detail": detail})
        c.close()
        return out
    except Exception as e:
        _trip(e)
        return None


def find_by_sauda_no(no: str) -> dict | None:
    """Look up ONE sauda by its SAP number -- the integration point other
    applications will use ("what is the delivery date for 2627000091?").
    Reads the flat columns, so no JSON parsing is needed. Returns None
    when the number is unknown or SQL is unreachable."""
    if not str(no or "").strip():
        return None
    if not _ok():
        rows = _standby_rows(sauda_no=str(no).strip())
        if not rows:
            return None
        r = rows[0]
        return {k: r.get(k) for k in (
            "sauda_no", "day", "chat", "status", "created_at", "sheet_date", "broker_name",
            "broker_code", "broker_text", "price_basis", "total_qty_qtl", "total_lorries",
            "mukam", "area_code", "grade", "delivery_date", "delivery_text", "is_deleted",
            "deleted_at", "deleted_by", "delete_requested_by", "delete_reason", "standby")}
    try:
        c = _conn(config.SAUDA_DB_NAME)
        cur = c.cursor(as_dict=True)
        cur.execute("""
SELECT TOP 1 sauda_no, day, chat, status, created_at, sheet_date,
       broker_name, broker_code, broker_text, price_basis,
       total_qty_qtl, total_lorries, mukam, area_code, grade,
       delivery_date, delivery_text, ISNULL(is_deleted,0) AS is_deleted,
       deleted_at, deleted_by, delete_requested_by, delete_reason
FROM dbo.sauda_sheets
WHERE sauda_no = %s OR sauda_nos LIKE %s
ORDER BY ISNULL(is_deleted,0), updated_at DESC""", (str(no), f"%{no}%"))
        rows = cur.fetchall()
        c.close()
        if not rows:
            return None
        r = dict(rows[0])
        for k, v in list(r.items()):
            if hasattr(v, "isoformat"):
                r[k] = v.isoformat()[:10] if k.endswith("date") else str(v)
        return r
    except Exception as e:
        _trip(e)
        return None


def load_range(day_from: str, day_to: str) -> list | None:
    """Sheets across an inclusive date range, oldest first. None on SQL
    failure (caller falls back to files)."""
    if not _available():
        return None
    ensure_schema()
    if not _SCHEMA_DONE:
        return None
    try:
        c = _conn(config.SAUDA_DB_NAME)
        cur = c.cursor(as_dict=True)
        cur.execute("SELECT * FROM dbo.sauda_sheets WHERE day BETWEEN %s "
                    "AND %s AND ISNULL(is_deleted,0)=0 ORDER BY created_at", (day_from, day_to))
        out = []
        for r in cur.fetchall():
            try:
                summary = json.loads(r.get("summary_json") or "{}")
            except Exception:
                summary = {}
            try:
                audit = json.loads(r.get("audit_json") or "[]")
            except Exception:
                audit = []
            out.append({"uid": r["uid"], "chat": r.get("chat") or "",
                        "status": r.get("status") or "",
                        "day": str(r.get("day") or "")[:10],
                        "created_at": str(r.get("created_at") or ""),
                        "updated_at": str(r.get("updated_at") or ""),
                        "summary": summary, "audit": audit})
        c.close()
        return out
    except Exception as e:
        _trip(e)
        return None


def saudas_for_broker(broker_code: str = "", broker_name: str = "",
                      limit: int = 20) -> list | None:
    """A broker's own saudas, newest first -- what `slip` and `prev` show
    a broker. Matched on code when we have it, else on the stored name."""
    if not _available():
        return None
    ensure_schema()
    if not _SCHEMA_DONE:
        return None
    try:
        c = _conn(config.SAUDA_DB_NAME)
        cur = c.cursor(as_dict=True)
        if broker_code:
            # the code with or without leading zeros, and the name as backup
            bc = str(broker_code).lstrip("0")
            cur.execute(f"""
SELECT TOP {int(limit)} * FROM dbo.sauda_sheets
WHERE (broker_code = %s OR broker_code = %s OR broker_code = %s
       OR (%s <> '' AND UPPER(broker_name) = UPPER(%s)))
  AND sauda_no IS NOT NULL AND ISNULL(is_deleted,0)=0
ORDER BY created_at DESC, sauda_no DESC""", (bc, bc.zfill(10), str(broker_code),
                                             str(broker_name or ""), str(broker_name or "")))
        else:
            cur.execute(f"""
SELECT TOP {int(limit)} * FROM dbo.sauda_sheets
WHERE UPPER(broker_name) = UPPER(%s) AND sauda_no IS NOT NULL AND ISNULL(is_deleted,0)=0
ORDER BY created_at DESC, sauda_no DESC""", (str(broker_name),))
        out = []
        for r in cur.fetchall():
            try:
                summary = json.loads(r.get("summary_json") or "{}")
            except Exception:
                summary = {}
            out.append({"sauda_no": r.get("sauda_no"),
                        "broker_name": r.get("broker_name"),
                        "broker_code": r.get("broker_code"),
                        "date": r.get("sheet_date"),
                        "price": float(r.get("price_basis") or 0),
                        "qty_qtl": float(r.get("total_qty_qtl") or 0),
                        "lorries": int(r.get("total_lorries") or 0),
                        "mukam": r.get("mukam"), "area_code": r.get("area_code"),
                        "grade": r.get("grade"),
                        "delivery_date": r.get("delivery_text") or "",
                        "created_at": summary.get("created_at")
                                      or str(r.get("created_at") or ""),
                        "booked_by": summary.get("booked_by") or ""})
        c.close()
        return out
    except Exception as e:
        _trip(e)
        return None


def fetch_events_range(day_from: str, day_to: str,
                       kind: str = "", actor: str = "") -> list | None:
    """Audit events across a date range, newest first, optional filters."""
    if not _available():
        return None
    ensure_schema()
    if not _SCHEMA_DONE:
        return None
    try:
        c = _conn(config.SAUDA_DB_NAME)
        cur = c.cursor(as_dict=True)
        q = "SELECT * FROM dbo.sauda_events WHERE day BETWEEN %s AND %s"
        args = [day_from, day_to]
        if kind:
            q += " AND kind = %s"
            args.append(kind)
        if actor:
            q += " AND (actor_id LIKE %s OR actor_name LIKE %s)"
            args += [f"%{actor}%", f"%{actor}%"]
        q += " ORDER BY ts DESC"
        cur.execute(q, tuple(args))
        rows = cur.fetchall()
        c.close()
        out = []
        for r in rows:
            try:
                stats = json.loads(r.get("stats_json") or "{}")
            except Exception:
                stats = {}
            try:
                detail = json.loads(r.get("detail_json") or "{}")
            except Exception:
                detail = {}
            out.append({"id": r.get("id"), "ts": str(r.get("ts") or ""), "kind": r.get("kind") or "",
                        "by": r.get("by_user") or "",
                        "actor_name": r.get("actor_name") or "",
                        "actor_role": r.get("actor_role") or "",
                        "sauda_no": r.get("sauda_no") or "",
                        "outcome": r.get("outcome") or "",
                        "duration_ms": r.get("duration_ms"),
                        "delivered": [x for x in (r.get("delivered") or "")
                                      .split(", ") if x],
                        "failed": [x for x in (r.get("failed") or "")
                                   .split(", ") if x],
                        "stats": stats, "detail": detail})
        return out
    except Exception as e:
        _trip(e)
        return None



# ------------------------------------------------- permanent deletion (audit)
# Used ONLY by the SaudaSetu Audit app, after the user confirmed twice.
# dbo.sauda_sheets may be shared with other apps, so from it only rows that
# SaudaSetu itself wrote (uid 'sauda-...') are ever deleted.
_OURS = "uid LIKE %s"          # the pattern is passed as a parameter:
_PAT = "sauda-%"               # a literal % in SQL text breaks pymssql formatting


def _dconn():
    import pymssql
    return pymssql.connect(
        server=config.SAUDA_DB_SERVER, port=int(config.SAUDA_DB_PORT),
        user=config.SAUDA_DB_USER, password=config.SAUDA_DB_PASSWORD,
        database=config.SAUDA_DB_NAME, autocommit=True,
        login_timeout=8, timeout=300, charset="UTF-8")


def count_data(day_from: str | None = None, day_to: str | None = None) -> dict:
    """How many events / SaudaSetu saudas exist (in the period, or in all)."""
    c = _dconn()
    cur = c.cursor()
    if day_from:
        cur.execute("SELECT COUNT(*) FROM dbo.sauda_events WHERE day BETWEEN %s AND %s",
                    (day_from, day_to))
    else:
        cur.execute("SELECT COUNT(*) FROM dbo.sauda_events")
    ev = cur.fetchone()[0]
    if day_from:
        cur.execute(f"SELECT COUNT(*) FROM dbo.sauda_sheets WHERE {_OURS} AND day BETWEEN %s AND %s",
                    (_PAT, day_from, day_to))
    else:
        cur.execute(f"SELECT COUNT(*) FROM dbo.sauda_sheets WHERE {_OURS}", (_PAT,))
    sh = cur.fetchone()[0]
    c.close()
    return {"events": int(ev), "saudas": int(sh)}


# NOTE: there are deliberately NO hard-delete functions any more.
# A sauda is only ever MARKED deleted (mark_deleted) and can be restored.


# =========================================================================
# SOFT DELETE, OLD-SLIP UPLOAD, REQUEST HISTORY  (SaudaSetu, Database app,
# Audit app all use these -- one place, one set of rules)
# =========================================================================
_DEL_CACHE = {"at": 0.0, "nos": set(), "uids": set(), "only": set(), "purged": set()}


def _ok() -> bool:
    if not _available():
        return False
    ensure_schema()
    return _SCHEMA_DONE


def _del_file():
    """Last known list of deleted saudas, kept on disk: if SQL cannot be
    reached (at start or later), a deleted sauda still stays out of
    reports, slips and lookups."""
    from pathlib import Path
    d = getattr(config, "DATA_DIR", None)
    return Path(d) / "deleted_saudas.json" if d else None


def _del_from_disk() -> None:
    try:
        f = _del_file()
        if f and f.exists():
            j = json.loads(f.read_text(encoding="utf-8"))
            _DEL_CACHE.update(nos=set(j.get("nos") or []), uids=set(j.get("uids") or []),
                              only=set(j.get("only") or []))
    except Exception:
        pass


def _del_refresh(max_age_s: int = 60) -> None:
    import time
    if time.time() - _DEL_CACHE["at"] < max_age_s:
        return
    if not _ok():
        if not _DEL_CACHE["nos"]:
            _del_from_disk()                    # SQL down: the last known list
        return
    try:
        c = _conn(config.SAUDA_DB_NAME)
        cur = c.cursor()
        cur.execute("SELECT uid, sauda_no, ISNULL(is_deleted,0) FROM dbo.sauda_sheets "
                    "WHERE sauda_no IN (SELECT sauda_no FROM dbo.sauda_sheets "
                    "WHERE ISNULL(is_deleted,0)=1 AND sauda_no IS NOT NULL)")
        rows = cur.fetchall()
        c.close()
        nos, uids, active = set(), set(), set()
        try:                                       # permanently deleted: gone for good
            c2 = _conn(config.SAUDA_DB_NAME)
            cu2 = c2.cursor()
            cu2.execute("IF OBJECT_ID('dbo.sauda_purged','U') IS NOT NULL "
                        "SELECT uid, sauda_no FROM dbo.sauda_purged")
            purged = set()
            for pu, pno in (cu2.fetchall() or []):
                purged.add(str(pu))
                uids.add(str(pu))
                if pno:
                    nos.add(str(pno).strip().lstrip("0"))
            c2.close()
            _DEL_CACHE["purged"] = purged
        except Exception:
            pass
        for uid, no, dele in rows:
            n = str(no or "").strip().lstrip("0")
            if dele:
                nos.add(n)
                uids.add(str(uid))
            else:
                active.add(n)
        _DEL_CACHE.update(at=time.time(), nos=nos, uids=uids, only=nos - active)
        try:
            f = _del_file()
            if f:
                f.parent.mkdir(parents=True, exist_ok=True)
                tmp = f.with_suffix(".tmp")
                tmp.write_text(json.dumps({"nos": sorted(nos), "uids": sorted(uids),
                                           "only": sorted(nos - active)}), encoding="utf-8")
                tmp.replace(f)
        except Exception:
            pass
    except Exception as e:
        _trip(e)
        if not _DEL_CACHE["nos"]:
            _del_from_disk()


def deleted_nos(max_age_s: int = 60) -> set:
    """Sauda numbers that have a record MARKED deleted (cached a minute).
    A number can ALSO have a newer active record -- see deleted_only_nos."""
    _del_refresh(max_age_s)
    return _DEL_CACHE["nos"]


def deleted_uids(max_age_s: int = 60) -> set:
    """The exact records (uid) marked deleted."""
    _del_refresh(max_age_s)
    return _DEL_CACHE["uids"]


def deleted_only_nos(max_age_s: int = 60) -> set:
    """Numbers that are deleted and have NO active record now."""
    _del_refresh(max_age_s)
    return _DEL_CACHE["only"]


def is_deleted_no(no) -> bool:
    """True when this number has only deleted records, no active one."""
    return str(no or "").strip().lstrip("0") in deleted_only_nos()


def get_full(no: str) -> dict | None:
    """ONE sauda with everything: the stored summary (all slip fields),
    the deleted flag with who/when/why, and whether a slip image exists.
    None when unknown or SQL is unreachable."""
    if not str(no or "").strip():
        return None
    if not _ok():
        rows = _standby_rows(sauda_no=str(no).strip())
        return rows[0] if rows else None
    try:
        c = _conn(config.SAUDA_DB_NAME)
        cur = c.cursor(as_dict=True)
        cur.execute("""
SELECT TOP 1 uid, day, chat, status, created_at, updated_at, summary_json,
       sauda_no, broker_name, broker_code, price_basis, total_qty_qtl,
       total_lorries, mukam, area_code, grade, premium, delivery_text,
       ISNULL(is_deleted,0) AS is_deleted, deleted_at, deleted_by,
       delete_requested_by, delete_reason, restored_at, restored_by,
       source, slip_mime, entered_by,
       CASE WHEN slip_image IS NULL THEN 0 ELSE 1 END AS has_image
FROM dbo.sauda_sheets
WHERE sauda_no = %s
ORDER BY ISNULL(is_deleted,0), updated_at DESC""", (str(no).strip(),))
        rows = cur.fetchall()
        c.close()
        if not rows:
            return None
        r = dict(rows[0])
        try:
            r["summary"] = json.loads(r.pop("summary_json") or "{}")
        except Exception:
            r["summary"] = {}
        for k, v in list(r.items()):
            if hasattr(v, "isoformat"):
                r[k] = v.isoformat(sep=" ") if hasattr(v, "hour") else v.isoformat()
        r["is_deleted"] = bool(r.get("is_deleted"))
        return r
    except Exception as e:
        _trip(e)
        return None


def get_slip_image(no: str, uid: str | None = None) -> tuple[bytes, str] | None:
    """The original slip picture of an UPLOADED sauda, if one was stored
    (that exact record when uid is given, else the active one first)."""
    if not _ok():
        return None
    try:
        c = _conn(config.SAUDA_DB_NAME)
        cur = c.cursor()
        if uid:
            cur.execute("SELECT slip_image, slip_mime FROM dbo.sauda_sheets "
                        "WHERE uid=%s AND slip_image IS NOT NULL", (str(uid),))
        else:
            cur.execute("SELECT TOP 1 slip_image, slip_mime FROM dbo.sauda_sheets "
                        "WHERE sauda_no=%s AND slip_image IS NOT NULL "
                        "ORDER BY ISNULL(is_deleted,0), updated_at DESC", (str(no),))
        r = cur.fetchone()
        c.close()
        return (bytes(r[0]), r[1] or "image/png") if r else None
    except Exception as e:
        _trip(e)
        return None


def mark_deleted(no: str, by: str, requested_by: str, reason: str, via: str = "database") -> dict:
    """MARK a sauda deleted -- the row stays, with when / by / who asked /
    why. It disappears from reports, slips and lookups. Raises on error."""
    if not _ok():
        raise RuntimeError("SQL Server not reachable")
    by, requested_by, reason = (str(by or "").strip(), str(requested_by or "").strip(),
                                str(reason or "").strip())
    if not (by and requested_by and reason):
        raise ValueError("Your name, who asked and the reason are all required.")
    now = datetime.now().isoformat(timespec="seconds")
    c = _conn(config.SAUDA_DB_NAME)
    cur = c.cursor()
    cur.execute("""
UPDATE dbo.sauda_sheets
SET is_deleted=1, deleted_at=%s, deleted_by=%s, delete_requested_by=%s,
    delete_reason=%s, updated_at=%s
WHERE sauda_no=%s AND ISNULL(is_deleted,0)=0""",
                (now, by[:120], requested_by[:120], reason[:400], now, str(no)))
    n = cur.rowcount
    c.close()
    if n:
        _DEL_CACHE["at"] = 0
        log_event("sauda_deleted", {"by": by, "actor_name": by, "actor_role": via, "via": via,
                                    "sauda_no": str(no), "outcome": "marked",
                                    "requested_by": requested_by, "reason": reason, "ts": now})
    return {"marked": n}


def restore(no: str, by: str, reason: str) -> dict:
    """Undo the delete mark of a sauda NUMBER (its most recently deleted
    record) -- refused while an active record of that number exists."""
    r = restore_many([no], by, reason)
    return {"restored": len(r["restored"]), "blocked": r["blocked"]}


def list_saudas(day_from: str, day_to: str, query: str = "", show: str = "all",
                limit: int = 5000) -> list:
    """For the Database / Audit apps: saudas in a date range with every
    flag. show = active | deleted | all.
    While SQL is down: the saudas held in the Neon standby (rows carry
    standby=True) -- raises only when neither can be reached."""
    if not _ok():
        nb = _nb()
        if not nb:
            raise RuntimeError("SQL Server not reachable")
        if show == "deleted":
            return []                       # Neon holds only new, active saudas
        q = str(query or "").strip().upper()
        q0 = re.sub(r"\D", "", q)
        by_no = bool(q0 and len(q0) >= 6 and q0 == q)
        out = []
        for r in _standby_rows(day_from=None if by_no else day_from,
                               day_to=None if by_no else day_to, strict=True):
            if q and not any(q in str(r.get(k) or "").upper() for k in
                             ("sauda_no", "broker_name", "broker_code", "mukam", "grade")):
                continue
            out.append(r)
        out.sort(key=lambda r: (str(r.get("day") or ""), str(r.get("created_at") or "")), reverse=True)
        return out[:int(limit)]
    # every row that carries a sauda number: WhatsApp bookings / typed-in
    # slips / imports (uid sauda-...) AND older photographed-sheet records
    where = ["(uid LIKE %s OR sauda_no IS NOT NULL)"]
    args = ["sauda-%"]
    q0 = re.sub(r"\D", "", str(query or ""))
    if not (q0 and len(q0) >= 6 and q0 == str(query or "").strip()):
        where.append("day BETWEEN %s AND %s")      # a sauda NUMBER is found on any date
        args += [day_from, day_to]
    if show == "active":
        where.append("ISNULL(is_deleted,0)=0")
    elif show == "deleted":
        where.append("ISNULL(is_deleted,0)=1")
    q = str(query or "").strip()
    if q:
        where.append("(sauda_no LIKE %s OR UPPER(broker_name) LIKE UPPER(%s) "
                     "OR broker_code LIKE %s OR UPPER(mukam) LIKE UPPER(%s) "
                     "OR UPPER(grade) LIKE UPPER(%s))")
        args += [f"%{q}%"] * 5
    c = _conn(config.SAUDA_DB_NAME)
    cur = c.cursor(as_dict=True)
    cur.execute(f"""
SELECT TOP {int(limit)} uid, day, sauda_no, broker_name, broker_code, price_basis,
       total_qty_qtl, total_lorries, mukam, area_code, grade, premium,
       delivery_text, created_at, updated_at, chat, summary_json,
       ISNULL(is_deleted,0) AS is_deleted, deleted_at, deleted_by,
       delete_requested_by, delete_reason, restored_at, restored_by,
       ISNULL(source, CASE WHEN uid LIKE %s THEN 'bot' ELSE 'sheet' END) AS source,
       entered_by,
       CASE WHEN slip_image IS NULL THEN 0 ELSE 1 END AS has_image
FROM dbo.sauda_sheets WHERE {' AND '.join(where)}
ORDER BY day DESC, created_at DESC""", tuple(["sauda-%"] + args))
    out = []
    for r in cur.fetchall():
        r = dict(r)
        try:
            r["summary"] = json.loads(r.pop("summary_json") or "{}")
        except Exception:
            r["summary"] = {}
        out.append(r)
    c.close()
    return out


def sauda_summary(fields: dict) -> dict:
    """The stored shape of a sauda (same as a WhatsApp booking writes)."""
    f = fields
    qty = float(f.get("qty_qtl") or 0)
    lorries = int(float(f.get("lorries") or 0))
    return {
        "sauda_no": str(f.get("sauda_no") or "").strip(),
        "broker_name": f.get("broker_name"), "broker_code": f.get("broker_code"),
        "broker_text": f.get("broker_name"), "date": f.get("date"),
        "price_basis": f.get("price"), "qty_qtl": qty, "lorries": lorries,
        "mukam": f.get("mukam"), "area_code": f.get("area_code"),
        "grade": f.get("grade"), "premium": f.get("premium"),
        "material_code": f.get("material_code") or "",
        "delivery_date": f.get("delivery_date") or "",
        "created_at": f.get("booked_at"), "booked_at": f.get("booked_at"),
        "booked_by": f.get("booked_by") or "", "booked_by_name": f.get("booked_by") or "",
        "broker_date": f.get("broker_date") or "", "request_no": "", "requested_by": "",
        "row_count": 1, "total_lorries": lorries, "total_qty_qtl": qty,
        "rows": [{"sl": 1, "broker_name": f.get("broker_name"),
                  "broker_code": f.get("broker_code"), "lorries": lorries,
                  "quantity_qtl": qty, "area_name": f.get("mukam"),
                  "area_code": f.get("area_code"), "grade": f.get("grade"),
                  "material_code": f.get("material_code") or "",
                  "sauda_no": str(f.get("sauda_no") or "").strip()}],
    }


import threading as _threading
_ADD_LOCK = _threading.Lock()      # one entry at a time: a double click can never make two


def purge(uids: list, by: str, asked_by: str, reason: str) -> dict:
    """PERMANENTLY delete records (by uid). A copy of each row, with who /
    when / why, goes to dbo.sauda_purged first; then the row is removed from
    dbo.sauda_sheets. The uid and number stay blocked, so a PC's local file,
    the 2-minute sync or a fresh install can never bring it back."""
    if not _ok():
        raise RuntimeError("SQL Server not reachable")
    done, failed = [], []
    now = datetime.now()
    c = _conn(config.SAUDA_DB_NAME)
    try:
        cur = c.cursor(as_dict=True)
        for uid in uids:
            try:
                cur.execute("SELECT * FROM dbo.sauda_sheets WHERE uid=%s", (uid,))
                r = cur.fetchone()
                if not r:
                    failed.append(f"{uid}: not found")
                    continue
                row = {k: (v.isoformat() if hasattr(v, "isoformat") else
                           (None if isinstance(v, (bytes, bytearray)) else v)) for k, v in r.items()}
                cur.execute("""
IF NOT EXISTS (SELECT 1 FROM dbo.sauda_purged WHERE uid=%s)
INSERT INTO dbo.sauda_purged (uid, sauda_no, purged_at, purged_by, asked_by, reason, row_json)
VALUES (%s,%s,%s,%s,%s,%s,%s)""", (uid, uid, str(r.get("sauda_no") or "")[:20], now,
                                    str(by or "")[:120], str(asked_by or "")[:120],
                                    str(reason or "")[:400], json.dumps(row, default=str)))
                cur.execute("DELETE FROM dbo.sauda_sheets WHERE uid=%s", (uid,))
                done.append({"uid": uid, "sauda_no": r.get("sauda_no"), "broker": r.get("broker_name")})
            except Exception as e:
                failed.append(f"{uid}: {str(e)[:120]}")
    finally:
        c.close()
    if done:
        log_event("sauda_purged", {"by": by, "actor_name": by, "asked_by": asked_by, "reason": reason,
                                   "saudas": [d["sauda_no"] for d in done], "records": len(done)})
        _DEL_CACHE["at"] = 0.0
    return {"purged": done, "failed": failed}


def is_purged_uid(uid: str) -> bool:
    _del_refresh()
    return str(uid) in _DEL_CACHE.get("purged", set())


def find_duplicates() -> list:
    """Sauda numbers that have MORE THAN ONE active record (should be one)."""
    if not _ok():
        raise RuntimeError("SQL Server not reachable")
    c = _conn(config.SAUDA_DB_NAME)
    try:
        cur = c.cursor(as_dict=True)
        cur.execute("""
SELECT uid, sauda_no, day, broker_name, total_qty_qtl, updated_at, source
FROM dbo.sauda_sheets
WHERE ISNULL(is_deleted,0)=0 AND sauda_no IS NOT NULL AND LTRIM(RTRIM(sauda_no)) <> ''
  AND sauda_no IN (SELECT sauda_no FROM dbo.sauda_sheets
                   WHERE ISNULL(is_deleted,0)=0 AND sauda_no IS NOT NULL
                   GROUP BY sauda_no HAVING COUNT(*) > 1)
ORDER BY sauda_no, updated_at DESC""")
        groups: dict = {}
        for r in cur.fetchall():
            groups.setdefault(str(r["sauda_no"]).strip(), []).append(dict(r))
        return [{"sauda_no": k, "rows": v} for k, v in groups.items() if len(v) > 1]
    finally:
        c.close()


def fix_duplicates(by: str) -> int:
    """Keep the NEWEST active record of each sauda number; the extra ones are
    MARKED deleted (reason: duplicate record) -- nothing is erased."""
    dups = find_duplicates()
    if not dups:
        return 0
    now = datetime.now()
    n = 0
    c = _conn(config.SAUDA_DB_NAME)
    try:
        cur = c.cursor()
        for g in dups:
            for r in g["rows"][1:]:                 # rows[0] is the newest: kept
                cur.execute("""
UPDATE dbo.sauda_sheets SET is_deleted=1, deleted_at=%s, deleted_by=%s,
       delete_requested_by=%s, delete_reason=%s, updated_at=%s
WHERE uid=%s AND ISNULL(is_deleted,0)=0""",
                            (now, str(by or "")[:120], str(by or "")[:120],
                             "duplicate record (same sauda number twice) -- the newest is kept",
                             now.isoformat(timespec="seconds"), r["uid"]))
                n += cur.rowcount or 0
        c.commit()
    finally:
        c.close()
    if n:
        log_event("duplicates_fixed", {"by": by, "actor_name": by, "records": n,
                                       "saudas": [g["sauda_no"] for g in dups]})
        _DEL_CACHE["at"] = 0.0
    return n


def add_sauda(fields: dict, source: str, entered_by: str,
              image: bytes | None = None, mime: str | None = None,
              overwrite: bool = False, note: dict | None = None) -> str:
    """Enter ONE sauda (an old slip typed in, or an imported one). It then
    behaves exactly like a WhatsApp booking: in reports, slips, lookups.
    ONE ACTIVE RECORD PER SAUDA NUMBER: refused while an active record of the
    number exists (unless overwrite=True, which updates that active one).
    Records marked deleted stay deleted and do not block: the new one is
    saved as a separate record. Returns 'added' / 'exists' / 'updated'."""
    with _ADD_LOCK:
        return _add_sauda(fields, source, entered_by, image, mime, overwrite, note)


def add_deleted(fields: dict, source: str, entered_by: str, reason: str,
                image: bytes | None = None, mime: str | None = None, note: dict | None = None) -> str:
    """Keep the RECORD of a sauda that was deleted / cancelled (e.g. its slip):
    saved and at once marked deleted -- never counted in totals, reports or
    slips, but listed in the Deleted log with its slip picture.
      "added"  -- recorded as deleted
      "exists" -- this number is already recorded as deleted (nothing changed)
      "active" -- this number is ACTIVE in the database: use 'Mark as deleted'"""
    no = str(fields.get("sauda_no") or "").strip()
    if not no:
        raise ValueError("Sauda number is required.")
    with _ADD_LOCK:
        if find_existing(no, active_only=True):
            return "active"
        full = get_full(no)
        if full and full.get("is_deleted"):
            return "exists"
        r = _add_sauda(fields, source, entered_by, image, mime, False,
                       dict(note or {}, action="record of a DELETED sauda (slip)"))
        if r != "added":
            return r
        m = mark_deleted(no, by=f"{entered_by} (deleted slip)", requested_by=entered_by,
                         reason=(reason or "recorded from the slip of a deleted sauda")[:400],
                         via="deleted slip")
        return "added" if m.get("marked") else "error"


def _add_sauda(fields, source, entered_by, image, mime, overwrite, note):
    if not _ok():
        raise RuntimeError("SQL Server not reachable")
    no = str(fields.get("sauda_no") or "").strip()
    if not no:
        raise ValueError("Sauda number is required.")
    ex = get_full(no)                          # the ACTIVE record first, if any
    deleted_exists = bool(ex and ex.get("is_deleted"))
    if deleted_exists:
        ex = None                              # only deleted ones: they STAY deleted
    if ex and not overwrite:
        return "exists"
    if not ex and find_existing(no, active_only=True):   # active inside an older sheet
        return "exists"
    summary = sauda_summary(fields)
    booked = str(fields.get("booked_at") or "")
    day = booked[:10] if len(booked) >= 10 else date.today().isoformat()
    now = datetime.now().isoformat(timespec="seconds")
    if ex:
        uid = ex["uid"]                        # overwrite=True: the active record
    elif deleted_exists or find_existing(no):
        # a deleted record keeps its own key -- the new one is a separate record
        uid = f"sauda-{no}~{datetime.now():%Y%m%d%H%M%S}"
    else:
        uid = f"sauda-{no}"
    if is_purged_uid(uid):                     # that record was deleted permanently: new key
        uid = f"sauda-{no}~{datetime.now():%Y%m%d%H%M%S}"
    trail = [{"ts": now, "action": f"entered via {source}", "by": entered_by}]
    if note:
        trail.append({"ts": now, **note})
    if not upsert_sheet(uid, entered_by, summary, "confirmed", trail,
                        booked or now, now, day=day):
        raise RuntimeError("Could not write to SQL Server")
    c = _conn(config.SAUDA_DB_NAME)
    cur = c.cursor()
    cur.execute("UPDATE dbo.sauda_sheets SET source=%s, entered_by=%s WHERE uid=%s",
                (source[:20], str(entered_by or "")[:120], uid))
    if image:
        # bytearray: pymssql sends plain bytes as TEXT, which a VARBINARY refuses
        cur.execute("UPDATE dbo.sauda_sheets SET slip_image=%s, slip_mime=%s WHERE uid=%s",
                    (bytearray(image), (mime or "image/png")[:40], uid))
    c.close()
    log_event(f"sauda_{source}", {"by": entered_by, "actor_name": entered_by,
                                  "actor_role": "database", "sauda_no": no,
                                  "outcome": "added" if not ex else "updated", "ts": now})
    return "updated" if ex else "added"


_REQ_SYNCED: dict = {}


def sync_requests(items: list, standby: bool = True) -> int:
    """Copy the bot's WhatsApp requests into SQL (newest copy wins), so a
    rebuilt or moved app still knows every booked / denied / expired one.
    While SQL is down they are ALSO put in the Neon standby."""
    n = _sync_requests_sql(items)
    if items and standby and _sql_down():
        nb = _nb()
        if nb:
            nb.put_requests(items)
    return n


def _sync_requests_sql(items: list) -> int:
    if not items or not _ok():
        return 0
    n = 0
    try:
        c = _conn(config.SAUDA_DB_NAME)
        cur = c.cursor()
        now = datetime.now().isoformat(timespec="seconds")

        ts = _ts
        for r in items:
            if not isinstance(r, dict) or r.get("no") in (None, ""):
                continue
            key = f"{r.get('day')}#{r.get('no')}"[:40]
            sig = (r.get("status"), str(r.get("decided_at") or ""), str(r.get("sauda_no") or ""))
            if _REQ_SYNCED.get(key) == sig:
                continue                       # unchanged since the last copy
            s0 = r.get("sauda") or {}
            if not isinstance(s0, dict):
                s0 = {}
            try:
                cur.execute("""
MERGE dbo.sauda_requests AS t USING (SELECT %s AS k) AS s ON t.req_key = s.k
WHEN MATCHED THEN UPDATE SET status=%s, decided_at=%s, decided_by=%s, sauda_no=%s,
    item_json=%s, synced_at=%s
WHEN NOT MATCHED THEN INSERT (req_key, day, req_no, status, received_at, decided_at,
    broker_name, requested_by, decided_by, sauda_no, item_json, synced_at)
    VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s);""",
                        (key, _cut(r.get("status"), 20), ts(r.get("decided_at")),
                         str(r.get("decided_by") or "")[:120], str(r.get("sauda_no") or "")[:20] or None,
                         json.dumps(r, ensure_ascii=False, default=str), now,
                         key, _day_ok(r.get("day")),
                         _int(r.get("no")),
                         _cut(r.get("status"), 20), ts(r.get("received_at")), ts(r.get("decided_at")),
                         str(s0.get("broker_name") or s0.get("broker_text") or r.get("broker") or "")[:120],
                         str(r.get("requester") or r.get("from_name") or r.get("by") or "")[:120],
                         str(r.get("decided_by") or "")[:120],
                         str(r.get("sauda_no") or "")[:20] or None,
                         json.dumps(r, ensure_ascii=False, default=str), now))
            except Exception as e:
                _fail(e, f"request {key}")
                if not _available():
                    break                      # SQL went away: the rest next round
                _REQ_SYNCED[key] = sig         # refused as it is: retried when it changes
                continue                       # the others go on
            _REQ_SYNCED[key] = sig
            n += 1
        c.close()
    except Exception as e:
        _trip(e)
    return n


def load_requests(day_from: str, day_to: str) -> list | None:
    """The bot's requests received in the range, from SQL (None if down)."""
    if not _ok():
        return None
    try:
        c = _conn(config.SAUDA_DB_NAME)
        cur = c.cursor()
        cur.execute("SELECT item_json FROM dbo.sauda_requests "
                    "WHERE day BETWEEN DATEADD(day,-2,%s) AND DATEADD(day,2,%s)",
                    (day_from, day_to))
        out = []
        for (j,) in cur.fetchall():
            try:
                out.append(json.loads(j))
            except Exception:
                continue
        c.close()
        return out
    except Exception as e:
        _trip(e)
        return None


# =========================================================================
# MANY AT ONCE: mark deleted / restore a whole selection with ONE reason,
# in ONE connection (a few hundred saudas take seconds, not minutes).
# =========================================================================
def _chunks(xs, n=200):
    for i in range(0, len(xs), n):
        yield xs[i:i + n]


def _events_batch(cur, kind: str, by: str, nos: list, outcome: str, extra: dict,
                  ts: str) -> None:
    detail = json.dumps(extra, ensure_ascii=False, default=str)
    cur.executemany("""
INSERT INTO dbo.sauda_events
    (ts, day, kind, by_user, file_name, delivered, failed, stats_json,
     actor_id, actor_name, actor_role, sauda_no, outcome, duration_ms, detail_json)
VALUES (%s, %s, %s, %s, '', '', '', '{}', %s, %s, 'database', %s, %s, NULL, %s)""",
                    [(ts, ts[:10], kind, by[:80], by[:80], by[:120], str(no)[:20], outcome, detail)
                     for no in nos])


def mark_deleted_many(nos: list, by: str, requested_by: str, reason: str) -> dict:
    """MARK every sauda in `nos` deleted with the SAME who / who asked / why.
    Already-deleted ones are left as they are. Returns {marked: [...],
    skipped: [...]}. Raises on error (nothing half-done is hidden: the
    marked list is exactly what SQL changed)."""
    if not _ok():
        raise RuntimeError("SQL Server not reachable")
    by, requested_by, reason = (str(by or "").strip(), str(requested_by or "").strip(),
                                str(reason or "").strip())
    if not (by and requested_by and reason):
        raise ValueError("Your name, who asked and the reason are all required.")
    nos = list(dict.fromkeys(str(n).strip() for n in nos if str(n or "").strip()))
    if not nos:
        return {"marked": [], "skipped": []}
    now = datetime.now().isoformat(timespec="seconds")
    marked = []
    c = _conn(config.SAUDA_DB_NAME)
    try:
        cur = c.cursor()
        for part in _chunks(nos):
            ph = ", ".join(["%s"] * len(part))
            cur.execute(f"""
UPDATE dbo.sauda_sheets
SET is_deleted=1, deleted_at=%s, deleted_by=%s, delete_requested_by=%s,
    delete_reason=%s, updated_at=%s
OUTPUT inserted.sauda_no
WHERE sauda_no IN ({ph}) AND ISNULL(is_deleted,0)=0""",
                        (now, by[:120], requested_by[:120], reason[:400], now, *part))
            got = [str(r[0]) for r in cur.fetchall()]
            marked += got
            if got:
                _events_batch(cur, "sauda_deleted", by, got, "marked",
                              {"requested_by": requested_by, "reason": reason,
                               "batch": len(nos)}, now)
    finally:
        c.close()
    _DEL_CACHE["at"] = 0
    return {"marked": marked, "skipped": [n for n in nos if n not in set(marked)]}


def restore_uids(uids: list, by: str, reason: str) -> dict:
    """Undo the delete mark of these exact records. ONE active record per
    sauda number: a record whose number already has an active one is NOT
    restored (mark that one deleted first); of two chosen records with the
    same number only the first is restored.
    Returns {restored: [no...], blocked: [(no, why)...]}."""
    if not _ok():
        raise RuntimeError("SQL Server not reachable")
    by, reason = str(by or "").strip(), str(reason or "").strip()
    if not (by and reason):
        raise ValueError("Your name and the reason are required.")
    now = datetime.now().isoformat(timespec="seconds")
    done, blocked = [], []
    c = _conn(config.SAUDA_DB_NAME)
    try:
        cur = c.cursor()
        for uid in dict.fromkeys(str(u) for u in uids if u):
            cur.execute("SELECT sauda_no, ISNULL(is_deleted,0) FROM dbo.sauda_sheets "
                        "WHERE uid=%s", (uid,))
            r = cur.fetchone()
            if not r:
                blocked.append((uid, "not found"))
                continue
            no, dele = str(r[0] or ""), r[1]
            if not dele:
                blocked.append((no, "already active"))
                continue
            if no:
                cur.execute("SELECT TOP 1 uid FROM dbo.sauda_sheets WHERE sauda_no=%s "
                            "AND ISNULL(is_deleted,0)=0", (no,))
                if cur.fetchone():
                    blocked.append((no, "an ACTIVE sauda with this number exists -- "
                                        "mark that one deleted first"))
                    continue
            cur.execute("""
UPDATE dbo.sauda_sheets SET is_deleted=0, restored_at=%s, restored_by=%s, updated_at=%s
WHERE uid=%s AND ISNULL(is_deleted,0)=1""", (now, by[:120], now, uid))
            if cur.rowcount:
                done.append(no)
                _events_batch(cur, "sauda_restored", by, [no], "restored",
                              {"reason": reason, "uid": uid}, now)
    finally:
        c.close()
    _DEL_CACHE["at"] = 0
    return {"restored": done, "blocked": blocked}


def restore_many(nos: list, by: str, reason: str) -> dict:
    """Restore sauda NUMBERS (each one's most recently deleted record);
    numbers that already have an active record are refused."""
    if not _ok():
        raise RuntimeError("SQL Server not reachable")
    nos = list(dict.fromkeys(str(n).strip() for n in nos if str(n or "").strip()))
    uids = []
    c = _conn(config.SAUDA_DB_NAME)
    try:
        cur = c.cursor()
        for no in nos:
            cur.execute("SELECT TOP 1 uid FROM dbo.sauda_sheets WHERE sauda_no=%s AND "
                        "ISNULL(is_deleted,0)=1 ORDER BY deleted_at DESC", (no,))
            r = cur.fetchone()
            if r:
                uids.append(str(r[0]))
    finally:
        c.close()
    r = restore_uids(uids, by, reason)
    got = set(r["restored"])
    return {"restored": r["restored"], "skipped": [n for n in nos if n not in got],
            "blocked": r["blocked"]}


# =========================================================================
# HEALTH: is everything really in SQL?
# =========================================================================
def db_check() -> dict:
    """Counts and the newest write per table -- shown by the apps so the
    operator can SEE that the data is in the central database."""
    if not _ok():
        raise RuntimeError("SQL Server not reachable")
    c = _conn(config.SAUDA_DB_NAME)
    try:
        cur = c.cursor()
        out = {"server": f"{config.SAUDA_DB_SERVER},{config.SAUDA_DB_PORT}",
               "database": config.SAUDA_DB_NAME}
        cur.execute("""SELECT COUNT(*), SUM(CASE WHEN ISNULL(is_deleted,0)=1 THEN 1 ELSE 0 END),
                              MAX(updated_at) FROM dbo.sauda_sheets WHERE uid LIKE %s""", ("sauda-%",))
        n, d, last = cur.fetchone()
        out.update(saudas=int(n or 0), deleted=int(d or 0), last_sauda=str(last or ""))
        cur.execute("SELECT COUNT(*), MAX(synced_at) FROM dbo.sauda_requests")
        n, last = cur.fetchone()
        out.update(requests=int(n or 0), last_request=str(last or ""))
        cur.execute("SELECT COUNT(*), MAX(ts) FROM dbo.sauda_events")
        n, last = cur.fetchone()
        out.update(events=int(n or 0), last_event=str(last or ""))
        cur.execute("SELECT instance, COUNT(*), MAX(updated_at) FROM dbo.saudasetu_state "
                    "GROUP BY instance")
        out["state"] = {str(r[0]): {"files": int(r[1]), "last": str(r[2] or "")}
                        for r in cur.fetchall()}
        return out
    finally:
        c.close()


# =========================================================================
# STATE MIRROR: the app's own working files, kept in SQL as well
# =========================================================================
def state_put(instance: str, name: str, body: bytes, updated_at: str | None = None,
              standby: bool = True) -> bool:
    ok = _state_put_sql(instance, name, body, updated_at)
    if not ok and standby and _sql_down():
        nb = _nb()
        if nb:
            nb.put_state(instance, name, body)
    return ok


def _state_put_sql(instance: str, name: str, body: bytes, updated_at: str | None = None) -> bool:
    if not _ok():
        return False
    import hashlib
    import socket
    try:
        c = _conn(config.SAUDA_DB_NAME)
        cur = c.cursor()
        now = _ts(updated_at) or datetime.now().isoformat(timespec="seconds")
        sha = hashlib.sha1(body).hexdigest()
        cur.execute("""
MERGE dbo.saudasetu_state AS t
USING (SELECT %s AS i, %s AS n) AS s ON t.instance = s.i AND t.name = s.n
WHEN MATCHED THEN UPDATE SET body=%s, size_bytes=%s, sha1=%s, updated_at=%s, host=%s
WHEN NOT MATCHED THEN INSERT (instance, name, body, size_bytes, sha1, updated_at, host)
    VALUES (%s, %s, %s, %s, %s, %s, %s);""",
                    (instance[:40], name[:200], bytearray(body), len(body), sha, now,
                     socket.gethostname()[:80],
                     instance[:40], name[:200], bytearray(body), len(body), sha, now,
                     socket.gethostname()[:80]))
        c.close()
        return True
    except Exception as e:
        _trip(e)
        return False


def state_get(instance: str, name: str) -> bytes | None:
    if not _ok():
        nb = _nb()
        if nb and nb.available():
            try:
                return nb.state_get(instance, name)
            except Exception:
                return None
        return None
    try:
        c = _conn(config.SAUDA_DB_NAME)
        cur = c.cursor()
        cur.execute("SELECT body FROM dbo.saudasetu_state WHERE instance=%s AND name=%s",
                    (instance[:40], name[:200]))
        r = cur.fetchone()
        c.close()
        return bytes(r[0]) if r and r[0] is not None else None
    except Exception as e:
        _trip(e)
        return None


def find_existing(no: str, active_only: bool = False) -> list:
    """Every stored row that already holds this sauda number -- as its own
    sauda OR inside an older photographed sheet -- with where it came from.
    [] = not in the database. Raises when SQL is unreachable."""
    no = re.sub(r"\D", "", str(no or ""))
    if not no:
        return []
    if not _ok():
        raise RuntimeError("SQL Server not reachable")
    c = _conn(config.SAUDA_DB_NAME)
    try:
        cur = c.cursor(as_dict=True)
        cur.execute("""
SELECT TOP 5 uid, day, sauda_no, sauda_nos, broker_name, total_qty_qtl,
       ISNULL(is_deleted,0) AS is_deleted, created_at,
       ISNULL(source, CASE WHEN uid LIKE %s THEN 'bot' ELSE 'sheet' END) AS source
FROM dbo.sauda_sheets
WHERE sauda_no = %s OR sauda_nos LIKE %s
ORDER BY ISNULL(is_deleted,0), updated_at DESC""", ("sauda-%", no, f"%{no}%"))
        rows = []
        for r in cur.fetchall():
            nos = re.findall(r"\d{10}", str(r.get("sauda_nos") or "")) + [str(r.get("sauda_no") or "")]
            if no in nos and not (active_only and r.get("is_deleted")):
                rows.append(dict(r))             # whole number, not a part of another
        return rows
    finally:
        c.close()


# =========================================================================
# DAILY CHECK: is every record this PC wrote really in SQL?
# =========================================================================
def existing_keys(kind: str, keys: list) -> set:
    """Which of these keys SQL already holds. kind: sauda (uid) | event
    (eid) | request (req_key). Raises when SQL is unreachable."""
    col = {"sauda": ("dbo.sauda_sheets", "uid"), "event": ("dbo.sauda_events", "eid"),
           "request": ("dbo.sauda_requests", "req_key")}[kind]
    keys = [str(k) for k in dict.fromkeys(keys) if k]
    if not keys:
        return set()
    if not _ok():
        raise RuntimeError("SQL Server not reachable")
    have = set()
    c = _conn(config.SAUDA_DB_NAME)
    try:
        cur = c.cursor()
        for i in range(0, len(keys), 500):
            part = keys[i:i + 500]
            cur.execute(f"SELECT {col[1]} FROM {col[0]} WHERE {col[1]} IN "
                        f"({', '.join(['%s'] * len(part))})", tuple(part))
            have |= {str(r[0]) for r in cur.fetchall()}
    finally:
        c.close()
    return have


# =========================================================================
# NEON STANDBY helpers (neon_standby.py): rows held there in this file's
# shapes, and what SQL already holds (so a copy back never goes over a
# newer record)
# =========================================================================
def _standby_rows(day_from=None, day_to=None, sauda_no=None, strict: bool = False) -> list:
    """Saudas held in Neon, shaped like list_saudas rows (standby=True).
    [] when Neon is not set up / not reachable (raises if strict)."""
    nb = _nb()
    if not nb or not (nb.available() or strict):
        return []
    try:
        got = nb.sheets(day_from, day_to, sauda_no)
    except Exception:
        if strict:
            raise RuntimeError("SQL Server not reachable, and the Neon backup neither")
        return []
    out = []
    for e in got:
        sm = e.get("summary") or {}
        f = _flatten(sm)
        if not f.get("sauda_no") and not str(e.get("uid") or "").startswith("sauda-"):
            continue
        out.append({
            "uid": e["uid"], "day": e.get("day"), "chat": e.get("chat") or "",
            "status": e.get("status") or "", "created_at": e.get("created_at") or "",
            "updated_at": e.get("updated_at") or "", "summary": sm, "audit": e.get("audit") or [],
            "sauda_no": f.get("sauda_no") or e.get("sauda_no") or "",
            "broker_name": f.get("broker_name"), "broker_code": f.get("broker_code"),
            "broker_text": f.get("broker_text"), "price_basis": f.get("price_basis"),
            "total_qty_qtl": f.get("total_qty_qtl"), "total_lorries": f.get("total_lorries"),
            "mukam": f.get("mukam"), "area_code": f.get("area_code"), "grade": f.get("grade"),
            "premium": f.get("premium"), "sheet_date": f.get("sheet_date"),
            "delivery_date": f.get("delivery_date"), "delivery_text": f.get("delivery_text"),
            "is_deleted": False, "deleted_at": None, "deleted_by": None,
            "delete_requested_by": None, "delete_reason": None,
            "restored_at": None, "restored_by": None,
            "source": "bot", "entered_by": sm.get("booked_by_name") or sm.get("booked_by") or "",
            "slip_mime": None, "has_image": 0,
            "standby": True, "standby_host": e.get("host") or ""})
    out.sort(key=lambda r: str(r.get("updated_at") or ""), reverse=True)
    return out


def sql_updated_at(uids: list) -> dict:
    """uid -> updated_at for the uids SQL holds. Raises when SQL is down."""
    uids = [str(u) for u in dict.fromkeys(uids) if u]
    if not uids:
        return {}
    if not _ok():
        raise RuntimeError("SQL Server not reachable")
    out = {}
    c = _conn(config.SAUDA_DB_NAME)
    try:
        cur = c.cursor()
        for i in range(0, len(uids), 500):
            part = uids[i:i + 500]
            cur.execute(f"SELECT uid, updated_at FROM dbo.sauda_sheets WHERE uid IN "
                        f"({', '.join(['%s'] * len(part))})", tuple(part))
            out.update({str(r[0]): r[1] for r in cur.fetchall()})
    finally:
        c.close()
    return out


def request_status(keys: list) -> dict:
    """req_key -> status for the requests SQL holds. Raises when SQL is down."""
    keys = [str(k) for k in dict.fromkeys(keys) if k]
    if not keys:
        return {}
    if not _ok():
        raise RuntimeError("SQL Server not reachable")
    out = {}
    c = _conn(config.SAUDA_DB_NAME)
    try:
        cur = c.cursor()
        for i in range(0, len(keys), 500):
            part = keys[i:i + 500]
            cur.execute(f"SELECT req_key, status FROM dbo.sauda_requests WHERE req_key IN "
                        f"({', '.join(['%s'] * len(part))})", tuple(part))
            out.update({str(r[0]): (r[1] or "") for r in cur.fetchall()})
    finally:
        c.close()
    return out


def state_updated(pairs: list) -> dict:
    """(instance, name) -> updated_at for the files SQL holds. Raises when SQL is down."""
    pairs = list(dict.fromkeys((str(i)[:40], str(n)[:200]) for i, n in pairs))
    if not pairs:
        return {}
    if not _ok():
        raise RuntimeError("SQL Server not reachable")
    out = {}
    c = _conn(config.SAUDA_DB_NAME)
    try:
        cur = c.cursor()
        for inst in sorted({i for i, _ in pairs}):
            names = [n for i, n in pairs if i == inst]
            for k in range(0, len(names), 500):
                part = names[k:k + 500]
                cur.execute(f"SELECT name, updated_at FROM dbo.saudasetu_state WHERE instance=%s "
                            f"AND name IN ({', '.join(['%s'] * len(part))})", (inst, *part))
                out.update({(inst, str(r[0])): r[1] for r in cur.fetchall()})
    finally:
        c.close()
    return out


def forget_request_sync(keys) -> None:
    """Make sync_requests copy these requests again."""
    for k in keys:
        _REQ_SYNCED.pop(k, None)
