"""Scheduled daily report -- WHO is due, and a durable ledger so a report
is sent ONCE per recipient per day, no matter how often the bot restarts.

The bot asks `/schedule/due` every minute. A recipient is due when their
Report Time has passed today and the ledger has no successful send for
them today. That single rule gives us:

  * on time      -- sent within a minute of the configured time
  * catch-up     -- bot was off at 18:30, comes back at 19:10 -> sent then
  * no doubles   -- a restart, a re-read of the sheet, a second bot
                    instance: the ledger says "already sent today"
  * bounded retry-- a failed send is retried each minute, up to
                    MAX_ATTEMPTS, then recorded as failed for the day

The ledger is a small JSON file beside the data (not the sheet), keyed by
day, and is also mirrored to the audit events so the Audit app shows
every scheduled send.
"""
from __future__ import annotations
import json
from datetime import datetime
from pathlib import Path

import config

MAX_ATTEMPTS = 8            # 8 minutes of retries, then give up for the day
LEDGER = Path(config.DATA_DIR) / "scheduled_reports.json"


_LAST_TIDY_DAY = ""


def housekeeping() -> None:
    """Once-a-day tidying, run off the back of the ledger.

    The ledger file is already rewritten when the day rolls over, so this
    is the one place in the app guaranteed to notice a new day exactly
    once -- no extra timer to keep alive, and nothing to go wrong while
    the operator is waiting for something.
    """
    try:
        import report_gen
        report_gen.prune_old_files()
    except Exception as e:
        print(f"[housekeeping] skipped: {e}", flush=True)


def _load() -> dict:
    try:
        d = json.loads(LEDGER.read_text(encoding="utf-8"))
        return d if isinstance(d, dict) else {}
    except Exception:
        return {}


def _save(d: dict) -> None:
    try:
        LEDGER.parent.mkdir(parents=True, exist_ok=True)
        # keep only the last 7 days so the file never grows
        for k in sorted(d.keys())[:-7]:
            d.pop(k, None)
        tmp = LEDGER.with_suffix(".tmp")
        tmp.write_text(json.dumps(d, ensure_ascii=False, indent=1),
                       encoding="utf-8")
        tmp.replace(LEDGER)          # atomic on both Windows and Linux
    except Exception as e:
        print(f"[schedule] could not save the ledger: {e}")


def due(now: datetime | None = None) -> list[dict]:
    """Recipients whose time has passed today and who have not been sent
    (successfully) yet, and are still under the retry cap."""
    import contacts
    now = now or datetime.now()
    day = now.strftime("%Y-%m-%d")
    hhmm = now.strftime("%H:%M")
    _all = _load()
    # First look at a new day: tidy yesterday's rendered files. Cheap, and
    # this runs once a day rather than on a timer that could stall.
    global _LAST_TIDY_DAY
    if _LAST_TIDY_DAY != day:
        _LAST_TIDY_DAY = day
        housekeeping()
    ledger = _all.get(day, {})
    out = []
    for m in contacts.management():
        if m["time"] > hhmm:
            continue                                  # not yet
        rec = ledger.get(m["jid"]) or {}
        if rec.get("sent"):
            continue                                  # done today
        if rec.get("attempts", 0) >= MAX_ATTEMPTS:
            continue                                  # gave up today
        out.append({"jid": m["jid"], "name": m["name"], "time": m["time"],
                    "attempts": rec.get("attempts", 0), "day": day})
    return out


def mark(jid: str, ok: bool, error: str = "", day: str | None = None) -> dict:
    """Record the outcome of one send attempt. Returns the ledger entry."""
    day = day or datetime.now().strftime("%Y-%m-%d")
    d = _load()
    rec = d.setdefault(day, {}).setdefault(jid, {"attempts": 0, "sent": False})
    rec["attempts"] = int(rec.get("attempts", 0)) + 1
    rec["last_at"] = datetime.now().isoformat(timespec="seconds")
    if ok:
        rec["sent"] = True
        rec["sent_at"] = rec["last_at"]
        rec.pop("error", None)
    else:
        rec["error"] = str(error)[:300]
        if rec["attempts"] >= MAX_ATTEMPTS:
            rec["gave_up"] = True
    _save(d)
    return rec


def status_today() -> list[dict]:
    """For the readiness block / Audit: each recipient's state today."""
    import contacts
    day = datetime.now().strftime("%Y-%m-%d")
    ledger = _load().get(day, {})
    out = []
    for m in contacts.management():
        rec = ledger.get(m["jid"]) or {}
        state = ("sent " + rec.get("sent_at", "")[11:19] if rec.get("sent")
                 else "GAVE UP" if rec.get("gave_up")
                 else f"retrying ({rec.get('attempts')})" if rec.get("attempts")
                 else "pending")
        out.append({"name": m["name"], "time": m["time"], "jid": m["jid"],
                    "state": state})
    return out
