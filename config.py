"""PC4_Sauda configuration. Mirrors PC1's conventions: everything overridable
from .env, sensible defaults, data\\ folder for master fallbacks."""
import os
import sys
from pathlib import Path

# Frozen-aware paths (same rule as PC1): running as SaudaMaster.exe, the
# editable files (.env, data\, whatsapp_bot\, report.txt) live BESIDE the
# exe -- __file__ would point inside the read-only bundle.
_IS_FROZEN = getattr(sys, "frozen", False)
BASE_DIR = (Path(sys.executable).parent if _IS_FROZEN
            else Path(__file__).resolve().parent)

try:
    from dotenv import load_dotenv
    load_dotenv(BASE_DIR / ".env")
except Exception:
    pass
DATA_DIR = Path(os.getenv("SAUDA_DATA_DIR") or BASE_DIR / "data")

# ---- OCR (same engine family as PC1) --------------------------------------

# ---- Local service ---------------------------------------------------------
SERVICE_HOST = os.getenv("SAUDA_SERVICE_HOST", "127.0.0.1")
SERVICE_PORT = int(os.getenv("SAUDA_SERVICE_PORT", "5095"))

# ---- SAP systems --------------------------------------------------------
# One place for both SAP systems. Hostnames are used (they match the SAP
# certificates and work the same on Windows and Linux). If a hostname does
# not resolve on this machine (no company DNS / hosts entry), the app falls
# back to the IP automatically -- so it works either way.
#   PRD  = production,  client 100
#   DEV  = development, client 120
SAP_PRD_HOST = os.getenv("SAP_PRD_HOST", "")
SAP_PRD_IP   = os.getenv("SAP_PRD_IP", "")
SAP_DEV_HOST = os.getenv("SAP_DEV_HOST", "")
SAP_DEV_IP   = os.getenv("SAP_DEV_IP", "")
# Where saudas are created and broker reports read: PRD or DEV
SAP_TARGET   = (os.getenv("SAP_TARGET", "PRD") or "PRD").strip().upper()
SAP_RESOLVED: dict = {}          # host -> what was really used (shown in /health)


def _reach(url: str, ip: str) -> str:
    """'https://name:port' -> the URL that actually answers from THIS machine.

    1. the hostname, if it resolves AND its port answers (office network);
    2. otherwise the IP, if that port answers (no company DNS, or the name
       resolves to an outside address that is closed from here);
    3. otherwise the hostname unchanged (SAP is simply down right now).
    Checked once at start (max ~6 s); never raises."""
    from urllib.parse import urlsplit, urlunsplit
    import socket

    def _open(h, port):
        try:
            with socket.create_connection((h, port), timeout=3):
                return True
        except OSError:
            return False
    try:
        u = urlsplit(url.rstrip("/"))
        host, port = u.hostname or "", u.port or 443
        if not host or host.replace(".", "").isdigit():
            return url.rstrip("/")
        if _open(host, port):
            SAP_RESOLVED[host] = "hostname"
            return url.rstrip("/")
        if ip and _open(ip, port):
            SAP_RESOLVED[host] = f"ip {ip}"
            return urlunsplit((u.scheme, f"{ip}:{port}", u.path, "", ""))
        SAP_RESOLVED[host] = "not reachable now"
        return url.rstrip("/")
    except Exception:
        return url.rstrip("/")


# tools that never call SAP (the audit viewer) skip the start-up probe
if os.getenv("SAUDA_SKIP_SAP_PROBE"):
    _reach = lambda url, ip: url.rstrip("/")          # noqa: E731
_PRD = _reach(SAP_PRD_HOST, SAP_PRD_IP)
# DEV is only probed when it is the target (keeps start-up quick)
_DEV = _reach(SAP_DEV_HOST, SAP_DEV_IP) if SAP_TARGET == "DEV" else SAP_DEV_HOST.rstrip("/")
_TGT = _DEV if SAP_TARGET == "DEV" else _PRD
_TGT_CLIENT = "120" if SAP_TARGET == "DEV" else "100"
_TGT_USER = os.getenv(f"SAP_{'DEV' if SAP_TARGET == 'DEV' else 'PRD'}_USER", "")
_TGT_PASS = os.getenv(f"SAP_{'DEV' if SAP_TARGET == 'DEV' else 'PRD'}_PASSWORD", "")


def _with_host(v: str, base: str) -> str:
    """A full URL in .env wins; a path (or nothing) is put on the host."""
    v = (v or "").strip()
    if v.lower().startswith("http"):
        return v
    return base + "/" + v.lstrip("/")


# ---- SAP OData masters (ZRAWJUTE_SRV_SRV, always PRODUCTION) ---------------
SAP_ODATA_BASE_URL = _with_host(os.getenv("SAP_ODATA_BASE_URL", ""),
                                _PRD) if os.getenv("SAP_ODATA_BASE_URL") else \
                     f"{_PRD}/sap/opu/odata/sap/ZRAWJUTE_SRV_SRV/"
SAP_ODATA_USER     = os.getenv("SAP_ODATA_USER", os.getenv("SAP_PRD_USER", ""))
SAP_ODATA_PASSWORD = os.getenv("SAP_ODATA_PASSWORD", os.getenv("SAP_PRD_PASSWORD", ""))
SAP_ODATA_CLIENT   = os.getenv("SAP_ODATA_CLIENT", "100")
# internal SAP uses a self-signed cert -> verification off by default
SAP_ODATA_VERIFY_SSL = os.getenv("SAP_ODATA_VERIFY_SSL", "false")

# ---- SAP OData PUSH (Sauda creation -> returns Sauda No) -------------------
# Follows SAP_TARGET (PRD client 100 / DEV client 120) unless overridden.
SAUDA_PUSH_BASE_URL = (os.getenv("SAUDA_PUSH_BASE_URL")
                       or f"{_TGT}/sap/opu/odata/sap/ZSAUDA_WPSRV_SRV/")
SAUDA_PUSH_ENTITYSET = os.getenv("SAUDA_PUSH_ENTITYSET", "SaudaSet")
SAUDA_PUSH_CLIENT   = os.getenv("SAUDA_PUSH_CLIENT", _TGT_CLIENT)
# Currency key for the BASIC price column:
SAUDA_PUSH_CURRENCY = os.getenv("SAUDA_PUSH_CURRENCY", "INR")
SAUDA_PUSH_USER     = os.getenv("SAUDA_PUSH_USER") or _TGT_USER or SAP_ODATA_USER
SAUDA_PUSH_PASSWORD = os.getenv("SAUDA_PUSH_PASSWORD") or _TGT_PASS or SAP_ODATA_PASSWORD

# ---- SAP: ZSAUDA_MASTER-DELETED follows SaudaSetu's deletes / restores ------
# OData service ZSAUDA_DELFLAG_SRV (same user as the sauda push). 0 = off.
SAP_DELFLAG_SYNC = os.getenv("SAP_DELFLAG_SYNC", "1").strip().lower() in ("1", "true", "yes", "on")
SAP_DELFLAG_URL = (os.getenv("SAP_DELFLAG_URL")
                   or f"{_TGT}/sap/opu/odata/sap/ZSAUDA_DELFLAG_SRV/")

# Send the Premium field in the sauda push. Only the new service
# ZSAUDA_BOOKING_SRV has it -- keep 0 while SAUDA_PUSH_BASE_URL still points
# at ZSAUDA_WPSRV_SRV. Default: on when the URL names the new service.
SAUDA_PUSH_PREMIUM = os.getenv("SAUDA_PUSH_PREMIUM", "1").strip().lower() in ("1", "true", "yes")

# Pending PO: POs dated from this day up to the day asked (today), when the
# user gives no dates. dd.mm.yyyy (01.07.2026) or yyyy-mm-dd.
def _start_date(v: str):
    from datetime import datetime as _dt
    v = str(v or "").strip()
    for f in ("%d.%m.%Y", "%d-%m-%Y", "%d/%m/%Y", "%Y-%m-%d", "%d.%m.%y", "%d-%m-%y"):
        try:
            return _dt.strptime(v, f).date()
        except ValueError:
            continue
    return None


PENDING_PO_START_DATE = _start_date(os.getenv("PENDING_PO_START_DATE", "01.07.2026"))

# Daily sauda report: only the saudas SaudaSetu itself booked (0, default),
# or also every sauda SAP holds for the day (1 -- needs SAUDASET_GET_ENTITYSET
# in ZSAUDA_WPSRV).
REPORT_INCLUDE_SAP = os.getenv("REPORT_INCLUDE_SAP", "0").strip().lower() in ("1", "true", "yes")

# ---- SAP OData for broker reports (pending PO, arrival) --------------------
# Services ZPENDING_PO_SRV and ZDAILY_ARRIVAL_SRV. Same system as the sauda
# push unless set here -- when they move to production, change ONLY these.
def _odata_root_from(url: str) -> str:
    try:
        from urllib.parse import urlsplit
        u = urlsplit(url)
        return f"{u.scheme}://{u.netloc}/sap/opu/odata/sap/"
    except Exception:
        return ""


BROKER_REPORTS_ODATA_ROOT = os.getenv(
    "BROKER_REPORTS_ODATA_ROOT", _odata_root_from(SAUDA_PUSH_BASE_URL))
BROKER_REPORTS_CLIENT   = os.getenv("BROKER_REPORTS_CLIENT", SAUDA_PUSH_CLIENT)
BROKER_REPORTS_USER = os.getenv("BROKER_REPORTS_USER") or _TGT_USER or SAUDA_PUSH_USER
BROKER_REPORTS_PASSWORD = os.getenv("BROKER_REPORTS_PASSWORD") or _TGT_PASS or SAUDA_PUSH_PASSWORD
PENDING_PO_SERVICE      = os.getenv("PENDING_PO_SERVICE", "ZPENDING_PO_SRV")
ARRIVAL_SERVICE         = os.getenv("ARRIVAL_SERVICE", "ZDAILY_ARRIVAL_SRV")
# MR report (Performa Report): SAP service ZSS_MR_REPORT_SRV, entity set
# MRSet (entity "MR" in SEGW). "MR Report" with no date = last N days.
MR_SERVICE              = os.getenv("MR_SERVICE", "ZSS_MR_REPORT_SRV")
MR_ENTITYSET            = os.getenv("MR_ENTITYSET", "MRSet")
try:
    MR_DEFAULT_DAYS     = max(1, min(366, int(os.getenv("MR_DEFAULT_DAYS", "30") or 30)))
except ValueError:
    MR_DEFAULT_DAYS     = 30
# 3 pm arrival report: seconds between two brokers (one by one, with a
# little random spread). Minimum 20.
def _gap_sec(v):
    try:
        return max(20, int(float(str(v).strip())))
    except Exception:
        return 90
ARRIVAL_SEND_GAP_SEC    = _gap_sec(os.getenv("ARRIVAL_SEND_GAP_SEC", "90"))
# Brokers (LFA1 LOEVM = X) / mukams (ACTIVE = NO) "not in use" in SAP:
# ON: a broker / mukam SAP marks "not in use" cannot be booked; the request
# gets "... is not in use in SAP". (While SAP does not send the two fields,
# everything counts as in use.) MASTERS_CHECK_ACTIVE=0 switches it off.
MASTERS_CHECK_ACTIVE    = os.getenv("MASTERS_CHECK_ACTIVE", "1").strip().lower() in ("1", "true", "yes", "on")
# "arrival" with no date: the latest N arrival days within the look-back
ARRIVAL_LATEST_DAYS     = int(os.getenv("ARRIVAL_LATEST_DAYS", "3"))
# Daily arrival report to EVERY broker in the Brokers sheet (Send Slip = Y)
# at this time (HH:MM, 24 h). "none" (or empty) = never send.
def _hhmm(v: str) -> str:
    """'15:00' / '3pm' / '3:00 PM' / '15.00' -> '15:00'; anything else -> 'none'."""
    import re as _re
    t = str(v or "").strip().lower().replace(".", ":")
    m = _re.fullmatch(r"(\d{1,2})(?::(\d{2}))?\s*(am|pm)?", t)
    if not m:
        return "none"
    h, mi, ap = int(m.group(1)), int(m.group(2) or 0), m.group(3)
    if ap == "pm" and h < 12:
        h += 12
    if ap == "am" and h == 12:
        h = 0
    return f"{h:02d}:{mi:02d}" if h < 24 and mi < 60 else "none"


ARRIVAL_SCHEDULE = _hhmm(os.getenv("ARRIVAL_SCHEDULE", "15:00"))
# MR LIVE: when an MR is settled, its Performa Report goes to the broker
# by itself. Checked every MR_LIVE_EVERY_MIN minutes between MR_LIVE_FROM
# and MR_LIVE_TO; at MR_LIVE_TO the Heads get one summary for the day.
MR_LIVE                 = os.getenv("MR_LIVE", "on").strip().lower() in ("1", "on", "yes", "true")
try:
    MR_LIVE_EVERY_MIN   = max(15, int(os.getenv("MR_LIVE_EVERY_MIN", "60") or 60))
except ValueError:
    MR_LIVE_EVERY_MIN   = 60
MR_LIVE_FROM            = _hhmm(os.getenv("MR_LIVE_FROM", "04:00"))
MR_LIVE_TO              = _hhmm(os.getenv("MR_LIVE_TO", "23:00"))

# ---- Image preprocessing scratch dir (used by preprocessor.py) -------------
PREPROC_DIR = Path(os.getenv("SAUDA_PREPROC_DIR") or DATA_DIR / "preproc")
PREPROC_DIR.mkdir(parents=True, exist_ok=True)

# ---- Master data fallback files (copy from PC1's data folder) --------------
VENDOR_MASTER_FILE = DATA_DIR / "vendor_master.json"
AREA_MASTER_FILE   = DATA_DIR / "area_master.csv"

# ---- Central SQL Server (shared with the challan system's server) ----
# The Sauda day log + events live here so PC4, PC5 and SSMS all see the
# same data from any machine. Files under data\sauda_log remain as an
# automatic OFFLINE FALLBACK when this server is unreachable.
# Server, user and password come ONLY from .env (this source is public).
# Blank server or user = SQL off: records stay in local files.
SAUDA_DB_ENABLED  = os.getenv("SAUDA_DB_ENABLED", "1") != "0"
SAUDA_DB_SERVER   = os.getenv("SAUDA_DB_SERVER", "")
SAUDA_DB_PORT     = os.getenv("SAUDA_DB_PORT", "1433")
SAUDA_DB_USER     = os.getenv("SAUDA_DB_USER", "")
SAUDA_DB_PASSWORD = os.getenv("SAUDA_DB_PASSWORD", "")
SAUDA_DB_NAME     = os.getenv("SAUDA_DB_NAME", "Sauda_OCR")

# ---- Neon (cloud PostgreSQL): STANDBY used ONLY while SQL Server is down.
# Records saved there are copied into SQL when it is back, then removed
# from Neon. Paste the connection string from Neon -> Connect. Blank = off.
NEON_URL     = os.getenv("NEON_URL", "").strip()
NEON_ENABLED = os.getenv("NEON_ENABLED", "1").strip().lower() not in ("0", "false", "no", "off")

# ---- Area GROUPS: code prefix -> human name (reports show the name) ----
AREA_GROUPS = {
    "SB": "South Bengal",
    "LA": "Lower Assam",
    "NR": "Northern",
    "SN": "Semi Northern",
    "BR": "Bihar",
}


def area_group(code: str | None) -> str:
    """SB001 -> 'South Bengal'; unknown prefixes fall back to the code."""
    c = str(code or "").strip().upper()
    if not c:
        return ""
    return AREA_GROUPS.get(c[:2], c)

# ---- Identity printed on the sauda slip and the daily report ----
COMPANY_NAME     = os.getenv("COMPANY_NAME",
                             "SHAKTIGARH TEXTILE AND INDUSTRIES LTD")
# Title printed under the logo on every slip and report: the three group
# companies the purchase desk books for.
GROUP_TITLE      = os.getenv("GROUP_TITLE", "STIL / MREL / HMPL")

# Logo on every slip and report. Looked for beside the exe first (so it
# can be swapped without a rebuild), then inside the PyInstaller bundle.
def _find_logo() -> Path | None:
    cands = [os.getenv("LOGO_FILE") or "",
             str(BASE_DIR / "assets" / "stil_logo.png")]
    mei = getattr(sys, "_MEIPASS", None)
    if mei:
        cands.append(str(Path(mei) / "assets" / "stil_logo.png"))
    cands.append(str(Path(__file__).resolve().parent / "assets"
                     / "stil_logo.png"))
    for c in cands:
        if c and Path(c).is_file():
            return Path(c)
    return None


LOGO_FILE = _find_logo()
COMPANY_SUBTITLE = os.getenv("COMPANY_SUBTITLE",
                             "Jute Division  \u00b7  Purchase Department")

# ---- Contacts workbook: the ONE place both permission lists live ----
# Sheet "Users"   -> who may message the bot (read by the bot directly)
# Sheet "Brokers" -> where a booked sauda's slip is sent automatically
CONTACTS_FILE = os.getenv("CONTACTS_FILE", "")      # blank = beside the exe
SLIP_AUTOSEND = os.getenv("SLIP_AUTOSEND", "1") != "0"
