"""Keep SAP's ZSAUDA_MASTER-DELETED flag equal to SaudaSetu's database.

Whenever a sauda is deleted -- on WhatsApp (Head / Master Broker), in the
Database app (mark deleted, delete permanently, deleted-slip record) -- or
restored, SQL Server changes first. This job then tells SAP, through the
OData service ZSAUDA_DELFLAG_SRV:

    PUT .../SaudaFlagSet('2627000019')   {"SaudaNo": "...", "Deleted": "X"}   deleted
    PUT .../SaudaFlagSet('2627000019')   {"SaudaNo": "...", "Deleted": ""}    restored

It runs every 2 minutes and right after a WhatsApp delete. What SAP already
has is remembered in data/sap_deleted_flags.json (mirrored to SQL), so each
sauda is sent once; if SAP cannot be reached the job simply tries again
next time -- nothing is lost.
"""
from __future__ import annotations

import json
import threading
import time
from datetime import datetime
from pathlib import Path

import config

STATE_FILE = Path(config.DATA_DIR) / "sap_deleted_flags.json"
_LOCK = threading.Lock()
_LAST = {"at": "", "sent": 0, "failed": 0, "waiting": 0, "error": ""}


def enabled() -> bool:
    return bool(getattr(config, "SAP_DELFLAG_SYNC", True)) and bool(_base())


def _base() -> str:
    return str(getattr(config, "SAP_DELFLAG_URL", "") or "").rstrip("/")


def _load() -> dict:
    try:
        return json.loads(STATE_FILE.read_text(encoding="utf-8"))
    except Exception:
        return {"sap": {}, "missing": {}}


def _save(st: dict) -> None:
    STATE_FILE.parent.mkdir(parents=True, exist_ok=True)
    tmp = STATE_FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps(st, indent=1), encoding="utf-8")
    tmp.replace(STATE_FILE)


def _session():
    import sauda_push                      # same SAP login + TLS settings as booking
    return sauda_push._session()


def _token(s) -> str:
    b = _base()
    for url in (f"{b}/", f"{b}/$metadata"):
        r = s.get(url, params=_client(), headers={"X-CSRF-Token": "Fetch"}, timeout=30)
        tok = r.headers.get("x-csrf-token") or r.headers.get("X-CSRF-Token")
        if tok and tok.lower() != "required":
            return tok
        if r.status_code == 404:
            raise RuntimeError("SAP service ZSAUDA_DELFLAG_SRV not found (404) -- "
                               "register it in /IWFND/MAINT_SERVICE")
        if r.status_code in (401, 403):
            raise RuntimeError(f"SAP refused the login ({r.status_code}) -- check the PFCG role "
                               "for ZSAUDA_DELFLAG_SRV")
    raise RuntimeError("SAP gave no CSRF token")


def _client() -> dict:
    c = str(getattr(config, "SAUDA_PUSH_CLIENT", "") or "")
    return {"sap-client": c} if c else {}


def _send(s, tok, no: str, flag: str) -> tuple:
    """-> ("ok" | "missing" | "error", text)"""
    url = f"{_base()}/SaudaFlagSet('{no}')"
    r = s.put(url, params=_client(), timeout=30,
              headers={"X-CSRF-Token": tok, "Content-Type": "application/json",
                       "Accept": "application/json"},
              data=json.dumps({"SaudaNo": no, "Deleted": flag}))
    if r.status_code in (200, 204):
        return "ok", ""
    txt = ""
    try:
        txt = r.json()["error"]["message"]["value"]
    except Exception:
        txt = (r.text or "")[:200]
    if "not found" in txt.lower():
        return "missing", txt
    return "error", f"HTTP {r.status_code}: {txt}"


def _get(s, no: str) -> dict:
    """SAP's current flag for one sauda: {"ok", "deleted": 'X'|'', "missing", "error"}"""
    r = s.get(f"{_base()}/SaudaFlagSet('{no}')", params=_client(), timeout=30,
              headers={"Accept": "application/json"})
    if r.status_code == 200:
        try:
            d = r.json().get("d") or {}
            return {"ok": True, "deleted": "X" if str(d.get("Deleted") or "").strip().upper() == "X" else ""}
        except Exception:
            return {"ok": False, "error": "unreadable answer from SAP"}
    txt = ""
    try:
        txt = r.json()["error"]["message"]["value"]
    except Exception:
        txt = (r.text or "")[:200]
    if "not found" in txt.lower():
        return {"ok": False, "missing": True, "error": txt}
    return {"ok": False, "error": f"HTTP {r.status_code}: {txt[:160]}"}


def read_flag(no: str) -> dict:
    """Ask SAP right now: is this sauda deleted in ZSAUDA_MASTER?"""
    if not enabled():
        return {"ok": False, "error": "SAP check is off (SAP_DELFLAG_SYNC=0)"}
    try:
        return _get(_session(), str(no).strip())
    except Exception as e:
        return {"ok": False, "error": f"{type(e).__name__}: {str(e)[:160]}"}


def full_check(progress=None) -> dict:
    """The Sync button: READ SAP for every sauda that should be deleted (and
    every one restored since), and fix each one that does not match SQL.
    -> {"checked", "already_ok", "fixed_deleted", "fixed_restored", "not_in_sap", "errors", "error"}"""
    out = {"checked": 0, "already_ok": 0, "fixed_deleted": 0, "fixed_restored": 0,
           "not_in_sap": 0, "errors": 0, "error": "", "details": []}
    if not enabled():
        out["error"] = "SAP check is off (SAP_DELFLAG_SYNC=0 in .env)"
        return out
    want = wanted()
    if want is None:
        out["error"] = "the SaudaSetu database (SQL Server) is not reachable"
        return out
    with _LOCK:
        st = _load()
        sap, missing = st.setdefault("sap", {}), st.setdefault("missing", {})
        try:
            s = _session()
            tok = _token(s)
        except Exception as e:
            out["error"] = str(e)
            return out
        nos = sorted(set(want) | {n for n, v in sap.items() if v == "X"})
        for i, n in enumerate(nos, 1):
            should = "X" if n in want else ""
            if progress:
                progress(i, len(nos))
            out["checked"] += 1
            try:
                g = _get(s, n)
                if g.get("missing"):
                    out["not_in_sap"] += 1
                    missing[n] = datetime.now().isoformat(timespec="seconds")
                    out["details"].append(f"{n}: not in SAP")
                    continue
                if not g.get("ok"):
                    raise RuntimeError(g.get("error"))
                if g["deleted"] == should:
                    out["already_ok"] += 1
                else:
                    res, txt = _send(s, tok, n, should)
                    if res == "missing":
                        out["not_in_sap"] += 1
                        missing[n] = datetime.now().isoformat(timespec="seconds")
                        out["details"].append(f"{n}: not in SAP")
                        continue
                    if res != "ok":
                        raise RuntimeError(txt)
                    out["fixed_deleted" if should else "fixed_restored"] += 1
                    out["details"].append(f"{n}: SAP set to {'X (deleted)' if should else 'blank (active)'}")
                    _log(n, should, "ok (sync button)", "")
                if should:
                    sap[n] = "X"
                else:
                    sap.pop(n, None)
                missing.pop(n, None)
            except Exception as e:
                out["errors"] += 1
                out["details"].append(f"{n}: {str(e)[:120]}")
        _save(st)
    _LAST.update(at=datetime.now().isoformat(timespec="seconds"),
                 waiting=out["errors"], error=(out["details"][-1] if out["errors"] else ""))
    return out


def wanted() -> dict:
    """{sauda_no: 'X'} for every sauda that is deleted in SaudaSetu (no
    active record left -- also permanently deleted ones)."""
    import sauda_store
    if not sauda_store._ok():
        return None
    return {n: "X" for n in sauda_store.deleted_only_nos(max_age_s=0)
            if n and n.isdigit() and len(n) == 10}


def sync() -> dict:
    """Bring SAP in line with SQL. Safe to call any time; one run at a time."""
    if not enabled():
        return {"ok": False, "skipped": "SAP_DELFLAG_SYNC is off"}
    if not _LOCK.acquire(blocking=False):
        return {"ok": True, "skipped": "already running"}
    try:
        want = wanted()
        if want is None:
            return {"ok": False, "skipped": "database not reachable"}
        st = _load()
        sap, missing = st.setdefault("sap", {}), st.setdefault("missing", {})
        # "not found in SAP" is tried again once a day (it may be created later)
        now_s = datetime.now()
        for n, t in list(missing.items()):
            try:
                if (now_s - datetime.fromisoformat(t)).total_seconds() > 86400:
                    missing.pop(n, None)
            except ValueError:
                missing.pop(n, None)
        todo = [(n, "X") for n in want if sap.get(n) != "X" and n not in missing]
        todo += [(n, "") for n, v in sap.items() if v == "X" and n not in want]   # restored
        _LAST.update(at=datetime.now().isoformat(timespec="seconds"), waiting=len(todo))
        if not todo:
            return {"ok": True, "sent": 0}
        s = _session()
        tok = _token(s)
        sent = failed = 0
        last_err = ""
        for n, flag in todo:
            try:
                res, txt = _send(s, tok, n, flag)
            except Exception as e:
                res, txt = "error", f"{type(e).__name__}: {e}"
            if res == "ok":
                if flag == "X":
                    sap[n] = "X"
                else:
                    sap.pop(n, None)
                missing.pop(n, None)
                sent += 1
                _log(n, flag, "ok", "")
            elif res == "missing":
                missing[n] = datetime.now().isoformat(timespec="seconds")
                _log(n, flag, "not in SAP", txt)
            else:
                failed += 1
                last_err = txt
                if "403" in txt or "CSRF" in txt.upper():
                    tok = _token(s)                    # token expired: one fresh token
            _save(st)
        _LAST.update(sent=sent, failed=failed, waiting=failed, error=last_err)
        if sent or failed:
            print(f"[sap-deleted] SAP flag: {sent} updated, {failed} waiting"
                  + (f" ({last_err[:120]})" if last_err else ""), flush=True)
        return {"ok": True, "sent": sent, "failed": failed}
    except Exception as e:
        _LAST.update(error=f"{type(e).__name__}: {e}")
        print(f"[sap-deleted] waiting -- {e}", flush=True)
        return {"ok": False, "error": str(e)}
    finally:
        _LOCK.release()


def _log(no, flag, outcome, txt):
    try:
        import report_gen
        report_gen.log_event("sap_deleted_flag", {
            "sauda_no": no, "deleted": flag or "(restored)", "outcome": outcome,
            "by": "SaudaSetu", "detail": txt[:200]})
    except Exception:
        pass


def status() -> dict:
    return dict(_LAST)


def sync_soon() -> None:
    """After a WhatsApp delete: tell SAP within seconds (in the background)."""
    threading.Thread(target=lambda: (time.sleep(3), sync()), daemon=True).start()


def start(every_s: int = 120) -> None:
    if not enabled():
        print("[sap-deleted] off (SAP_DELFLAG_SYNC=0)", flush=True)
        return

    def loop():
        time.sleep(45)
        while True:
            try:
                sync()
            except Exception as e:
                print(f"[sap-deleted] {e}", flush=True)
            time.sleep(every_s)
    threading.Thread(target=loop, daemon=True, name="sap-deleted-flags").start()
