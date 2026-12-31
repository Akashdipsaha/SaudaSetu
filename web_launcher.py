"""SaudaSetu in the browser.

    python web_launcher.py            start, then open the panel
      --no-browser                    do not open a browser window
      --no-bot                        keep the WhatsApp bot stopped
      --quiet                         for the autostart task: no window, no popup

The process you start is a small guard. It runs the real app as a child, so
"Restart" in the panel loads new code and settings in seconds -- there is no
exe to rebuild. If the app cannot start (a bad edit, say), the guard opens
the panel in SAFE MODE, where the problem is shown and can be repaired.
"""
from __future__ import annotations
import os
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path

BASE = Path(__file__).resolve().parent
CRASH = BASE / "logs" / "web_crash.txt"
RESTART, ALREADY = 42, 3
# numpy (pulled in by openpyxl) otherwise reserves memory for every CPU core,
# hundreds of MB, and cannot load at all when the PC is short of memory.
os.environ.setdefault("OPENBLAS_NUM_THREADS", "1")


# ------------------------------------------------------------------ guard --
def guard() -> int:
    args = [a for a in sys.argv[1:] if a not in ("--child", "--safe")]
    safe, fails = False, 0
    while True:
        t0 = time.time()
        cmd = [sys.executable, str(BASE / "web_launcher.py"), "--child", *args]
        child = subprocess.Popen(cmd + (["--safe"] if safe else []), cwd=str(BASE))
        if os.name != "nt":                    # "docker stop" reaches only this process
            signal.signal(signal.SIGTERM, lambda *_: child.send_signal(signal.SIGTERM))
        try:
            code = child.wait()
        except KeyboardInterrupt:
            try:
                child.wait(timeout=20)
            except (KeyboardInterrupt, subprocess.TimeoutExpired):
                child.kill()
            return 0
        if "--no-browser" not in args:
            args.append("--no-browser")        # only the first start opens a tab
        if code == RESTART:
            safe, fails = False, 0
            continue
        if code in (0, ALREADY):
            return code
        if safe:
            print("\nSaudaSetu could not start, even in safe mode. The reason is in:\n  "
                  f"{CRASH}\nEarlier versions of every edited file are in:\n  {BASE / 'backups'}")
            return 1
        fails = fails + 1 if time.time() - t0 < 60 else 1
        safe = fails >= 2                      # twice in a row: it will not fix itself
        time.sleep(2)


# ------------------------------------------------------------------ child --
class Tee:
    """Everything the modules print also goes to the Logs page and log file."""

    def __init__(self, ml, out):
        self.ml, self.out, self.buf, self.lock = ml, out, "", threading.RLock()

    def write(self, s: str) -> int:
        with self.lock:
            try:
                if self.out:
                    self.out.write(s)
            except Exception:
                pass
            self.buf += s
            while "\n" in self.buf:
                line, self.buf = self.buf.split("\n", 1)
                if not line.strip():
                    continue
                if any(line == x for x in list(self.ml._log_lines)[-20:]):
                    continue                   # ml.log() has stored it already
                line = f"{time.strftime('%Y-%m-%d %H:%M:%S')}  {line}"
                self.ml._log_lines.append(line)
                try:
                    self.ml._LOG_FILE.write(line + "\n")
                    self.ml._LOG_FILE.flush()
                except Exception:
                    pass
        return len(s)

    def flush(self) -> None:
        try:
            self.out.flush()
        except Exception:
            pass

    def isatty(self) -> bool:
        return False


def child() -> None:
    safe = "--safe" in sys.argv
    for s in (sys.stdout, sys.stderr):
        try:
            s.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass
    from dotenv import load_dotenv
    load_dotenv(BASE / ".env")
    engine, error = None, ""
    if safe:
        try:
            error = CRASH.read_text(encoding="utf-8")[-4000:]
        except OSError:
            error = "SaudaSetu stopped unexpectedly."
    else:
        import master_launcher as engine
        if not engine._acquire_single_instance():
            print("SaudaSetu is already running on this PC.")
            if "--quiet" not in sys.argv:
                _open_browser()
            os._exit(ALREADY)
        engine._open_log_file()
        import logging
        logging.getLogger("werkzeug").setLevel(logging.WARNING)   # no line per request
        sys.stdout = Tee(engine, sys.stdout)
        sys.stderr = Tee(engine, sys.stderr)
        engine.log(f"base folder: {BASE}  (web panel)")
        if not (BASE / ".env").exists():
            engine.log("WARNING: no .env yet -- open Settings in the panel and fill it in.")
        if "--no-bot" in sys.argv:
            engine._bot_paused.set()

    from webapp import server
    host, port, domain = _address()
    lan = host != "127.0.0.1"
    if lan and not server.SERVER and not server.password_hash():
        print("WEB_HOST opens the panel to the network, but no password is set. "
              "Listening on this PC only.")
        host, lan = "127.0.0.1", False
    app = server.create_app(engine, error, domain, lan)
    from waitress import create_server
    try:
        srv = create_server(app, host=host, port=port, threads=16, ident=None,
                            channel_timeout=2000)
    except OSError as e:
        raise SystemExit(f"Port {port} is not available ({e}). Set another WEB_PORT in .env.")
    if engine:
        engine.start_background()
        engine._keep_awake_windows()
    print(f"\n  SaudaSetu{' SAFE MODE' if safe else ''} is ready:  {_url()}\n")
    if "--quiet" not in sys.argv and "--no-browser" not in sys.argv:
        threading.Timer(0.8, _open_browser).start()
    if os.name != "nt":
        signal.signal(signal.SIGTERM, signal.default_int_handler)
    try:
        srv.run()
    except KeyboardInterrupt:
        pass
    for _ in range(25):                        # let a running booking finish
        if not server.booking_now():
            break
        time.sleep(1)
    if engine:
        engine._stop.set()
        engine._bot_paused.set()
        engine.stop_bot_process()
        engine._release_awake()
    os._exit(0)


def _address() -> tuple[str, int, str]:
    try:
        port = int(os.getenv("WEB_PORT") or 8090)
    except ValueError:
        port = 8090
    return ((os.getenv("WEB_HOST") or "127.0.0.1").strip(), port,
            (os.getenv("WEB_DOMAIN") or "saudasetu.localhost").strip().lower())


def _url() -> str:
    _, port, domain = _address()
    return f"http://{domain}" + ("" if port == 80 else f":{port}")


def _open_browser() -> None:
    import webbrowser
    webbrowser.open(_url())


if __name__ == "__main__":
    if "--child" not in sys.argv:
        sys.exit(guard())
    try:
        child()
    except SystemExit as e:
        if e.code not in (0, None):
            CRASH.parent.mkdir(exist_ok=True)
            CRASH.write_text(str(e.code), encoding="utf-8")
            print(e.code)
            os._exit(1)
        os._exit(0)
    except BaseException:
        import traceback
        CRASH.parent.mkdir(exist_ok=True)
        CRASH.write_text(traceback.format_exc(), encoding="utf-8")
        traceback.print_exc()
        os._exit(1)
