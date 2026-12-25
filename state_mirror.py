"""Keep the app's small working files in SQL as well as on disk.

Saudas, requests and events already live in SQL. A few small files hold
the app's WORKING state -- open requests and their numbering, the tap
cards, which MR reports were already sent, the booking ledger that stops
a double booking, the contacts workbook. They are copied to SQL whenever
they change, and on start-up any of them that is MISSING on disk (a new
build, a new PC, a wiped folder) is put back from SQL. A file that exists
on disk is never overwritten -- the copy on this PC always wins.

Mirrored under SAUDA_INSTANCE (default LIVE). Two copies of the app that
must not share state need different SAUDA_INSTANCE values in .env.
"""
from __future__ import annotations

import os
from datetime import datetime
import threading
import time
from pathlib import Path

import config

INSTANCE = (os.getenv("SAUDA_INSTANCE", "").strip() or "LIVE")[:40]

# name in SQL -> path on disk
FILES = {
    "whatsapp_bot/requests.json":      config.BASE_DIR / "whatsapp_bot" / "requests.json",
    "whatsapp_bot/polls.json":         config.BASE_DIR / "whatsapp_bot" / "polls.json",
    "whatsapp_bot/polls_options.json": config.BASE_DIR / "whatsapp_bot" / "polls_options.json",
    "whatsapp_bot/arrival_sched.txt":  config.BASE_DIR / "whatsapp_bot" / "arrival_sched.txt",
    "whatsapp_bot/told_admin.txt":     config.BASE_DIR / "whatsapp_bot" / "told_admin.txt",
    "whatsapp_bot/seen_users.txt":     config.BASE_DIR / "whatsapp_bot" / "seen_users.txt",
    "data/request_ledger.json":        config.DATA_DIR / "request_ledger.json",
    "data/mr_live.json":               config.DATA_DIR / "mr_live.json",
    "data/scheduled_reports.json":     config.DATA_DIR / "scheduled_reports.json",
    "data/sap_deleted_flags.json":     config.DATA_DIR / "sap_deleted_flags.json",
    "Sauda_Contacts.xlsx":             config.BASE_DIR / "Sauda_Contacts.xlsx",
}
MAX_BYTES = 8 * 1024 * 1024
_sent: dict = {}                      # name -> (mtime, size) last copied


def restore_missing() -> list:
    """Start-up: put back every mirrored file that is not on disk."""
    try:
        import sauda_store
    except Exception:
        return []
    back = []
    for name, p in FILES.items():
        try:
            if p.exists():
                continue
            body = sauda_store.state_get(INSTANCE, name)
            if not body:
                continue
            p.parent.mkdir(parents=True, exist_ok=True)
            tmp = p.with_name(p.name + ".restore")
            tmp.write_bytes(body)
            tmp.replace(p)
            st = p.stat()
            _sent[name] = (st.st_mtime, st.st_size)
            back.append(name)
        except Exception as e:
            print(f"[state] could not restore {name}: {e}", flush=True)
    if back:
        print(f"[state] restored from the database ({INSTANCE}): {', '.join(back)}", flush=True)
    return back


_RANK = {"pending": 0, "expired": 1, "denied": 2, "booked": 3}


def merge_requests_from_sql(days: int = 3) -> int:
    """Start-up (before the bot runs): the bot's request list
    (whatsapp_bot/requests.json) is completed from SQL table sauda_requests,
    where every request is copied within 2 minutes. After a rebuild, a new
    PC or a deleted app folder, "Sauda Details", "Pending Saudas", slips and
    approvals carry on exactly where they were. A request already on disk
    is replaced only by a newer state from SQL (pending -> booked, etc.)."""
    import json
    from datetime import date, timedelta
    try:
        import sauda_store
    except Exception:
        return 0
    today = date.today()
    rows = sauda_store.load_requests((today - timedelta(days=days)).isoformat(), today.isoformat())
    if not rows:
        return 0
    p = FILES["whatsapp_bot/requests.json"]
    try:
        st = json.loads(p.read_text(encoding="utf-8")) if p.exists() else None
    except Exception:
        st = None
    if not isinstance(st, dict) or not isinstance(st.get("items"), dict):
        st = {"day": today.isoformat(), "seq": 0, "items": {}, "msgs": []}
    items = st["items"]
    cut = datetime.now() - timedelta(days=2)
    changed = 0
    for r in rows:
        if not isinstance(r, dict) or not r.get("day") or r.get("no") in (None, ""):
            continue
        k = f"{r['day']}#{r['no']}"
        try:
            t = datetime.fromisoformat(str(r.get("decided_at") or r.get("received_at") or "")[:19])
        except ValueError:
            t = None
        if r.get("status") != "pending" and t and t < cut:
            continue                                   # older than the bot keeps
        cur = items.get(k)
        if cur is None or _RANK.get(r.get("status"), 0) > _RANK.get(cur.get("status"), 0):
            items[k] = r
            changed += 1
    if not changed:
        return 0
    if st.get("day") == today.isoformat():
        nos = [int(v.get("no") or 0) for v in items.values() if v.get("day") == today.isoformat()]
        st["seq"] = max([int(st.get("seq") or 0)] + nos)
    msgs = list(st.get("msgs") or [])
    for v in items.values():                           # never take the same message twice
        m = str(v.get("msg_id") or "")
        m = m.rsplit(".", 1)[0] if m.rsplit(".", 1)[-1].isdigit() else m   # "<id>.<block>" -> "<id>"
        if m and m not in msgs:
            msgs.append(m)
    st["msgs"] = msgs[-400:]
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_name(p.name + ".restore")
    tmp.write_text(json.dumps(st, ensure_ascii=False, indent=1), encoding="utf-8")
    tmp.replace(p)
    print(f"[state] {changed} request(s) completed from the database", flush=True)
    return changed


def backup_changed() -> int:
    """Copy every mirrored file that changed since its last copy."""
    try:
        import sauda_store
        if not sauda_store._available():
            return 0
    except Exception:
        return 0
    n = 0
    for name, p in FILES.items():
        try:
            if not p.exists():
                continue
            st = p.stat()
            sig = (st.st_mtime, st.st_size)
            if _sent.get(name) == sig or st.st_size > MAX_BYTES:
                continue
            body = p.read_bytes()
            if name.endswith(".json"):
                import json
                json.loads(body.decode("utf-8"))   # never mirror a half-written file
            if sauda_store.state_put(INSTANCE, name, body):
                _sent[name] = sig
                n += 1
        except Exception:
            continue                          # half-written now: next round
    return n


def start(every_s: int = 60) -> None:
    def loop():
        time.sleep(15)
        while True:
            try:
                backup_changed()
            except Exception as e:
                print(f"[state] mirror: {e}", flush=True)
            time.sleep(every_s)
    threading.Thread(target=loop, name="state-mirror", daemon=True).start()
