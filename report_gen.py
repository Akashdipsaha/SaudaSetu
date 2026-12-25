"""PC4_Sauda daily report: day-store + professional PDF.

Every photographed sheet is upserted into data/sauda_log/YYYY-MM-DD.json
(write-through: extraction, every correction, and OK all update it), so
'report' at ANY time covers the ENTIRE day's uploads.

The PDF (ReportLab) carries the Shaktigarh company identity: masthead with
the red mark, structured per-sheet tables, day grand totals, page footers.
"""
from __future__ import annotations
import base64, json, os, re
from datetime import datetime, timedelta
from pathlib import Path

import config
import time

LOG_DIR = Path(config.DATA_DIR) / "sauda_log"
REPORT_DIR = Path(config.DATA_DIR) / "reports"
RECIPIENTS_FILE = Path(config.BASE_DIR) / "report.txt"

_RECIPIENTS_TEMPLATE = """\
# ============================================================
#  SAUDA DAILY REPORT -- RECIPIENTS
#  One WhatsApp number per line, digits only, with country code
#  (e.g. 919830012345). Lines starting with # are ignored.
#  'send' on WhatsApp delivers the day's PDF to every number here.
# ============================================================
"""


def ensure_files() -> None:
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    REPORT_DIR.mkdir(parents=True, exist_ok=True)
    if not RECIPIENTS_FILE.exists():
        RECIPIENTS_FILE.write_text(_RECIPIENTS_TEMPLATE, encoding="utf-8")
    send_f = RECIPIENTS_FILE.with_name("report_send.txt")
    if not send_f.exists():
        send_f.write_text(
            "# ============================================================\n"
            "#  SAUDA DAILY REPORT -- @lid RECIPIENTS\n"
            "#  One entry per line. Paste the full <digits>@lid exactly as\n"
            "#  shown in seen_users.txt. Plain numbers with country code\n"
            "#  also work here. Lines starting with # are ignored.\n"
            "# ============================================================\n",
            encoding="utf-8")


def recipients() -> list[str]:
    """Who receives the daily PDF on `send`. Reads BOTH files (either may
    be absent):
        report.txt       -- kept for plain numbers (legacy)
        report_send.txt  -- same format; use this for @lid recipients
    Each non-comment line is either a plain number with country code
    (punctuation tolerated) or a full `<digits>@lid` as shown in
    seen_users.txt. Returns ready-to-send JIDs."""
    ensure_files()
    out, seen = [], set()
    files = [RECIPIENTS_FILE, RECIPIENTS_FILE.with_name("report_send.txt")]
    for f in files:
        try:
            lines = f.read_text(encoding="utf-8").splitlines()
        except Exception:
            continue
        for line in lines:
            line = line.split("#")[0].strip()
            if not line:
                continue
            m = None
            import re as _re
            m = _re.match(r"^(\d+)@lid$", line, _re.IGNORECASE)
            if m:
                jid = f"{m.group(1)}@lid"
            else:
                digits = "".join(ch for ch in line if ch.isdigit())
                if len(digits) < 10:
                    continue
                jid = f"{digits}@s.whatsapp.net"
            if jid not in seen:
                seen.add(jid)
                out.append(jid)
    return out


# ------------------------------------------------------------ event log --
import threading as _threading
_FILE_LOCK = _threading.RLock()        # local fallback files: one writer at a time


def _atomic_write(f: Path, text: str) -> None:
    """Write via a temp file + rename: a crash never leaves half a file."""
    tmp = f.with_name(f.name + ".tmp")
    tmp.write_text(text, encoding="utf-8")
    try:
        tmp.replace(f)
    except OSError:                    # Windows: file held by a scanner -- retry once
        time.sleep(0.3)
        tmp.replace(f)


# ---- JOURNAL: every record also written to data/journal/<day>.jsonl, ALWAYS
# (SQL up or down). It is what the daily check compares with SQL.
JOURNAL_DIR = config.DATA_DIR / "journal"


def journal(kind: str, key: str, rec: dict) -> None:
    try:
        with _FILE_LOCK:
            JOURNAL_DIR.mkdir(parents=True, exist_ok=True)
            f = JOURNAL_DIR / f"{datetime.now():%Y-%m-%d}.jsonl"
            with open(f, "a", encoding="utf-8") as fh:
                fh.write(json.dumps({"t": kind, "k": key, "r": rec},
                                    ensure_ascii=False, default=str) + "\n")
    except Exception as e:
        print(f"[journal] could not write: {e}", flush=True)


def log_event(kind: str, payload: dict | None = None) -> None:
    """Record a global event (report_generated, report_sent, sauda_pushed)
    for the PC5 audit app. SQL Server first (visible from any machine);
    the local events-YYYY-MM-DD.json only when SQL is unreachable.
    Never raises."""
    try:
        import sauda_store
        import uuid
        p = dict(payload or {})
        p.setdefault("ts", datetime.now().isoformat(timespec="seconds"))
        p.setdefault("eid", uuid.uuid4().hex)          # one id: never stored twice
        payload = p
        journal("event", p["eid"], {"kind": kind, **p})
        if sauda_store.log_event(kind, p):
            return
    except Exception:
        pass
    try:
        ensure_files()
        with _FILE_LOCK:                  # two requests at once must not lose one
            f = LOG_DIR / f"events-{datetime.now().strftime('%Y-%m-%d')}.json"
            try:
                events = json.loads(f.read_text(encoding="utf-8"))
                if not isinstance(events, list):
                    events = []
            except FileNotFoundError:
                events = []
            except Exception:
                # unreadable: keep it aside (it may hold events), start a new one
                try:
                    f.replace(f.with_name(f"{f.stem}-unreadable-{int(time.time())}.bak"))
                except Exception:
                    pass
                events = []
            # NOT trimmed: the copy to SQL counts entries by position, and
            # every event must reach SQL
            events.append({"ts": datetime.now().isoformat(timespec="seconds"),
                           **(payload or {}), "kind": kind})
            _atomic_write(f, json.dumps(events, ensure_ascii=False, default=str))
    except Exception as e:
        print(f"[event] could not keep event {kind}: {e}", flush=True)


# ------------------------------------------------------------- day store --
def _day_file(date: str | None = None) -> Path:
    d = date or datetime.now().strftime("%Y-%m-%d")
    return LOG_DIR / f"{d}.json"


def _load_day_file_only(date: str | None = None) -> list[dict]:
    ensure_files()
    try:
        data = json.loads(_day_file(date).read_text(encoding="utf-8"))
        return data if isinstance(data, list) else []
    except Exception:
        return []


# did the last report read reach SQL? (shown on the report and on WhatsApp
# instead of a silent "0 saudas" built from this PC's files only)
LAST_SQL = {"ok": True, "error": ""}


def _note_sql(rows) -> None:
    if rows is None:
        try:
            import sauda_store
            err = sauda_store.probe()["error"] or sauda_store.LAST_ERROR.get("text") or "not reachable"
        except Exception as e:
            err = str(e)[:200]
        LAST_SQL.update(ok=False, error=err)
    else:
        LAST_SQL.update(ok=True, error="")


def _load_range(d_from: str, d_to: str) -> list[dict]:
    """Entries across an inclusive range: SQL first, else the local day
    files one by one."""
    sql_rows = None
    try:
        import sauda_store
        sql_rows = sauda_store.load_range(d_from, d_to)
        if sql_rows is None:                       # one retry after a fresh connection test
            if sauda_store.probe()["ok"]:
                sql_rows = sauda_store.load_range(d_from, d_to)
    except Exception:
        sql_rows = None
    _note_sql(sql_rows)
    # Same rule as _load_day: an empty SQL answer is not an answer.
    out = []
    a = datetime.strptime(d_from, "%Y-%m-%d")
    b = datetime.strptime(d_to, "%Y-%m-%d")
    while a <= b:
        out.extend(_load_day_file_only(a.strftime("%Y-%m-%d")))
        a += timedelta(days=1)
    return _merge_entries(sql_rows or [], out)


def _merge_entries(a: list, b: list) -> list:
    """SQL rows + local-file rows, ONE entry per uid. Never "whichever list
    is longer": the shared Sauda_OCR table can hold other apps' rows for
    the same day (e.g. drafts), and picking the longer list hid the saudas
    that only reached the local file -- so today's report said 0."""
    by: dict = {}

    def rank(x):
        s = x.get("summary") or {}
        return (1 if (s.get("sauda_no") or x.get("status") == "confirmed") else 0,
                str(x.get("updated_at") or ""))
    try:
        import sauda_store
        gone = sauda_store.deleted_only_nos()      # numbers with no active record
        gone_uid = sauda_store.deleted_uids()      # the exact deleted records
    except Exception:
        gone, gone_uid = set(), set()
    for e in list(a or []) + list(b or []):
        if not isinstance(e, dict):
            continue
        no = str((e.get("summary") or {}).get("sauda_no") or "").strip().lstrip("0")
        if (no and no in gone) or str(e.get("uid") or "") in gone_uid:
            continue                      # MARKED deleted: never in a report
        k = e.get("uid") or id(e)
        if k not in by or rank(e) > rank(by[k]):
            by[k] = e
    # ONE sauda per sauda NUMBER: two active records of the same number
    # (e.g. an import clicked twice) are counted once -- the newest wins
    one: dict = {}
    rest = []
    for e in by.values():
        no = str((e.get("summary") or {}).get("sauda_no") or "").strip().lstrip("0")
        if not no:
            rest.append(e)
        elif no not in one or str(e.get("updated_at") or "") > str(one[no].get("updated_at") or ""):
            one[no] = e
    return rest + list(one.values())


def _load_day(date: str | None = None) -> list[dict]:
    """One day's entries. SQL is preferred, the local file is the backup --
    but an EMPTY answer from SQL is not an answer.

    `load_day` returns None when SQL is unreachable and a list when it is.
    An empty list was being treated as "today had no saudas", so the local
    file -- which did have them -- was never read, and `report today` said
    zero minutes after a sauda was booked. That happens whenever the SQL
    write did not land: the box was briefly down, the row went to a
    different day, the schema moved. The local file is written on every
    push and is the one thing guaranteed to be there.

    So: use SQL when it actually returns something, otherwise fall back,
    and if BOTH have rows keep whichever has more.
    """
    d = date or datetime.now().strftime("%Y-%m-%d")
    sql_rows = None
    try:
        import sauda_store
        sql_rows = sauda_store.load_day(d)
        if sql_rows is None:
            if sauda_store.probe()["ok"]:
                sql_rows = sauda_store.load_day(d)
    except Exception:
        sql_rows = None
    _note_sql(sql_rows)

    ensure_files()
    try:
        data = json.loads(_day_file(date).read_text(encoding="utf-8"))
        file_rows = data if isinstance(data, list) else []
    except Exception:
        file_rows = []

    # both sources, merged by uid (see _merge_entries)
    return _merge_entries(sql_rows or [], file_rows)


def prune_old_files(days: int | None = None) -> dict:
    """Delete slips and reports older than the retention window.

    Every sauda writes a slip PNG and every report a PDF, and nothing ever
    removed them. A mill booking thirty saudas a day produces roughly
    eleven thousand files a year; on a PC that also runs SAP this is the
    kind of thing that fails at the worst possible moment, months from
    now, with no obvious cause.

    The DATA these are rendered FROM is kept forever (the day files and
    SQL) -- only the rendered copies go, and any of them can be produced
    again on demand with `sauda <no>`. Default window is a year, which
    comfortably covers "send me last month's slip again".
    """
    keep_days = int(days if days is not None
                    else int(os.getenv("SAUDA_KEEP_DAYS", "7") or 7))
    # slips and sauda report PDFs: a month (people ask for them again);
    # broker report PDFs and OCR scratch: the short window above
    keep_slips = int(os.getenv("SAUDA_KEEP_DAYS_SLIPS", "30") or 30)
    if keep_days <= 0:
        return {"removed": 0, "freed_kb": 0}      # 0 disables pruning
    cutoff = time.time() - keep_days * 86400
    removed, freed = 0, 0
    for sub in ("slips", "reports", "broker_reports", "preproc"):
        d = config.DATA_DIR / sub
        if not d.is_dir():
            continue
        cut_here = (time.time() - max(keep_slips, 1) * 86400
                    if sub in ("slips", "reports") else cutoff)
        for f in list(d.rglob("*")):
            try:
                if not f.is_file():
                    continue
                st = f.stat()
                if st.st_mtime >= cut_here:
                    continue
                freed += st.st_size
                f.unlink()
                removed += 1
            except Exception:
                # a file open in a viewer, a permission quirk -- skip it
                # and carry on; housekeeping must never break the app
                continue
    # empty per-request folders left behind by broker reports
    for d in (config.DATA_DIR / "broker_reports",):
        if d.is_dir():
            for sd in d.iterdir():
                try:
                    if sd.is_dir() and not any(sd.iterdir()):
                        sd.rmdir()
                except Exception:
                    pass
    try:
        sync_local_to_sql()                     # everything to SQL first
    except Exception:
        pass
    s_removed = _sync_and_prune_fallback(cutoff)
    if removed or s_removed:
        print(f"[housekeeping] removed {removed} rendered file(s) and "
              f"{s_removed} synced fallback file(s) older than {keep_days} "
              f"days, freed {freed // 1024} KB", flush=True)
    return {"removed": removed, "freed_kb": freed // 1024,
            "fallback_removed": s_removed}


_SYNC_MARK = "_sql_synced.json"
_SYNC_STATE = {"at": "", "pushed": 0, "waiting": 0, "last_ok": "", "error": ""}


def _neon_on() -> bool:
    try:
        import sauda_store
        return bool(sauda_store._nb())
    except Exception:
        return False


def _to_neon(e: dict, day: str | None) -> None:
    """A record kept only on this PC (SQL down): put a copy in the Neon
    backup too. Never raises; a copy already there is not sent again."""
    try:
        import sauda_store
        nb = sauda_store._nb()
        if nb and isinstance(e, dict) and e.get("uid"):
            nb.put_sheet(e["uid"], e.get("chat") or "", e.get("summary") or {},
                         e.get("status") or "confirmed", e.get("audit") or [],
                         e.get("created_at") or "", e.get("updated_at") or "", day)
    except Exception:
        pass


def sync_local_to_sql() -> dict:
    """Copy EVERY entry the app had to keep in a local file (written while
    SQL was unreachable -- even for a few seconds) into SQL, whatever its
    age, as soon as SQL answers again. Idempotent (keyed by uid / event
    position); the files stay as a local backup until housekeeping.
    Returns {pushed, waiting}."""
    out = {"pushed": 0, "waiting": 0}
    try:
        LOG_DIR.mkdir(parents=True, exist_ok=True)   # (so the heartbeat below always runs)
    except Exception:
        return out
    try:
        import sauda_store
    except Exception:
        return out
    mark_f = LOG_DIR / _SYNC_MARK
    try:
        marks = json.loads(mark_f.read_text(encoding="utf-8"))
    except Exception:
        marks = {}
    up = sauda_store._available()
    changed = False
    for f in sorted(LOG_DIR.glob("*.json")):
        if f.name == _SYNC_MARK:
            continue
        try:
            data = json.loads(f.read_text(encoding="utf-8"))
        except Exception:
            continue
        if not isinstance(data, list):
            continue
        if f.name.startswith("events-"):
            done = int(marks.get(f"ev:{f.name}", 0))
            todo = data[done:]
            if not todo:
                continue
            if not up:
                out["waiting"] += len(todo)
                try:                           # SQL down: the Neon backup gets them
                    nb = sauda_store._nb()
                    for e in todo if nb else []:
                        if isinstance(e, dict) and e.get("eid"):
                            nb.put_event(str(e.get("kind") or "event"),
                                         {k: v for k, v in e.items() if k != "kind"})
                except Exception:
                    pass
                continue
            for e in todo:
                e = dict(e)
                kind = str(e.pop("kind", "event") or "event")
                if not sauda_store.log_event(kind, e):
                    if not sauda_store._available():
                        up = False             # SQL down: the rest next round
                        break
                    # SQL answers but refused this one event: it is reported in
                    # the log and skipped, so it never blocks the events behind it
                    _SYNC_STATE["error"] = f"event refused: {kind}"
                done += 1
                out["pushed"] += 1
            marks[f"ev:{f.name}"] = done
            changed = True
            out["waiting"] += len(data) - done
            continue
        day = f.stem if len(f.stem) == 10 else None
        for e in data:
            if not isinstance(e, dict) or not e.get("uid"):
                continue
            sig = str(e.get("updated_at") or e.get("created_at") or "")
            if marks.get(e["uid"]) == sig:
                continue
            if not up:
                out["waiting"] += 1
                _to_neon(e, day)               # SQL down: the Neon backup gets it
                continue
            if sauda_store.upsert_sheet(e.get("uid"), e.get("chat") or "", e.get("summary") or {},
                                        e.get("status") or "confirmed", e.get("audit") or [],
                                        e.get("created_at") or "", e.get("updated_at") or "",
                                        day=day):
                marks[e["uid"]] = sig
                changed = True
                out["pushed"] += 1
            else:
                if not sauda_store._available():
                    up = False                 # SQL down: everything waits
                else:
                    _SYNC_STATE["error"] = f"record refused: {e.get('uid')}"
                out["waiting"] += 1            # a refused record is retried, others go on
    if changed:
        try:
            tmp = mark_f.with_suffix(".tmp")
            tmp.write_text(json.dumps(marks), encoding="utf-8")
            tmp.replace(mark_f)
        except Exception:
            pass
    now = datetime.now().isoformat(timespec="seconds")
    _SYNC_STATE.update(at=now, pushed=_SYNC_STATE["pushed"] + out["pushed"],
                       waiting=out["waiting"])
    if out["waiting"] == 0:
        _SYNC_STATE["last_ok"] = now
    # heartbeat for the Database app: "is everything in SQL?"
    try:
        import socket
        import state_mirror
        sauda_store.state_put(state_mirror.INSTANCE, "sync_status", json.dumps({
            "at": now, "waiting": out["waiting"], "copied_now": out["pushed"],
            "last_all_in_sql": _SYNC_STATE["last_ok"], "host": socket.gethostname(),
        }).encode("utf-8"))
    except Exception:
        pass
    if out["pushed"]:
        print(f"[sql-sync] copied {out['pushed']} local record(s) to SQL"
              + (f", {out['waiting']} still waiting" if out["waiting"] else ""), flush=True)
    return out


def start_sql_sync(every_s: int = 120) -> None:
    """Background: copy local-only records to SQL every 2 minutes."""
    import threading
    import time as _t

    def loop():
        _t.sleep(20)
        while True:
            try:
                sync_local_to_sql()
            except Exception as e:
                _SYNC_STATE["error"] = str(e)[:200]
            # every WhatsApp request (booked / denied / expired / waiting)
            # goes to SQL straight away -- not only when a report is made
            try:
                import sauda_store
                sauda_store.sync_requests(_local_requests())
            except Exception as e:
                _SYNC_STATE["error"] = str(e)[:200]
            _t.sleep(every_s)
    threading.Thread(target=loop, name="sql-sync", daemon=True).start()
    # Neon standby: while it holds anything, SQL is checked every minute and
    # everything is copied back (then removed from Neon) as soon as SQL answers
    try:
        import sauda_store
        import neon_standby
        neon_standby.start_watch(sauda_store)
    except Exception as e:
        print(f"[neon] watch not started: {e}", flush=True)


def _sync_and_prune_fallback(cutoff: float) -> int:
    """The day files and events files are written ONLY when SQL was down --
    they may be the one copy of a sauda. Older than the window: push every
    entry to SQL first, and delete the file only when ALL of it is in SQL.
    If SQL is unreachable the file stays (it is data, not a cache)."""
    try:
        import sauda_store
        if not sauda_store._available():
            return 0
    except Exception:
        return 0
    n = 0
    if not LOG_DIR.is_dir():
        return 0
    for f in LOG_DIR.glob("*.json"):
        try:
            if f.stat().st_mtime >= cutoff:
                continue
            data = json.loads(f.read_text(encoding="utf-8"))
            ok = True
            if f.name.startswith("events-"):
                for e in data if isinstance(data, list) else []:
                    e = dict(e)
                    kind = str(e.pop("kind", "event") or "event")
                    if not sauda_store.log_event(kind, e):
                        ok = False
                        break
            else:
                for e in data if isinstance(data, list) else []:
                    # keep the ORIGINAL day (file name), not today
                    if not sauda_store.upsert_sheet(
                            e.get("uid"), e.get("chat") or "", e.get("summary") or {},
                            e.get("status") or "confirmed", e.get("audit") or [],
                            e.get("created_at") or "", e.get("updated_at") or "",
                            day=f.stem if len(f.stem) == 10 else None):
                        ok = False
                        break
            if ok:
                f.unlink()
                n += 1
        except Exception:
            continue
    return n


def upsert_sauda(sauda: dict, by: str = "", audit: list | None = None) -> int:
    """Store ONE created sauda in today's log (SQL first, local file when
    the server is unreachable). Keyed by sauda_no, so a re-render or a
    duplicate callback can never create a second record. Returns the
    day's running count."""
    now = datetime.now().isoformat(timespec="seconds")
    uid = f"sauda-{sauda.get('sauda_no')}"
    summary = {
        "sauda_no": sauda.get("sauda_no"),
        "broker_name": sauda.get("broker_name"),
        "broker_code": sauda.get("broker_code"),
        "broker_text": sauda.get("broker_text"),
        "date": sauda.get("date"),
        "price_basis": sauda.get("price"),
        "qty_qtl": sauda.get("qty_qtl"),
        "lorries": sauda.get("lorries"),
        "mukam": sauda.get("mukam"),
        "area_code": sauda.get("area_code"),
        "grade": sauda.get("grade"),
        "premium": sauda.get("premium"),
        "material_code": sauda.get("material_code"),
        "delivery_date": sauda.get("delivery_date"),
        # the SAUDA DATE is the moment the Head forwarded the message --
        # the system clock, to the second -- not whatever date the broker
        # typed. That typed date is kept separately as broker_date.
        "created_at": sauda.get("created_at") or now,
        "_rev": _BUILD_TAG,
        "booked_at": sauda.get("booked_at") or now,
        "booked_by": sauda.get("booked_by") or by,
        "booked_by_name": sauda.get("booked_by_name") or "",
        "broker_date": sauda.get("broker_date") or "",
        "request_no": sauda.get("request_no") or "",
        "requested_by": sauda.get("requested_by") or "",
        # rows[] kept so the SQL flattener and PC5 see a familiar shape
        "row_count": 1,
        "total_lorries": int(sauda.get("lorries") or 0),
        "total_qty_qtl": float(sauda.get("qty_qtl") or 0),
        "rows": [{"sl": 1,
                  "broker_name": sauda.get("broker_name"),
                  "broker_code": sauda.get("broker_code"),
                  "lorries": sauda.get("lorries"),
                  "quantity_qtl": sauda.get("qty_qtl"),
                  "area_name": sauda.get("mukam"),
                  "area_code": sauda.get("area_code"),
                  "grade": sauda.get("grade"),
        "material_code": sauda.get("material_code"),
                  "sauda_no": sauda.get("sauda_no")}],
    }
    journal("sauda", uid, {"uid": uid, "chat": by, "summary": summary, "status": "confirmed",
                           "created_at": now, "updated_at": now, "audit": audit or [],
                           "day": datetime.now().strftime("%Y-%m-%d")})
    try:
        import sauda_store
        prev = sauda_store.load_day(datetime.now().strftime("%Y-%m-%d"))
        if prev is not None:
            created = next((e.get("created_at") for e in prev
                            if e.get("uid") == uid), now)
            if sauda_store.upsert_sheet(uid, by, summary, "confirmed",
                                        audit or [], created, now):
                after = sauda_store.load_day(
                    datetime.now().strftime("%Y-%m-%d")) or []
                return len(after)
    except Exception:
        pass
    ensure_files()
    with _FILE_LOCK:                   # two bookings at once must not lose one
        f0 = _day_file()
        try:
            entries = json.loads(f0.read_text(encoding="utf-8"))
            if not isinstance(entries, list):
                raise ValueError("not a list")
        except FileNotFoundError:
            entries = []
        except Exception:
            # never overwrite a file we cannot read -- keep it aside
            try:
                f0.replace(f0.with_name(f"{f0.stem}-unreadable-{int(time.time())}.bak"))
            except Exception:
                pass
            entries = []
        for e in entries:
            if e.get("uid") == uid:
                e.update({"summary": summary, "status": "confirmed",
                          "updated_at": now, "audit": audit or []})
                break
        else:
            entries.append({"uid": uid, "chat": by, "summary": summary,
                            "status": "confirmed", "created_at": now,
                            "updated_at": now, "audit": audit or []})
        _atomic_write(_day_file(), json.dumps(entries, ensure_ascii=False, indent=1,
                                              default=str))
        mine = next((e for e in entries if e.get("uid") == uid), {})
    _to_neon(mine, None)               # and off this PC: the Neon backup
    print(f"[store] SQL not reachable -- sauda {sauda.get('sauda_no')} kept locally"
          f"{' and in the Neon backup' if _neon_on() else ''}, copied to SQL automatically "
          "when it answers", flush=True)
    return len(entries)


def load_saudas(date: str | None = None) -> list[dict]:
    """Today's created saudas as flat dicts (for the slip re-render and
    the report)."""
    out = []
    for e in _load_day(date):                  # (already without deleted ones)
        s_ = e.get("summary") or {}
        if s_.get("sauda_no"):
            out.append({"sauda_no": s_.get("sauda_no"),
                        "broker_name": s_.get("broker_name"),
                        "broker_code": s_.get("broker_code"),
                        "date": s_.get("date"),
                        "price": s_.get("price_basis"),
                        "qty_qtl": s_.get("qty_qtl"),
                        "lorries": s_.get("lorries"),
                        "mukam": s_.get("mukam"),
                        "area_code": s_.get("area_code"),
                        "grade": s_.get("grade"),
                        "premium": s_.get("premium"),
                        "material_code": s_.get("material_code") or "",
                        "delivery_date": s_.get("delivery_date"),
                        "created_at": s_.get("created_at"),
                        "booked_at": s_.get("booked_at") or s_.get("created_at"),
                        "booked_by": s_.get("booked_by") or e.get("chat") or "",
                        "booked_by_name": s_.get("booked_by_name") or "",
                        "broker_date": s_.get("broker_date") or "",
                        "request_no": s_.get("request_no") or "",
                        "by": e.get("chat") or ""})
    return out


def upsert_entry(uid: str, chat: str, summary: dict,
                 status: str = "reviewed",
                 audit: list | None = None) -> int:
    """Write-through upsert of one sheet into today's log. Returns the
    entry's 1-based sheet number for the day. `audit` is the full
    timestamped event trail from the bot (photo, ocr, every edit with
    old->new, ok, push start/result) -- PC5's Timeline and timing digest
    are built from it, so it is stored verbatim on every update."""
    now = datetime.now().isoformat(timespec="seconds")
    try:
        import sauda_store
        # SQL Server first: any machine (PC5, SSMS) sees it immediately.
        prev = sauda_store.load_day(datetime.now().strftime("%Y-%m-%d"))
        if prev is not None:
            created = next((e.get("created_at") for e in prev
                            if e.get("uid") == uid), now)
            if sauda_store.upsert_sheet(uid, chat, summary, status,
                                        audit or [], created, now):
                after = sauda_store.load_day(
                    datetime.now().strftime("%Y-%m-%d")) or []
                for i, e in enumerate(after):
                    if e.get("uid") == uid:
                        return i + 1
                return len(after)
    except Exception:
        pass
    # ---- local file fallback (SQL unreachable) ----
    ensure_files()
    entries = _load_day_file_only()
    for e in entries:
        if e.get("uid") == uid:
            e["summary"] = summary
            e["status"] = status
            e["updated_at"] = now
            if audit:
                e["audit"] = audit
            break
    else:
        entries.append({"uid": uid, "chat": chat, "summary": summary,
                        "status": status, "created_at": now,
                        "updated_at": now, "audit": audit or []})
    # atomic write: crash mid-write must never corrupt the day store
    f = _day_file()
    tmp = f.with_suffix(".tmp")
    tmp.write_text(json.dumps(entries, ensure_ascii=False, default=str),
                   encoding="utf-8")
    os.replace(tmp, f)
    _to_neon(next((e for e in entries if e.get("uid") == uid), {}), None)   # and the Neon backup
    return next(i + 1 for i, e in enumerate(entries) if e.get("uid") == uid)


# ------------------------------------------------------------------ PDF --
_SAP_NOTE = "* These are the findings from SAP. Do confirm with the Jute department if required."
_BUILD_TAG = "akashdip"               # build/provenance tag
# palette taken from the STIL logo: charcoal wordmark + maroon mark
_NAVY = (0x1f / 255, 0x23 / 255, 0x29 / 255)
_RED = (0x7f / 255, 0x00 / 255, 0x15 / 255)


def _local_requests() -> list:
    """The bot's own request files (this app folder)."""
    import glob
    bot = config.BASE_DIR / "whatsapp_bot"
    items = []
    for f in [bot / "requests.json"] + [Path(p) for p in
              glob.glob(str(bot / "requests_history" / "*.json"))]:
        try:
            data = json.loads(Path(f).read_text(encoding="utf-8"))
            it = data.get("items") or {}
            items.extend(it.values() if isinstance(it, dict) else it)
        except Exception:
            continue
    return items


def _all_requests(d_from: str, d_to: str) -> list:
    """Requests from the bot's files AND from SQL. The local ones are first
    copied to SQL, so a rebuilt or moved app (empty files) still shows
    every booked / denied / expired request of the past."""
    local = _local_requests()
    sql = None
    try:
        import sauda_store
        sauda_store.sync_requests(local)
        sql = sauda_store.load_requests(d_from, d_to)
    except Exception:
        sql = None
    by = {}
    for r in (sql or []) + local:              # the local (newest) copy wins
        if isinstance(r, dict):
            by[f"{r.get('day')}#{r.get('no')}"] = r
    return list(by.values())


def _bot_booked(d_from: str, d_to: str) -> list:
    """Requests the WhatsApp bot BOOKED between the two days (inclusive),
    from its own files and SQL. Never raises."""
    items = _all_requests(d_from, d_to)
    try:
        import sauda_store
        gone = sauda_store.deleted_only_nos()      # an active re-entry stays in
    except Exception:
        gone = set()
    out, seen = [], set()
    for r in items:
        try:
            if r.get("status") != "booked" or not r.get("sauda_no"):
                continue
            if str(r.get("sauda_no")).strip().lstrip("0") in gone:
                continue                      # MARKED deleted
            day = str(r.get("decided_at") or "")[:10]
            # decided_at is UTC (ISO 'Z'): take the local day
            try:
                from datetime import timezone as _tz
                dt_ = datetime.fromisoformat(str(r["decided_at"]).replace("Z", "+00:00"))
                day = dt_.astimezone().strftime("%Y-%m-%d")
                r = dict(r, decided_at=dt_.astimezone().replace(tzinfo=None)
                         .isoformat(timespec="seconds"))
            except Exception:
                pass
            if not (d_from <= day <= d_to) or r["sauda_no"] in seen:
                continue
            seen.add(r["sauda_no"])
            out.append(r)
        except Exception:
            continue
    return out


def _bot_unbooked(d_from: str, d_to: str) -> list:
    """Requests RECEIVED between the two days that did not become a sauda:
    denied by the Head, expired (no answer in 24 hours) or still waiting.
    From the bot's own files; never raises."""
    items = {f"{r.get('day')}#{r.get('no')}": r for r in _all_requests(d_from, d_to)}

    def local(iso):
        try:
            return datetime.fromisoformat(str(iso).replace("Z", "+00:00")).astimezone() \
                .replace(tzinfo=None)
        except Exception:
            return None
    out = []
    for r in items.values():
        st = r.get("status")
        if st not in ("denied", "expired", "pending"):
            continue
        rec = local(r.get("received_at"))
        day = rec.strftime("%Y-%m-%d") if rec else str(r.get("day") or "")
        if not (d_from <= day <= d_to):
            continue
        dec = local(r.get("decided_at"))
        out.append(dict(r, _rec=rec, _dec=dec))
    order = {"denied": 0, "expired": 1, "pending": 2}
    out.sort(key=lambda r: (order[r["status"]], r["_rec"] or datetime.min))
    return out


def _f(v) -> float:
    """Tolerant float: stored values may be strings or None."""
    try:
        return float(v)
    except Exception:
        return 0.0


def generate_pdf(date: str | None = None,
                 date_to: str | None = None) -> tuple[Path, dict]:
    """Build the sauda report for ONE day (`date`) or an inclusive RANGE
    (`date`..`date_to`): one flat table listing every sauda booked in the
    period -- with the exact booking time and who booked it -- a totals
    row, and two short summaries. Returns (path, stats)."""
    from reportlab.lib import colors
    from reportlab.lib.pagesizes import A4, landscape
    from reportlab.lib.styles import ParagraphStyle
    from reportlab.lib.units import mm
    from reportlab.platypus import (BaseDocTemplate, Frame, KeepTogether,
                                    PageTemplate, Paragraph, Spacer, Table,
                                    TableStyle)

    ensure_files()
    d = date or datetime.now().strftime("%Y-%m-%d")
    d2 = date_to or d
    if d2 < d:
        d, d2 = d2, d
    is_range = d2 != d

    # ---- collect: one flat list of saudas that really are in SAP ----
    saudas = []
    for e in (_load_range(d, d2) if is_range else _load_day(d)):
        s_ = e.get("summary") or {}
        rows = [r for r in (s_.get("rows") or []) if isinstance(r, dict)]
        # A BOOKED SAUDA MUST NEVER BE INVISIBLE.
        #
        # The report was built around summaries that carry a `rows` list,
        # and skipped anything without one -- so a record written in the
        # flat shape (all the fields at the top level, no rows array)
        # counted as nothing, and "report today" said zero minutes after
        # a sauda went into SAP. Records can arrive flat from an older
        # build, from a hand-repaired file, or from a partial SQL write.
        # If the summary itself names a sauda, that IS the row.
        if not rows and (s_.get("sauda_no")
                         or e.get("status") == "confirmed"):
            rows = [{
                "sl": 1,
                "sauda_no": s_.get("sauda_no"),
                "broker_name": s_.get("broker_name"),
                "broker_code": s_.get("broker_code"),
                "lorries": s_.get("lorries"),
                "quantity_qtl": s_.get("qty_qtl"),
                "area_name": s_.get("mukam"),
                "area_code": s_.get("area_code"),
                "grade": s_.get("grade"),
            }]
        # status "confirmed" is written only when SAP created the sauda,
        # so such a record counts even if the stored copy lost its number.
        if not rows:
            continue
        for r in rows:
            no = r.get("sauda_no") or s_.get("sauda_no")
            if not no and e.get("status") != "confirmed":
                continue
            saudas.append({
                "sauda_no": no or "—",
                "broker": (s_.get("broker_name") or r.get("broker_name")
                           or "—"),
                "code": s_.get("broker_code") or r.get("broker_code") or "",
                "date": s_.get("date") or "",
                "price": _f(s_.get("price_basis")),
                "qty": _f(r.get("quantity_qtl") or s_.get("qty_qtl")),
                "lorries": int(_f(r.get("lorries")
                                  or s_.get("lorries") or 0)),
                "mukam": (s_.get("mukam") or r.get("area_name") or ""),
                "area": config.area_group(s_.get("area_code")
                                          or r.get("area_code")) or "",
                "grade": s_.get("grade") or r.get("grade") or "",
                "premium": _f(s_.get("premium")) if s_.get("premium") not in (None, "") else None,
                "delivery": s_.get("delivery_date") or "",
                "req": s_.get("request_no") or "",
                "booked_at": s_.get("booked_at") or s_.get("created_at")
                             or str(e.get("created_at") or ""),
                "booked_by": s_.get("booked_by_name")
                             or str(s_.get("booked_by") or e.get("chat")
                                    or "").split("@")[0],
            })
    # ---- SAFETY NET: every sauda THIS system booked on these days. The bot
    # keeps its own record of each request it booked (requests.json and
    # requests_history). If the store above missed one -- SQL write lost,
    # an older build, a moved data folder -- it is taken from there, so a
    # sauda booked through SaudaSetu can never be missing from the report.
    have0 = {str(x["sauda_no"]).lstrip("0") for x in saudas}
    _n_store = len(saudas)
    for r in _bot_booked(d, d2):
        s0 = r.get("sauda") or {}
        no = str(r.get("sauda_no") or "").strip()
        if not no or no.lstrip("0") in have0:
            continue
        have0.add(no.lstrip("0"))
        saudas.append({
            "sauda_no": no, "broker": s0.get("broker_name") or "—",
            "code": str(s0.get("broker_code") or ""), "date": s0.get("date") or "",
            "price": _f(s0.get("price")), "qty": _f(s0.get("qty_qtl")),
            "lorries": int(_f(s0.get("lorries"))), "mukam": s0.get("mukam") or "",
            "area": config.area_group(s0.get("area_code")) or "",
            "grade": s0.get("grade") or "",
            "premium": _f(s0.get("premium")) if s0.get("premium") not in (None, "") else None,
            "delivery": s0.get("delivery_date") or "", "req": r.get("no") or "",
            "booked_at": r.get("decided_at") or r.get("received_at") or "",
            "booked_by": r.get("decided_by") or ""})
    if len(saudas) > _n_store:
        print(f"[report] {len(saudas) - _n_store} booked sauda(s) were missing in the "
              f"store for {d}..{d2} -- taken from the bot's booking record", flush=True)

    # ---- plus every sauda SAP itself holds for these days (entered in
    # ZMM_SAUDA or while the bot was off): SAP is the book of record ----
    sap_rows = None
    if config.REPORT_INCLUDE_SAP:                  # off by default
        try:
            import sauda_push
            sap_rows = sauda_push.list_saudas(d, d2)
        except Exception:
            sap_rows = None
    if sap_rows:
        have = {str(x["sauda_no"]).lstrip("0") for x in saudas}
        for r in sap_rows:
            no = str(r.get("SaudaNo") or "").strip()
            if not no or no.lstrip("0") in have:
                continue
            sd = str(r.get("SaudaDate") or "")
            try:
                ms = int(sd.split("/Date(")[1].split(")")[0].split("+")[0])
                sdt = datetime(1970, 1, 1) + timedelta(milliseconds=ms)
                booked = sdt.strftime("%Y-%m-%d") + "T00:00:00"
            except Exception:
                booked = ""
            dd = str(r.get("DeliveryDate") or "").strip()
            saudas.append({
                "sauda_no": no, "broker": r.get("BrokerName") or "—",
                "code": str(r.get("BrokerCode") or "").lstrip("0"),
                "date": booked[:10], "price": _f(r.get("Basic")),
                "qty": _f(r.get("Totalbales")), "lorries": int(_f(r.get("NoOfLorry"))),
                "mukam": r.get("Mukam") or "", "area": config.area_group(r.get("Area")) or "",
                "grade": "", "premium": _f(r.get("Premium")) if _f(r.get("Premium")) else None,
                "delivery": (f"{dd[6:8]}-{dd[4:6]}-{dd[2:4]}" if len(dd) == 8 and dd.isdigit() else dd),
                "req": "", "booked_at": booked, "booked_by": "SAP"})
            have.add(no.lstrip("0"))
    saudas.sort(key=lambda x: (str(x["booked_at"]), str(x["sauda_no"])))
    # text from people (names, mukam, grade...) goes into PDF paragraphs:
    # escape it so a stray "<" or "</x>" can never break the report
    from xml.sax.saxutils import escape as _esc
    for x in saudas:
        for k, v in list(x.items()):
            if isinstance(v, str):
                x[k] = _esc(v)

    tot_qty = sum(x["qty"] for x in saudas)
    tot_lor = sum(x["lorries"] for x in saudas)
    brokers = {x["code"] or x["broker"] for x in saudas}

    # ---- palette / page ----
    INK = colors.Color(*_NAVY)
    MAROON = colors.Color(*_RED)
    MUTE = colors.Color(0.42, 0.45, 0.50)
    GREY = colors.Color(0.955, 0.96, 0.965)
    TINT = colors.Color(0.985, 0.955, 0.958)       # very light maroon
    ROSE = colors.Color(0.988, 0.945, 0.953)
    ROSE2 = colors.Color(0.965, 0.84, 0.863)
    GOLD = colors.Color(0.831, 0.647, 0.216)
    MAROON2 = colors.Color(0.66, 0.086, 0.204)
    LINE = colors.Color(0.83, 0.85, 0.88)
    PAGE = landscape(A4)
    LM = RM = 12 * mm
    W = PAGE[0] - LM - RM
    HEAD_H = 30 * mm                               # letterhead band

    _fmt = lambda x: f"{datetime.strptime(x, '%Y-%m-%d'):%d %B %Y}"
    period = (f"{_fmt(d)}  to  {_fmt(d2)}" if is_range else _fmt(d))

    logo_img = None
    if getattr(config, "LOGO_FILE", None):
        try:
            from reportlab.lib.utils import ImageReader
            logo_img = ImageReader(str(config.LOGO_FILE))
        except Exception:
            logo_img = None

    def _page(canvas, doc_):
        canvas.saveState()
        top = PAGE[1] - 8 * mm
        # The group mark -- the same one the slip carries: one slanted
        # chip per company in maroon, charcoal and gold.
        #   [ STIL ][ MREL ][ HMPL ]
        parts = [p.strip() for p in str(config.GROUP_TITLE).split("/")
                 if p.strip()] or [str(config.GROUP_TITLE)]
        fills = [(MAROON, MAROON2, colors.white),
                 (colors.Color(0.047, 0.384, 0.251), colors.Color(0.118, 0.541, 0.353), colors.white),
                 (GOLD, colors.Color(0.92, 0.77, 0.41), INK)]
        chh, fs, track, pad = 12 * mm, 17, 2.6, 4.2 * mm
        sl = chh * 0.34
        x, ybase = LM, top - chh - 3 * mm
        for i, p_ in enumerate(parts):
            c1, c2, fg = fills[i % 3]
            tw = canvas.stringWidth(p_, "Helvetica-Bold", fs) + track * (len(p_) - 1)
            w = tw + 2 * pad + sl
            pth = canvas.beginPath()
            pth.moveTo(x + sl, ybase + chh); pth.lineTo(x + w, ybase + chh)
            pth.lineTo(x + w - sl, ybase); pth.lineTo(x, ybase); pth.close()
            canvas.saveState()
            canvas.clipPath(pth, stroke=0, fill=0)
            canvas.linearGradient(x, ybase, x + w, ybase, (c1, c2), extend=False)
            canvas.restoreState()
            canvas.saveState()
            canvas.setFillColor(fg)
            t_ = canvas.beginText(x + (w - tw) / 2, ybase + (chh - fs * 0.72) / 2)
            t_.setFont("Helvetica-Bold", fs)
            t_.setCharSpace(track)
            t_.textOut(p_)
            t_.setCharSpace(0)
            canvas.drawText(t_)
            canvas.restoreState()
            x += w - sl + 1.6 * mm
        # right side: a slanted maroon block carrying the title -- the
        # chevron of the logo, stretched into a banner
        yr = PAGE[1] - HEAD_H
        bx = PAGE[0] - 118 * mm
        sl = HEAD_H * 0.45
        pth = canvas.beginPath()
        pth.moveTo(bx + sl, PAGE[1]); pth.lineTo(PAGE[0], PAGE[1])
        pth.lineTo(PAGE[0], yr); pth.lineTo(bx, yr); pth.close()
        canvas.setFillColor(MAROON)
        canvas.drawPath(pth, stroke=0, fill=1)
        # lighter chevron stripes along its left edge
        canvas.saveState()
        canvas.clipPath(pth, stroke=0, fill=0)
        canvas.setFillColor(MAROON2)
        for i in range(4):
            x0 = bx + 6 * mm + i * 7 * mm
            st_ = canvas.beginPath()
            st_.moveTo(x0, yr); st_.lineTo(x0 + 3 * mm, yr)
            st_.lineTo(x0 + 3 * mm + sl, PAGE[1]); st_.lineTo(x0 + sl, PAGE[1])
            st_.close()
            canvas.drawPath(st_, stroke=0, fill=1)
        canvas.restoreState()
        canvas.setFillColor(colors.white)
        canvas.setFont("Helvetica-Bold", 16)
        canvas.drawRightString(PAGE[0] - RM, PAGE[1] - 13 * mm,
                               "SAUDA REPORT" if is_range
                               else "DAILY SAUDA REPORT")
        canvas.setFillColor(colors.Color(0.96, 0.80, 0.84))
        canvas.setFont("Helvetica", 10)
        canvas.drawRightString(PAGE[0] - RM, PAGE[1] - 19.5 * mm, period)
        # gold + charcoal rules under the letterhead
        canvas.setFillColor(GOLD)
        canvas.rect(0, yr - 1.2 * mm, PAGE[0], 1.2 * mm, stroke=0, fill=1)
        canvas.setFillColor(INK)
        canvas.rect(0, yr - 1.6 * mm, PAGE[0], 0.4 * mm, stroke=0, fill=1)
        # footer: maroon strip with a gold edge
        canvas.setFillColor(MAROON)
        canvas.rect(0, 0, PAGE[0], 3 * mm, stroke=0, fill=1)
        canvas.setFillColor(GOLD)
        canvas.rect(0, 3 * mm, PAGE[0], 0.6 * mm, stroke=0, fill=1)
        canvas.setFillColor(MUTE)
        canvas.setFont("Helvetica", 7.5)
        canvas.drawString(LM, 7 * mm,
                          f"{config.GROUP_TITLE}  ·  Generated by SaudaSetu "
                          f"App  ·  {datetime.now():%d-%m-%Y %H:%M}")
        canvas.drawRightString(PAGE[0] - RM, 7 * mm, f"Page {doc_.page}")
        canvas.setFillColor(colors.Color(0.86, 0.87, 0.89))
        canvas.setFont("Helvetica", 6.5)
        canvas.drawCentredString(PAGE[0] / 2, 7 * mm, f"rev {_BUILD_TAG}")
        canvas.restoreState()

    path = REPORT_DIR / (f"Sauda_Report_{d}_to_{d2}.pdf" if is_range
                         else f"Sauda_Report_{d}.pdf")
    doc = BaseDocTemplate(str(path), pagesize=PAGE,
                          topMargin=HEAD_H + 7 * mm, bottomMargin=15 * mm,
                          leftMargin=LM, rightMargin=RM,
                          title="Daily Sauda Report", author=_BUILD_TAG,
                          creator=f"SaudaSetu/{_BUILD_TAG}",
                          subject=config.GROUP_TITLE)
    doc.addPageTemplates([PageTemplate(id="p", frames=[
        Frame(LM, 15 * mm, W, PAGE[1] - HEAD_H - 7 * mm - 15 * mm,
              leftPadding=0, rightPadding=0, topPadding=0,
              bottomPadding=0)], onPage=_page)])

    # ---- text styles ----
    cell = ParagraphStyle("cell", fontName="Helvetica", fontSize=8.6,
                          leading=11, textColor=INK)
    cellb = ParagraphStyle("cellb", parent=cell, fontName="Helvetica-Bold")
    cellr = ParagraphStyle("cellr", parent=cell, alignment=2)
    cellbr = ParagraphStyle("cellbr", parent=cellb, alignment=2)
    cellc = ParagraphStyle("cellc", parent=cell, alignment=1)
    cellbc = ParagraphStyle("cellbc", parent=cellb, alignment=1)
    totst = ParagraphStyle("totst", parent=cellb, textColor=MAROON)
    reqst = ParagraphStyle("reqst", parent=cellb, textColor=MAROON,
                           fontSize=8.2)
    muted = ParagraphStyle("muted", parent=cell, textColor=MUTE,
                           fontSize=8)
    head = ParagraphStyle("head", parent=cellb, fontSize=7.6, leading=9.5,
                          textColor=colors.white)
    headr = ParagraphStyle("headr", parent=head, alignment=2)
    headc = ParagraphStyle("headc", parent=head, alignment=1)
    h2 = ParagraphStyle("h2", fontName="Helvetica-Bold", fontSize=11.5,
                        leading=14, textColor=MAROON, spaceBefore=4,
                        spaceAfter=4)
    note = ParagraphStyle("note", parent=cell, textColor=MUTE, fontSize=8,
                          leading=10.5, spaceAfter=3)

    def unbooked_section():
        """Last section: requests of the day that did not become a sauda."""
        rows_u = _bot_unbooked(d, d2)
        if not rows_u:
            return [Spacer(1, 8 * mm), Paragraph(
                "Requests not booked: none (no request was denied or left unanswered).", cell)]
        WORD = {"denied": "DENIED by Head", "expired": "Expired - no answer in 24 hrs",
                "pending": "Still waiting (not answered yet)"}
        cnt = {k: sum(1 for r in rows_u if r["status"] == k) for k in WORD}
        head_line = "  ·  ".join(f"{WORD[k].split(' -')[0].split(' (')[0]}: {v}"
                                 for k, v in cnt.items() if v)
        tbl = [[P("#", headr), P("RECEIVED", head), P("BROKER", head), P("QTY (QTL)", headr),
                P("LORRIES", headr), P("PRICE", headr), P("PREMIUM", headr), P("MUKAM", head),
                P("SENT BY", head), P("RESULT", head), P("DECIDED", head)]]
        stl = []
        for i, r in enumerate(rows_u, 1):
            s0 = r.get("sauda") or {}
            rec, dec = r["_rec"], r["_dec"]
            tone = {"denied": colors.Color(1, 0.93, 0.93), "expired": colors.Color(1, 0.96, 0.84),
                    "pending": colors.Color(0.94, 0.95, 0.97)}[r["status"]]
            tbl.append([
                P(i, cellr),
                P(rec.strftime("%d-%m %H:%M") if rec else "—"),
                P(s0.get("broker_name") or s0.get("broker_text") or "—"),
                P(q2(_f(s0.get("qty_qtl"))) if s0.get("qty_qtl") else "—", cellr),
                P(s0.get("lorries") or "—", cellr),
                P(f"{_f(s0.get('price')):,.0f}" if s0.get("price") else "—", cellr),
                P(f"{_f(s0.get('premium')):,.0f}" if s0.get("premium") not in (None, "") else "—", cellr),
                P(s0.get("mukam") or "—"),
                P(r.get("requester") or ("Master Broker" if r.get("master") else "—")),
                P(f"<b>{WORD[r['status']]}</b>"),
                P((f"{dec:%d-%m %H:%M}" if dec else "—")
                  + (f" · {r.get('decided_by')}" if r.get("decided_by") else "")),
            ])
            stl.append(("BACKGROUND", (0, len(tbl) - 1), (-1, len(tbl) - 1), tone))
        t_u = Table(tbl, colWidths=[W * f for f in
                                    (0.04, 0.09, 0.17, 0.08, 0.06, 0.07, 0.07, 0.09, 0.10, 0.11, 0.12)],
                    repeatRows=1)
        t_u.setStyle(TableStyle(base_style(len(tbl), total_last=False) + stl))
        h = Paragraph(f"Requests not booked  ({head_line})", h2)
        h.keepWithNext = True
        return [Spacer(1, 9 * mm), h,
                Paragraph("Sauda requests of this period that did NOT become a sauda: denied by the "
                          "Head, not answered within 24 hours (expired), or still waiting.", cell),
                Spacer(1, 2 * mm), t_u]

    def deleted_section():
        """Very last section: saudas of this period that were DELETED
        (on WhatsApp or in the Database app). They are not counted in any
        total above; they are listed so nobody wonders where they went."""
        try:
            import sauda_store
            rows_d = sauda_store.list_saudas(d, d2, show="deleted") if sauda_store._ok() else []
            only = sauda_store.deleted_only_nos()
            # a number that has an ACTIVE record again (restored / re-entered)
            # is not "deleted" -- and each number is listed once
            seen_no, keep = set(), []
            for r in rows_d:
                n = str(r.get("sauda_no") or "").strip().lstrip("0")
                if n in only and n not in seen_no:
                    seen_no.add(n)
                    keep.append(r)
            rows_d = keep
        except Exception:
            rows_d = []
        if not rows_d:
            return []
        rows_d = sorted(rows_d, key=lambda r: (str(r.get("day") or ""), str(r.get("sauda_no") or "")))
        tbl = [[P("#", headr), P("SAUDA NO.", head), P("BOOKED", head), P("BROKER", head),
                P("QTY (QTL)", headr), P("LORRIES", headr), P("PRICE", headr), P("MUKAM", head),
                P("DELETED ON", head), P("DELETED BY", head), P("REASON", head)]]
        stl = []
        dq = 0.0
        for i, r in enumerate(rows_d, 1):
            sm = r.get("summary") or {}
            q = _f(r.get("total_qty_qtl") or sm.get("qty_qtl"))
            dq += q
            da = r.get("deleted_at")
            da_s = da.strftime("%d-%m %H:%M") if hasattr(da, "strftime") else str(da or "—")[:16]
            day = str(r.get("day") or "")
            tbl.append([
                P(i, cellr), P(f"<strike>{r.get('sauda_no') or '—'}</strike>", cellb),
                P(f"{day[8:10]}-{day[5:7]}-{day[2:4]}" if len(day) == 10 else "—"),
                P(r.get("broker_name") or sm.get("broker_name") or "—"),
                P(f"{q:,.2f}" if q else "—", cellr),
                P(r.get("total_lorries") or sm.get("lorries") or "—", cellr),
                P(f"{_f(r.get('price_basis') or sm.get('price')):,.0f}" if (r.get("price_basis") or sm.get("price")) else "—", cellr),
                P(r.get("mukam") or sm.get("mukam") or "—"),
                P(da_s), P(r.get("deleted_by") or "—"),
                P((r.get("delete_reason") or "—")
                  + (f" (asked by {r['delete_requested_by']})" if r.get("delete_requested_by")
                     and r.get("delete_requested_by") not in str(r.get("deleted_by") or "") else "")),
            ])
            stl.append(("BACKGROUND", (0, len(tbl) - 1), (-1, len(tbl) - 1), colors.Color(0.96, 0.96, 0.96)))
            stl.append(("TEXTCOLOR", (0, len(tbl) - 1), (-1, len(tbl) - 1), MUTE))
        t_d = Table(tbl, colWidths=[W * f for f in
                                    (0.04, 0.10, 0.07, 0.16, 0.08, 0.06, 0.07, 0.09, 0.09, 0.11, 0.13)],
                    repeatRows=1)
        # own style: this section may come before the main table's styles exist
        t_d.setStyle(TableStyle([
            ("BACKGROUND", (0, 0), (-1, 0), colors.Color(0.35, 0.35, 0.38)),
            ("GRID", (0, 0), (-1, -1), 0.3, colors.Color(0.82, 0.82, 0.84)),
            ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
            ("TOPPADDING", (0, 0), (-1, -1), 3), ("BOTTOMPADDING", (0, 0), (-1, -1), 3),
            ("LEFTPADDING", (0, 0), (-1, -1), 4), ("RIGHTPADDING", (0, 0), (-1, -1), 4),
        ] + stl))
        h = Paragraph(f"Deleted saudas  ({len(rows_d)} sauda{'s' if len(rows_d) != 1 else ''} · "
                      f"{dq:,.2f} Qtl)", h2)
        h.keepWithNext = True
        return [Spacer(1, 9 * mm), h,
                Paragraph("Saudas of this period that were booked and later DELETED. They are NOT "
                          "included in any total of this report.", cell),
                Spacer(1, 2 * mm), t_d]

    def P(t, st=cell):
        return Paragraph("" if t is None else str(t), st)

    q2 = lambda v: f"{v:,.2f}"

    from reportlab.platypus import Flowable

    class ShareBar(Flowable):
        """Tiny horizontal bar + percentage: share of the day's quantity."""
        def __init__(self, frac, width, color):
            super().__init__()
            self.frac = max(0.0, min(1.0, frac))
            self.width, self.height, self.color = width, 9, color

        def draw(self):
            c = self.canv
            bw = self.width - 30
            c.setFillColor(ROSE2)
            c.roundRect(0, 2, bw, 5, 2.5, stroke=0, fill=1)
            if self.frac > 0:
                c.setFillColor(self.color)
                c.roundRect(0, 2, max(5, bw * self.frac), 5, 2.5,
                            stroke=0, fill=1)
            c.setFillColor(INK)
            c.setFont("Helvetica-Bold", 7.6)
            c.drawRightString(self.width, 1.5, f"{self.frac * 100:.1f}%")
    rs = lambda v: f"Rs. {v:,.2f}" if v else "Not specified"

    story = []
    if not LAST_SQL["ok"]:
        # never a silent "0": say plainly that the central database was not read
        warn = ParagraphStyle("sqlwarn", parent=cell, textColor=colors.white,
                              backColor=colors.HexColor("#B45309"), borderPadding=6, fontSize=9.5)
        story += [Paragraph("⚠ The central database (SQL Server) could NOT be read -- this report "
                            "shows only the records kept on this PC and may be incomplete. "
                            f"Reason: {LAST_SQL['error'][:180]}", warn), Spacer(1, 4 * mm)]

    # ---- headline + KPI strip ----
    price_keys = sorted({x["price"] for x in saudas})
    story.append(Paragraph(
        f"Saudas booked {'from' if is_range else 'on'} <b>{period}</b>", h2))

    def kpi(v, lab):
        return [Paragraph(f"<b>{v}</b>",
                          ParagraphStyle("k", fontName="Helvetica-Bold",
                                         fontSize=17, textColor=MAROON,
                                         alignment=1, leading=20)),
                Paragraph(lab, ParagraphStyle("kl", fontName="Helvetica-Bold",
                                              fontSize=7, alignment=1,
                                              leading=9, textColor=MUTE))]
    k = [kpi(len(saudas), "SAUDAS CREATED"),
         kpi(len(price_keys), "BASIS PRICES (SB TD5)"),
         kpi(len(brokers), "BROKERS"),
         kpi(tot_lor, "LORRIES"),
         kpi(q2(tot_qty), "QUANTITY (QTL)"),
         kpi(q2(tot_qty / 10), "QUANTITY (MT)")]
    GAP = 3 * mm
    tw_ = (W - GAP * (len(k) - 1)) / len(k)
    r1, r2, cw = [], [], []
    for i, c in enumerate(k):
        if i:
            r1.append(""); r2.append(""); cw.append(GAP)
        r1.append(c[0]); r2.append(c[1]); cw.append(tw_)
    kt = Table([r1, r2], colWidths=cw)
    tone = [MAROON, INK, GOLD]
    kst = [("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
           ("TOPPADDING", (0, 0), (-1, 0), 9),
           ("BOTTOMPADDING", (0, 0), (-1, 0), 1),
           ("BOTTOMPADDING", (0, 1), (-1, 1), 8)]
    for i in range(len(k)):
        c_ = i * 2
        kst += [("BACKGROUND", (c_, 0), (c_, 1), ROSE),
                ("LINEABOVE", (c_, 0), (c_, 0), 2.6, tone[i % 3]),
                ("BOX", (c_, 0), (c_, 1), 0.4, ROSE2)]
    kt.setStyle(TableStyle(kst))
    story.append(kt)

    if not saudas:
        story.append(Spacer(1, 12 * mm))
        story.append(Paragraph(
            ("No saudas were booked in this period."
             if is_range else "No saudas were booked on this day."), cellb))
        story += unbooked_section()
        story += deleted_section()
        story.append(Spacer(1, 6 * mm))
        story.append(Paragraph(_SAP_NOTE, cell))
        doc.build(story)
        stats = {"sheets": 0, "rows": 0, "lorries": 0, "qty_qtl": 0,
                 "warn_rows": 0, "date": d, "date_to": d2,
                 "range": is_range, "file": path.name,
                 "sql_ok": LAST_SQL["ok"], "sql_error": LAST_SQL["error"]}
        log_event("report_generated", {"stats": stats})
        return path, stats

    # common look for every data table
    def base_style(n_rows, total_last=True):
        st = [("BACKGROUND", (0, 0), (-1, 0), INK),
              ("LINEBELOW", (0, 0), (-1, 0), 1.2, GOLD),
              ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
              ("TOPPADDING", (0, 0), (-1, -1), 3.5),
              ("BOTTOMPADDING", (0, 0), (-1, -1), 3.5),
              ("LEFTPADDING", (0, 0), (-1, -1), 5),
              ("RIGHTPADDING", (0, 0), (-1, -1), 5)]
        last = n_rows - (1 if total_last else 0)
        for r_ in range(1, last):
            st.append(("LINEBELOW", (0, r_), (-1, r_), 0.25, LINE))
            if r_ % 2 == 0:
                st.append(("BACKGROUND", (0, r_), (-1, r_), ROSE))
        if total_last:
            st += [("LINEABOVE", (0, -1), (-1, -1), 1, MAROON),
                   ("BACKGROUND", (0, -1), (-1, -1), ROSE2)]
        return st

    def grp_key(x):
        return (x["code"] or "").strip() or (x["broker"] or "—").strip()

    # ---- 1. overview: one line per base price ----
    story.append(Spacer(1, 6 * mm))
    story.append(Paragraph("Summary by basis price (as per SB TD5)", h2))
    rows_ = [[P("BASIS PRICE (SB TD5)", head), P("SAUDAS", headr),
              P("BROKERS", headr), P("LORRIES", headr),
              P("QTY (QTL)", headr), P("QTY (MT)", headr),
              P("SHARE OF QTY", headr)]]
    for pr in price_keys:
        xs = [x for x in saudas if x["price"] == pr]
        q = sum(x["qty"] for x in xs)
        rows_.append([P(rs(pr), cellb), P(len(xs), cellr),
                      P(len({grp_key(x) for x in xs}), cellr),
                      P(sum(x["lorries"] for x in xs), cellr),
                      P(q2(q), cellr), P(q2(q / 10), cellr),
                      ShareBar(q / (tot_qty or 1), W * 0.14 - 10, MAROON)])
    rows_.append([P("TOTAL", cellb), P(len(saudas), cellbr),
                  P(len(brokers), cellbr), P(tot_lor, cellbr),
                  P(q2(tot_qty), cellbr), P(q2(tot_qty / 10), cellbr),
                  P("100%", cellbr)])
    ov = Table(rows_, colWidths=[W * f for f in
                                 (0.25, 0.11, 0.11, 0.11, 0.15, 0.13, 0.14)],
               repeatRows=1)
    ov.setStyle(TableStyle(base_style(len(rows_))))
    story.append(ov)

    # ---- 2. detail: base price -> broker -> saudas ----
    #          #   sauda booked  qty   mt  lorr mukam area grade prem deliv  by
    fr = ([5.5, 12, 15, 10, 8.5, 8, 12, 10, 7.5, 7.5, 9.5, 11] if is_range
          else [5.5, 12, 9, 10, 8.5, 8, 13, 11, 8, 7.5, 9.5, 12])
    widths = [w / sum(fr) * W for w in fr]
    NC = len(widths)

    def _when(x):
        """Booking moment as 'dd-mm-yyyy hh:mm:ss' on two short lines."""
        b = str(x.get("booked_at") or "")
        dd = tt = None
        if re.match(r"^\d{4}-\d{2}-\d{2}", b):       # ISO from SQL
            try:
                dt = datetime.fromisoformat(b[:19])
                dd, tt = f"{dt:%d-%m-%Y}", f"{dt:%H:%M:%S}"
            except Exception:
                pass
        if dd is None:
            m = re.match(r"^(\d{2}-\d{2}-\d{4})\s+(\d{2}:\d{2}(?::\d{2})?)",
                         b)
            if not m:
                return b or "—"
            dd, tt = m.group(1), m.group(2)
        # one line: a daily report needs only the time; a range needs both
        return (f"{dd}  {tt}" if is_range else tt)

    story.append(Spacer(1, 8 * mm))
    story.append(Paragraph("Sauda details — grouped by basis price (as per SB TD5), then "
                           "by broker", h2))
    story.append(Paragraph(
        "Each basis price has its own section. Inside it, every broker is "
        "listed once, with that broker's saudas under the name and a "
        "subtotal after them.", note))

    serial = 0
    for pi, pr in enumerate(price_keys):
        xs = [x for x in saudas if x["price"] == pr]
        pq = sum(x["qty"] for x in xs)
        pl = sum(x["lorries"] for x in xs)
        by_b = {}
        for x in xs:
            by_b.setdefault(grp_key(x), []).append(x)
        order = sorted(by_b, key=lambda kk: str(by_b[kk][0]["broker"]).upper())

        # section band
        band = Table([[
            Paragraph(f"<font size=7.5 color='#f2c4cc'>BASIS PRICE (AS PER SB TD5)</font>"
                      f"<br/><b>{rs(pr)}</b>",
                      ParagraphStyle("bp", parent=cell, fontSize=13.5,
                                     leading=16, textColor=colors.white)),
            Paragraph(f"{len(xs)} sauda{'s' if len(xs) != 1 else ''}"
                      f"  ·  {len(order)} broker"
                      f"{'s' if len(order) != 1 else ''}  ·  {pl} lorries"
                      f"  ·  <b>{q2(pq)} Qtl</b>  ({q2(pq / 10)} MT)",
                      ParagraphStyle("bps", parent=cell, alignment=2,
                                     fontSize=9.2, textColor=colors.white)),
        ]], colWidths=[W * 0.4, W * 0.6])
        band.setStyle(TableStyle([
            ("BACKGROUND", (0, 0), (-1, -1), MAROON),
            ("LINEBEFORE", (0, 0), (0, 0), 4, GOLD),
            ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
            ("TOPPADDING", (0, 0), (-1, -1), 5),
            ("BOTTOMPADDING", (0, 0), (-1, -1), 6),
            ("LEFTPADDING", (0, 0), (0, 0), 9),
            ("RIGHTPADDING", (-1, 0), (-1, 0), 9)]))
        story.append(Spacer(1, 6 * mm if pi else 2 * mm))

        # row 0 = the base-price band, row 1 = column heads; both repeat
        # at the top of every page, so a continued section always says
        # which base price it belongs to
        data = [[band] + [""] * (NC - 1), [P("#", headr), P("SAUDA NO.", head), P("BOOKED AT" if not is_range else "BOOKED (DATE / TIME)", head),
                 P("QTY (QTL)", headr), P("QTY (MT)", headr),
                 P("LORRIES", headc), P("MUKAM", head), P("AREA", head),
                 P("GRADE", head), P("PREMIUM", headr), P("DELIVERY", head),
                 P("BOOKED BY", head)]]
        st = [("SPAN", (0, 0), (-1, 0)),
              ("LEFTPADDING", (0, 0), (-1, 0), 0),
              ("RIGHTPADDING", (0, 0), (-1, 0), 0),
              ("TOPPADDING", (0, 0), (-1, 0), 0),
              ("BOTTOMPADDING", (0, 0), (-1, 0), 4),
              ("BACKGROUND", (0, 1), (-1, 1), INK),
              ("LINEBELOW", (0, 1), (-1, 1), 1.2, GOLD),
              ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
              ("TOPPADDING", (0, 1), (-1, -1), 3.2),
              ("BOTTOMPADDING", (0, 0), (-1, -1), 3.2),
              ("LEFTPADDING", (0, 0), (-1, -1), 5),
              ("RIGHTPADDING", (0, 0), (-1, -1), 5)]
        for bk in order:
            items = sorted(by_b[bk], key=lambda z: (str(z["booked_at"]),
                                                     str(z["sauda_no"])))
            b0 = items[0]
            bq = sum(z["qty"] for z in items)
            bl = sum(z["lorries"] for z in items)
            # broker name row -- appears ONCE for all of their saudas
            r0 = len(data)
            data.append([Paragraph(
                f"<font color='#7f0015'><b>{b0['broker']}</b></font>"
                + (f"<font color='#6b7280'>   ·   Code {b0['code']}</font>"
                   if b0["code"] else "")
                + f"<font color='#6b7280'>   ·   {len(items)} sauda"
                  f"{'s' if len(items) != 1 else ''}</font>",
                ParagraphStyle("bh", parent=cell, fontSize=9.2,
                               leading=12))] + [""] * (NC - 1))
            st += [("SPAN", (0, r0), (-1, r0)),
                   ("BACKGROUND", (0, r0), (-1, r0), ROSE),
                   ("LINEBEFORE", (0, r0), (0, r0), 3, MAROON),
                   ("LINEABOVE", (0, r0), (-1, r0), 0.6, ROSE2),
                   ("TOPPADDING", (0, r0), (-1, r0), 5),
                   ("BOTTOMPADDING", (0, r0), (-1, r0), 5)]
            for z in items:
                serial += 1
                data.append([
                    P(serial, cellr), P(z["sauda_no"], cellb), P(_when(z)),
                    P(q2(z["qty"]), cellr), P(q2(z["qty"] / 10), cellr),
                    P(z["lorries"], cellc),
                    P(z["mukam"] or "—"),
                    P(z["area"] or "—"), P(z["grade"] or "—"),
                    P(f"{z['premium']:,.2f}" if z.get("premium") else "—", cellr),
                    P(z["delivery"] or "—"), P(z["booked_by"] or "—")])
                st.append(("LINEBELOW", (0, len(data) - 1),
                           (-1, len(data) - 1), 0.25, LINE))
            if len(items) > 1:
                rs_ = len(data)
                data.append([P(""), P("Broker subtotal", muted), P(""),
                             P(q2(bq), cellbr), P(q2(bq / 10), cellbr),
                             P(bl, cellbc)] + [P("")] * (NC - 6))
                st += [("SPAN", (1, rs_), (2, rs_)),
                       ("TOPPADDING", (0, rs_), (-1, rs_), 2.5),
                       ("BOTTOMPADDING", (0, rs_), (-1, rs_), 4)]
            # page breaks: a broker block of up to 8 rows is never split;
            # a longer one keeps its name with the first saudas and its
            # subtotal with the last, so nothing is ever orphaned
            r1 = len(data) - 1
            if r1 - r0 <= 8:
                st.append(("NOSPLIT", (0, r0), (-1, r1)))
            else:
                st.append(("NOSPLIT", (0, r0), (-1, r0 + 2)))
                st.append(("NOSPLIT", (0, r1 - 2), (-1, r1)))
        st.append(("NOSPLIT", (0, len(data) - 1), (-1, len(data))))
        data.append([P(""), P(f"TOTAL — {rs(pr)}", totst), P(""),
                     P(q2(pq), cellbr), P(q2(pq / 10), cellbr),
                     P(pl, cellbc)] + [P("")] * (NC - 6))
        st += [("SPAN", (1, -1), (2, -1)),
               ("LINEABOVE", (0, -1), (-1, -1), 1, MAROON),
               ("BACKGROUND", (0, -1), (-1, -1), ROSE2),
               ("TOPPADDING", (0, -1), (-1, -1), 5),
               ("BOTTOMPADDING", (0, -1), (-1, -1), 5)]
        t = Table(data, colWidths=widths, repeatRows=2)
        t.setStyle(TableStyle(st))
        story.append(t)

    # grand total bar under the last section
    gt = Table([[P("GRAND TOTAL — ALL BASIS PRICES", ParagraphStyle(
                    "gt", parent=cellb, textColor=colors.white)),
                 P(f"{len(saudas)} saudas  ·  {tot_lor} lorries  ·  "
                   f"<b>{q2(tot_qty)} Qtl</b>  ({q2(tot_qty / 10)} MT)",
                   ParagraphStyle("gtr", parent=cell, alignment=2,
                                  textColor=colors.white))]],
               colWidths=[W * 0.45, W * 0.55])
    gt.setStyle(TableStyle([("BACKGROUND", (0, 0), (-1, -1), MAROON),
                            ("LINEABOVE", (0, 0), (-1, 0), 2, GOLD),
                            ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
                            ("TOPPADDING", (0, 0), (-1, -1), 6),
                            ("BOTTOMPADDING", (0, 0), (-1, -1), 7),
                            ("LEFTPADDING", (0, 0), (-1, -1), 9),
                            ("RIGHTPADDING", (0, 0), (-1, -1), 9)]))
    story.append(Spacer(1, 4 * mm))
    story.append(gt)

    # ---- 3. broker-wise summary (all prices) + area summary ----
    agg = {}
    for x in saudas:
        a = agg.setdefault(grp_key(x), {"name": x["broker"],
                                        "code": x["code"], "n": 0,
                                        "qty": 0.0, "lor": 0,
                                        "prices": set()})
        a["n"] += 1
        a["qty"] += x["qty"]
        a["lor"] += x["lorries"]
        a["prices"].add(x["price"])
    pf = lambda v: f"{v:,.0f}" if float(v).is_integer() else f"{v:,.2f}"
    brow = [[P("BROKER", head), P("CODE", head), P("SAUDAS", headr),
             P("BASIS PRICE(S) (SB TD5)", head), P("LORRIES", headr),
             P("QTY (QTL)", headr), P("SHARE", headr)]]
    # A to Z by broker name (dots and "&" ignored), so a broker is easy to find
    _az = lambda z: (re.sub(r"[^A-Z0-9 ]+", "", str(z["name"] or "").upper()).strip() or "~", str(z["code"] or ""))
    for a in sorted(agg.values(), key=_az):
        brow.append([P(a["name"] or "—", cellb), P(a["code"] or "—"),
                     P(a["n"], cellr),
                     P("  ·  ".join(pf(p_) for p_ in sorted(a["prices"]))
                       or "—"),
                     P(a["lor"], cellr), P(q2(a["qty"]), cellr),
                     ShareBar(a["qty"] / (tot_qty or 1), W * 0.12 - 10, GOLD)])
    brow.append([P("TOTAL", cellb), P(""), P(len(saudas), cellbr), P(""),
                 P(tot_lor, cellbr), P(q2(tot_qty), cellbr),
                 P("100%", cellbr)])
    bt = Table(brow, colWidths=[W * f for f in
                                (0.29, 0.09, 0.07, 0.22, 0.08, 0.13, 0.12)],
               repeatRows=1)
    bt.setStyle(TableStyle(base_style(len(brow))))

    AW = W * 0.5
    area = {}
    for x in saudas:
        a = area.setdefault(x["area"] or "—", {"n": 0, "qty": 0.0})
        a["n"] += 1
        a["qty"] += x["qty"]
    arow = [[P("AREA", head), P("SAUDAS", headr), P("QTY (QTL)", headr),
             P("SHARE", headr)]]
    for nm, a in sorted(area.items(), key=lambda z: -z[1]["qty"]):
        arow.append([P(nm), P(a["n"], cellr), P(q2(a["qty"]), cellr),
                     ShareBar(a["qty"] / (tot_qty or 1), AW * 0.28 - 10,
                              INK)])
    at = Table(arow, colWidths=[AW * f for f in (0.36, 0.14, 0.22, 0.28)],
               repeatRows=1, hAlign="LEFT")
    at.setStyle(TableStyle(base_style(len(arow), total_last=False)))

    h2b = Paragraph("Broker-wise summary (all basis prices, as per SB TD5)", h2)
    h2b.keepWithNext = True
    story += [Spacer(1, 9 * mm), h2b, bt]
    h2a = Paragraph("Area-wise summary", h2)
    h2a.keepWithNext = True
    story += [Spacer(1, 7 * mm), h2a, at]

    # ---- remarks + signature (kept together on one page) ----
    tail = [Spacer(1, 8 * mm), Paragraph("Remarks", h2)]
    for _ in range(2):
        ln = Table([[""]], colWidths=[W])
        ln.setStyle(TableStyle([("LINEBELOW", (0, 0), (-1, -1), 0.5, LINE),
                                ("TOPPADDING", (0, 0), (-1, -1), 8)]))
        tail.append(ln)
    tail.append(Spacer(1, 14 * mm))
    sig = Table([["", "____________________________"],
                 ["", Paragraph("Authorised Signatory",
                                ParagraphStyle("sg", parent=cell,
                                               alignment=1))]],
                colWidths=[W - 70 * mm, 70 * mm])
    sig.setStyle(TableStyle([("TOPPADDING", (0, 0), (-1, -1), 1),
                             ("ALIGN", (1, 0), (1, -1), "CENTER")]))
    tail.append(sig)
    story.append(KeepTogether(tail))
    story += unbooked_section()
    story += deleted_section()                   # the very last section
    story.append(Spacer(1, 4 * mm))
    story.append(Paragraph(_SAP_NOTE, cell))

    doc.build(story)
    stats = {"sheets": len(saudas), "rows": len(saudas),
             "lorries": tot_lor, "qty_qtl": round(tot_qty, 2),
             "warn_rows": 0, "date": d, "date_to": d2,
             "range": is_range, "file": path.name,
             "sql_ok": LAST_SQL["ok"], "sql_error": LAST_SQL["error"]}
    log_event("report_generated", {"stats": stats})
    return path, stats


def generate_pdf_b64(date: str | None = None,
                     date_to: str | None = None) -> dict:
    path, stats = generate_pdf(date, date_to)
    b64 = base64.b64encode(path.read_bytes()).decode()
    return {"ok": True, "pdf_b64": b64, "stats": stats,
            "filename": path.name}


# ===================================================== DAILY SQL CHECK ===
# Every day at SQL_VERIFY_AT (default 00:00, .env) -- and at start-up when
# the last check is more than a day old -- every record in the journal and
# every WhatsApp request this PC holds is looked up in SQL; whatever is
# missing is copied in. The result is logged (event 'sql_verify').
_VERIFY_FILE = config.DATA_DIR / "sql_verify_last.json"
_VERIFY_STATE: dict = {}


def verify_sql(keep_days: int | None = None) -> dict:
    import sauda_store
    keep_days = int(keep_days or int(os.getenv("SQL_JOURNAL_DAYS", "30") or 30))
    out = {"at": datetime.now().isoformat(timespec="seconds"), "ok": False,
           "checked": 0, "missing": 0, "copied": 0, "still_missing": 0}
    if not sauda_store._ok():
        out["error"] = "SQL Server not reachable"
        return out
    sync_local_to_sql()                         # the old fallback files first
    # ---- journal: the newest copy of every record
    saudas, events = {}, {}
    files = sorted(JOURNAL_DIR.glob("*.jsonl")) if JOURNAL_DIR.is_dir() else []
    for f in files:
        try:
            lines = f.read_text(encoding="utf-8").splitlines()
        except Exception:
            continue
        for ln in lines:
            try:
                j = json.loads(ln)
            except Exception:
                continue                        # a torn last line
            (saudas if j.get("t") == "sauda" else events if j.get("t") == "event"
             else {})[str(j.get("k"))] = j.get("r") or {}
    reqs = {}
    for r in _local_requests():
        if isinstance(r, dict) and r.get("no") not in (None, ""):
            reqs[f"{r.get('day')}#{r.get('no')}"[:40]] = r
    out["checked"] = len(saudas) + len(events) + len(reqs)
    try:
        have_s = sauda_store.existing_keys("sauda", list(saudas))
        have_e = sauda_store.existing_keys("event", list(events))
        have_r = sauda_store.existing_keys("request", list(reqs))
    except Exception as e:
        out["error"] = str(e)
        return out
    miss_s = [k for k in saudas if k not in have_s]
    miss_e = [k for k in events if k not in have_e]
    miss_r = [k for k in reqs if k not in have_r]
    out["missing"] = len(miss_s) + len(miss_e) + len(miss_r)
    copied = 0
    for k in miss_s:
        e = saudas[k]
        if sauda_store.upsert_sheet(k, e.get("chat") or "", e.get("summary") or {},
                                    e.get("status") or "confirmed", e.get("audit") or [],
                                    e.get("created_at") or "", e.get("updated_at") or "",
                                    day=e.get("day")):
            copied += 1
    for k in miss_e:
        e = dict(events[k])
        kind = str(e.pop("kind", "event") or "event")
        if sauda_store.log_event(kind, e):
            copied += 1
    if miss_r:
        sauda_store.forget_request_sync(miss_r)
        copied += sauda_store.sync_requests([reqs[k] for k in miss_r])
    out["copied"] = copied
    try:
        left = (len([k for k in miss_s if k not in sauda_store.existing_keys("sauda", miss_s)])
                + len([k for k in miss_e if k not in sauda_store.existing_keys("event", miss_e)])
                + len([k for k in miss_r if k not in sauda_store.existing_keys("request", miss_r)]))
    except Exception as e:
        out["error"] = str(e)
        return out
    out["still_missing"] = left
    out["ok"] = left == 0
    # journal files older than the window go only when everything is in SQL
    if out["ok"]:
        cut = (datetime.now() - timedelta(days=keep_days)).strftime("%Y-%m-%d")
        for f in files:
            if f.stem < cut:
                try:
                    f.unlink()
                except Exception:
                    pass
    print(f"[sql-check] {out['checked']} records checked, {out['missing']} missing in SQL, "
          f"{out['copied']} copied, {out['still_missing']} still missing", flush=True)
    log_event("sql_verify", {"by": "system", "actor_name": "SQL check",
                             "actor_role": "system", "outcome": "ok" if out["ok"] else "missing",
                             "stats": {k: out[k] for k in ("checked", "missing", "copied",
                                                           "still_missing")}})
    return out


def start_sql_verify() -> None:
    """Background: the daily SQL check (and a catch-up after a missed day)."""
    import threading
    import time as _t
    at = config._hhmm(os.getenv("SQL_VERIFY_AT", "00:00")) if hasattr(config, "_hhmm") \
        else "00:00"
    if at == "none":
        at = "00:00"

    def last_day() -> str:
        try:
            return json.loads(_VERIFY_FILE.read_text(encoding="utf-8")).get("day", "")
        except Exception:
            return ""

    def loop():
        _t.sleep(90)                            # let the app settle first
        while True:
            try:
                now = datetime.now()
                today = now.strftime("%Y-%m-%d")
                yesterday = (now - timedelta(days=1)).strftime("%Y-%m-%d")
                done = last_day()
                due_today = now.strftime("%H:%M") >= at and done != today
                missed = done < yesterday       # the app was off over the check time
                if due_today or missed:
                    r = verify_sql()
                    _VERIFY_STATE.update(r)
                    if r.get("ok"):
                        _atomic_write(_VERIFY_FILE, json.dumps({"day": today, **r}))
                    else:
                        _t.sleep(15 * 60)       # SQL down / something left: again soon
                        continue
            except Exception as e:
                print(f"[sql-check] {e}", flush=True)
            _t.sleep(60)
    threading.Thread(target=loop, name="sql-verify", daemon=True).start()
