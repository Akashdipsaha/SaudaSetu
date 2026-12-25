"""Read and write .env from the Settings page.

* comments, order and unknown keys are kept; only changed lines are touched
* secrets are never sent to the browser -- it only learns "set" or "empty"
* every save first copies the old file to backups/
"""
from __future__ import annotations
import re
from pathlib import Path

SECRET = re.compile(r"PASS|SECRET|TOKEN|NEON_URL|API_KEY")
KEY_RE = re.compile(r"[A-Z][A-Z0-9_]{1,59}")
LINE_RE = re.compile(r"^\s*(?:export\s+)?([A-Za-z_][A-Za-z0-9_]*)\s*=")


def _f(key, label, help_="", kind="text", default="", options=None):
    return {"key": key, "label": label, "help": help_, "kind": kind,
            "default": default, "options": options or []}


# kind: text | number | bool | time | select
# bool fields are written as 1 / 0
GROUPS = [
    {"id": "sap", "title": "SAP connection", "icon": "server",
     "help": "Where saudas are created and masters are read.", "fields": [
        _f("SAP_TARGET", "Target system", "PRD creates real saudas. DEV is the test system.",
           "select", "PRD", ["PRD", "DEV"]),
        _f("SAP_PRD_HOST", "Production host", "https://name:port"),
        _f("SAP_PRD_IP", "Production IP", "Used when the host name does not resolve."),
        _f("SAP_PRD_USER", "Production user"),
        _f("SAP_PRD_PASSWORD", "Production password"),
        _f("SAP_DEV_HOST", "Development host"),
        _f("SAP_DEV_IP", "Development IP"),
        _f("SAP_DEV_USER", "Development user"),
        _f("SAP_DEV_PASSWORD", "Development password")]},
    {"id": "push", "title": "Sauda booking", "icon": "send",
     "help": "Leave the URL blank to follow the target system.", "fields": [
        _f("SAUDA_PUSH_USER", "Booking user", "Blank = the target system's user."),
        _f("SAUDA_PUSH_PASSWORD", "Booking password"),
        _f("SAUDA_PUSH_BASE_URL", "Service URL"),
        _f("SAUDA_PUSH_CLIENT", "SAP client", "100 for PRD, 120 for DEV when blank."),
        _f("SAUDA_PUSH_CURRENCY", "Currency", default="INR"),
        _f("SAUDA_PUSH_PREMIUM", "Send the premium field", kind="bool", default="1"),
        _f("SLIP_AUTOSEND", "Send slips to brokers automatically", kind="bool", default="1"),
        _f("MASTERS_CHECK_ACTIVE", "Refuse brokers and mukams SAP marks not in use",
           kind="bool", default="1"),
        _f("SAP_DELFLAG_SYNC", "Keep SAP's Deleted flag in step", kind="bool", default="1")]},
    {"id": "database", "title": "SQL Server", "icon": "database",
     "help": "The central database. Records stay on this PC while it is down.", "fields": [
        _f("SAUDA_DB_ENABLED", "Use SQL Server", kind="bool", default="1"),
        _f("SAUDA_DB_SERVER", "Server"),
        _f("SAUDA_DB_PORT", "Port", kind="number", default="1433"),
        _f("SAUDA_DB_NAME", "Database", default="Sauda_OCR"),
        _f("SAUDA_DB_USER", "User"),
        _f("SAUDA_DB_PASSWORD", "Password"),
        _f("SQL_VERIFY_AT", "Daily completeness check", kind="time", default="00:00"),
        _f("SQL_JOURNAL_DAYS", "Keep the local journal (days)", kind="number", default="30")]},
    {"id": "neon", "title": "Neon backup", "icon": "cloud",
     "help": "Free cloud PostgreSQL, used only while SQL Server is down.", "fields": [
        _f("NEON_ENABLED", "Use Neon as standby", kind="bool", default="1"),
        _f("NEON_URL", "Connection string", "From Neon: Connect, then Connection string.")]},
    {"id": "reports", "title": "Broker reports", "icon": "report",
     "help": "Pending PO, arrival and MR reports.", "fields": [
        _f("ARRIVAL_SCHEDULE", "Daily arrival report at", "HH:MM, or none to switch it off.",
           default="15:00"),
        _f("ARRIVAL_SEND_GAP_SEC", "Gap between two brokers (seconds)", "20 or more.",
           "number", "90"),
        _f("ARRIVAL_LATEST_DAYS", "Arrival days shown without a date", kind="number", default="3"),
        _f("PENDING_PO_START_DATE", "Pending POs start from", "dd.mm.yyyy", default="01.07.2026"),
        _f("MR_DEFAULT_DAYS", "MR report days without a date", kind="number", default="30"),
        _f("MR_LIVE", "Send settled MRs to brokers by themselves", kind="bool", default="1"),
        _f("MR_LIVE_EVERY_MIN", "Check for settled MRs every (minutes)", "15 or more.",
           "number", "60"),
        _f("MR_LIVE_FROM", "MR sending starts", kind="time", default="04:00"),
        _f("MR_LIVE_TO", "MR sending ends", kind="time", default="23:00"),
        _f("REPORT_INCLUDE_SAP", "Daily report also lists saudas made in SAP",
           kind="bool", default="0"),
        _f("PENDING_PO_SERVICE", "Pending PO service", default="ZPENDING_PO_SRV"),
        _f("ARRIVAL_SERVICE", "Arrival service", default="ZDAILY_ARRIVAL_SRV"),
        _f("MR_SERVICE", "MR service", default="ZSS_MR_REPORT_SRV"),
        _f("MR_ENTITYSET", "MR entity set", default="MRSet"),
        _f("BROKER_REPORTS_USER", "Reports user", "Blank = the target system's user."),
        _f("BROKER_REPORTS_PASSWORD", "Reports password")]},
    {"id": "identity", "title": "Slips and identity", "icon": "slip",
     "help": "What is printed on every slip and report.", "fields": [
        _f("COMPANY_NAME", "Company name", default="SHAKTIGARH TEXTILE AND INDUSTRIES LTD"),
        _f("COMPANY_SUBTITLE", "Subtitle", default="Jute Division · Purchase Department"),
        _f("GROUP_TITLE", "Group title", "Separate companies with /", default="STIL / MREL / HMPL")]},
    {"id": "bot", "title": "WhatsApp bot", "icon": "chat",
     "help": "Timing and admin access for the bot.", "fields": [
        _f("ADMIN_IDS", "Admin numbers", "Comma separated phone numbers or @lid ids."),
        _f("REQ_TTL_MIN", "Requests expire after (minutes)", kind="number", default="1440"),
        _f("DRAFT_TTL_MIN", "Drafts expire after (minutes)", kind="number", default="30"),
        _f("NODE_EXE", "Node.js program", default="node")]},
    {"id": "storage", "title": "Storage on this PC", "icon": "folder",
     "help": "Only local copies are removed. SQL is never touched.", "fields": [
        _f("SAUDA_KEEP_DAYS_SLIPS", "Keep slips and report PDFs (days)", kind="number", default="30"),
        _f("SAUDA_KEEP_DAYS", "Keep other local files (days)", kind="number", default="7"),
        _f("CONTACTS_FILE", "Contacts workbook", "Blank = Sauda_Contacts.xlsx in the app folder.")]},
    {"id": "panel", "title": "Web panel address", "icon": "globe",
     "help": "The address you open this panel on.", "fields": [
        _f("WEB_DOMAIN", "Local domain", "Any name ending in .localhost is free and needs no setup.",
           default="saudasetu.localhost"),
        _f("WEB_PORT", "Port", "Use 80 to open the panel without a port number.",
           "number", "8090"),
        _f("WEB_HOST", "Listen on", "0.0.0.0 opens the panel to your network. It needs a password first.",
           "select", "127.0.0.1", ["127.0.0.1", "0.0.0.0"]),
        _f("SAUDA_SERVICE_PORT", "Internal service port", kind="number", default="5095")]},
]
KNOWN = {f["key"]: f for g in GROUPS for f in g["fields"]}


def is_secret(key: str) -> bool:
    return bool(SECRET.search(key))


def values(path: Path) -> dict:
    from dotenv import dotenv_values
    if not path.exists():
        return {}
    return {k: (v or "") for k, v in dotenv_values(path).items()}


def describe(path: Path) -> dict:
    """Everything the Settings page shows. No secret leaves this function."""
    cur = values(path)

    def show(f):
        k, v = f["key"], cur.get(f["key"], "")
        out = {**f, "secret": is_secret(k), "set": bool(v), "present": k in cur}
        if out["secret"]:
            out["value"] = ""
        elif f["kind"] == "bool" and v:
            out["value"] = "1" if v.strip().lower() in ("1", "true", "yes", "on") else "0"
        else:
            out["value"] = v
        return out
    groups = [{**g, "fields": [show(f) for f in g["fields"]]} for g in GROUPS]
    extra = [show(_f(k, k)) for k in cur if k not in KNOWN]
    groups.append({"id": "other", "title": "Other settings", "icon": "sliders",
                   "help": "Any other line in .env. Add your own keys here too.",
                   "fields": extra})
    return {"groups": groups, "exists": path.exists()}


def _check(key: str, val: str) -> str:
    """'' when fine, else what is wrong."""
    if not KEY_RE.fullmatch(key):
        return "Use capital letters, digits and _ in a setting name."
    if re.search(r"[\r\n\x00]", val):
        return "A setting must stay on one line."
    if "${" in val:
        return "A setting cannot contain ${ because .env files treat it as a variable."
    f = KNOWN.get(key)
    if not f or not val:
        return ""
    if f["kind"] == "number" and not re.fullmatch(r"\d{1,7}", val):
        return "Enter a whole number."
    if f["kind"] == "time" and not re.fullmatch(r"([01]?\d|2[0-3]):[0-5]\d", val):
        return "Enter a time as HH:MM."
    if f["kind"] == "select" and val not in f["options"]:
        return "Choose one of: " + ", ".join(f["options"])
    if key.endswith("_PORT") and not 1 <= int(val) <= 65535:
        return "A port is between 1 and 65535."
    if key == "WEB_DOMAIN" and not re.fullmatch(r"[a-z0-9]([a-z0-9.-]*[a-z0-9])?", val):
        return "Use small letters, digits, dots and dashes."
    if key == "PENDING_PO_START_DATE" and not re.fullmatch(r"\d{1,2}\.\d{1,2}\.\d{4}", val):
        return "Enter the date as dd.mm.yyyy."
    if key == "ARRIVAL_SCHEDULE" and val != "none" \
            and not re.fullmatch(r"([01]?\d|2[0-3]):[0-5]\d", val):
        return "Enter a time as HH:MM, or none."
    return ""


def _quote(v: str) -> str:
    """The value as python-dotenv will read it back, unchanged."""
    if v and (v != v.strip() or re.search(r"""['"\\$`]|\s#""", v) or v[0] == "#"):
        return "'" + v.replace("\\", "\\\\").replace("'", "\\'") + "'"
    return v


def save(path: Path, changes: dict, remove: list, backup) -> dict:
    """Apply changes. Returns {"ok", "errors": {key: text}}; all or nothing."""
    errors = {k: e for k, v in changes.items() if (e := _check(k, str(v)))}
    if errors:
        return {"ok": False, "errors": errors}
    raw = path.read_bytes().decode("utf-8-sig") if path.exists() else ""
    nl = "\r\n" if "\r\n" in raw else "\n"
    left = {k: str(v) for k, v in changes.items()}
    lines, seen = [], set()
    for ln in raw.splitlines():
        m = LINE_RE.match(ln)
        k = m.group(1) if m else None
        if k in remove:
            continue
        if k in changes:
            if k in seen:
                continue                     # a repeated key: keep one line
            seen.add(k)
            ln = f"{k}={_quote(left.pop(k))}"
        lines.append(ln)
    if left:
        lines += [""] + [f"{k}={_quote(v)}" for k, v in left.items()]
    body = nl.join(lines).rstrip() + nl
    # prove it reads back exactly before it replaces the live file
    from io import StringIO
    from dotenv import dotenv_values
    back = dotenv_values(stream=StringIO(body))
    bad = {k: "This value cannot be stored in .env." for k, v in changes.items()
           if (back.get(k) or "") != str(v)}
    if bad:
        return {"ok": False, "errors": bad}
    if path.exists():
        backup(path)
    tmp = path.with_name(".env.tmp")
    tmp.write_bytes(body.encode("utf-8"))
    tmp.replace(path)
    return {"ok": True, "errors": {}}
