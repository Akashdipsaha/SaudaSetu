"""Neon (PostgreSQL in the cloud) -- STANDBY for the central SQL Server.

WHEN IT IS USED
    Only while SQL Server is down / not reachable. Every record that cannot
    reach SQL (a sauda, an event, a WhatsApp request, an app working file)
    is ALSO written here, so it is safe outside this PC and visible to the
    Database app on any machine. The local data files stay as a third copy.

WHEN SQL IS BACK
    sync_to_sql() copies every Neon record into SQL (never over a NEWER
    record already in SQL), checks each one is really in SQL, and only then
    deletes it from Neon. Neon is empty again when everything is in SQL.

COST
    Neon is NOT polled all the time (that would keep the free-plan compute
    awake 24x7). It is touched only when SQL is down, when this program
    has put something there, at start-up, and every few hours as a check.

    .env:  NEON_URL=postgresql://user:password@ep-....neon.tech/neondb?sslmode=require
           NEON_ENABLED=1        (0 = never use Neon)
"""
from __future__ import annotations

import json
import os
import queue
import socket
import ssl
import threading
import time
from datetime import datetime
from urllib.parse import parse_qs, unquote, urlparse

import config

def _clean_url(u: str) -> str:
    """What people paste: the bare string, the whole psql command, with
    quotes or spaces around it -- all become the bare postgresql:// string."""
    t = str(u or "").strip()
    if t.lower().startswith("psql"):
        t = t[4:].strip()
    t = t.strip().strip('"').strip("'").strip()
    return t


URL = _clean_url(getattr(config, "NEON_URL", "") or os.getenv("NEON_URL", "") or "")
ENABLED = str(getattr(config, "NEON_ENABLED", os.getenv("NEON_ENABLED", "1"))).strip().lower() \
    not in ("0", "false", "no", "off")
_VERIFY = os.getenv("NEON_SSL_VERIFY", "1").strip().lower() not in ("0", "false", "no", "off")
HOST = socket.gethostname()[:80]
_LOCK_ID = 77123401                  # one sync at a time, across every PC

LAST = {"error": "", "at": "", "ok_at": "", "synced_at": "", "copied": 0, "removed": 0}
_DOWN_UNTIL = 0.0
_SCHEMA = False
_SCHEMA_LOCK = threading.Lock()
_SYNC_LOCK = threading.Lock()
WROTE = {"since_sync": False}        # this program put something in Neon since the last sync
_REQ_SIG: dict = {}                  # request key -> what was last put in Neon


def configured() -> bool:
    return bool(ENABLED and URL)


def setting_text() -> str:
    """How it is set in .env, in words (for the apps)."""
    if not URL:
        return "not set up (NEON_URL is blank in .env)"
    if not ENABLED:
        return "switched OFF (NEON_ENABLED=0 in .env)"
    return "on"


def available() -> bool:
    return configured() and time.time() >= _DOWN_UNTIL


def where() -> str:
    """The Neon host for messages (no user name, no password)."""
    try:
        return _params()["host"]
    except Exception:
        return "?"


def _params() -> dict:
    u = urlparse(URL)
    if u.scheme not in ("postgres", "postgresql"):
        raise ValueError("NEON_URL must start with postgresql://")
    host = (u.hostname or "").strip()
    if not host:
        raise ValueError("NEON_URL has no host")
    # the "-pooler" address and the direct address reach the same database;
    # the direct one needs no prepared-statement support from the pooler
    host = host.replace("-pooler.", ".")
    q = parse_qs(u.query)
    return {"host": host, "port": int(u.port or 5432),
            "user": unquote(u.username or ""), "password": unquote(u.password or ""),
            "database": (u.path or "/").lstrip("/") or "neondb",
            "sslmode": (q.get("sslmode") or ["require"])[0].lower()}


def _ssl_ctx(mode: str):
    if mode == "disable":
        return None
    ctx = ssl.create_default_context()
    try:
        import certifi                # the same root list the SAP calls use
        ctx.load_verify_locations(certifi.where())
    except Exception:
        pass
    if not _VERIFY:
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE
    return ctx


def _conn():
    import pg8000.dbapi
    p = _params()
    c = pg8000.dbapi.connect(user=p["user"], password=p["password"], host=p["host"],
                             port=p["port"], database=p["database"],
                             ssl_context=_ssl_ctx(p["sslmode"]), timeout=12,
                             application_name="SaudaSetu")
    c.autocommit = True
    return c


def _now() -> str:
    return datetime.now().isoformat(timespec="seconds")


def plain(e: Exception) -> str:
    """A Neon error in plain words (shown by 'status' and the Database app)."""
    t = f"{type(e).__name__}: {e}"
    low = t.lower()
    if "28p01" in low or "password authentication failed" in low:
        return "wrong user name or password in NEON_URL -- copy it again from Neon (Connect)"
    if "3d000" in low or ("database" in low and "does not exist" in low):
        return "the database name in NEON_URL does not exist (should be neondb)"
    if "must start with postgresql" in low or "has no host" in low:
        return "NEON_URL is not a postgresql://... connection string"
    if "getaddrinfo" in low or "name or service not known" in low or "nodename" in low:
        return "Neon address not found -- check NEON_URL, or no internet on this PC"
    if "certificate" in low:
        return "secure (SSL) connection to Neon refused: " + t[:150]
    if "quota" in low or "exceeded" in low:
        return "Neon free-plan limit reached: " + t[:150]
    if "timeout" in low or "can't create a connection" in low or "refused" in low:
        return "Neon not reachable (internet / firewall?) -- " + t[:120]
    if "no module named" in low:
        return "the Neon driver (pg8000) is missing -- rebuild the app"
    return t[:300]


def _trip(e: Exception, what: str = "") -> None:
    global _DOWN_UNTIL
    LAST.update(error=plain(e), at=_now())
    _DOWN_UNTIL = time.time() + 60
    print(f"[neon] {what + ': ' if what else ''}{LAST['error']} -- retry in 60s", flush=True)


def _ok_mark() -> None:
    global _DOWN_UNTIL
    _DOWN_UNTIL = 0.0
    LAST["ok_at"] = _now()


_DDL = (
    """CREATE TABLE IF NOT EXISTS ss_sheets (
        uid          TEXT PRIMARY KEY,
        day          DATE,
        chat         TEXT,
        status       TEXT,
        created_at   TEXT,
        updated_at   TEXT,
        summary_json TEXT,
        audit_json   TEXT,
        sauda_no     TEXT,
        broker_name  TEXT,
        host         TEXT,
        stored_at    TIMESTAMPTZ DEFAULT now(),
        version      BIGINT NOT NULL DEFAULT 1)""",
    "CREATE INDEX IF NOT EXISTS ix_ss_sheets_no ON ss_sheets(sauda_no)",
    "CREATE INDEX IF NOT EXISTS ix_ss_sheets_day ON ss_sheets(day)",
    """CREATE TABLE IF NOT EXISTS ss_events (
        eid          TEXT PRIMARY KEY,
        kind         TEXT,
        day          DATE,
        ts           TEXT,
        payload_json TEXT,
        host         TEXT,
        stored_at    TIMESTAMPTZ DEFAULT now())""",
    """CREATE TABLE IF NOT EXISTS ss_requests (
        req_key      TEXT PRIMARY KEY,
        day          DATE,
        status       TEXT,
        item_json    TEXT,
        host         TEXT,
        stored_at    TIMESTAMPTZ DEFAULT now(),
        version      BIGINT NOT NULL DEFAULT 1)""",
    """CREATE TABLE IF NOT EXISTS ss_state (
        instance     TEXT NOT NULL,
        name         TEXT NOT NULL,
        body         BYTEA,
        updated_at   TEXT,
        host         TEXT,
        stored_at    TIMESTAMPTZ DEFAULT now(),
        version      BIGINT NOT NULL DEFAULT 1,
        PRIMARY KEY (instance, name))""",
)


def _schema(c) -> None:
    global _SCHEMA
    if _SCHEMA:
        return
    with _SCHEMA_LOCK:
        if _SCHEMA:
            return
        cur = c.cursor()
        for sql in _DDL:
            try:
                cur.execute(sql)
            except Exception as e:      # two PCs creating at once: the other one won
                if "already exists" not in str(e) and "duplicate" not in str(e).lower():
                    raise
        _SCHEMA = True


def _open():
    """A ready connection, or raises (and trips the circuit)."""
    try:
        c = _conn()
        _schema(c)
        _ok_mark()
        return c
    except Exception as e:
        _trip(e, "not reachable")
        raise


def _day(v) -> str | None:
    t = str(v or "").strip()[:10]
    try:
        return datetime.strptime(t, "%Y-%m-%d").date().isoformat()
    except ValueError:
        return None


# ------------------------------------------------------------------ writes
# Writes go through ONE background worker: a broker never waits for Neon,
# and a dead Neon never stalls the bot. Items that could not be written are
# kept and tried again (the local data file is the copy on this PC anyway).
_Q: "queue.Queue" = queue.Queue()
_RETRY: list = []                    # [(first_try_ts, fn, args)]
_WORKER = {"t": None, "busy": False}
_MAX_KEEP_S = 48 * 3600


def _start_worker() -> None:
    if _WORKER["t"] and _WORKER["t"].is_alive():
        return
    t = threading.Thread(target=_worker, name="neon-writer", daemon=True)
    _WORKER["t"] = t
    t.start()


def _worker() -> None:
    while True:
        try:
            item = _Q.get(timeout=30)
        except queue.Empty:
            item = None
        batch = []
        if item is not None:
            batch.append(item)
            while True:                       # everything queued, in one connection
                try:
                    batch.append(_Q.get_nowait())
                except queue.Empty:
                    break
        if _RETRY and time.time() >= _DOWN_UNTIL:
            batch = _RETRY[:] + batch
            _RETRY.clear()
        if not batch:
            continue
        _WORKER["busy"] = True
        try:
            _write_batch(batch)
        finally:
            _WORKER["busy"] = False


def _write_batch(batch) -> None:
    if True:
        if not available():
            _keep(batch)
            return
        try:
            c = _open()
        except Exception:
            _keep(batch)
            return
        try:
            for i, (t0, fn, args) in enumerate(batch):
                try:
                    fn(c, *args)
                    WROTE["since_sync"] = True
                except Exception as e:
                    if _conn_lost(e):
                        _trip(e, "write")
                        _keep(batch[i:])
                        break
                    print(f"[neon] a record was refused: {type(e).__name__}: {str(e)[:200]}", flush=True)
        finally:
            try:
                c.close()
            except Exception:
                pass


def _keep(items) -> None:
    now = time.time()
    for it in items:
        if now - it[0] < _MAX_KEEP_S:
            _RETRY.append(it)
    del _RETRY[:-20000]                    # bounded


def _conn_lost(e: Exception) -> bool:
    t = f"{type(e).__name__} {e}".lower()
    return any(w in t for w in ("network", "connection", "timed out", "timeout", "socket",
                                "broken pipe", "reset", "eof", "closed", "interfaceerror"))


def _enqueue(fn, *args) -> bool:
    if not configured():
        return False
    _start_worker()
    _Q.put((time.time(), fn, args))
    return True


def flush(timeout: float = 30.0) -> bool:
    """Wait until everything queued has been tried (tests / shutdown)."""
    end = time.time() + timeout
    while time.time() < end:
        if _Q.empty() and not _WORKER["busy"] and not (_RETRY and available()):
            return True
        time.sleep(0.2)
    return False


def waiting_here() -> int:
    """Records this program still has to put in Neon (Neon unreachable)."""
    return _Q.qsize() + len(_RETRY)


def _w_sheet(c, uid, chat, summary, status, audit, created_at, updated_at, day):
    s = summary if isinstance(summary, dict) else {}
    rows = [r for r in (s.get("rows") or []) if isinstance(r, dict)]
    nos = [str(r.get("sauda_no")) for r in rows if r.get("sauda_no")]
    no = str(s.get("sauda_no") or (nos[0] if len(nos) == 1 else "") or "")[:20] or None
    c.cursor().execute("""
INSERT INTO ss_sheets (uid, day, chat, status, created_at, updated_at, summary_json,
                       audit_json, sauda_no, broker_name, host, stored_at, version)
VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, now(), 1)
ON CONFLICT (uid) DO UPDATE SET
    day=EXCLUDED.day, chat=EXCLUDED.chat, status=EXCLUDED.status,
    created_at=EXCLUDED.created_at, updated_at=EXCLUDED.updated_at,
    summary_json=EXCLUDED.summary_json, audit_json=EXCLUDED.audit_json,
    sauda_no=EXCLUDED.sauda_no, broker_name=EXCLUDED.broker_name,
    host=EXCLUDED.host, stored_at=now(), version=ss_sheets.version + 1""",
        (str(uid)[:64], _day(day) or _day(created_at) or datetime.now().date().isoformat(),
         str(chat or "")[:80], str(status or "")[:32], str(created_at or ""), str(updated_at or ""),
         json.dumps(s, ensure_ascii=False, default=str),
         json.dumps(audit or [], ensure_ascii=False, default=str),
         no, str(s.get("broker_name") or s.get("broker_text") or "")[:120] or None, HOST))


def _w_event(c, kind, payload):
    p = dict(payload or {})
    c.cursor().execute("""
INSERT INTO ss_events (eid, kind, day, ts, payload_json, host, stored_at)
VALUES (%s, %s, %s, %s, %s, %s, now()) ON CONFLICT (eid) DO NOTHING""",
        (str(p["eid"])[:40], str(kind or "event")[:40],
         _day(p.get("ts")) or datetime.now().date().isoformat(), str(p.get("ts") or ""),
         json.dumps(p, ensure_ascii=False, default=str), HOST))


def _w_request(c, key, item):
    c.cursor().execute("""
INSERT INTO ss_requests (req_key, day, status, item_json, host, stored_at, version)
VALUES (%s, %s, %s, %s, %s, now(), 1)
ON CONFLICT (req_key) DO UPDATE SET day=EXCLUDED.day, status=EXCLUDED.status,
    item_json=EXCLUDED.item_json, host=EXCLUDED.host, stored_at=now(),
    version=ss_requests.version + 1""",
        (key, _day(item.get("day")), str(item.get("status") or "")[:20],
         json.dumps(item, ensure_ascii=False, default=str), HOST))


def _w_state(c, instance, name, body, updated_at):
    c.cursor().execute("""
INSERT INTO ss_state (instance, name, body, updated_at, host, stored_at, version)
VALUES (%s, %s, %s, %s, %s, now(), 1)
ON CONFLICT (instance, name) DO UPDATE SET body=EXCLUDED.body, updated_at=EXCLUDED.updated_at,
    host=EXCLUDED.host, stored_at=now(), version=ss_state.version + 1""",
        (str(instance)[:40], str(name)[:200], bytes(body), updated_at, HOST))


_SHEET_SIG: dict = {}                # uid -> updated_at last put in Neon
_EVENT_SENT: set = set()


def put_sheet(uid, chat, summary, status, audit, created_at, updated_at, day=None) -> bool:
    if not uid:
        return False
    sig = (str(updated_at or ""), str(status or ""))
    if _SHEET_SIG.get(uid) == sig:
        return True                  # this exact copy is already on its way / in Neon
    _SHEET_SIG[uid] = sig
    return _enqueue(_w_sheet, uid, chat, summary, status, audit, created_at, updated_at, day)


def put_event(kind: str, payload: dict) -> bool:
    p = dict(payload or {})
    if not p.get("eid"):
        return False                 # without its id an event could be stored twice in SQL
    if p["eid"] in _EVENT_SENT:
        return True
    _EVENT_SENT.add(p["eid"])
    if len(_EVENT_SENT) > 50000:
        _EVENT_SENT.clear()
    p.setdefault("ts", _now())
    return _enqueue(_w_event, kind, p)


def request_key(r: dict) -> str:
    return f"{r.get('day')}#{r.get('no')}"[:40]


def put_requests(items: list) -> int:
    n = 0
    for r in items or []:
        if not isinstance(r, dict) or r.get("no") in (None, ""):
            continue
        key = request_key(r)
        sig = (r.get("status"), str(r.get("decided_at") or ""), str(r.get("sauda_no") or ""))
        if _REQ_SIG.get(key) == sig:
            continue                 # already in Neon as it is
        _REQ_SIG[key] = sig
        if _enqueue(_w_request, key, dict(r)):
            n += 1
    return n


def put_state(instance: str, name: str, body: bytes) -> bool:
    if body is None:
        return False
    return _enqueue(_w_state, instance, name, bytes(body), _now())


# ------------------------------------------------------------------- reads
def _loads(t, dflt):
    try:
        return json.loads(t) if t else dflt
    except Exception:
        return dflt


def sheets(day_from: str | None = None, day_to: str | None = None,
           sauda_no: str | None = None) -> list:
    """Saudas held in Neon (saved while SQL was down). Raises if Neon is
    not reachable."""
    if not configured():
        return []
    c = _open()
    try:
        cur = c.cursor()
        q = ("SELECT uid, day, chat, status, created_at, updated_at, summary_json, audit_json, "
             "sauda_no, host, stored_at FROM ss_sheets")
        args: list = []
        if sauda_no:
            q += " WHERE sauda_no = %s"
            args.append(str(sauda_no))
        elif day_from and day_to:
            q += " WHERE day BETWEEN %s AND %s"
            args += [day_from, day_to]
        cur.execute(q + " ORDER BY created_at", tuple(args) if args else None)
        out = []
        for r in cur.fetchall():
            out.append({"uid": r[0], "day": str(r[1] or "")[:10], "chat": r[2] or "",
                        "status": r[3] or "", "created_at": r[4] or "", "updated_at": r[5] or "",
                        "summary": _loads(r[6], {}), "audit": _loads(r[7], []),
                        "sauda_no": r[8] or "", "host": r[9] or "", "stored_at": str(r[10] or "")})
        return out
    finally:
        c.close()


def state_get(instance: str, name: str) -> bytes | None:
    if not configured():
        return None
    c = _open()
    try:
        cur = c.cursor()
        cur.execute("SELECT body FROM ss_state WHERE instance=%s AND name=%s",
                    (str(instance)[:40], str(name)[:200]))
        r = cur.fetchone()
        return bytes(r[0]) if r and r[0] is not None else None
    finally:
        c.close()


def counts() -> dict:
    """How many records wait in Neon. Raises if Neon is not reachable."""
    out = {"saudas": 0, "events": 0, "requests": 0, "files": 0, "total": 0}
    if not configured():
        return out
    c = _open()
    try:
        cur = c.cursor()
        for k, t in (("saudas", "ss_sheets"), ("events", "ss_events"),
                     ("requests", "ss_requests"), ("files", "ss_state")):
            cur.execute(f"SELECT COUNT(*) FROM {t}")
            out[k] = int(cur.fetchone()[0])
        out["total"] = out["saudas"] + out["events"] + out["requests"] + out["files"]
        cur.execute("SELECT MIN(stored_at) FROM ss_sheets")
        r = cur.fetchone()
        out["oldest_sauda"] = str(r[0] or "")[:19]
        return out
    finally:
        c.close()


def status() -> dict:
    """For 'status' / the Database app. Touches Neon only when asked."""
    d = {"configured": configured(), "host": where() if configured() else "",
         "reachable": None, "waiting": None, "error": LAST["error"], "synced_at": LAST["synced_at"]}
    if not configured():
        return d
    try:
        n = counts()
        d.update(reachable=True, waiting=n["total"], detail=n, error="")
    except Exception as e:
        d.update(reachable=False, error=plain(e))
    return d


# -------------------------------------------------------- back into SQL
def _iso(v) -> str:
    """Any stored time -> 'YYYY-MM-DDTHH:MM:SS' for comparing ('' if none)."""
    if v is None or v == "":
        return ""
    if hasattr(v, "isoformat"):
        try:
            if getattr(v, "tzinfo", None):
                v = v.astimezone().replace(tzinfo=None)
            return v.isoformat(timespec="seconds")
        except TypeError:
            return v.isoformat()
    t = str(v).strip().replace(" ", "T")
    try:
        d = datetime.fromisoformat(t.replace("Z", "+00:00"))
        if d.tzinfo:
            d = d.astimezone().replace(tzinfo=None)
        return d.isoformat(timespec="seconds")
    except ValueError:
        pass
    for f in ("%d-%m-%YT%H:%M:%S", "%d-%m-%YT%H:%M", "%d-%m-%Y"):
        try:
            return datetime.strptime(t, f).isoformat(timespec="seconds")
        except ValueError:
            continue
    return t[:19]


def sync_to_sql(store, batch: int = 500) -> dict:
    """Copy everything held in Neon into SQL, check it is there, then delete
    it from Neon. Safe to run from several PCs at once (one wins, the others
    skip) and safe to interrupt at any point: a record leaves Neon only
    after SQL is seen holding it (or holding something newer)."""
    res = {"copied": 0, "removed": 0, "left": 0, "refused": 0, "skipped": False, "error": ""}
    if not configured():
        return res
    if not _SYNC_LOCK.acquire(blocking=False):
        res["skipped"] = True
        return res
    c = None
    try:
        pr = store.probe(force=True)
        if not pr.get("ok"):
            res["error"] = "SQL Server not reachable: " + str(pr.get("error") or "")[:200]
            return res
        c = _open()
        cur = c.cursor()
        cur.execute("SELECT pg_try_advisory_lock(%s)", (_LOCK_ID,))
        if not cur.fetchone()[0]:
            res["skipped"] = True    # another PC is copying right now
            return res
        try:
            for part in (_sync_sheets, _sync_events, _sync_requests, _sync_state):
                while True:
                    n_before = res["removed"]
                    more = part(c, store, batch, res)
                    if not more or res["removed"] == n_before:
                        break        # done, or nothing could move this round
                if res["error"]:
                    break
            res["left"] = counts()["total"]
            if res["left"] and res["refused"]:
                LAST["error"] = (f"{res['refused']} record(s) refused by SQL stay in Neon -- "
                                 "see the log ([neon] SQL refused ...)")
        finally:
            try:
                cur.execute("SELECT pg_advisory_unlock(%s)", (_LOCK_ID,))
            except Exception:
                pass
        if res["left"] == 0:
            WROTE["since_sync"] = False
            _SHEET_SIG.clear()
            _EVENT_SENT.clear()
            _REQ_SIG.clear()
        LAST.update(synced_at=_now(), copied=LAST["copied"] + res["copied"],
                    removed=LAST["removed"] + res["removed"])
        if res["copied"] or res["removed"]:
            print(f"[neon] copied {res['copied']} record(s) to SQL, removed {res['removed']} "
                  f"from Neon" + (f", {res['left']} still in Neon" if res["left"] else
                                  " -- Neon is empty"), flush=True)
    except Exception as e:
        res["error"] = f"{type(e).__name__}: {str(e)[:300]}"
        print(f"[neon] copy to SQL stopped: {res['error']}", flush=True)
    finally:
        if c is not None:
            try:
                c.close()
            except Exception:
                pass
        _SYNC_LOCK.release()
    return res


def _delete(c, table: str, keycols: tuple, keyvals: tuple, version) -> int:
    where = " AND ".join(f"{k}=%s" for k in keycols)
    cur = c.cursor()
    if version is None:
        cur.execute(f"DELETE FROM {table} WHERE {where}", keyvals)
    else:                            # changed in Neon meanwhile? then it stays for the next round
        cur.execute(f"DELETE FROM {table} WHERE {where} AND version=%s", keyvals + (version,))
    return cur.rowcount or 0


def _sync_sheets(c, store, batch, res) -> bool:
    cur = c.cursor()
    cur.execute("SELECT uid, day, chat, status, created_at, updated_at, summary_json, audit_json, "
                "version FROM ss_sheets ORDER BY stored_at LIMIT %s", (batch,))
    rows = cur.fetchall()
    if not rows:
        return False
    in_sql = store.sql_updated_at([r[0] for r in rows])
    done = []
    for uid, day, chat, status, created, updated, sj, aj, ver in rows:
        n_iso = _iso(store._ts(updated) or updated)
        s_iso = _iso(in_sql.get(uid))
        if uid in in_sql and s_iso and n_iso and s_iso >= n_iso:
            done.append((uid, ver))  # SQL already has this (or a newer) copy
            continue
        if store.is_purged_uid(uid):
            done.append((uid, ver))  # permanently deleted in SQL: never brought back
            continue
        ok = store.upsert_sheet(uid, chat or "", _loads(sj, {}), status or "confirmed",
                                _loads(aj, []), created or "", updated or "",
                                day=str(day or "")[:10] or None, standby=False)
        if ok:
            res["copied"] += 1
            done.append((uid, ver))
        elif not store._available():
            res["error"] = "SQL Server went away during the copy"
            break
        else:
            res["refused"] += 1      # SQL answered but refused it: stays in Neon, see the log
            print(f"[neon] SQL refused sauda record {uid}: "
                  f"{(getattr(store, 'LAST_ERROR', {}) or {}).get('text', '')[:200]}", flush=True)
    have = store.existing_keys("sauda", [u for u, _ in done]) if done else set()
    for uid, ver in done:
        if uid in have or store.is_purged_uid(uid):
            res["removed"] += _delete(c, "ss_sheets", ("uid",), (uid,), ver)
    return len(rows) >= batch


def _sync_events(c, store, batch, res) -> bool:
    cur = c.cursor()
    cur.execute("SELECT eid, kind, payload_json FROM ss_events ORDER BY stored_at LIMIT %s", (batch,))
    rows = cur.fetchall()
    if not rows:
        return False
    have = store.existing_keys("event", [r[0] for r in rows])
    for eid, kind, pj in rows:
        if eid in have:
            continue
        p = _loads(pj, {})
        p["eid"] = eid
        p.pop("kind", None)
        if store.log_event(kind or "event", p, standby=False):
            res["copied"] += 1
        elif not store._available():
            res["error"] = "SQL Server went away during the copy"
            break
        else:
            res["refused"] += 1
    have = store.existing_keys("event", [r[0] for r in rows])
    for eid, _, _ in rows:
        if eid in have:
            res["removed"] += _delete(c, "ss_events", ("eid",), (eid,), None)
    return len(rows) >= batch


def _sync_requests(c, store, batch, res) -> bool:
    cur = c.cursor()
    cur.execute("SELECT req_key, status, item_json, version FROM ss_requests "
                "ORDER BY stored_at LIMIT %s", (batch,))
    rows = cur.fetchall()
    if not rows:
        return False
    in_sql = store.request_status([r[0] for r in rows])
    write, done = [], []
    for key, st, ij, ver in rows:
        s_st = in_sql.get(key)
        # the bot's own copy is the master for requests and is sent to SQL by
        # the bot itself: Neon only fills a request SQL does not have, or one
        # SQL still shows as waiting while Neon knows how it ended
        if key not in in_sql or (str(s_st or "").lower() == "pending"
                                 and str(st or "").lower() not in ("", "pending")):
            write.append(_loads(ij, {}))
        done.append((key, ver))
    if write:
        store.forget_request_sync([request_key(r) for r in write])
        res["copied"] += store.sync_requests(write, standby=False)
        if not store._available():
            res["error"] = "SQL Server went away during the copy"
            return False
    have = store.existing_keys("request", [k for k, _ in done])
    for key, ver in done:
        if key in have:
            res["removed"] += _delete(c, "ss_requests", ("req_key",), (key,), ver)
    return len(rows) >= batch


def _sync_state(c, store, batch, res) -> bool:
    cur = c.cursor()
    cur.execute("SELECT instance, name, body, updated_at, version FROM ss_state "
                "ORDER BY stored_at LIMIT %s", (batch,))
    rows = cur.fetchall()
    if not rows:
        return False
    in_sql = store.state_updated([(r[0], r[1]) for r in rows])
    done = []
    for inst, name, body, upd, ver in rows:
        s_iso = _iso(in_sql.get((inst, name)))
        if (inst, name) in in_sql and s_iso and s_iso >= _iso(upd):
            done.append((inst, name, ver))         # SQL holds a newer copy
            continue
        if store.state_put(inst, name, bytes(body or b""), updated_at=upd, standby=False):
            res["copied"] += 1
            done.append((inst, name, ver))
        elif not store._available():
            res["error"] = "SQL Server went away during the copy"
            break
    now_in = store.state_updated([(i, n) for i, n, _ in done]) if done else {}
    for inst, name, ver in done:
        if (inst, name) in now_in:
            res["removed"] += _delete(c, "ss_state", ("instance", "name"), (inst, name), ver)
    return len(rows) >= batch


# ------------------------------------------------------------ watching
_WATCH = {"t": None, "last_check": 0.0}


def start_watch(store, check_every_s: int = 60, idle_check_s: int = 6 * 3600) -> None:
    """Background: while Neon holds anything, look at SQL every minute and
    copy back as soon as it answers. Neon itself is looked at only when this
    program wrote there, at start, and every few hours (records left by
    another PC) -- so its free compute can sleep."""
    if not configured() or (_WATCH["t"] and _WATCH["t"].is_alive()):
        return

    def loop():
        time.sleep(15)
        pending = True                         # look once at start
        not_before = 0.0
        while True:
            try:
                due = (WROTE["since_sync"] or pending
                       or time.time() - _WATCH["last_check"] >= idle_check_s)
                if due and time.time() >= not_before:
                    # sync_to_sql looks at SQL FIRST and touches Neon only
                    # when SQL answers -- so this is a cheap SQL check a minute
                    r = sync_to_sql(store)
                    if not r.get("error"):
                        _WATCH["last_check"] = time.time()
                    pending = bool(r.get("left") or r.get("error") or r.get("skipped"))
                    # SQL is up but what is left cannot move (refused records):
                    # try again in 30 min, not every minute (lets Neon sleep)
                    stuck = bool(r.get("left") and not r.get("error") and not r.get("skipped")
                                 and not r.get("copied") and not r.get("removed"))
                    not_before = time.time() + (1800 if stuck else 0)
                    if stuck:
                        WROTE["since_sync"] = False
            except Exception as e:
                print(f"[neon] watch: {type(e).__name__}: {str(e)[:200]}", flush=True)
            time.sleep(check_every_s)

    t = threading.Thread(target=loop, name="neon-watch", daemon=True)
    _WATCH["t"] = t
    t.start()


if __name__ == "__main__":
    # Quick check from the program folder:
    #   .venv\Scripts\python.exe neon_standby.py
    print("Neon backup:", setting_text())
    if configured():
        try:
            print("Host:", where())
            d = status()
            if d.get("reachable"):
                print("Connected OK. Tables ready. Records waiting in Neon:", d.get("waiting"))
            else:
                print("NOT reachable:", d.get("error"))
        except Exception as e:
            print("Error:", type(e).__name__, e)
