"""The web control panel: one Flask app that serves the page and its API.

It runs inside the same process as the SaudaSetu engine (master_launcher),
so it sees exactly what the desktop window saw. In safe mode there is no
engine -- only the pages that can repair a broken setting or file.

Security model: this panel can edit code and create saudas, so
  * it listens on 127.0.0.1 unless a password is set AND WEB_HOST says so
  * the Host header must be one of our names (stops DNS rebinding)
  * every change needs a custom header a foreign site cannot send
  * untrusted text (WhatsApp messages, SAP names) is only ever sent as JSON
"""
from __future__ import annotations
import hashlib
import io
import json
import os
import re
import secrets
import subprocess
import sys
import threading
import time
import uuid
import zipfile
from datetime import date, datetime, timedelta
from pathlib import Path

from flask import Flask, Response, jsonify, request, send_file, send_from_directory, session
from werkzeug.exceptions import HTTPException
from werkzeug.security import check_password_hash, generate_password_hash

from webapp import envfile
from webapp.codefiles import FileError, Files

BASE = Path(__file__).resolve().parent.parent
DATA = BASE / "data"
ENV = BASE / ".env"
UI_FILE = DATA / "web_ui.json"
AUTH_FILE = DATA / "web_auth.json"
KEY_FILE = DATA / "web_secret.key"
LOGO_FILE = DATA / "web_logo.png"
SLIP_LOGO = BASE / "assets" / "stil_logo.png"
STATIC = Path(__file__).resolve().parent / "static"

files = Files(BASE)
_env_at_start = envfile.values(ENV)
_source_changed = False
_drafts: dict = {}
_drafts_lock = threading.Lock()


class UserError(Exception):
    """A problem the person at the screen can act on."""


# ------------------------------------------------------------ small files --
def _read_json(p: Path, default):
    try:
        d = json.loads(p.read_text(encoding="utf-8"))
        return d if isinstance(d, type(default)) else default
    except Exception:
        return default


def _write_json(p: Path, d) -> None:
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_name(p.name + ".tmp")
    tmp.write_text(json.dumps(d, ensure_ascii=False, indent=1), encoding="utf-8")
    tmp.replace(p)


def _secret_key() -> bytes:
    if not KEY_FILE.exists():
        KEY_FILE.parent.mkdir(parents=True, exist_ok=True)
        KEY_FILE.write_text(secrets.token_hex(32), encoding="ascii")
    return KEY_FILE.read_text(encoding="ascii").strip().encode()


# On a server (Docker) the panel is reachable from elsewhere, always over
# https, so it stays locked until a password is set and can never lose it.
SERVER = os.getenv("SAUDASETU_SERVER") == "1"
MIN_PASSWORD = 10 if SERVER else 8


def password_hash() -> str:
    return str(_read_json(AUTH_FILE, {}).get("hash") or "")


def set_password(pw: str) -> str:
    h = generate_password_hash(pw)
    _write_json(AUTH_FILE, {"hash": h})
    return h


def booking_now() -> bool:
    """A sauda is on its way to SAP. Leaving now would lose the answer."""
    s = sys.modules.get("service")
    return any(lk.locked() for lk in list(getattr(s, "_key_locks", {}).values()))


# -------------------------------------------------------------- appearance --
UI_DEFAULT = {
    "appName": "SaudaSetu", "tagline": "WhatsApp to SAP", "theme": "auto",
    "accent": "#9b1230", "radius": 18, "density": "comfortable", "fontSize": 15,
    "startPage": "dashboard", "refreshSeconds": 8, "nav": [], "hidden": [],
    "widgets": {"kpis": True, "trend": True, "brokers": True, "health": True, "schedule": True},
    "links": [], "customCss": "",
}


def _clean_ui(d: dict) -> dict:
    o = json.loads(json.dumps(UI_DEFAULT))

    def num(k, lo, hi):
        try:
            o[k] = max(lo, min(hi, int(d.get(k, o[k]))))
        except (TypeError, ValueError):
            pass
    o["appName"] = str(d.get("appName") or o["appName"]).strip()[:40] or UI_DEFAULT["appName"]
    o["tagline"] = str(d.get("tagline", o["tagline"]))[:60]
    if d.get("theme") in ("auto", "light", "dark"):
        o["theme"] = d["theme"]
    if d.get("density") in ("comfortable", "compact"):
        o["density"] = d["density"]
    if re.fullmatch(r"#[0-9a-fA-F]{6}", str(d.get("accent") or "")):
        o["accent"] = d["accent"].lower()
    num("radius", 0, 24)
    num("fontSize", 13, 19)
    num("refreshSeconds", 3, 120)
    ids = lambda v: [x for x in (v or []) if isinstance(x, str) and re.fullmatch(r"[a-z]{2,20}", x)][:40] \
        if isinstance(v, list) else []                                          # noqa: E731
    o["nav"], o["hidden"] = ids(d.get("nav")), [x for x in ids(d.get("hidden")) if x != "customize"]
    if re.fullmatch(r"[a-z]{2,20}", str(d.get("startPage") or "")):
        o["startPage"] = d["startPage"]
    if isinstance(d.get("widgets"), dict):
        o["widgets"] = {k: bool(d["widgets"].get(k, True)) for k in UI_DEFAULT["widgets"]}
    for x in (d.get("links") or [])[:12] if isinstance(d.get("links"), list) else []:
        if isinstance(x, dict) and re.match(r"https?://\S+$", str(x.get("url") or "")):
            o["links"].append({"label": str(x.get("label") or x["url"])[:40], "url": str(x["url"])[:500]})
    o["customCss"] = str(d.get("customCss") or "")[:50_000]
    return o


# --------------------------------------------------------------------- app --
def create_app(engine=None, safe_error: str = "", domain: str = "saudasetu.localhost",
               lan: bool = False) -> Flask:
    """engine = the master_launcher module, or None in safe mode."""
    app = Flask(__name__, static_folder=None)
    app.secret_key = _secret_key()
    app.config.update(SESSION_COOKIE_NAME="saudasetu", SESSION_COOKIE_HTTPONLY=True,
                      SESSION_COOKIE_SAMESITE="Strict", SESSION_COOKIE_SECURE=SERVER, MAX_CONTENT_LENGTH=12 * 1024 * 1024,
                      PERMANENT_SESSION_LIFETIME=timedelta(days=14))
    hosts = {"localhost", "127.0.0.1", domain}
    fails = {"n": 0, "until": 0.0}
    found = {"n": 0}                         # updates waiting on GitHub
    git_lock = threading.Lock()

    def body() -> dict:
        d = request.get_json(silent=True)
        return d if isinstance(d, dict) else {}

    def arg_day(v, default: date) -> date:
        if not v:
            return default
        try:
            return date.fromisoformat(str(v)[:10])
        except ValueError:
            raise UserError("Choose a valid date.")

    def need_engine():
        if engine is None:
            raise UserError("SaudaSetu is in safe mode. Fix the problem shown at the top, then restart.")

    def svc(method: str, path: str, payload=None, params=None, timeout=60) -> dict:
        """Call SaudaSetu's own local service."""
        need_engine()
        import config
        import requests
        s = requests.Session()
        s.trust_env = False
        try:
            r = s.request(method, f"http://{config.SERVICE_HOST}:{config.SERVICE_PORT}{path}",
                          json=payload, params=params, timeout=timeout)
        except requests.Timeout:
            raise UserError("SaudaSetu's service took too long to answer. Try again in a minute.")
        except requests.RequestException:
            raise UserError("SaudaSetu's service is still starting. Try again in a few seconds.")
        try:
            return r.json()
        except ValueError:
            raise UserError(f"SaudaSetu's service answered with an error ({r.status_code}). See Logs.")

    def signed_in() -> bool:
        h = password_hash()
        if not h:
            return not SERVER
        return session.get("v") == hashlib.sha256(h.encode()).hexdigest()[:24]

    # ------------------------------------------------------------ guards --
    @app.before_request
    def guard():
        host = (request.host or "").rsplit(":", 1)[0].strip("[]").lower()
        ip_ok = lan and re.fullmatch(r"\d{1,3}(\.\d{1,3}){3}", host)
        if host not in hosts and not ip_ok:
            return Response("Unknown address. Open the panel on its own domain.", 421)
        if request.path.startswith("/api/"):
            if request.method != "GET" and request.headers.get("X-SaudaSetu") != "1":
                return jsonify(ok=False, error="This request did not come from the panel."), 403
            if request.path not in ("/api/session", "/api/login", "/api/logo") and not signed_in():
                return jsonify(ok=False, error="Please sign in.", signin=True), 401
        return None

    @app.after_request
    def headers(r):
        r.headers["X-Content-Type-Options"] = "nosniff"
        r.headers["X-Frame-Options"] = "DENY"
        r.headers["Referrer-Policy"] = "no-referrer"
        r.headers["Content-Security-Policy"] = (
            "default-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data: blob:; "
            "frame-src blob:; object-src 'none'; base-uri 'none'; form-action 'self'; "
            "frame-ancestors 'none'")
        r.headers["Cache-Control"] = "no-store" if request.path.startswith("/api/") else "no-cache"
        return r

    @app.errorhandler(Exception)
    def on_error(e):
        if isinstance(e, HTTPException):
            return jsonify(ok=False, error=e.description), e.code
        # Not imported here: that loads config.py, which may be the broken file.
        sheet_error = getattr(sys.modules.get("webapp.sheets"), "SheetError", UserError)
        if isinstance(e, (UserError, FileError, sheet_error)):
            return jsonify(ok=False, error=str(e)), 400
        if isinstance(e, PermissionError):
            return jsonify(ok=False, error="Windows would not allow that file to be changed. "
                                           "Close it in other programs, then try again."), 400
        import traceback
        print(f"[web] {request.path}: {traceback.format_exc()}", flush=True)
        return jsonify(ok=False, error=f"Something went wrong ({type(e).__name__}). "
                                       "The details are in Logs."), 500

    # -------------------------------------------------------------- page --
    @app.get("/")
    def index():
        return send_from_directory(STATIC, "index.html")

    @app.get("/static/<path:name>")
    def static_file(name):
        return send_from_directory(STATIC, name)

    @app.get("/favicon.ico")
    def favicon():
        return send_from_directory(BASE, "saudasetu.ico")

    # ----------------------------------------------------------- sign-in --
    @app.get("/api/session")
    def api_session():
        ok = signed_in()
        ui = _clean_ui(_read_json(UI_FILE, {}))
        return jsonify(ok=True, signedIn=ok, hasPassword=bool(password_hash()),
                       server=SERVER, minPassword=MIN_PASSWORD,
                       ui=ui if ok else {k: ui[k] for k in
                                         ("appName", "tagline", "theme", "accent", "radius", "fontSize")},
                       safe=safe_error if ok else "")

    @app.post("/api/login")
    def api_login():
        if time.time() < fails["until"]:
            raise UserError("Too many wrong passwords. Wait 30 seconds, then try again.")
        h = password_hash()
        if SERVER and not h:
            raise UserError("No password has been set yet. Finish CLICK ME on the server first.")
        if h and not check_password_hash(h, str(body().get("password") or "")):
            fails["n"] += 1
            if fails["n"] >= 5:
                fails.update(n=0, until=time.time() + 30)
            raise UserError("Wrong password.")
        fails["n"] = 0
        session.permanent = True
        session["v"] = hashlib.sha256(h.encode()).hexdigest()[:24]
        return jsonify(ok=True)

    @app.post("/api/logout")
    def api_logout():
        session.clear()
        return jsonify(ok=True)

    @app.post("/api/password")
    def api_password():
        b, h = body(), password_hash()
        if h and not check_password_hash(h, str(b.get("current") or "")):
            raise UserError("The current password is wrong.")
        new = str(b.get("new") or "")
        if not new:
            if SERVER or envfile.values(ENV).get("WEB_HOST", "").strip() not in ("", "127.0.0.1"):
                raise UserError("The panel is open to your network, so it must keep a password.")
            AUTH_FILE.unlink(missing_ok=True)
            session.clear()
            return jsonify(ok=True)
        if len(new) < MIN_PASSWORD:
            raise UserError(f"Use at least {MIN_PASSWORD} characters.")
        nh = set_password(new)
        session.permanent = True
        session["v"] = hashlib.sha256(nh.encode()).hexdigest()[:24]
        return jsonify(ok=True)

    # ------------------------------------------------------------ status --
    @app.get("/api/status")
    def api_status():
        out = {"ok": True, "safe": safe_error, "restartNeeded": _restart_needed(),
               "updates": found["n"] if (BASE / ".git").exists() else None,
               "now": datetime.now().isoformat(timespec="seconds")}
        if engine is None:
            return jsonify(out)
        import config
        with engine._snapshot_lock:
            st = dict(engine._snapshot)
        bot_up = engine._bot_proc is not None and engine._bot_proc.poll() is None
        paired = engine._paired()
        paused = engine._bot_paused.is_set()
        qr = engine.BOT_DIR / "whatsapp_qr.png"
        has_qr = bot_up and qr.exists() and qr.stat().st_mtime >= engine._APP_STARTED - 5
        out.update(
            checked=bool(st), target=config.SAP_TARGET, instance=os.getenv("SAUDA_INSTANCE", ""),
            startedAt=datetime.fromtimestamp(engine._APP_STARTED).isoformat(timespec="seconds"),
            service={"up": bool(st.get("service_up")),
                     "error": engine._service_error[0] if engine._service_error else ""},
            masters={"state": "ok" if st.get("masters_ok") else "warn" if st.get("vendors") else "bad",
                     "brokers": st.get("vendors") or 0, "mukams": st.get("areas") or 0,
                     "source": st.get("vendor_source") or ""},
            push={"ok": bool(st.get("push_ok")), "detail": st.get("push_detail") or "",
                  "client": st.get("push_client") or config.SAUDA_PUSH_CLIENT},
            bot={"state": "paused" if paused else "connected" if bot_up and paired
                 else "qr" if has_qr else "starting" if bot_up or not engine._bot_error else "error",
                 "running": bot_up, "error": engine._bot_error})
        try:
            import contacts
            out["contacts"] = {"users": len(contacts.users()), "brokers": len(contacts.brokers()),
                               "management": len(contacts.management()),
                               "warnings": list(contacts._cache.get("warnings") or [])}
        except Exception as e:
            out["contacts"] = {"error": str(e)[:200]}
        try:
            import sauda_store
            on = bool(sauda_store._sql_configured())
            out["sql"] = {"configured": on, "ok": on and not sauda_store._sql_down(),
                          "error": sauda_store.LAST_ERROR.get("text") or "",
                          "neon": bool(sauda_store._nb())}
        except Exception as e:
            out["sql"] = {"configured": False, "ok": False, "error": str(e)[:200]}
        return jsonify(out)

    def _restart_needed() -> bool:
        return _source_changed or envfile.values(ENV) != _env_at_start

    # ------------------------------------------------------------ saudas --
    def _flat(r: dict) -> dict:
        s = r.get("summary") if isinstance(r.get("summary"), dict) else {}

        def pick(*ks):
            for src in (r, s):
                for k in ks:
                    if src.get(k) not in (None, ""):
                        return src[k]
            return ""

        def num(v):
            try:
                return float(v)
            except (TypeError, ValueError):
                return 0.0
        booked = str(s.get("booked_at") or s.get("created_at") or r.get("created_at") or "")
        return {"no": str(pick("sauda_no")), "day": str(pick("day") or booked)[:10],
                "broker": pick("broker_name"), "code": str(pick("broker_code")),
                "qty": num(pick("total_qty_qtl", "qty_qtl")),
                "lorries": num(pick("total_lorries", "lorries")),
                "price": num(pick("price_basis", "price")),
                "premium": str(pick("premium")), "mukam": pick("mukam"),
                "area": pick("area_code"), "grade": pick("grade"),
                "delivery": str(pick("delivery_text", "delivery_date")), "bookedAt": booked[:19],
                "bookedBy": s.get("booked_by_name") or s.get("booked_by") or r.get("entered_by") or "",
                "source": r.get("source") or "bot", "deleted": bool(r.get("is_deleted")),
                "deletedAt": str(r.get("deleted_at") or "")[:19], "deletedBy": r.get("deleted_by") or "",
                "deleteReason": r.get("delete_reason") or ""}

    def _saudas(a: date, b: date, query="", show="active") -> tuple[list, str]:
        """(rows, where they came from: sql | neon | local)"""
        need_engine()
        import sauda_store
        try:
            raw = sauda_store.list_saudas(a.isoformat(), b.isoformat(), query, show)
            src = "neon" if any(r.get("standby") for r in raw) or sauda_store._sql_down() else "sql"
            return [_flat(r) for r in raw], src
        except Exception:
            import report_gen
            raw, d = [], a
            while d <= b:                       # this PC's own day files
                raw += [{**e, "day": d.isoformat()} for e in
                        report_gen._load_day_file_only(d.isoformat())]
                d += timedelta(days=1)
        rows = [x for x in map(_flat, raw) if x["no"]]
        q = query.strip().upper()
        if q:
            rows = [x for x in rows if any(q in str(x[k]).upper()
                                           for k in ("no", "broker", "code", "mukam", "grade"))]
        rows = [] if show == "deleted" else rows
        return sorted(rows, key=lambda x: x["bookedAt"], reverse=True), "local"

    def _range():
        t = date.today()
        a, b = arg_day(request.args.get("from"), t), arg_day(request.args.get("to"), t)
        if a > b:
            a, b = b, a
        if (b - a).days > 731:
            raise UserError("Choose a period of two years or less.")
        return a, b

    @app.get("/api/overview")
    def api_overview():
        days = max(7, min(90, request.args.get("days", 14, type=int)))
        t = date.today()
        a = t - timedelta(days=days - 1)
        rows, src = _saudas(a, t)
        by = {(a + timedelta(days=i)).isoformat(): {"qty": 0.0, "lorries": 0.0, "count": 0}
              for i in range(days)}
        brokers: dict = {}
        for r in rows:
            d = by.get(r["day"])
            if d is not None:
                d["qty"] += r["qty"]
                d["lorries"] += r["lorries"]
                d["count"] += 1
            brokers[r["broker"] or "?"] = brokers.get(r["broker"] or "?", 0) + r["qty"]
        td = [r for r in rows if r["day"] == t.isoformat()]
        qty = sum(r["qty"] for r in td)
        reqs = _requests()
        return jsonify(ok=True, source=src, days=[{"day": k, **v} for k, v in by.items()],
                       brokers=[{"name": k, "qty": v} for k, v in
                                sorted(brokers.items(), key=lambda x: -x[1])[:6]],
                       today={"count": len(td), "qty": qty, "lorries": sum(r["lorries"] for r in td),
                              "avg": (sum(r["price"] * r["qty"] for r in td) / qty) if qty else 0,
                              "waiting": sum(1 for r in reqs if r["status"] == "pending")},
                       latest=rows[:5])

    @app.get("/api/saudas")
    def api_saudas():
        a, b = _range()
        show = request.args.get("show", "active")
        rows, src = _saudas(a, b, request.args.get("q", "")[:60],
                            show if show in ("active", "deleted", "all") else "active")
        return jsonify(ok=True, rows=rows, source=src)

    @app.get("/api/saudas.xlsx")
    def api_saudas_xlsx():
        a, b = _range()
        show = request.args.get("show", "active")
        rows, _ = _saudas(a, b, request.args.get("q", "")[:60],
                          show if show in ("active", "deleted", "all") else "active")
        cols = [("Sauda no", "no"), ("Date", "day"), ("Broker", "broker"), ("Code", "code"),
                ("Qty (Qtl)", "qty"), ("Lorries", "lorries"), ("Basis price", "price"),
                ("Premium", "premium"), ("Mukam", "mukam"), ("Area", "area"), ("Grade", "grade"),
                ("Delivery", "delivery"), ("Booked at", "bookedAt"), ("Booked by", "bookedBy"),
                ("Deleted", "deleted"), ("Delete reason", "deleteReason")]
        return _xlsx("Saudas", cols, rows, f"saudas_{a}_{b}.xlsx")

    def _xlsx(title, cols, rows, name):
        from openpyxl import Workbook
        from openpyxl.styles import Font
        wb = Workbook()
        ws = wb.active
        ws.title = title
        ws.append([c[0] for c in cols])
        for c in ws[1]:
            c.font = Font(bold=True)
        for r in rows:
            ws.append([None] * len(cols))
            for i, (_, k) in enumerate(cols, 1):
                v = r.get(k, "")
                v = ("Yes" if v else "") if isinstance(v, bool) else v
                c = ws.cell(row=ws.max_row, column=i, value=v)
                if isinstance(v, str) and v[:1] == "=":
                    c.data_type = "s"
        for i, (h, k) in enumerate(cols, 1):
            ws.column_dimensions[ws.cell(row=1, column=i).column_letter].width = \
                min(48, max([len(h)] + [len(str(r.get(k, ""))) for r in rows[:300]]) + 2)
        ws.freeze_panes = "A2"
        buf = io.BytesIO()
        wb.save(buf)
        buf.seek(0)
        return send_file(buf, as_attachment=True, download_name=name)

    def _no(v) -> str:
        n = str(v or "").strip()
        if not re.fullmatch(r"[0-9A-Za-z-]{1,20}", n):
            raise UserError("That is not a sauda number.")
        return n

    @app.get("/api/saudas/<no>/slip")
    def api_slip(no):
        r = svc("GET", "/sauda/slip", params={"no": _no(no)})
        if not r.get("ok"):
            raise UserError(r.get("error") or "The slip could not be made.")
        return jsonify(ok=True, image=r["png_b64"], filename=r["filename"])

    def _who_why(b):
        who, why = str(b.get("by") or "").strip()[:80], str(b.get("reason") or "").strip()[:300]
        if len(who) < 2 or len(why) < 3:
            raise UserError("Enter your name and a reason.")
        return who, why

    def _tell_sap():
        try:
            import sap_flag_sync
            sap_flag_sync.sync_soon()
        except Exception as e:
            print(f"[web] SAP flag sync: {e}", flush=True)

    @app.post("/api/saudas/<no>/delete")
    def api_delete(no):
        need_engine()
        who, why = _who_why(body())
        import sauda_store
        try:
            r = sauda_store.mark_deleted(_no(no), by=f"{who} (Web panel)", requested_by=who,
                                         reason=why, via="web")
        except RuntimeError:
            raise UserError("The SQL database is not reachable, so nothing was deleted. Try again later.")
        if not r.get("marked"):
            raise UserError(f"Sauda {no} was not found, or it is already deleted.")
        _tell_sap()
        return jsonify(ok=True)

    @app.post("/api/saudas/<no>/restore")
    def api_restore(no):
        need_engine()
        who, why = _who_why(body())
        import sauda_store
        try:
            r = sauda_store.restore(_no(no), by=f"{who} (Web panel)", reason=why)
        except RuntimeError:
            raise UserError("The SQL database is not reachable, so nothing was restored. Try again later.")
        if not r.get("restored"):
            raise UserError(f"Sauda {no} was not restored. An active sauda with this number may exist.")
        _tell_sap()
        return jsonify(ok=True)

    @app.post("/api/sap/sync-deleted")
    def api_sync_deleted():
        r = svc("POST", "/sap/deleted/sync", {}, timeout=1800)
        if r.get("error"):
            raise UserError(r["error"])
        return jsonify(ok=True, result=r)

    # ----------------------------------------------------------- booking --
    # The draft stays on the server: what is confirmed is exactly what was
    # checked and shown, whatever the browser sends.
    @app.get("/api/booking/template")
    def api_template():
        import sauda_parser
        return jsonify(ok=True, template=sauda_parser.TEMPLATE)

    @app.get("/api/brokers/search")
    def api_broker_search():
        need_engine()
        import mapper
        q = mapper._normalise(request.args.get("q", ""))
        out = []
        for v in mapper._load_vendors() if len(q) >= 2 else []:
            if q in mapper._normalise(v["name"]) or str(v["code"]).startswith(q):
                out.append({"name": v["name"], "code": v["code"]})
                if len(out) == 12:
                    break
        return jsonify(ok=True, rows=out)

    @app.get("/api/mukams")
    def api_mukams():
        need_engine()
        import mapper
        return jsonify(ok=True, rows=sorted({a["mukam"] for a in mapper._load_areas() if a.get("mukam")}))

    @app.post("/api/booking/draft")
    def api_draft():
        text = str(body().get("text") or "")[:5000]
        if not text.strip():
            raise UserError("Paste a broker message or fill in the form first.")
        r = svc("POST", "/sauda/parse", {"text": text, "strict": True})
        out = {"ok": True, "ready": bool(r.get("ok")), "sauda": r.get("sauda") or {},
               "missing": r.get("missing") or [], "errors": r.get("errors") or [],
               "warnings": r.get("warnings") or [], "unknown": r.get("unknown_lines") or []}
        if out["ready"]:
            did = uuid.uuid4().hex
            now = time.time()
            with _drafts_lock:
                for k in [k for k, v in _drafts.items() if now - v["at"] > 3600]:
                    del _drafts[k]
                _drafts[did] = {"at": now, "sauda": out["sauda"],
                                "key": f"{date.today().isoformat()}#web#{did}"}
            out["draft"] = did
        return jsonify(out)

    @app.post("/api/booking/confirm")
    def api_confirm():
        b = body()
        who = str(b.get("by") or "").strip()[:60]
        if len(who) < 2:
            raise UserError("Enter your name, so the record shows who booked it.")
        with _drafts_lock:
            d = _drafts.get(str(b.get("draft") or ""))
        if not d or time.time() - d["at"] > 3600:
            raise UserError("This draft has expired. Check the details again to make a new one.")
        try:
            r = svc("POST", "/sauda/push", {
                "sauda": d["sauda"], "request_key": d["key"], "force": bool(b.get("force")),
                "by": "web-panel", "by_name": who}, timeout=240)
        except UserError:
            # no answer from our own service: SAP may or may not have it. The
            # request key makes asking again safe.
            return jsonify(ok=False, uncertain=True, error="No answer yet.")
        if not r.get("ok"):
            return jsonify(ok=False, uncertain=bool(r.get("uncertain")),
                           error=r.get("error") or "SAP refused the sauda.")
        return jsonify(ok=True, no=r["sauda_no"], image=r.get("slip_b64"),
                       filename=r.get("slip_filename"), duplicate=bool(r.get("duplicate")),
                       slipError=r.get("slip_error") or "")

    # ---------------------------------------------------------- requests --
    def _requests() -> list:
        if engine is None:
            return []
        for name in ("requests.json", "requests.json.bak"):
            items = _read_json(engine.BOT_DIR / name, {}).get("items")
            if isinstance(items, dict):
                break
        else:
            return []
        out = []
        for r in items.values():
            if not isinstance(r, dict):
                continue
            s = r.get("sauda") if isinstance(r.get("sauda"), dict) else {}
            out.append({"no": r.get("no"), "day": r.get("day"), "status": r.get("status"),
                        "requester": r.get("requester") or "", "receivedAt": r.get("received_at") or "",
                        "decidedAt": r.get("decided_at") or "", "raw": str(r.get("raw") or "")[:3000],
                        "broker": s.get("broker_name") or s.get("broker_text") or "",
                        "qty": s.get("qty_qtl"), "lorries": s.get("lorries"), "price": s.get("price"),
                        "mukam": s.get("mukam") or "", "grade": s.get("grade") or "",
                        "delivery": s.get("delivery_date") or "",
                        "saudaNo": r.get("sauda_no") or s.get("sauda_no") or "",
                        "by": r.get("decided_by") or r.get("by") or "",
                        "reason": r.get("reason") or "", "warnings": r.get("warnings") or []})
        return sorted(out, key=lambda x: str(x["receivedAt"]), reverse=True)

    @app.get("/api/requests")
    def api_requests():
        need_engine()
        return jsonify(ok=True, rows=_requests())

    # ----------------------------------------------------------- reports --
    @app.post("/api/reports")
    def api_reports():
        b = body()
        kind = str(b.get("kind") or "")
        a = str(b.get("from") or "")[:10] or None
        z = str(b.get("to") or "")[:10] or None
        for v in (a, z):
            arg_day(v, date.today())
        who = {"web_panel": True, "from": a, "to": z}
        if kind == "sauda":
            r = svc("POST", "/report/generate", {"date": a, "date_to": z, "by": "web-panel",
                                                 "by_name": "Web panel", "role": "head"}, timeout=180)
        elif kind == "mr_all":
            r = svc("POST", "/mr/all", who, timeout=300)
        elif kind == "pendmr_all":
            r = svc("POST", "/mr/pending/all", who, timeout=300)
        elif kind in ("pending", "arrival", "mr", "pendmr"):
            q = str(b.get("broker") or "").strip()
            if not q:
                raise UserError("Enter a broker name or code.")
            r = svc("POST", "/broker/report", {**who, "kind": kind, "broker_query": q[:80]}, timeout=300)
        else:
            raise UserError("Choose a report.")
        if not r.get("ok"):
            raise UserError(str(r.get("message") or r.get("error") or "The report could not be made.")
                            .replace("*", ""))
        return jsonify(ok=True, pdf=r["pdf_b64"], filename=r["filename"],
                       caption=r.get("caption") or "", stats=r.get("stats") or {})

    @app.get("/api/recipients")
    def api_recipients():
        return jsonify(ok=True, files=[
            {"name": n, "text": (BASE / n).read_text(encoding="utf-8-sig") if (BASE / n).exists() else ""}
            for n in ("report.txt", "report_send.txt")])

    @app.post("/api/recipients")
    def api_recipients_save():
        b = body()
        n = b.get("name")
        if n not in ("report.txt", "report_send.txt"):
            raise UserError("Unknown list.")
        for i, ln in enumerate(str(b.get("text") or "").splitlines(), 1):
            t = ln.split("#")[0].strip()
            if t and not re.fullmatch(r"\d+@lid", t, re.I) and \
                    not 10 <= len(re.sub(r"\D", "", t)) <= 15:
                raise UserError(f"Line {i} is not a phone number or an @lid: {t[:40]}")
        p = BASE / n
        files.backup(p)
        p.write_text(str(b.get("text") or "").rstrip() + "\n", encoding="utf-8")
        return jsonify(ok=True)

    @app.get("/api/schedule")
    def api_schedule():
        need_engine()
        import config
        import scheduler
        return jsonify(ok=True, rows=[{k: x[k] for k in ("name", "time", "state")}
                                      for x in scheduler.status_today()],
                       arrival=config.ARRIVAL_SCHEDULE,
                       mrLive={"on": config.MR_LIVE, "from": config.MR_LIVE_FROM,
                               "to": config.MR_LIVE_TO, "every": config.MR_LIVE_EVERY_MIN})

    # ---------------------------------------------------------- contacts --
    @app.get("/api/contacts/<which>")
    def api_contacts(which):
        from webapp import sheets
        if which not in sheets.SHEETS:
            raise UserError("Unknown list.")
        return jsonify(ok=True, **sheets.read(which))

    @app.post("/api/contacts/<which>")
    def api_contacts_save(which):
        from webapp import sheets
        if which not in sheets.SHEETS:
            raise UserError("Unknown list.")
        b = body()
        row = b.get("row")
        if row is not None and not isinstance(row, int):
            raise UserError("Unknown row.")
        if b.get("delete"):
            return jsonify(sheets.delete(which, row or 0, str(b.get("finger") or ""), files.backup))
        vals = b.get("values") if isinstance(b.get("values"), dict) else {}
        r = sheets.write(which, vals, row, str(b.get("finger") or ""), files.backup)
        if not r["ok"]:
            return jsonify(ok=False, error="Check the marked fields.", fields=r["errors"]), 400
        return jsonify(r)

    @app.get("/api/contacts.xlsx")
    def api_contacts_file():
        import contacts
        p = contacts.contacts_path()
        if not p.exists():
            raise UserError("The workbook does not exist yet.")
        return send_file(p, as_attachment=True, download_name=p.name)

    @app.get("/api/contacts-check")
    def api_contacts_check():
        r = svc("GET", "/contacts/check")
        if not r.get("ok"):
            raise UserError(r.get("error") or "The workbook could not be checked.")
        return jsonify(ok=True, warnings=r.get("warnings") or [], badRoles=r.get("bad_roles") or [],
                       missing=r.get("missing_sheets") or [], modified=r.get("modified") or "")

    # ---------------------------------------------------------- whatsapp --
    @app.get("/api/whatsapp/qr.png")
    def api_qr():
        need_engine()
        p = engine.BOT_DIR / "whatsapp_qr.png"
        if not p.exists():
            return jsonify(ok=False, error="No QR code is waiting."), 404
        return send_file(io.BytesIO(p.read_bytes()), mimetype="image/png")

    @app.post("/api/whatsapp/<action>")
    def api_whatsapp(action):
        need_engine()
        if action == "stop":
            engine._bot_paused.set()
            engine.log("bot stopped from the web panel")
        elif action == "start":
            engine._bot_paused.clear()
            engine.log("bot started from the web panel")
        elif action == "restart":
            engine.log("bot restart requested from the web panel")
            engine._bot_paused.set()
            try:
                engine.stop_bot_process()
            finally:
                engine._bot_paused.clear()
        elif action == "relink":
            engine.clear_whatsapp_session()
        else:
            raise UserError("Unknown action.")
        return jsonify(ok=True)

    def _senders() -> list:
        out = []
        try:
            lines = (BASE / "seen_users.txt").read_text(encoding="utf-8", errors="replace").splitlines()
        except FileNotFoundError:
            lines = []
        for ln in lines:
            ln = ln.strip()
            if not ln or ln.startswith("#"):
                continue
            x = [v.strip() for v in ln.split("|")]
            if len(x) >= 6:
                last, n, cid, phone, msg = x[1], x[2], x[3], x[4], "|".join(x[5:])
            elif len(x) == 5:                    # the older format, without a phone
                last, n, cid, phone, msg = x[1], x[2], x[3], "", x[4]
            else:
                continue
            if phone in ("", "-"):
                phone = cid.split("@")[0] if cid.endswith("@s.whatsapp.net") else ""
            out.append({"last": last, "count": int(n) if n.isdigit() else 0, "id": cid,
                        "phone": phone, "message": msg[:300]})
        if out:
            import contacts
            for r in out:
                w = contacts.who_is(r["id"]) or {}
                if not w.get("role") or w.get("role") == "none":
                    w = contacts.who_is(r["phone"]) or {} if r["phone"] else {}
                r["role"] = w.get("role") if w.get("role") not in (None, "none") else ""
                r["name"] = w.get("name") or ""
        return out

    @app.get("/api/senders")
    def api_senders():
        need_engine()
        return jsonify(ok=True, rows=_senders())

    @app.get("/api/senders.xlsx")
    def api_senders_xlsx():
        need_engine()
        return _xlsx("Seen users", [("Last seen", "last"), ("WhatsApp id", "id"),
                                    ("Phone number", "phone"), ("Messages", "count"),
                                    ("Last message", "message")], _senders(),
                     f"seen_users_{datetime.now():%Y%m%d_%H%M}.xlsx")

    # ---------------------------------------------------------- activity --
    @app.get("/api/activity")
    def api_activity():
        need_engine()
        a, b = _range()
        import sauda_store
        rows = sauda_store.fetch_events_range(a.isoformat(), b.isoformat(),
                                              actor=request.args.get("actor", "")[:60])
        if rows is None:
            raise UserError("Activity is kept in the SQL database, which is not reachable now.")
        return jsonify(ok=True, total=len(rows), rows=[
            {"ts": r["ts"][:19], "kind": r["kind"], "who": r["actor_name"] or r["by"],
             "role": r["actor_role"], "no": r["sauda_no"], "outcome": r["outcome"],
             "detail": {**(r["stats"] or {}), **(r["detail"] or {})}} for r in rows[:1000]])

    # ---------------------------------------------------------- settings --
    @app.get("/api/settings")
    def api_settings():
        return jsonify(ok=True, restartNeeded=_restart_needed(), **envfile.describe(ENV))

    @app.post("/api/settings")
    def api_settings_save():
        b = body()
        ch = {str(k): str(v) for k, v in (b.get("changes") or {}).items()}
        rm = [str(k) for k in b.get("remove") or [] if envfile.KEY_RE.fullmatch(str(k))]
        if ch.get("WEB_HOST", "127.0.0.1") not in ("", "127.0.0.1") and not password_hash():
            return jsonify(ok=False, error="Check the marked fields.", fields={
                "WEB_HOST": "Set a panel password on the System page first."}), 400
        r = envfile.save(ENV, ch, rm, files.backup)
        if not r["ok"]:
            return jsonify(ok=False, error="Check the marked fields.", fields=r["errors"]), 400
        return jsonify(ok=True, restartNeeded=_restart_needed())

    @app.post("/api/settings/test/<what>")
    def api_settings_test(what):
        need_engine()
        if what == "sap":
            r = svc("GET", "/push/ping", timeout=120)
            return jsonify(ok=True, good=bool(r.get("ok")), detail=r.get("detail") or "")
        if what == "sql":
            import sauda_store
            r = sauda_store.probe(force=True)
            return jsonify(ok=True, good=r["ok"], detail=r["error"] or f"{r['saudas']} active saudas found")
        if what == "neon":
            import neon_standby
            if not neon_standby.configured():
                return jsonify(ok=True, good=False, detail="No connection string is set.")
            r = neon_standby.status()
            return jsonify(ok=True, good=bool(r.get("reachable")),
                           detail=str(r.get("error") or "Connected")[:300])
        raise UserError("Unknown test.")

    # -------------------------------------------------------- appearance --
    @app.post("/api/ui")
    def api_ui():
        ui = _clean_ui(body())
        _write_json(UI_FILE, ui)
        return jsonify(ok=True, ui=ui)

    @app.get("/api/logo")
    def api_logo():
        p = LOGO_FILE if LOGO_FILE.exists() else SLIP_LOGO
        return send_file(p, mimetype="image/png")

    @app.post("/api/logo/<where>")
    def api_logo_save(where):
        if where not in ("panel", "slips"):
            raise UserError("Unknown place for a logo.")
        f = request.files.get("file")
        if f is None:
            if where == "panel":
                LOGO_FILE.unlink(missing_ok=True)
                return jsonify(ok=True)
            raise UserError("Choose an image.")
        from PIL import Image
        try:
            im = Image.open(f.stream)
            if im.width * im.height > 25_000_000:
                raise UserError("Use an image smaller than 25 megapixels.")
            im = im.convert("RGBA")
        except UserError:
            raise
        except Exception:
            raise UserError("That file is not an image. Use PNG or JPG.")
        im.thumbnail((1200, 600))
        to = LOGO_FILE if where == "panel" else SLIP_LOGO
        files.backup(to)
        to.parent.mkdir(parents=True, exist_ok=True)
        im.save(to, "PNG")
        return jsonify(ok=True)

    # ------------------------------------------------------------- files --
    @app.get("/api/files")
    def api_files():
        return jsonify(ok=True, files=files.tree())

    @app.get("/api/file")
    def api_file():
        p = request.args.get("path", "")
        return jsonify(ok=True, history=files.history(p),
                       **files.read(p, request.args.get("version", "")))

    @app.post("/api/file")
    def api_file_save():
        global _source_changed
        b = body()
        p = str(b.get("path") or "")
        if b.get("delete"):
            files.delete(p)
            _source_changed = True
            return jsonify(ok=True)
        r = files.save(p, str(b.get("text") or ""), str(b.get("hash") or ""), bool(b.get("create")))
        if not r["live"]:
            _source_changed = True
        return jsonify(ok=True, history=files.history(p), **r)

    # ------------------------------------------------------------ system --
    @app.get("/api/logs")
    def api_logs():
        if engine is not None:
            lines = list(engine._log_lines)
        else:
            try:
                lines = (BASE / "logs" / "saudasetu.log").read_text(
                    encoding="utf-8", errors="replace").splitlines()
            except OSError:
                lines = []
        return jsonify(ok=True, lines=lines[-1500:])

    @app.get("/api/logs.txt")
    def api_logs_file():
        p = BASE / "logs" / "saudasetu.log"
        if not p.exists():
            raise UserError("There is no log file yet.")
        return send_file(io.BytesIO(p.read_bytes()), as_attachment=True, download_name="saudasetu.log",
                         mimetype="text/plain")

    def _git(*a, timeout=60) -> tuple[int, str]:
        try:
            r = subprocess.run(["git", "-C", str(BASE), *a], capture_output=True, timeout=timeout,
                               env={**os.environ, "GIT_TERMINAL_PROMPT": "0", "GCM_INTERACTIVE": "never"},
                               creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            return r.returncode, (r.stdout + r.stderr).decode("utf-8", "replace").strip()
        except (OSError, subprocess.TimeoutExpired) as e:
            return 1, str(e)

    @app.get("/api/updates")
    def api_updates():
        if not (BASE / ".git").exists():
            return jsonify(ok=True, git=False)
        with git_lock:
            code, msg = _git("fetch", "--quiet")
        behind = _git("log", "--format=%h%x09%cs%x09%s", "HEAD..@{u}")
        found["n"] = 0 if behind[0] else len(behind[1].splitlines())
        return jsonify(ok=True, git=True, version=_git("log", "-1", "--format=%h, %cs: %s")[1],
                       error=msg[:300] if code else "",
                       changed=_git("diff", "--name-only", "HEAD")[1].splitlines(),
                       incoming=[dict(zip(("id", "day", "text"), x.split("\t", 2)))
                                 for x in behind[1].splitlines()] if not behind[0] else [])

    @app.post("/api/updates")
    def api_updates_apply():
        """Take the newest version from GitHub, then restart into it."""
        global _source_changed
        if booking_now():
            raise UserError("A sauda is being sent to SAP right now. Try again in a minute.")
        with git_lock:
            old = _git("rev-parse", "HEAD")[1]
            code, msg = _git("fetch", "--quiet", timeout=120)
            if code:
                raise UserError("GitHub could not be reached, so nothing was changed. "
                                "Try again in a minute.\n" + msg[:300])
            new = set(_git("diff", "--name-only", "HEAD...@{u}")[1].splitlines())
            mine = set(_git("diff", "--name-only", "HEAD")[1].splitlines())
            both = sorted(new & mine)
            if both and not body().get("replace"):
                return jsonify(ok=False, clash=both, error="You changed files that the update "
                               "also changes: " + ", ".join(both[:6])), 409
            for rel in both:                     # kept under Earlier versions
                files.backup(BASE / rel)
                _git("checkout", "HEAD", "--", rel)
            code, msg = _git("merge", "--ff-only", "@{u}", timeout=120)
            if code:
                raise UserError("The update was not applied.\n" + msg[:600])
            found["n"] = 0
        note = ""
        if "requirements.txt" in _git("diff", "--name-only", old, "HEAD")[1]:
            r = subprocess.run([sys.executable, "-m", "pip", "install", "-r",
                                str(BASE / "requirements.txt"), "--disable-pip-version-check"],
                               capture_output=True, timeout=900,
                               creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            if r.returncode:
                note = "Some Python packages could not be installed. See Logs."
                print("[web] pip: " + r.stderr.decode("utf-8", "replace")[-1500:], flush=True)
        if old != _git("rev-parse", "HEAD")[1]:
            _source_changed = True
        restarting, updated = False, old != _git("rev-parse", "HEAD")[1]
        if updated and _restart_needed() and not note:
            try:
                _leave(42)
                restarting = True
            except UserError as e:
                note = "Updated. " + str(e).replace("Try again", "Restart")
        return jsonify(ok=True, note=note, updated=updated, restarting=restarting)

    @app.get("/api/backup.zip")
    def api_backup():
        """Settings, contacts and working state in one file. Holds passwords."""
        buf = io.BytesIO()
        names = [".env", "Sauda_Contacts.xlsx", "report.txt", "report_send.txt", "seen_users.txt",
                 "assets/stil_logo.png", "whatsapp_bot/requests.json"]
        with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
            for p in [BASE / n for n in names] + sorted(DATA.glob("*.json")):
                if p.is_file() and p != AUTH_FILE:
                    z.write(p, p.relative_to(BASE).as_posix())
        buf.seek(0)
        return send_file(buf, as_attachment=True,
                         download_name=f"SaudaSetu_backup_{datetime.now():%Y-%m-%d_%H%M}.zip")

    @app.post("/api/restart")
    def api_restart():
        _leave(42)
        return jsonify(ok=True)

    @app.post("/api/shutdown")
    def api_shutdown():
        _leave(0)
        return jsonify(ok=True)

    def _leave(code: int):
        if booking_now():
            raise UserError("A sauda is being sent to SAP right now. Try again in a minute.")

        def go():
            time.sleep(0.6)                      # let the answer reach the page
            if engine is not None:
                engine.log("restarting" if code else "stopping (web panel)")
                engine._stop.set()
                engine._bot_paused.set()
                engine.stop_bot_process()
                engine._release_awake()
            os._exit(code)
        threading.Thread(target=go, daemon=True).start()

    def watch_updates():
        time.sleep(60)
        while (BASE / ".git").exists():
            with git_lock:
                if not _git("fetch", "--quiet")[0]:
                    code, n = _git("rev-list", "--count", "HEAD..@{u}")
                    found["n"] = int(n) if not code and n.isdigit() else 0
            time.sleep(1800)
    threading.Thread(target=watch_updates, daemon=True, name="updates").start()

    return app
