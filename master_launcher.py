"""PC4_Sauda launcher -- windowed app, PC1 presentation model.

* The Flask service runs IN-PROCESS in a thread (a frozen exe's
  sys.executable is the exe itself, so a subprocess relaunch loops).
* The launcher itself shows a small always-on-top Tk STATUS WINDOW
  (like PC1's "Jute Challan System"): colour-coded lines for the two
  SAP OData services, permissions and the bot, plus buttons for the
  WhatsApp QR, logs, allowlist / seen-users files and the report list.
* The Node bot runs in ITS OWN console window (Windows) so the ASCII QR
  is visible there too; the bot additionally saves whatsapp_qr.png,
  which the window's "Show WhatsApp QR" button opens.
* No Tk available (headless test) -> falls back to console mode.
"""
from __future__ import annotations
import json
import os
import re
import subprocess
import sys
import threading
import time
import urllib.request
from collections import deque
from pathlib import Path

# See web_launcher.py: keeps numpy from reserving memory for every CPU core.
os.environ.setdefault("OPENBLAS_NUM_THREADS", "1")

_IS_FROZEN = getattr(sys, "frozen", False)
_singleton_handle = None      # kept open for the life of the process
BASE = (Path(sys.executable).parent if _IS_FROZEN
        else Path(__file__).resolve().parent)
BOT_DIR = BASE / "whatsapp_bot"

_service_error: list[str] = []
_log_lines: deque[str] = deque(maxlen=3000)
_bot_proc: subprocess.Popen | None = None
# WHY the bot is not running, in plain words, shown in the status row.
# Without this the window only said "not running" and the real cause
# (npm install failed / Node missing / bot.js absent) was invisible.
_bot_error: str = ""
_stop = threading.Event()
_bot_paused = threading.Event()   # set = keep the bot stopped (web panel)
_APP_STARTED = time.time()   # for "is this QR from THIS run?"

# UI_FONT and MONO_FONT are Windows fonts. Tk silently substitutes
# something on Linux, but the result is inconsistent between machines --
# naming a font that actually exists keeps the window looking the same.
if os.name == "nt":
    UI_FONT, MONO_FONT = "Segoe UI", "Consolas"
elif sys.platform == "darwin":
    UI_FONT, MONO_FONT = "Helvetica Neue", "Menlo"
else:
    UI_FONT, MONO_FONT = "DejaVu Sans", "DejaVu Sans Mono"


_LOG_FILE = None


def _open_log_file():
    global _LOG_FILE
    try:
        d = BASE / "logs"
        d.mkdir(parents=True, exist_ok=True)
        # roll if the current file got large (>5 MB); keep one previous
        f = d / "saudasetu.log"
        if f.exists() and f.stat().st_size > 5_000_000:
            try:
                (d / "saudasetu.prev.log").unlink(missing_ok=True)
                f.rename(d / "saudasetu.prev.log")
            except Exception:
                pass
        _LOG_FILE = open(f, "a", encoding="utf-8")
    except Exception:
        _LOG_FILE = None


def log(msg: str) -> None:
    line = f"{time.strftime('%Y-%m-%d %H:%M:%S')}  {msg}"
    _log_lines.append(line)
    try:
        print(line, flush=True)
    except Exception:
        pass
    if _LOG_FILE is not None:
        try:
            _LOG_FILE.write(line + "\n")
            _LOG_FILE.flush()
            # a 24x7 server never restarts: roll the file while running too
            if _LOG_FILE.tell() > 5_000_000:
                _LOG_FILE.close()
                _open_log_file()
        except Exception:
            pass


def _health_url() -> str:
    import config
    return f"http://{config.SERVICE_HOST}:{config.SERVICE_PORT}/health"


def _get_json(url: str, timeout: float = 20.0):
    try:
        import json as _j
        with urllib.request.urlopen(url, timeout=timeout) as r:
            if r.status == 200:
                return _j.loads(r.read().decode() or "{}")
    except Exception:
        pass
    return None


_service_thread: "threading.Thread | None" = None


def _service_watchdog() -> None:
    """The Flask service runs in a thread of this app. If it ever stops
    answering and its thread has died, start it again -- the bot cannot
    parse, book or report without it."""
    global _service_thread
    misses = 0
    while not _stop.is_set():
        _stop.wait(60)
        if _get_json(_health_url(), 10) is not None:
            misses = 0
            continue
        misses += 1
        if misses >= 3 and (_service_thread is None
                            or not _service_thread.is_alive()):
            log("service not answering and its thread is gone -- restarting it")
            _service_error.clear()
            _service_thread = threading.Thread(target=_run_service, daemon=True,
                                               name="sauda-service")
            _service_thread.start()
            misses = 0


def _run_service() -> None:
    try:
        import config
        import service
        service.app.run(host=config.SERVICE_HOST, port=config.SERVICE_PORT,
                        debug=False, use_reloader=False, threaded=True)
    except Exception as e:
        _service_error.append(f"{type(e).__name__}: {e}")


# ---------------------------------------------------------------- bot ------
def _npm_exe():
    import shutil as _sh
    for name in ("npm.cmd", "npm"):
        p = _sh.which(name)
        if p:
            return p
    return None


def _ensure_bot_deps() -> bool:
    global _bot_error
    need = ["whatsapp-web.js", "puppeteer", "axios", "qrcode-terminal",
            "qrcode"]
    nm = BOT_DIR / "node_modules"
    missing = [p for p in need if not (nm / p).exists()]
    # package.json changed (new library versions) since the last install
    lock = nm / ".package-lock.json"
    try:
        stale = (not missing and lock.exists()
                 and (BOT_DIR / "package.json").stat().st_mtime > lock.stat().st_mtime + 2)
    except OSError:
        stale = False
    if not missing and not stale:
        return _ensure_chrome()
    if stale:
        log("bot library versions changed -- running npm install (~1 min)…")
    else:
        log(f"bot dependencies missing ({', '.join(missing)}) -- "
            f"running npm install (one-time, ~1 min)…")
    npm = _npm_exe()
    if not npm:
        _bot_error = ("Node.js/npm not found on this PC — install it from "
                      "nodejs.org, then restart this app")
        log(f"ERROR: {_bot_error}")
        return False
    try:
        r = subprocess.run([npm, "install", "--no-audit", "--no-fund"],
                           cwd=str(BOT_DIR), timeout=900,
                           stdout=subprocess.PIPE,
                           stderr=subprocess.STDOUT,
                           creationflags=getattr(subprocess,
                                                 "CREATE_NO_WINDOW", 0)
                           if os.name == "nt" else 0)
        # Log npm's own words: a blocked registry, a proxy, or a missing
        # lockfile all look identical from the outside otherwise.
        for line in (r.stdout or b"").decode("utf-8", "replace").splitlines():
            if line.strip():
                log(f"  npm: {line.rstrip()}")
        if r.returncode != 0:
            _bot_error = ("npm install failed — see View Logs. Run "
                          f'"npm.cmd install" inside {BOT_DIR}')
            log(f"npm install FAILED (exit {r.returncode}). {_bot_error}")
            return False
    except subprocess.TimeoutExpired:
        _bot_error = "npm install timed out (network/registry blocked?)"
        log(f"ERROR: {_bot_error}")
        return False
    except Exception as e:
        _bot_error = f"npm install could not run: {e}"
        log(f"ERROR: {_bot_error}")
        return False
    still = [p for p in need if not (nm / p).exists()]
    if still:
        _bot_error = (f"packages still missing after install: "
                      f"{', '.join(still)}")
        log(f"ERROR: {_bot_error}")
        return False
    log("bot dependencies installed ✔")
    return _ensure_chrome()


def _chrome_dir() -> Path:
    return BOT_DIR / ".cache" / "puppeteer"


def _ensure_chrome() -> bool:
    """WhatsApp Web runs in a hidden Chrome kept inside whatsapp_bot/.cache.
    npm install normally fetches it; if it is missing, fetch it once."""
    global _bot_error
    if os.getenv("PUPPETEER_EXECUTABLE_PATH") or os.getenv("CHROME_PATH"):
        return True
    d = _chrome_dir()
    # the EXACT Chrome the installed puppeteer expects (a library update
    # changes it -- an older Chrome folder alone is not enough)
    want = ""
    try:
        rev = (BOT_DIR / "node_modules" / "puppeteer-core" / "lib" / "cjs" / "puppeteer"
               / "revisions.js").read_text(encoding="utf-8")
        m = re.search(r"chrome:\s*'([\d.]+)'", rev)
        want = m.group(1) if m else ""
    except OSError:
        pass
    if d.exists():
        if want:
            if any(x.is_dir() and x.name.endswith("-" + want) for x in d.rglob("*")):
                return True
        elif any(d.rglob("chrome*")):
            return True
    log(f"WhatsApp Web browser (Chrome {want or ''}) missing -- downloading it once (~2 min)…")
    npx = None
    import shutil as _sh
    for name in ("npx.cmd", "npx"):
        npx = npx or _sh.which(name)
    if not npx:
        _bot_error = "npx not found -- reinstall Node.js from nodejs.org"
        log(f"ERROR: {_bot_error}")
        return False
    try:
        r = subprocess.run([npx, "--yes", "puppeteer", "browsers", "install", "chrome"],
                           cwd=str(BOT_DIR), timeout=1200, stdout=subprocess.PIPE,
                           stderr=subprocess.STDOUT,
                           creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)
                           if os.name == "nt" else 0)
        for line in (r.stdout or b"").decode("utf-8", "replace").splitlines()[-5:]:
            if line.strip():
                log(f"  chrome: {line.rstrip()}")
        if r.returncode != 0:
            _bot_error = ("Chrome for WhatsApp Web could not be downloaded -- "
                          "check the internet / proxy, then restart the app")
            log(f"ERROR: {_bot_error}")
            return False
    except Exception as e:
        _bot_error = f"Chrome download failed: {e}"
        log(f"ERROR: {_bot_error}")
        return False
    log("WhatsApp Web browser ready ✔")
    return True


def _kill_orphan_chrome() -> None:
    """A killed bot can leave its hidden Chrome running (it would then hold
    the WhatsApp login). Close every Chrome that uses OUR login folder."""
    # only OUR folder: the TEST copy and the live app must not close each
    # other's browser
    marker = str(BOT_DIR / ".wwebjs_auth")
    try:
        if os.name == "nt":
            ps = ("Get-CimInstance Win32_Process -Filter \"Name='chrome.exe' OR "
                  "Name='chrome-headless-shell.exe'\" | Where-Object { $_.CommandLine -like "
                  f"'*{marker}*' }} | ForEach-Object {{ Stop-Process -Id $_.ProcessId -Force "
                  "-ErrorAction SilentlyContinue }")
            subprocess.run(["powershell", "-NoProfile", "-Command", ps], timeout=60,
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                           creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        else:
            subprocess.run(["pkill", "-f", "--", marker], timeout=30,
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except Exception:
        pass


def _paired() -> bool:
    """Linked to WhatsApp? The bot's heartbeat tells (open = connected);
    before the first beat, a saved WhatsApp Web login counts."""
    try:
        hb = BOT_DIR / ".heartbeat"
        if hb.exists() and time.time() - hb.stat().st_mtime < 180:
            d = json.loads(hb.read_text(encoding="utf-8"))
            if d.get("open"):
                return True
            if d.get("qr"):
                return False
    except Exception:
        pass
    sess = BOT_DIR / ".wwebjs_auth" / "session-saudasetu"
    return sess.exists() and any(sess.rglob("Local Storage"))


def _pump_output(proc) -> None:
    """Read the bot's stdout/stderr into the app's log view. The bot has
    NO console window of its own -- everything the operator needs is in
    this one window (QR included, via the QR button)."""
    try:
        for raw in iter(proc.stdout.readline, b""):
            line = raw.decode("utf-8", "replace").rstrip()
            if line:
                log(line)
    except Exception:
        pass


def _start_bot(env: dict):
    global _bot_error
    _kill_orphan_chrome()                 # never two browsers on one login
    node = os.getenv("NODE_EXE", "node")
    kw = {}
    if os.name == "nt":
        # NO separate console: this is ONE app. CREATE_NO_WINDOW keeps the
        # node process invisible; its output is pumped into View Logs.
        kw["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    try:
        p = subprocess.Popen([node, "--no-deprecation", "bot.js"], cwd=str(BOT_DIR), env=env,
                             stdout=subprocess.PIPE,
                             stderr=subprocess.STDOUT, **kw)
        threading.Thread(target=_pump_output, args=(p,), daemon=True,
                         name="bot-output").start()
        return p
    except FileNotFoundError:
        _bot_error = ("Node.js not found — install it from nodejs.org, or "
                      "set NODE_EXE in .env to the full path of node.exe")
        log(f"ERROR: {_bot_error}")
        return None


def stop_bot_process() -> None:
    """Stop the bot process, if one is running. The supervisor starts it
    again within seconds unless _bot_paused is set."""
    global _bot_proc
    p = _bot_proc
    try:
        if p and p.poll() is None:
            p.terminate()
            try:
                p.wait(timeout=10)
            except Exception:
                p.kill()
    except Exception as e:
        log(f"could not stop the bot cleanly: {e}")
    if p is not None:
        _bot_proc = None
        _kill_orphan_chrome()


def clear_whatsapp_session() -> None:
    """Forget the linked phone: stop the bot and delete its saved login.
    The supervisor then restarts it and WhatsApp issues a new QR."""
    log("re-link requested: stopping the bot and clearing the session")
    was_paused = _bot_paused.is_set()
    _bot_paused.set()                     # no restart while files are removed
    try:
        stop_bot_process()
        import shutil as _sh
        _kill_orphan_chrome()
        for target in (BOT_DIR / ".wwebjs_auth", BOT_DIR / ".wwebjs_cache",
                       BOT_DIR / ".baileys_auth", BOT_DIR / "whatsapp_qr.png"):
            try:
                if target.is_dir():
                    _sh.rmtree(target, ignore_errors=True)
                elif target.exists():
                    target.unlink()
            except Exception as e:
                log(f"could not remove {target.name}: {e}")
    finally:
        if not was_paused:
            _bot_paused.clear()
    log("session cleared -- the supervisor will restart the bot and "
        "WhatsApp will issue a new QR")


def _bot_supervisor(env: dict) -> None:
    global _bot_proc, _bot_error
    delay = 3
    started_at = time.time()
    # Give the local service up to 60 s to come up before the FIRST bot
    # start (it is loading the SAP masters). The window is already showing
    # by now, so this wait costs the operator nothing.
    alive = _health_url().replace("/health", "/alive")
    for _ in range(60):
        if _stop.is_set() or _get_json(alive, 2):
            break
        time.sleep(1)
    # One-time environment report: the two things that stop the bot dead.
    if not (BOT_DIR / "bot.js").exists():
        _bot_error = (f"bot.js is missing from {BOT_DIR} — copy the "
                      "whatsapp_bot folder next to the exe")
        log(f"ERROR: {_bot_error}")
    else:
        try:
            v = subprocess.run([os.getenv("NODE_EXE", "node"), "--version"],
                               capture_output=True, timeout=20,
                               creationflags=getattr(subprocess,
                                                     "CREATE_NO_WINDOW", 0)
                               if os.name == "nt" else 0)
            ver = (v.stdout or b"").decode().strip()
            if v.returncode == 0 and ver:
                log(f"Node.js {ver} found")
                m = re.match(r"v(\d+)\.(\d+)", ver)
                if m and (int(m.group(1)), int(m.group(2))) < (22, 12):
                    _bot_error = (f"Node.js {ver} is too old -- install Node.js 24 LTS "
                                  "from nodejs.org, then restart this app")
                    log(f"ERROR: {_bot_error}")
            else:
                _bot_error = "Node.js did not respond to --version"
                log(f"WARNING: {_bot_error}")
        except Exception as e:
            _bot_error = ("Node.js not found — install it from nodejs.org "
                          "(or set NODE_EXE in .env)" if isinstance(e, FileNotFoundError)
                          else f"Node.js could not be started: {e}")
            log(f"ERROR: {_bot_error} [{e}]")
    while not _stop.is_set():
        if _bot_paused.is_set():              # stopped on purpose, stay stopped
            stop_bot_process()
            delay = 3
            _stop.wait(1)
            continue
        if _bot_proc is None or _bot_proc.poll() is not None:
            if _bot_proc is not None:
                log(f"bot exited (code {_bot_proc.returncode}); "
                    f"restarting in {delay}s")
                time.sleep(delay)
                delay = min(delay * 2, 60)
            if not _ensure_bot_deps():
                time.sleep(30)
                continue
            log("starting WhatsApp bot")
            _bot_proc = _start_bot(env)
            started_at = time.time()
            if _bot_proc is None:
                time.sleep(30)
            else:
                _bot_error = ""          # it started; clear the reason
        else:
            # HUNG-BOT GUARD: the bot rewrites .heartbeat every minute. A
            # process that is alive but has stopped writing it (a stuck
            # event loop) cannot recover on its own -- restart it.
            try:
                hb = BOT_DIR / ".heartbeat"
                age = time.time() - hb.stat().st_mtime if hb.exists() else None
                up = time.time() - started_at
                if up > 300 and (age is None or age > 300):
                    log(f"bot heartbeat stale ({'none' if age is None else int(age)}s)"
                        " -- restarting the bot")
                    try:
                        _bot_proc.kill()
                    except Exception:
                        pass
            except Exception:
                pass
            if time.time() - started_at > 600:
                delay = 3                 # it ran fine; reset the backoff
        _stop.wait(5)


# ------------------------------------------------------------ readiness ----
def _allowed_count() -> int:
    """How many ids the Users sheet grants -- the SAME source the bot
    uses, so the window can never disagree with the bot."""
    try:
        import contacts
        return len(contacts.allowed_ids())
    except Exception:
        return 0


def _count_file_entries(path: Path) -> int:
    """Non-comment lines in a plain list file (report.txt)."""
    try:
        return sum(1 for ln in path.read_text(encoding="utf-8-sig")
                   .splitlines() if ln.split("#")[0].strip())
    except Exception:
        return 0


_snapshot: dict = {}            # latest status, written by the worker
_snapshot_at: float = 0.0
_snapshot_lock = threading.Lock()


def _status_worker() -> None:
    """Refresh the status snapshot every 8 s -- OFF the UI thread. The
    push ping alone can take up to 25 s when SAP is slow; doing that on
    the Tk thread froze the window. Now the window only ever reads a dict."""
    global _snapshot, _snapshot_at
    while not _stop.is_set():
        try:
            st = collect_status()
            with _snapshot_lock:
                _snapshot = st
                _snapshot_at = time.time()
        except Exception as e:
            log(f"status worker: {e}")
        _stop.wait(8)


def collect_status() -> dict:
    """One snapshot of everything the status window shows."""
    h = _get_json(_health_url(), 8) or {}
    p = _get_json(_health_url().replace("/health", "/push/ping"), 25) or {}
    return {
        "service_up": bool(h),
        "vendors": h.get("vendors"), "areas": h.get("areas"),
        "vendor_source": h.get("vendor_source") or "?",
        "masters_ok": "live" in str(h.get("vendor_source") or ""),
        "masters_cache": "cache" in str(h.get("vendor_source") or ""),
        "push_ok": bool(p.get("ok")),
        "push_detail": p.get("detail") or "no answer",
        "push_client": p.get("client"),
        "allow_n": _allowed_count(),
        "report_n": _count_file_entries(BASE / "report.txt"),
        "bot_up": _bot_proc is not None and _bot_proc.poll() is None,
        "bot_error": _bot_error,
        "paired": _paired(),
        "qr_png": (BOT_DIR / "whatsapp_qr.png"),
    }


def print_readiness(st: dict) -> None:
    log("================ SAUDASETU READINESS ================")
    log(f"[{'OK  ' if st['masters_ok'] else ('WARN' if st['masters_cache'] else 'FAIL')}] "
        f"Masters OData : {st['vendors']} brokers, {st['areas']} mukams "
        f"({st['vendor_source']})")
    log(f"[{'OK  ' if st['push_ok'] else 'FAIL'}] Sauda push    : "
        f"{st['push_detail']} (client {st['push_client']})")
    if not st["push_ok"]:
        log("       -> OK in WhatsApp will refuse to push until this is "
            "green (guide: troubleshooting table)")
    try:
        import contacts as _c2
        _roles = {}
        for _i in _c2.all_identities():
            _roles[_i["role"]] = _roles.get(_i["role"], 0) + 1
        _rs = ", ".join(f"{v} {k}" for k, v in sorted(_roles.items()))
        if _roles.get("none"):
            log(f"[WARN] Roles         : {_rs} -- {_roles['none']} user(s) "
                f"have NO role and cannot act; set Head/Viewer/Broker")
        elif not _roles.get("head"):
            log(f"[WARN] Roles         : {_rs or 'none'} -- there is NO Head, "
                f"so nobody can book saudas")
        else:
            log(f"[OK  ] Roles         : {_rs}")
    except Exception:
        pass
    log(f"[{'OK  ' if st['allow_n'] else 'WARN'}] Allowed users : "
        f"{st['allow_n']} number(s)"
        + ("" if st["allow_n"] else "  -- EMPTY: bot refuses EVERYONE; see "
                                    "add a row in Sauda_Contacts.xlsx (Users sheet)"))
    log(f"[{'OK  ' if st['report_n'] else 'WARN'}] Report numbers: "
        f"{st['report_n']} recipient(s) in report.txt")
    try:
        import scheduler as _sch
        _st = _sch.status_today()
        if _st:
            log(f"[OK  ] Scheduled rpt : {len(_st)} recipient(s) -- "
                + "; ".join(f"{x['name']} {x['time']} ({x['state']})"
                            for x in _st))
        else:
            log("[WARN] Scheduled rpt : none -- add rows to the Management "
                "sheet (Name, number/@lid, Report Time HH:MM)")
    except Exception as e:
        log(f"[WARN] Scheduled rpt : {e}")
    try:
        import sauda_store
        sauda_store.ensure_schema()
        db_ok = sauda_store._SCHEMA_DONE
    except Exception:
        db_ok = False
    import config as _c
    log(f"[{'OK  ' if db_ok else 'WARN'}] Central SQL   : "
        + (f"{_c.SAUDA_DB_NAME} on {_c.SAUDA_DB_SERVER},{_c.SAUDA_DB_PORT}"
           if db_ok else
           "unreachable -- day log falls back to LOCAL files until it "
           "returns"))
    log("=====================================================")


# ------------------------------------------------------------- window ------
def run_status_window() -> None:
    # Linux server / systemd: no window at all. Everything (service, bot,
    # supervisors, schedules) runs exactly the same; the log goes to
    # stdout -> journalctl, and logs/saudasetu.log.
    headless = ("--headless" in sys.argv
                or (os.name != "nt" and not os.environ.get("DISPLAY")
                    and not os.environ.get("WAYLAND_DISPLAY")))
    if headless:
        log("headless mode: no window. Stop with Ctrl+C or systemctl stop.")
        import signal
        stop = threading.Event()
        for sg in (signal.SIGTERM, signal.SIGINT):
            try:
                signal.signal(sg, lambda *_: stop.set())
            except Exception:
                pass
        stop.wait()
        try:
            if _bot_proc and _bot_proc.poll() is None:
                _bot_proc.terminate()
        except Exception:
            pass
        _kill_orphan_chrome()
        return
    try:
        import tkinter as tk
        from tkinter import scrolledtext, ttk, messagebox, simpledialog
        from datetime import datetime
    except Exception as e:
        log(f"Tk unavailable ({e}); console mode. Ctrl+C to quit.")
        try:
            while True:
                time.sleep(1)
        except KeyboardInterrupt:
            pass
        return

    root = tk.Tk()
    _inst_t = os.getenv("SAUDA_INSTANCE", "").strip()
    root.title(f"SaudaSetu — {_inst_t}" if _inst_t else "SaudaSetu")
    root.geometry("470x470")
    root.attributes("-topmost", True)
    try:
        root.resizable(False, False)
        root.iconbitmap(str(BASE / "saudasetu.ico"))
    except Exception:
        pass

    tk.Label(root, text="SaudaSetu",
             font=(UI_FONT, 14, "bold")).pack(pady=(12, 2))
    tk.Label(root, text="WhatsApp \u2192 SAP (OData) \u00b7 keep this window open",
             font=(UI_FONT, 8), fg="#555").pack()

    rows_frame = tk.Frame(root)
    rows_frame.pack(pady=8, padx=14, fill="x")
    vars_ = {}
    for key, label in [("service", "Service"), ("masters", "Masters OData"),
                       ("push", "Sauda push"), ("contacts", "Contacts xlsx"),
                       ("sched", "Daily report"),
                       ("allow", "Allowed users"), ("bot", "WhatsApp bot")]:
        row = tk.Frame(rows_frame)
        row.pack(fill="x", pady=1)
        tk.Label(row, text=label + ":", width=13, anchor="w",
                 font=(UI_FONT, 9, "bold")).pack(side="left")
        v = tk.StringVar(value="…")
        lab = tk.Label(row, textvariable=v, anchor="w",
                       font=(UI_FONT, 9), wraplength=330, justify="left")
        lab.pack(side="left", fill="x", expand=True)
        vars_[key] = (v, lab)

    def _set(key, text, ok=None):
        v, lab = vars_[key]
        v.set(text)
        lab.config(fg={True: "#0a7a2f", False: "#c40000",
                       None: "#666"}[ok])

    def refresh():
        with _snapshot_lock:
            st = dict(_snapshot)
        if not st:
            # worker has not produced a snapshot yet: show "checking"
            for key in ("service", "masters", "push", "contacts", "sched",
                        "allow", "bot"):
                _set(key, "checking…", None)
            root.after(1000, refresh)
            return
        _set("service", "running" if st["service_up"] else
             ("FAILED: " + (_service_error[0] if _service_error else "down")),
             st["service_up"])
        _set("masters", f"{st['vendors']} brokers / {st['areas']} mukams "
                        f"({st['vendor_source']})",
             True if st["masters_ok"] else (None if st["masters_cache"]
                                            else False))
        _set("push", st["push_detail"], st["push_ok"])
        _set("allow", f"{st['allow_n']} user id(s)"
             + ("" if st["allow_n"] else " — EMPTY, bot refuses everyone"),
             bool(st["allow_n"]) or None)
        try:
            import contacts as _c
            nu, nb, nm = (len(_c.users()), len(_c.brokers()),
                          len(_c.management()))
            _set("contacts", f"{nu} user(s) · {nb} broker(s) · {nm} mgmt",
                 True if nu else None)
        except Exception as e:
            _set("contacts", f"not readable: {e}", False)
        try:
            import scheduler as _sch
            _st = _sch.status_today()
            if not _st:
                _set("sched", "no Management rows", None)
            else:
                sent = sum(1 for x in _st if x["state"].startswith("sent"))
                bad = sum(1 for x in _st if "GAVE UP" in x["state"])
                nxt = sorted(x["time"] for x in _st if x["state"] == "pending")
                _set("sched", f"{sent}/{len(_st)} sent today"
                     + (f" · next {nxt[0]}" if nxt else "")
                     + (f" · {bad} FAILED" if bad else ""),
                     False if bad else (True if sent == len(_st) else None))
        except Exception as e:
            _set("sched", f"{e}", False)
        if st["bot_up"] and st["paired"]:
            _set("bot", "connected (paired)", True)
        elif st["bot_up"]:
            _set("bot", "waiting for QR scan — click 'Show WhatsApp QR'",
                 None)
        elif _bot_error:
            _set("bot", f"not running — {_bot_error}", False)
        else:
            _set("bot", "starting… (first run installs packages)", None)
        root.after(2000, refresh)

    btns = tk.Frame(root)
    btns.pack(pady=6)

    def show_qr(force_note: str = ""):
        """Display the QR INSIDE this app (Tk 8.6 renders PNG natively),
        refreshing until it is scanned. Says WHAT IT IS WAITING FOR
        instead of a bare 'no QR' -- the first run spends up to a minute
        installing the bot's packages before any QR exists."""
        png = BOT_DIR / "whatsapp_qr.png"
        win = tk.Toplevel(root)
        win.title("Link WhatsApp")
        win.attributes("-topmost", True)
        tk.Label(win, text="WhatsApp \u2192 Settings \u2192 Linked devices "
                           "\u2192 Link a device",
                 font=(UI_FONT, 10, "bold")).pack(padx=24, pady=(16, 2))
        note = tk.Label(win, text=force_note or "", font=(UI_FONT, 9),
                        fg="#0a7a2f", wraplength=460, justify="center")
        note.pack()
        lbl = tk.Label(win, text="Starting the bot\u2026",
                       font=(UI_FONT, 11), wraplength=460,
                       justify="center")
        lbl.pack(padx=24, pady=18)
        status = tk.Label(win, text="", font=(UI_FONT, 8), fg="#666",
                          wraplength=460, justify="center")
        status.pack(pady=(0, 14))
        state = {"img": None, "shown": False, "waited": 0}

        def tick():
            if not win.winfo_exists():
                return
            paired = _paired()
            running = _bot_proc is not None and _bot_proc.poll() is None
            if png.exists():
                try:
                    img = tk.PhotoImage(file=str(png))
                    state["img"] = img
                    lbl.config(image=img, text="")
                    state["shown"] = True
                    status.config(text="Scan within ~20 seconds; a fresh "
                                       "code replaces it automatically.")
                except Exception as e:
                    lbl.config(text=f"Could not display the QR image: {e}")
            elif state["shown"]:
                lbl.config(image="", text="\u2705 Linked — you can close "
                                          "this window.")
                state["img"] = None
                status.config(text="")
            else:
                state["waited"] += 1
                if paired:
                    lbl.config(text="Already linked.\n\nTo link a "
                                    "DIFFERENT phone, close this and click "
                                    "\u201cRe-link WhatsApp\u201d.")
                    status.config(text="")
                elif not running:
                    lbl.config(text="The bot is not running yet\u2026")
                    status.config(text="First run installs its packages "
                                       "(about a minute). See View Logs.")
                else:
                    lbl.config(text="Waiting for WhatsApp to send a QR "
                                    "code\u2026")
                    status.config(
                        text="Taking longer than ~30s? Open View Logs — the "
                             "code is also drawn there as text."
                        if state["waited"] > 20 else
                        "Usually appears within a few seconds.")
            win.after(1500, tick)
        tick()

    def open_file(p: Path, template: str = ""):
        """Open a text file for the operator, with fallbacks. On a
        locked-down mill PC .txt may have no default application, and
        "Seen users" is exactly the file needed to authorise a new
        operator -- so if the shell cannot open it we try Notepad
        explicitly, and failing that show the contents in this app."""
        try:
            p.parent.mkdir(parents=True, exist_ok=True)
            if not p.exists():
                p.write_text(template, encoding="utf-8")
        except Exception as e:
            log(f"could not create {p.name}: {e}")
        # Hand the file to whatever the DESKTOP uses to open it. os.startfile
        # exists only on Windows; on Linux/macOS the equivalent is
        # xdg-open/open. The in-app viewer below is the final fallback on
        # every platform, so a headless or unusual desktop still works.
        try:
            if hasattr(os, "startfile"):
                os.startfile(str(p))        # Windows
                return
            opener = "open" if sys.platform == "darwin" else "xdg-open"
            subprocess.Popen([opener, str(p)],
                             stdout=subprocess.DEVNULL,
                             stderr=subprocess.DEVNULL)
            return
        except Exception as e1:
            log(f"the desktop could not open {p.name} ({e1}); "
                f"trying a text editor")
        try:
            editor = ["notepad.exe"] if os.name == "nt" else \
                     [os.getenv("EDITOR") or "gedit"]
            subprocess.Popen(editor + [str(p)],
                             stdout=subprocess.DEVNULL,
                             stderr=subprocess.DEVNULL)
            return
        except Exception as e2:
            log(f"editor failed for {p.name} ({e2}); showing it in-app")
        # last resort: read-only viewer inside the app
        try:
            win = tk.Toplevel(root)
            win.title(str(p))
            win.geometry("720x420")
            txt = scrolledtext.ScrolledText(win, font=(MONO_FONT, 9))
            txt.pack(fill="both", expand=True)
            try:
                txt.insert("end", p.read_text(encoding="utf-8",
                                              errors="replace"))
            except Exception as e3:
                txt.insert("end", f"Could not read the file: {e3}")
            tk.Label(win, fg="#b35c00", font=(UI_FONT, 8),
                     text=f"Read-only view. Edit the file directly at: {p}"
                     ).pack(pady=3)
        except Exception as e4:
            log(f"could not display {p.name}: {e4}")

    def view_logs():
        win = tk.Toplevel(root)
        win.title("Logs")
        win.geometry("720x420")
        txt = scrolledtext.ScrolledText(win, font=(MONO_FONT, 9))
        txt.pack(fill="both", expand=True)

        def pump():
            # Guarded + rescheduled from `finally`: a closed window or a Tk
            # hiccup must not silently stop the log from updating.
            try:
                if not win.winfo_exists():
                    return
                txt.delete("1.0", "end")
                txt.insert("end", "\n".join(_log_lines))
                txt.see("end")
            except Exception:
                pass
            finally:
                try:
                    if win.winfo_exists():
                        win.after(2000, pump)
                except Exception:
                    pass
        pump()

    def relink_whatsapp():
        """Force a brand-new QR: stop the bot, DELETE the saved WhatsApp
        session, restart, and open the QR window. This is the escape
        hatch when the bot is paired to the wrong phone, when the
        session is stale/logged-out, or when no QR ever appeared."""
        import tkinter.messagebox as mb
        if not mb.askyesno(
                "Re-link WhatsApp",
                "This will DISCONNECT the phone currently linked and show "
                "a fresh QR code.\n\nMessages are not lost, but the bot "
                "stops answering until a phone scans the new code.\n\n"
                "Continue?"):
            return
        clear_whatsapp_session()
        show_qr(force_note="Session cleared. A new QR appears in a few "
                           "seconds \u2014 keep this window open.")

    def quit_all():
        _stop.set()
        try:
            if _bot_proc:
                _bot_proc.terminate()
        except Exception:
            pass
        _kill_orphan_chrome()
        root.destroy()
        os._exit(0)

    def lid_extractor():
        """Live @lid / phone capture for everyone who messages the bot.

        The bot appends every sender to seen_users.txt the moment their
        message arrives. This window tails that file, so ids appear as
        people write in -- ask a broker to send "hi" and their id shows up
        a second later, ready to copy into Sauda_Contacts.xlsx. It
        replaces having to run the separate LidExtractor app just to
        collect an id.
        """
        win = tk.Toplevel(root)
        win.title("LID Extractor — live @lid / phone capture")
        win.geometry("980x480")
        win.configure(bg="#f4f6f9")

        head = tk.Frame(win, bg="#0f2f5e")
        head.pack(fill="x")
        tk.Label(head, text="LID Extractor", bg="#0f2f5e", fg="white",
                 font=(UI_FONT, 11, "bold"), padx=12, pady=6).pack(side="left")
        cnt = tk.StringVar(value="")
        tk.Label(head, textvariable=cnt, bg="#0f2f5e", fg="#c3d5ec",
                 font=(UI_FONT, 9), padx=12).pack(side="right")

        tk.Label(win, text="Ask the person to send any message to the bot — "
                           "their id appears here within a second. Select a "
                           "row and use the buttons below.",
                 bg="#f4f6f9", fg="#3d4757", font=(UI_FONT, 9),
                 anchor="w", padx=12, pady=4).pack(fill="x")

        cols = ("when", "id", "phone", "msgs", "last")
        tv = ttk.Treeview(win, columns=cols, show="headings", height=14)
        for c, txt, w in (("when", "Last seen", 150), ("id", "WhatsApp id", 260),
                          ("phone", "Phone number", 150),
                          ("msgs", "Msgs", 60), ("last", "Last message", 330)):
            tv.heading(c, text=txt)
            tv.column(c, width=w, anchor="w")
        sb = ttk.Scrollbar(win, orient="vertical", command=tv.yview)
        tv.configure(yscrollcommand=sb.set)
        tv.pack(side="top", fill="both", expand=True, padx=(12, 0), pady=4)
        sb.place(in_=tv, relx=1.0, rely=0, relheight=1.0, anchor="ne")

        rows: list = []

        def _parse():
            """seen_users.txt -> rows. Tolerates the OLD 5-column format
            (written before the phone column existed) so an existing file
            still displays."""
            p = BASE / "seen_users.txt"
            out = []
            try:
                for line in p.read_text(encoding="utf-8",
                                        errors="replace").splitlines():
                    line = line.strip()
                    if not line or line.startswith("#"):
                        continue
                    parts = [x.strip() for x in line.split("|")]
                    if len(parts) >= 6:
                        first, last, cnt_, cid, phone = parts[:5]
                        body = "|".join(parts[5:])
                    elif len(parts) == 5:
                        first, last, cnt_, cid, body = parts
                        phone = ""
                    else:
                        continue
                    if not phone or phone == "-":
                        # an id like 919812345678@s.whatsapp.net IS a phone
                        phone = (cid.split("@")[0]
                                 if cid.endswith("@s.whatsapp.net") else "")
                    out.append({"when": last, "id": cid, "phone": phone,
                                "msgs": cnt_, "last": body})
            except FileNotFoundError:
                pass
            except Exception as e:
                log(f"LID extractor: {e}")
            return out

        def redraw():
            try:
                if not win.winfo_exists():
                    return
                new = _parse()
                if new != rows:
                    rows[:] = new
                    sel = tv.selection()
                    tv.delete(*tv.get_children())
                    for i, r in enumerate(rows):
                        tv.insert("", "end", iid=str(i),
                                  values=(r["when"], r["id"], r["phone"],
                                          r["msgs"], r["last"][:80]))
                    for x in sel:
                        if x in tv.get_children():
                            tv.selection_add(x)
                    cnt.set(f"{len(rows)} sender(s) seen")
            except Exception as e:
                log(f"LID extractor redraw: {e}")
            finally:
                try:
                    if win.winfo_exists():
                        win.after(1000, redraw)      # live
                except Exception:
                    pass

        def _selected():
            return [rows[int(i)] for i in tv.selection()
                    if i.isdigit() and int(i) < len(rows)]

        def copy_sel(field):
            vals = [r[field] for r in _selected() if r[field]]
            if not vals:
                vals = [r[field] for r in rows if r[field]]
            if not vals:
                messagebox.showinfo("LID Extractor", "Nothing to copy yet.")
                return
            win.clipboard_clear()
            win.clipboard_append("\n".join(vals))
            messagebox.showinfo("LID Extractor",
                                f"{len(vals)} value(s) copied.")

        def add_to_sheet():
            """Put the selected sender straight into the Users sheet, so a
            new person can be authorised without opening Excel."""
            sel = _selected()
            if not sel:
                messagebox.showinfo("LID Extractor",
                                    "Select a row first.")
                return
            r = sel[0]
            ident = r["phone"] or r["id"]
            name = simpledialog.askstring(
                "Add to Users sheet",
                f"Name for {ident}?", parent=win)
            if not name:
                return
            role = simpledialog.askstring(
                "Role", "Head, Viewer or Broker?", parent=win,
                initialvalue="Viewer")
            if not role:
                return
            try:
                import contacts
                res = contacts.add_user(ident, name.strip(), role.strip())
                if res.get("ok"):
                    messagebox.showinfo(
                        "Added",
                        f"{name} added as {role}.\n"
                        f"{'Already listed.' if res.get('already') else ''}"
                        "\nThe bot picks this up within seconds — no "
                        "restart needed.")
                else:
                    messagebox.showerror("Could not add",
                                         str(res.get("error")))
            except Exception as e:
                messagebox.showerror("Could not add", str(e))

        def export_excel():
            try:
                from openpyxl import Workbook
                wb = Workbook(); ws = wb.active; ws.title = "Seen users"
                ws.append(["Last seen", "WhatsApp id", "Phone number",
                           "Msgs", "Last message"])
                for r in rows:
                    ws.append([r["when"], r["id"], r["phone"], r["msgs"],
                               r["last"]])
                for col, w in zip("ABCDE", (20, 34, 18, 8, 60)):
                    ws.column_dimensions[col].width = w
                    # ids as TEXT so Excel cannot turn them into 5.99E+13
                for row in ws.iter_rows(min_row=2, min_col=2, max_col=3):
                    for c in row:
                        c.number_format = "@"
                out = BASE / f"seen_users_{datetime.now():%Y%m%d_%H%M}.xlsx"
                wb.save(out)
                messagebox.showinfo("Exported", f"Saved:\n{out}")
            except Exception as e:
                messagebox.showerror("Export failed", str(e))

        bar = tk.Frame(win, bg="#f4f6f9")
        bar.pack(fill="x", padx=12, pady=8)
        for txt, cmd in (("Copy id(s)", lambda: copy_sel("id")),
                         ("Copy phone(s)", lambda: copy_sel("phone")),
                         ("Add to Users sheet", add_to_sheet),
                         ("Export to Excel", export_excel),
                         ("Open the file", lambda: open_file(
                             BASE / "seen_users.txt",
                             "# nobody has messaged the bot yet\n")),
                         ("Close", win.destroy)):
            tk.Button(bar, text=txt, command=cmd, relief="flat",
                      bg="#0f2f5e" if txt == "Add to Users sheet" else "#4a5768",
                      fg="white", font=(UI_FONT, 9, "bold"),
                      padx=10, pady=5, cursor="hand2").pack(side="left", padx=3)
        redraw()

    tk.Button(btns, text="Show WhatsApp QR", width=18,
              command=lambda: show_qr()).grid(row=0, column=0,
                                              padx=4, pady=2)
    tk.Button(btns, text="View Logs", width=18,
              command=lambda: view_logs()).grid(row=0, column=1, padx=4, pady=2)
    def open_contacts():
        """Open Sauda_Contacts.xlsx, creating it from the template the
        first time so the operator never has to build the layout."""
        try:
            import contacts
            p = contacts.contacts_path()
            if not p.exists():
                import make_contacts_template
                make_contacts_template.build(p)
                log(f"created {p.name}")
            open_file(p)
        except Exception as e:
            log(f"could not open the contacts workbook: {e}")

    tk.Button(btns, text="Contacts (Excel)", width=18, fg="#0a5c2f",
              command=lambda: open_contacts()
              ).grid(row=1, column=0, padx=4, pady=2)
    tk.Button(btns, text="LID Extractor", width=18, fg="#0a3a6b",
              command=lambda: lid_extractor()
              ).grid(row=1, column=1, padx=4, pady=2)
    tk.Button(btns, text="Report recipients", width=18,
              command=lambda: open_file(
                  BASE / "report.txt",
                  "# One WhatsApp number per line, with country code\n")
              ).grid(row=2, column=0, padx=4, pady=2)
    tk.Button(btns, text="Re-link WhatsApp", width=18, fg="#b35c00",
              command=lambda: relink_whatsapp()
              ).grid(row=2, column=1, padx=4, pady=2)

    def sync_sap_deleted():
        """Button: read SAP's ZSAUDA_MASTER-DELETED for every deleted (and
        restored) sauda and fix each one that does not match the database."""
        if not messagebox.askyesno(
                "Sync SAP 'Deleted' flags",
                "Check every deleted sauda in SAP (ZSAUDA_MASTER-DELETED) and fix any "
                "that does not match SaudaSetu's database?\n\nThis may take a minute."):
            return
        sync_btn.config(state="disabled", text="Syncing SAP…")
        log("SAP 'Deleted' flags: checking every deleted sauda in SAP…")

        def work():
            res = None
            try:
                import config as _c
                req = urllib.request.Request(
                    f"http://{_c.SERVICE_HOST}:{_c.SERVICE_PORT}/sap/deleted/sync",
                    data=b"{}", headers={"Content-Type": "application/json"}, method="POST")
                with urllib.request.urlopen(req, timeout=1800) as r:
                    res = json.loads(r.read().decode() or "{}")
            except Exception as e:
                res = {"error": f"the SaudaSetu service did not answer ({e})"}

            def show():
                sync_btn.config(state="normal", text="Sync SAP 'Deleted'")
                if res.get("error"):
                    log(f"SAP 'Deleted' sync: {res['error']}")
                    messagebox.showwarning("Sync SAP 'Deleted' flags", f"Not done:\n{res['error']}")
                    return
                lines = [f"Checked in SAP: {res.get('checked', 0)} sauda(s)",
                         f"Already correct: {res.get('already_ok', 0)}",
                         f"Fixed -> marked deleted (X): {res.get('fixed_deleted', 0)}",
                         f"Fixed -> back to active: {res.get('fixed_restored', 0)}"]
                if res.get("not_in_sap"):
                    lines.append(f"Not in SAP (ZSAUDA_MASTER): {res['not_in_sap']}")
                if res.get("errors"):
                    lines.append(f"Could not check / fix: {res['errors']}")
                det = res.get("details") or []
                msg = "\n".join(lines) + (("\n\n" + "\n".join(det[:15]) + ("\n…" if len(det) > 15 else ""))
                                          if det else "")
                log("SAP 'Deleted' sync: " + " · ".join(lines))
                (messagebox.showwarning if res.get("errors") else messagebox.showinfo)(
                    "Sync SAP 'Deleted' flags", msg)
            root.after(0, show)
        threading.Thread(target=work, daemon=True).start()

    sync_btn = tk.Button(btns, text="Sync SAP 'Deleted'", width=18, fg="#7F0015",
                         command=lambda: sync_sap_deleted())
    sync_btn.grid(row=3, column=0, columnspan=2, padx=4, pady=2)

    tk.Button(btns, text="Exit", width=18, fg="#c40000",
              command=lambda: quit_all()).grid(row=4, column=0,
                                               columnspan=2, padx=4, pady=6)
    root.protocol("WM_DELETE_WINDOW", lambda: quit_all())

    refresh()

    # Open the QR window BY ITSELF, the moment a QR actually exists.
    #
    # This used to fire once at a fixed 4 s if creds.json was absent. Two
    # ways that failed:
    #   * on a fresh machine the bot is still installing packages at 4 s,
    #     so there was no QR to show;
    #   * after a rebuild the previous .baileys_auth is copied forward, so
    #     creds.json EXISTS -- but the session may be stale, the bot asks
    #     for a new QR, and the check said "already paired, nothing to
    #     do". The operator saw no QR and had to press Re-link.
    # Watching for the QR file itself is true in every case.
    _qr_shown = {"done": False}

    def _watch_for_qr():
        try:
            if _qr_shown["done"]:
                return
            # The bot DELETES whatsapp_qr.png the moment it pairs, so a
            # file that exists and was written during THIS run means a
            # scan is genuinely outstanding. No need to guess from
            # creds.json, which can be present but stale.
            png = BOT_DIR / "whatsapp_qr.png"
            if png.exists() and png.stat().st_mtime >= _APP_STARTED - 5:
                _qr_shown["done"] = True
                log("a QR is waiting — opening the link window")
                show_qr(force_note="Not linked yet — scan this to connect "
                                   "the bot.")
        except Exception as e:
            log(f"QR watch: {e}")
        finally:
            try:
                if root.winfo_exists() and not _qr_shown["done"]:
                    root.after(2000, _watch_for_qr)
            except Exception:
                pass

    root.after(2500, _watch_for_qr)
    root.mainloop()


# --------------------------------------------------------------- main ------
def _acquire_single_instance() -> bool:
    """Guarantee ONLY ONE SaudaSetu runs on this machine.

    Windows: a NAMED MUTEX. This is the canonical mechanism -- the kernel
    owns it, it is released the instant the process dies (crash, power
    cut, Task Manager), and it cannot be fooled by file positions or
    permissions. The previous file-range lock could be bypassed because a
    second process opened the file at a different offset and locked a
    different byte -- so two copies ran. Never again.

    Other OSes: an exclusive flock() on a lockfile.
    """
    global _singleton_handle
    if os.name == "nt":
        try:
            import ctypes
            from ctypes import wintypes
            kernel32 = ctypes.windll.kernel32
            kernel32.CreateMutexW.restype = wintypes.HANDLE
            kernel32.CreateMutexW.argtypes = [wintypes.LPVOID, wintypes.BOOL,
                                              wintypes.LPCWSTR]
            # "Global\\" so it is machine-wide, not per-desktop-session
            # SAUDA_INSTANCE (.env) lets a TEST copy run beside the live one
            _inst = re.sub(r"[^A-Za-z0-9_]", "", os.getenv("SAUDA_INSTANCE", ""))
            name = "Global\\SaudaSetu_STIL_single_instance" + (f"_{_inst}" if _inst else "")
            h = kernel32.CreateMutexW(None, True, name)
            err = ctypes.GetLastError()
            ERROR_ALREADY_EXISTS = 183
            ERROR_ACCESS_DENIED = 5
            if not h:
                return True                      # cannot create -> don't block
            if err in (ERROR_ALREADY_EXISTS, ERROR_ACCESS_DENIED):
                kernel32.CloseHandle(h)
                return False
            _singleton_handle = h                # keep alive for the process
            return True
        except Exception:
            pass                                 # fall through to the file lock
    lock_path = BASE / ".saudasetu.lock"
    try:
        fh = open(lock_path, "a+")
        if os.name == "nt":
            import msvcrt
            fh.seek(0)                           # ALWAYS lock byte 0
            try:
                msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)
            except OSError:
                fh.close()
                return False
        else:
            import fcntl
            try:
                fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            except OSError:
                fh.close()
                return False
        _singleton_handle = fh
        return True
    except Exception:
        return True


def _already_running_popup():
    """Tell the operator plainly, then exit. No silent second instance."""
    try:
        import tkinter as tk
        import tkinter.messagebox as mb
        r = tk.Tk()
        r.withdraw()
        mb.showwarning(
            "SaudaSetu",
            "SaudaSetu is already running on this computer.\n\n"
            "Look for its window (it may be minimised in the taskbar). "
            "Only one copy may run at a time, so this one will now close.")
        r.destroy()
    except Exception:
        print("SaudaSetu is already running -- this instance will "
              "exit.")


def _keep_awake_windows():
    """Stop Windows sleeping / turning the screen off while the bot runs,
    so a 24/7 laptop on the lid-closed setting does not silently drop
    WhatsApp at night. ES_CONTINUOUS keeps the request in force until we
    clear it on exit."""
    if os.name != "nt":
        return
    try:
        import ctypes
        ES_CONTINUOUS = 0x80000000
        ES_SYSTEM_REQUIRED = 0x00000001
        ES_AWAYMODE_REQUIRED = 0x00000040
        ctypes.windll.kernel32.SetThreadExecutionState(
            ES_CONTINUOUS | ES_SYSTEM_REQUIRED | ES_AWAYMODE_REQUIRED)
        log("keep-awake enabled (the PC will not sleep while this runs)")
    except Exception as e:
        log(f"could not set keep-awake: {e}")


def _release_awake():
    if os.name != "nt":
        return
    try:
        import ctypes
        ctypes.windll.kernel32.SetThreadExecutionState(0x80000000)
    except Exception:
        pass


def start_background() -> None:
    """Service, readiness, bot supervisor and watchdog -- everything except
    the user interface. Shared by the Tk window and the web panel."""
    pre = _get_json(_health_url(), 1)
    if pre is not None and pre.get("service") != "sauda":
        log("ERROR: another program occupies the service port. Change "
            "SAUDA_SERVICE_PORT in .env and restart.")
        sys.exit(1)
    global _service_thread
    if pre is None:
        _service_thread = threading.Thread(target=_run_service, daemon=True,
                                           name="sauda-service")
        _service_thread.start()
        log(f"starting service on {_health_url()}")
    else:
        log("reusing the service already listening on this port.")

    # Everything that can be slow (SAP masters, push ping, SQL, Excel) now
    # runs in the background so the window appears within a second.
    def _background_readiness():
        try:
            import contacts
            p = contacts.contacts_path()
            if not p.exists():
                import make_contacts_template
                make_contacts_template.build(p)
                log(f"created {p.name} -- open it with the 'Contacts (Excel)' "
                    f"button and add yourself to the Users sheet as Head")
            log(f"contacts: {len(contacts.users())} active user(s), "
                f"{len(contacts.brokers())} broker(s) in {p.name}")
        except Exception as e:
            log(f"contacts: {e}")
        try:
            st = collect_status()
            with _snapshot_lock:
                global _snapshot, _snapshot_at
                _snapshot = st
                _snapshot_at = time.time()
            print_readiness(st)
        except Exception as e:
            log(f"readiness: {e}")
        _status_worker()

    threading.Thread(target=_background_readiness, daemon=True,
                     name="readiness").start()

    bot_env = dict(os.environ)
    import config
    bot_env["SAUDA_SERVICE_URL"] = (f"http://{config.SERVICE_HOST}:"
                                    f"{config.SERVICE_PORT}")
    bot_env["JUTE_SEEN_EXT"] = str(BASE / "seen_users.txt")
    threading.Thread(target=_bot_supervisor, args=(bot_env,),
                     daemon=True, name="bot-supervisor").start()
    threading.Thread(target=_service_watchdog, daemon=True,
                     name="service-watchdog").start()


def main() -> None:
    if not _acquire_single_instance():
        # --quiet: the auto-restart task checks every few minutes; when the
        # app is already running it must just leave, without a popup.
        if "--quiet" not in sys.argv:
            _already_running_popup()
        sys.exit(0)
    _open_log_file()

    if "--selftest" in sys.argv:
        import sap_selftest
        sys.exit(sap_selftest.main())
    log(f"base folder: {BASE}" + ("  (frozen exe)" if _IS_FROZEN
                                  else "  (source)"))
    if not (BASE / ".env").exists():
        log("WARNING: no .env beside the "
            + ("exe" if _IS_FROZEN else "script")
            + " -- SAP credentials will be missing.")
    if not BOT_DIR.exists():
        log(f"ERROR: {BOT_DIR} not found -- whatsapp_bot must sit beside "
            "the " + ("exe" if _IS_FROZEN else "script"))
        sys.exit(1)

    start_background()
    _keep_awake_windows()
    run_status_window()
    _release_awake()


if __name__ == "__main__":
    main()
