"""Sauda_Contacts.xlsx -- the single place both permission lists live.

    Sheet "Users"   : Name | Phone Number | WhatsApp @lid | Role | Active
    Sheet "Brokers" : Broker Code | Broker Name | Phone Number | @lid |
                      Send Slip | Multiple Brokers Code | Multiple @lid |
                      Multiple ph nos   (read BY HEADER -- see _col_kind)
                      The Broker Code is the SAP vendor number and is used
                      as-is for slips and reports; a row without a code
                      falls back to the old name lookup in the SAP master.

Two jobs:

1. `allowed_ids()` IS the allowlist. The bot asks the local service for
   it over HTTP, so the workbook is the ONE place permissions live --
   there is no allowed_numbers.txt to drift out of step with it.
   `add_user()` / `remove_user()` let the WhatsApp admin commands write
   back into the same sheet.

2. `broker_contact(name)` finds where a booked sauda's slip should go.
   Matched on the broker NAME because that is what the bot resolves from
   the message, tolerantly (case, punctuation, honorifics, small spelling
   differences) so the sheet does not have to be a byte-perfect copy of
   the SAP master.

Reading is cached on the file's mtime+size, so an edit is picked up within
seconds without a restart, and a file left OPEN in Excel (which holds a
lock and can read as a partial/temp state) never breaks the bot: the last
good copy is kept and the failure is logged once.
"""
from __future__ import annotations
import re
from pathlib import Path

import config

SHEET_USERS = "Users"
SHEET_BROKERS = "Brokers"
SHEET_MGMT = "Management"

_INVISIBLE = dict.fromkeys(
    [0x200b, 0x200c, 0x200d, 0x200e, 0x200f, 0x2060, 0xfeff, 0x00ad])

_cache: dict = {"stat": None, "users": [], "brokers": [], "mgmt": [],
                "warned": False}


def contacts_path() -> Path:
    """Beside the exe, so the operator finds it next to the other files."""
    return Path(getattr(config, "CONTACTS_FILE", "")
                or (config.BASE_DIR / "Sauda_Contacts.xlsx"))


# --------------------------------------------------------------- helpers --
def _clean(v) -> str:
    if v is None:
        return ""
    # Excel hands back 919748912345 as a float when the cell was numeric;
    # str() would give "919748912345.0" and the number would never match.
    if isinstance(v, float) and v.is_integer():
        v = int(v)
    return str(v).translate(_INVISIBLE).strip()


# A cell may legitimately hold SEVERAL ids -- people naturally paste
# "id1, id2" (or one per line) into the @lid column when a person messages
# from more than one device/number. Parsed as a single value that produced
# an empty result, so the whole row was ignored and that person silently
# lost all access. Every id in the cell is now honoured.
_SPLIT_RE = re.compile(r"[,;|/\n\r\t]+|\s{2,}")


def _cell_parts(v) -> list[str]:
    raw = _clean(v)
    if not raw:
        return []
    parts = [p.strip() for p in _SPLIT_RE.split(raw) if p.strip()]
    if len(parts) <= 1:
        # a single space-separated pair ("id1 id2") is still two ids when
        # both halves look like ids on their own
        toks = raw.split()
        if len(toks) > 1 and all(
                re.fullmatch(r"\+?[\d\s\-()]{8,}|\d+@lid", t, re.I)
                for t in toks):
            return toks
    return parts or [raw]


def _digits_list(v) -> list[str]:
    out = []
    for part in _cell_parts(v):
        d = re.sub(r"\D", "", part.split("@")[0])
        if len(d) >= 8 and d not in out:
            out.append(d)
    return out


def _lid_list(v) -> list[str]:
    out = []
    for part in _cell_parts(v):
        t = part.replace(" ", "")
        m = re.fullmatch(r"(\d+)@lid", t, re.IGNORECASE)
        if m:
            val = f"{m.group(1)}@lid"
        elif re.fullmatch(r"\d{10,}", t):
            val = f"{t}@lid"
        else:
            continue
        if val not in out:
            out.append(val)
    return out


def _digits(v) -> str:
    """First phone number in the cell (kept for callers that want one)."""
    lst = _digits_list(v)
    return lst[0] if lst else ""


def _lid(v) -> str:
    """First @lid in the cell (kept for callers that want one)."""
    lst = _lid_list(v)
    return lst[0] if lst else ""


def _yes(v, default=True) -> bool:
    s = _clean(v).upper()
    if not s:
        return default
    return s[0] in ("Y", "1", "T", "A")      # Y/yes, 1, True, Active


def _parse_hhmm(v) -> str:
    """'18:30' / '18.30' / '1830' / '6:30 pm' / '6pm' / Excel time cell ->
    'HH:MM', or '' when unreadable. Excel may hand back a datetime.time."""
    import datetime as _dt
    if isinstance(v, _dt.time):
        return f"{v.hour:02d}:{v.minute:02d}"
    if isinstance(v, _dt.datetime):
        return f"{v.hour:02d}:{v.minute:02d}"
    if isinstance(v, float) and 0 <= v < 1:          # Excel fraction of day
        mins = int(round(v * 24 * 60))
        return f"{mins // 60:02d}:{mins % 60:02d}"
    t = _clean(v).lower().replace(".", ":").replace(" ", "")
    if not t:
        return ""
    m = re.fullmatch(r"(\d{1,2}):?(\d{2})(am|pm)?", t)
    if not m:
        m = re.fullmatch(r"(\d{1,2})(am|pm)", t)
        if not m:
            return ""
        h, mi, ap = int(m.group(1)), 0, m.group(2)
    else:
        h, mi, ap = int(m.group(1)), int(m.group(2)), m.group(3)
    if ap == "pm" and h < 12:
        h += 12
    if ap == "am" and h == 12:
        h = 0
    if not (0 <= h <= 23 and 0 <= mi <= 59):
        return ""
    return f"{h:02d}:{mi:02d}"


def management() -> list[dict]:
    """Scheduled-report recipients: {name, phone, lid, time 'HH:MM', jid}."""
    _read()
    return _cache.get("mgmt", [])


def _norm_name(s: str) -> str:
    """Compare broker names ignoring case, punctuation, '&'/'and',
    honorifics and spacing -- the sheet is typed by hand."""
    t = _clean(s).lower().replace("&", " and ")
    t = re.sub(r"^(m\s*/?\s*s|ms|mr|mrs|shri|sri|smt|messrs)\s+", "", t)
    t = re.sub(r"[^a-z0-9]+", " ", t)
    return re.sub(r"\s+", " ", t).strip()


# --------------------------------------------------------- Brokers sheet --
# The Brokers sheet is located BY HEADER TEXT, so columns can be added or
# moved without breaking the reader. Recognised headers (any wording that
# contains these words; first match wins):
#
#   Broker Code                        -> code      (SAP vendor number)
#   Broker Name (as in SAP)            -> name
#   Phone Number (with country code)   -> phone
#   WhatsApp @lid                      -> lid
#   Send Slip (Y/N)                    -> send
#   Multiple Brokers Code with Comma   -> codes_x   (more firms on this number)
#   Multiple @lid with comma           -> lids_x    (more devices/people)
#   Multiple ph nos with comma         -> phones_x  (more numbers)
#   Remarks                            -> remarks
#
# How the two "many" cases are expressed -- every layout works, mix freely:
#   ONE NUMBER, SEVERAL BROKERS : put the other codes in "Multiple Brokers
#       Code", OR give each broker its own row with the same number.
#   ONE BROKER, SEVERAL NUMBERS : put them in "Multiple ph nos" (comma), OR
#       comma-separate them in the Phone cell, OR repeat the broker code on
#       a second row with the other number.
_OLD_LAYOUT = {"name": 0, "phone": 1, "lid": 2, "send": 3, "remarks": 4,
               "code": 5}
_MULTI_WORDS = ("multiple", "comma", "other", "additional", "extra", "more",
                "alternate", "alt ")


def _col_kind(text: str) -> str:
    t = _clean(text).lower()
    if not t:
        return ""
    multi = any(w in t for w in _MULTI_WORDS)
    if "lid" in t:
        return "lids_x" if multi else "lid"
    if re.search(r"phone|mobile|\bph\b|\bph\.|\bnos?\b|number|contact", t):
        return "phones_x" if multi else "phone"
    if "code" in t or "vendor" in t:
        return "codes_x" if multi else "code"
    if "send" in t or "slip" in t or "active" in t:
        return "send"
    if "remark" in t or "note" in t:
        return "remarks"
    if "name" in t:
        return "name"
    return ""


def _broker_columns(wb) -> tuple[int, dict]:
    """(header row number, {kind: column index}) of the Brokers sheet.
    (0, old layout) when no header row can be found."""
    if SHEET_BROKERS not in wb.sheetnames:
        return 0, dict(_OLD_LAYOUT)
    ws = wb[SHEET_BROKERS]
    for i, row in enumerate(ws.iter_rows(min_row=1, max_row=15,
                                         values_only=True), 1):
        kinds = {}
        for ci, cv in enumerate(row or []):
            t = _clean(cv)
            if not t or len(t) > 60:          # the notes paragraph
                continue
            k = _col_kind(t)
            if k and k not in kinds:
                kinds[k] = ci
        if "name" in kinds and ("phone" in kinds or "code" in kinds):
            return i, kinds
    return 0, dict(_OLD_LAYOUT)


def _sheet_rows(ws, hdr_row: int):
    """(excel row number, values) for every non-empty row below the header."""
    for i, r in enumerate(ws.iter_rows(min_row=1, values_only=True), 1):
        if i <= hdr_row:
            continue
        if not r or all(c is None or _clean(c) == "" for c in r):
            continue
        yield i, list(r) + [None] * max(0, 14 - len(r))


def _norm_code(v) -> str:
    """SAP vendor number without leading zeros ("" when not a code)."""
    d = re.sub(r"\s", "", _clean(v))
    d = re.sub(r"\.0+$", "", d)
    return (d.lstrip("0") or "0") if re.fullmatch(r"\d{3,10}", d) else ""


def _codes_list(v) -> tuple[list, list]:
    """(good codes, unreadable parts) of a code cell -- may hold several."""
    good, bad = [], []
    for part in _cell_parts(v):
        c = _norm_code(part)
        if c:
            if c not in good:
                good.append(c)
        elif part.strip():
            bad.append(part.strip())
    return good, bad


def _merge_digits(*lists) -> list:
    out, seen = [], set()
    for lst in lists:
        for d in lst:
            k = d[-10:] if len(d) >= 10 else d
            if k not in seen:
                seen.add(k)
                out.append(d)
    return out


def _broker_row(r: list, cols: dict, xr: int, warnings: list) -> dict | None:
    def get(k):
        i = cols.get(k)
        return r[i] if i is not None and i < len(r) else None

    name = _clean(get("name"))
    low = name.lower()
    if low.startswith("example"):
        return None
    if len(name) > 60 or ":" in name[:30]:
        return None                                   # a notes paragraph
    if low.startswith(("broker name", "brokers", "name")):
        return None                                   # a repeated header
    codes, bad = _codes_list(get("code"))
    c2, bad2 = _codes_list(get("codes_x"))
    codes += [c for c in c2 if c not in codes]
    phones = _merge_digits(_digits_list(get("phone")),
                           _digits_list(get("phones_x")))
    lids = []
    for v in _lid_list(get("lid")) + _lid_list(get("lids_x")):
        if v not in lids:
            lids.append(v)
    if not name and not codes:
        if phones or lids:
            warnings.append(f"⚠ Brokers row {xr}: a number but no Broker "
                            f"Name or Code -- row ignored")
        return None
    for b in bad + bad2:
        warnings.append(f"⚠ Brokers row {xr} ({name or '?'}): '{b[:20]}' is "
                        f"not a broker code (digits only) -- ignored")
    send = _yes(get("send"), default=True)
    if send and not phones and not lids:
        warnings.append(f"⚠ Brokers row {xr} ({name or codes[0]}): no phone "
                        f"and no @lid -- this broker cannot message the bot "
                        f"and no slip can be sent")
    return {"name": name,
            "code": codes[0] if codes else "",
            "codes": codes,
            "phone": phones[0] if phones else "",
            "lid": lids[0] if lids else "",
            "phones": phones, "lids": lids,
            "send": send,
            "remarks": _clean(get("remarks")),
            "vendor_code": codes[0] if codes else "",
            "_key": _norm_name(name),
            "row": xr}


def _index_codes(brokers: list, warnings: list) -> dict:
    """code -> {code, name, rows}. The name is the Broker Name of the row
    where the code is the row's OWN (first) code; a code that appears only
    in a "Multiple Brokers Code" cell gets its name from SAP later."""
    by_code: dict = {}
    for b in brokers:
        for i, c in enumerate(b["codes"]):
            e = by_code.setdefault(c, {"code": c, "name": "", "rows": []})
            e["rows"].append(b["row"])
            if i == 0 and b["name"]:
                if not e["name"]:
                    e["name"] = b["name"]
                elif _norm_name(e["name"]) != b["_key"]:
                    warnings.append(
                        f"⚠ Broker code {c} has two names: '{e['name']}' and "
                        f"'{b['name']}' (row {b['row']}) -- '{e['name']}' is "
                        f"used. One code = one SAP broker.")
    return by_code


def _check_shared(brokers: list, users: list, warnings: list) -> None:
    """Facts worth showing in `contacts check`: numbers shared by several
    firms (allowed), and Users-sheet people silently locked out by a
    Brokers row with Send Slip = N."""
    owners: dict = {}
    for b in brokers:
        if not b["send"]:
            continue
        firms = b["codes"] or [f"N:{b['_key']}"]
        for v in b["phones"] + b["lids"]:
            k = v[-10:] if v.isdigit() and len(v) >= 10 else v
            for f in firms:
                lst = owners.setdefault(k, [])
                if f not in lst:
                    lst.append(f)
    _cache["shared"] = {k: v for k, v in owners.items() if len(v) > 1}
    off = set()
    on = set()
    for b in brokers:
        for v in b["phones"] + b["lids"]:
            k = v[-10:] if v.isdigit() and len(v) >= 10 else v
            (on if b["send"] else off).add(k)
    for u in users:
        if _role_of(u["role"]) in (ROLE_BROKER, ROLE_NONE):
            continue
        for v in u["phones"] + u["lids"]:
            k = v[-10:] if v.isdigit() and len(v) >= 10 else v
            if k in off and k not in on:
                warnings.append(
                    f"❌ {u['name']} (Users: {u['role']}) uses {v}, which is "
                    f"on a Brokers row with Send Slip = N -- they are LOCKED "
                    f"OUT. Set that row to Y or remove the number from it.")
                break


def _master_name(code: str) -> str:
    """Name of a vendor code in the SAP master (cached there) or ''."""
    try:
        import mapper
        for v in mapper._load_vendors() or []:
            if str(v.get("code") or "").lstrip("0") == code:
                return str(v.get("name") or "")
    except Exception:
        pass
    return ""


def firm_name(code: str, fallback: str = "") -> str:
    """Display name for a broker code: Brokers sheet, else SAP master."""
    e = (_cache.get("by_code") or {}).get(code) or {}
    return e.get("name") or fallback or _master_name(code) or f"Broker {code}"


# ------------------------------------------------------------------ read --
def _read() -> tuple[list, list]:
    """(users, brokers) as dicts. Cached on mtime+size; never raises."""
    p = contacts_path()
    try:
        st = p.stat()
        key = (st.st_mtime_ns, st.st_size)
    except Exception:
        if not _cache["warned"]:
            print(f"[contacts] {p.name} NOT FOUND -- nobody can use the "
                  f"bot until it exists. Click 'Contacts (Excel)' in the "
                  f"app window to create it.")
            _cache["warned"] = True
        return _cache["users"], _cache["brokers"]
    if key == _cache["stat"]:
        return _cache["users"], _cache["brokers"]

    try:
        from openpyxl import load_workbook
        # data_only: we want typed values, and this file has no formulas
        wb = load_workbook(p, data_only=True, read_only=True)
    except Exception as e:
        # Excel holds a lock / mid-save temp state -> keep the last good copy
        print(f"[contacts] could not read {p.name} ({e}); using the last "
              f"good copy ({len(_cache['users'])} users, "
              f"{len(_cache['brokers'])} brokers)")
        return _cache["users"], _cache["brokers"]

    def rows(sheet_name):
        if sheet_name not in wb.sheetnames:
            print(f"[contacts] sheet '{sheet_name}' is missing from "
                  f"{p.name} -- expected 'Users' and 'Brokers'")
            return []
        ws = wb[sheet_name]
        out = []
        for r in ws.iter_rows(min_row=1, values_only=True):
            if not r or all(c is None or _clean(c) == "" for c in r):
                continue
            out.append(list(r) + [None] * max(0, 12 - len(r)))
        # drop the legend/notes/header rows: keep only rows that carry a
        # name AND at least one contact, and skip the EXAMPLE row
        keep = []
        for r in out:
            name = _clean(r[0])
            if not name:
                continue
            low = name.lower().strip()
            # skip the legend, the notes paragraph, the header row and the
            # example row -- they are documentation, not data
            if low.startswith(("example", "users", "brokers", "management",
                               "name", "broker name", "phone number")):
                continue
            # a bare documentation word on its own in column A
            if low in ("note", "notes", "legend", "help", "instructions",
                       "management", "role", "time", "report time",
                       "-", "--", "n/a", "na"):
                continue
            if len(name) > 60 or ":" in name[:30]:
                continue          # the notes paragraph
            keep.append(r)
        return keep

    bcols = _broker_columns(wb)
    users, brokers = [], []
    for r in rows(SHEET_USERS):
        name, phone, lid, role, active = r[:5]
        if not _yes(active, default=True):
            continue
        ds, ls = _digits_list(phone), _lid_list(lid)
        if not ds and not ls:
            print(f"[contacts] user '{_clean(name)}' has no phone and no "
                  f"@lid -- ignored")
            continue
        _rtxt = _clean(role)
        if _role_of(_rtxt) == ROLE_NONE:
            # Silently giving no access is the worst outcome: the person is
            # listed, messages the bot, and nothing happens. Say it loudly.
            print(f"[contacts] user '{_clean(name)}' has Role "
                  f"'{_rtxt or '(blank)'}' which is NOT recognised -- they "
                  f"can do NOTHING. Use exactly Head, Viewer or Broker.")
        users.append({"name": _clean(name),
                      "phone": ds[0] if ds else "",
                      "lid": ls[0] if ls else "",
                      "phones": ds, "lids": ls,
                      "role": _rtxt})
    warnings: list = []
    # Brokers sheet: read by HEADER, so the operator may add or move
    # columns (Broker Code first, the "multiple ..." columns at the end)
    # without breaking anything. Rows are read raw -- not through rows(),
    # which keys on column A and would treat the code column as the name.
    if SHEET_BROKERS in wb.sheetnames:
        hdr_row, cols = bcols
        for xr, r in _sheet_rows(wb[SHEET_BROKERS], hdr_row):
            b = _broker_row(r, cols, xr, warnings)
            if b:
                brokers.append(b)
    else:
        print(f"[contacts] sheet '{SHEET_BROKERS}' is missing from {p.name}")
    by_code = _index_codes(brokers, warnings)
    _check_shared(brokers, users, warnings)
    mgmt = []
    if SHEET_MGMT not in wb.sheetnames:
        # A workbook created by an older build has no Management sheet, so
        # the scheduled report silently had nobody to send to. Say so.
        print(f"[contacts] SHEET '{SHEET_MGMT}' IS MISSING from {p.name} -- "
              f"the daily scheduled report has no recipients. Add a sheet "
              f"named exactly '{SHEET_MGMT}' with columns: Name | Phone "
              f"Number | WhatsApp @lid | Report Time (HH:MM) | Active, or "
              f"delete the workbook and let the app recreate it.")
    if SHEET_MGMT in wb.sheetnames:
        for r in rows(SHEET_MGMT):
            name, phone, lid, when, active = r[:5]
            if not _yes(active, default=True):
                continue
            _mds, _mls = _digits_list(phone), _lid_list(lid)
            d, l = (_mds[0] if _mds else ""), (_mls[0] if _mls else "")
            hhmm = _parse_hhmm(when)
            if not d and not l:
                print(f"[contacts] management '{_clean(name)}' has no phone "
                      f"and no @lid -- ignored")
                continue
            if not hhmm:
                print(f"[contacts] management '{_clean(name)}': report time "
                      f"'{_clean(when)}' is not HH:MM -- row ignored until "
                      f"fixed")
                continue
            mgmt.append({"name": _clean(name), "phone": d, "lid": l,
                         "phones": _mds, "lids": _mls, "time": hhmm,
                         "jid": f"{d}@s.whatsapp.net" if d else l})
    try:
        wb.close()
    except Exception:
        pass
    _cache.update({"stat": key, "users": users, "brokers": brokers,
                   "mgmt": mgmt, "warned": False, "by_code": by_code,
                   "warnings": warnings})
    for w in warnings:
        print(f"[contacts] {w}")
    print(f"[contacts] {p.name}: {len(users)} active user(s), "
          f"{len(brokers)} broker(s), {len(mgmt)} scheduled report "
          f"recipient(s)")
    return users, brokers


# ---------------------------------------------------------------- public --
def users() -> list[dict]:
    return _read()[0]


def brokers() -> list[dict]:
    return _read()[1]


def allowed_ids() -> list[str]:
    """Every id an active user may message from: both the @lid and the
    phone number, because WhatsApp presents one or the other depending on
    the contact relationship."""
    out, seen = [], set()
    _sus = suspended_ids()
    for u in users():
        for v in list(u.get("lids") or []) + list(u.get("phones") or []):
            if v in _sus or (v.isdigit() and len(v) >= 10
                             and v[-10:] in _sus):
                continue          # Send Slip = N overrides the Users row
            if v and v not in seen:
                seen.add(v)
                out.append(v)
    return out


def add_user(ident: str, name: str = "", role: str = "") -> dict:
    """Append a user to the Users sheet (what the WhatsApp `allow` command
    does). The workbook stays the single source of truth -- there is no
    text file to drift out of step.

    Returns {ok, already, id, error}. Never raises. A workbook held open
    by Excel cannot be written; that is reported plainly rather than
    failing silently.
    """
    ident = _clean(ident)
    # Typed by an admin: "...@lid" is a lid, anything else is a PHONE
    # NUMBER. (The bare-digits-means-lid rule belongs to the @lid COLUMN
    # of the sheet only; applied here it turned "919555555555" into a
    # bogus lid.)
    if "@lid" in ident.lower():
        lid, phone = _lid(ident), ""
    else:
        lid, phone = "", _digits(ident)
    if not lid and not phone:
        return {"ok": False, "already": False, "id": ident,
                "error": "not a valid @lid or phone number"}
    key = lid or phone
    for u in users():
        if key in (u["lid"], u["phone"]):
            return {"ok": True, "already": True, "id": key, "error": ""}
    p = contacts_path()
    try:
        from openpyxl import load_workbook
        if not p.exists():
            import make_contacts_template
            make_contacts_template.build(p)
        wb = load_workbook(p)
        if SHEET_USERS not in wb.sheetnames:
            return {"ok": False, "already": False, "id": key,
                    "error": f"sheet '{SHEET_USERS}' is missing"}
        ws = wb[SHEET_USERS]
        row = ws.max_row + 1
        # find the first genuinely empty row instead of appending past the
        # pre-formatted block, so the sheet stays tidy
        for r in range(5, ws.max_row + 2):
            if all(_clean(ws.cell(row=r, column=c).value) == ""
                   for c in (1, 2, 3)):
                row = r
                break
        ws.cell(row=row, column=1,
                value=name or "added from WhatsApp")
        ws.cell(row=row, column=2, value=phone or "")
        ws.cell(row=row, column=3, value=lid or "")
        ws.cell(row=row, column=4, value=role or "")
        ws.cell(row=row, column=5, value="Y")
        for c in (2, 3):
            ws.cell(row=row, column=c).number_format = "@"
        wb.save(p)
        _cache["stat"] = None                 # force a re-read
        return {"ok": True, "already": False, "id": key, "error": ""}
    except PermissionError:
        return {"ok": False, "already": False, "id": key,
                "error": (f"{p.name} is open in Excel — close it and try "
                          f"again")}
    except Exception as e:
        return {"ok": False, "already": False, "id": key, "error": str(e)}


def remove_user(ident: str) -> dict:
    """Mark a user Active = N (the row is kept, so the history of who had
    access is not lost). Returns {ok, found, id, error}."""
    ident = _clean(ident)
    key = _lid(ident) if "@lid" in ident.lower() else _digits(ident)
    if not key:
        return {"ok": False, "found": False, "id": ident,
                "error": "not a valid @lid or phone number"}
    p = contacts_path()
    try:
        from openpyxl import load_workbook
        wb = load_workbook(p)
        ws = wb[SHEET_USERS]
        found = False
        for r in range(1, ws.max_row + 1):
            phone = _digits(ws.cell(row=r, column=2).value)
            lid = _lid(ws.cell(row=r, column=3).value)
            if key in (phone, lid) and (phone or lid):
                ws.cell(row=r, column=5, value="N")
                found = True
        if found:
            wb.save(p)
            _cache["stat"] = None
        return {"ok": True, "found": found, "id": key, "error": ""}
    except PermissionError:
        return {"ok": False, "found": False, "id": key,
                "error": f"{p.name} is open in Excel — close it and retry"}
    except Exception as e:
        return {"ok": False, "found": False, "id": key, "error": str(e)}


def _recipients(rows: list) -> list[dict]:
    """Every person a slip should reach, from these sheet rows (Send = Y
    only). Per row: each phone number; a row with no phone falls back to
    its @lids. One entry per person (same last 10 digits = same person)."""
    out, seen = [], set()
    for b in rows:
        if not b.get("send", True):
            continue
        targets = ([("phone", p) for p in b["phones"]] if b["phones"]
                   else [("lid", l) for l in b["lids"]])
        for kind, v in targets:
            k = v[-10:] if kind == "phone" and len(v) >= 10 else v
            if k in seen:
                continue
            seen.add(k)
            out.append({"phone": v if kind == "phone" else "",
                        "lid": v if kind == "lid" else "",
                        "jid": f"{v}@s.whatsapp.net" if kind == "phone" else v,
                        "row_name": b["name"]})
    return out


def _match_name_row(name: str, rows: list):
    """(row, how) for a broker NAME, tolerant but never loose."""
    key = _norm_name(name)
    if not key:
        return None, ""
    for b in rows:
        if b["_key"] and b["_key"] == key:
            return b, "exact"
    # Same firm written with / without its legal suffix ("(HUF)", "PVT
    # LTD", "& SONS"...). A plain "one name contains the other" test was
    # unsafe: "JUTE SUPPLIERS" is inside "SHREE JUTE SUPPLIERS", and the
    # slip would go to the WRONG broker.
    _SUF = {"huf", "pvt", "pvt ltd", "ltd", "limited", "private", "co",
            "company", "and", "sons", "and sons", "and co", "the"}

    def _core(k):
        return " ".join(x for x in k.split() if x not in _SUF)
    kc = _core(key)
    if kc:
        for b in rows:
            if b["_key"] and _core(b["_key"]) == kc:
                return b, "suffix"
    try:
        from rapidfuzz import fuzz, process
        idx = {}
        for b in rows:
            if b["_key"]:
                idx.setdefault(b["_key"], b)
        if idx:
            hit = process.extractOne(key, list(idx.keys()),
                                     scorer=fuzz.token_sort_ratio,
                                     score_cutoff=90)
            if hit:
                return idx[hit[0]], f"fuzzy {int(hit[1])}"
    except Exception:
        pass
    return None, ""


def broker_contact(name: str, code: str = "") -> dict | None:
    """Where to send this broker's slip.

    Returns {name, code, jid, phone, lid, send, matched_on, recipients}
    or None when the broker is not listed.

    The SAP CODE decides first: every sheet row carrying that code (as
    its own code or in "Multiple Brokers Code") is this broker, so a
    broker with several numbers gets the slip on every one, and a number
    shared by several brokers gets the slip of each of them. Only a sheet
    row WITHOUT a code is matched by name -- a row whose code differs from
    the sauda's is never used, however similar the name (that is how a
    slip would reach the wrong firm).
    """
    rows = brokers()
    cn = _norm_code(code)
    hits, how = [], ""
    if cn:
        hits = [b for b in rows if cn in b["codes"]]
        how = "code"
    if not hits:
        cand = [b for b in rows if not (cn and b["codes"] and cn not in b["codes"])]
        b0, how = _match_name_row(name, cand)
        if b0 is None and cn and str(name or "").strip():
            # the code is not in the sheet, but a row carries EXACTLY this
            # firm name (spacing / case ignored, a final dot respected):
            # that row is this broker (its code was typed differently)
            k = re.sub(r"\s+", " ", str(name).strip()).upper()
            same = [b for b in rows if re.sub(r"\s+", " ", str(b.get("name") or "").strip()).upper() == k]
            if len(same) == 1:
                b0, how = same[0], "exact name (code not in sheet)"
        if b0 is None:
            return None
        hits = ([b for b in rows if b0["code"] and b0["code"] in b["codes"]]
                or [b for b in rows if b["_key"] == b0["_key"]] or [b0])
    rec = _recipients(hits)
    first = rec[0] if rec else {"phone": "", "lid": "", "jid": ""}
    shown = firm_name(cn, hits[0]["name"]) if cn else hits[0]["name"]
    return {"name": shown, "code": cn or hits[0]["code"],
            "jid": first["jid"], "phone": first["phone"], "lid": first["lid"],
            "send": any(b["send"] for b in hits) and bool(rec),
            "matched_on": how, "recipients": rec,
            "remarks": "; ".join(b["remarks"] for b in hits if b["remarks"])}


# ------------------------------------------------------------------ roles --
# The hierarchy, decided by the Role column of the Users sheet:
#
#   head    Sauda Head -- forwards broker messages, confirms with OK, posts
#           to SAP, pulls any date's report and distributes it. Everything.
#   viewer  Report viewers -- `report` for a date or a date range. Nothing
#           else: cannot book, cannot send.
#   broker  A broker -- `slip` for their most recent sauda, `prev` to step
#           back through earlier ones. Only THEIR saudas, ever.
#
# Anyone listed in the BROKERS sheet is a broker automatically -- the same
# sheet that routes their slips -- so brokers are entered once, not twice.
# A Users-sheet row with a blank or unknown Role gets NO commands beyond
# help/status and is told to ask the admin: least privilege by default.
ROLE_HEAD, ROLE_VIEWER, ROLE_BROKER, ROLE_NONE = "head", "viewer", "broker", "none"
# Master broker: may send sauda requests for ANY broker in SAP (confirmed
# against the SAP vendor master first); Heads still approve them.
ROLE_MASTER = "master_broker"

_ROLE_WORDS = {
    "head": ROLE_HEAD, "sauda head": ROLE_HEAD, "saudahead": ROLE_HEAD,
    "master": ROLE_HEAD, "admin": ROLE_HEAD, "purchaser": ROLE_HEAD,
    "purchase": ROLE_HEAD, "full": ROLE_HEAD,
    "viewer": ROLE_VIEWER, "view": ROLE_VIEWER, "report": ROLE_VIEWER,
    # Support = a Viewer who ALSO receives every problem / issue message
    "support": ROLE_VIEWER, "it support": ROLE_VIEWER, "sap support": ROLE_VIEWER,
    "issues": ROLE_VIEWER, "issue": ROLE_VIEWER, "helpdesk": ROLE_VIEWER,
    "help desk": ROLE_VIEWER, "technical": ROLE_VIEWER, "tech support": ROLE_VIEWER,
    "reports": ROLE_VIEWER, "director": ROLE_VIEWER, "management": ROLE_VIEWER,
    "accounts": ROLE_VIEWER, "read": ROLE_VIEWER, "readonly": ROLE_VIEWER,
    "broker": ROLE_BROKER, "party": ROLE_BROKER, "supplier": ROLE_BROKER,
    "master broker": ROLE_MASTER, "masterbroker": ROLE_MASTER,
    "master_broker": ROLE_MASTER, "main broker": ROLE_MASTER,
    "chief broker": ROLE_MASTER, "agent": ROLE_MASTER,
}


def is_support(text: str) -> bool:
    """A "Support" row: Viewer rights + every problem / issue message."""
    t = re.sub(r"[^a-z ]", " ", _clean(text).lower())
    return any(w in t.split() for w in ("support", "issue", "issues", "helpdesk", "technical")) \
        or "help desk" in t


def priority_of(text: str) -> int:
    """Head1 / Head 2 / HEAD-3 -> 1 / 2 / 3. A plain "Head" counts as 1.
    The request cards go out in this order (every Head still gets one;
    whoever answers first decides)."""
    m = re.search(r"(\d+)", _clean(text))
    return int(m.group(1)) if m else 1


def _role_of(text: str) -> str:
    t = re.sub(r"[_\-/]+", " ", _clean(text).lower())      # "Head_1", "Master-Broker"
    t = re.sub(r"\s+", " ", re.sub(r"[^a-z ]", "", t)).strip()
    if not t:
        return ROLE_NONE
    if t in _ROLE_WORDS:
        return _ROLE_WORDS[t]
    # "Master Broker" must never fall through to the single word "master"
    # (= Head) or "broker"
    if "master" in t and "broker" in t:
        return ROLE_MASTER
    for w in t.split():
        if w in _ROLE_WORDS:
            return _ROLE_WORDS[w]
    return ROLE_NONE


def _id_matches(key: str, phone, lid) -> bool:
    """Does this chat id belong to the row? A row may list SEVERAL phone
    numbers and/or @lids (one person, two devices), so every one is
    checked -- comparing only the first is why a second id stopped
    working."""
    if not key:
        return False
    phones = phone if isinstance(phone, (list, tuple)) else [phone]
    lids = lid if isinstance(lid, (list, tuple)) else [lid]
    for l in lids:
        if l and key == l:
            return True
    for p in phones:
        if not p:
            continue
        if key == p:
            return True
        # last-10-digit tolerance (written with/without a country prefix)
        if key.isdigit() and len(key) >= 10 and len(p) >= 10 \
                and key[-10:] == p[-10:]:
            return True
    return False


def suspended_ids() -> set:
    """Ids belonging to a Brokers row with Send Slip = N.

    Send Slip = N is an OFF SWITCH, not merely "do not auto-send". It
    overrides everything, including a Users row that would otherwise grant
    access -- otherwise suspending someone would mean hunting through two
    sheets to find every row that mentions them. They are treated exactly
    like an unknown number.
    """
    off, on = set(), set()
    for b in brokers():
        tgt = on if b.get("send", True) else off
        for v in list(b.get("lids") or []) + list(b.get("phones") or []):
            if v:
                tgt.add(v)
                if v.isdigit() and len(v) >= 10:
                    tgt.add(v[-10:])
    return off - on


def _is_suspended(key: str) -> bool:
    if not key:
        return False
    sus = suspended_ids()
    if key in sus:
        return True
    return bool(key.isdigit() and len(key) >= 10 and key[-10:] in sus)


def firms_for(key: str) -> list[dict]:
    """EVERY broker firm this id belongs to, per the Brokers sheet
    ([{code, name}], sheet order). One number may serve several firms --
    its own rows, or the codes in "Multiple Brokers Code" -- and the
    broker then sees all of them, each kept separate. Rows with Send
    Slip = N give nothing."""
    out, seen = [], set()
    for b in brokers():
        if not b.get("send", True):
            continue
        if not _id_matches(key, b.get("phones") or [b["phone"]],
                           b.get("lids") or [b["lid"]]):
            continue
        if b["codes"]:
            for i, c in enumerate(b["codes"]):
                if c in seen:
                    continue
                seen.add(c)
                out.append({"code": c,
                            "name": firm_name(c, b["name"] if i == 0 else "")})
        elif b["name"]:
            k = f"N:{b['_key']}"
            if k not in seen:
                seen.add(k)
                out.append({"code": "", "name": b["name"]})
    return out


def _broker_names_for(key: str) -> list[str]:
    return [f["name"] for f in firms_for(key)]


def _broker_fields(firms: list) -> dict:
    return {"broker_name": firms[0]["name"] if firms else "",
            "broker_names": [f["name"] for f in firms],
            "broker_codes": [f["code"] for f in firms],
            "firms": firms}


def who_is(chat_id: str) -> dict:
    """Identify a sender: {role, name, phone, lid, broker_name(s), firms,
    source}.

    Users sheet first (an explicit role wins), then the Brokers sheet
    (auto-role broker). Unknown -> role 'none' with allowed False.
    """
    key = _lid(chat_id) or _digits(chat_id)
    if _is_suspended(key):
        return {"allowed": False, "role": ROLE_NONE, "name": "",
                "source": "suspended", **_broker_fields([])}
    for u in users():
        if _id_matches(key, u.get("phones") or [u["phone"]],
                       u.get("lids") or [u["lid"]]):
            role = _role_of(u["role"])
            out = {"allowed": True, "role": role, "name": u["name"],
                   "support": is_support(u["role"]), "priority": priority_of(u["role"]),
                   "phone": u["phone"], "lid": u["lid"], "source": "users",
                   **_broker_fields([])}
            # a Users-sheet person whose role says broker still needs a
            # Brokers-sheet row to know WHICH broker(s) they are
            if role == ROLE_BROKER:
                out.update(_broker_fields(firms_for(key)))
            return out
    firms = firms_for(key)
    if firms:
        return {"allowed": True, "role": ROLE_BROKER,
                "name": " / ".join(f["name"] for f in firms),
                "phone": key if key.isdigit() else "",
                "lid": key if key.endswith("@lid") else "",
                "source": "brokers", **_broker_fields(firms)}
    for m in management():
        if _id_matches(key, m.get("phones") or [m["phone"]],
                       m.get("lids") or [m["lid"]]):
            return {"allowed": True, "role": ROLE_VIEWER, "name": m["name"],
                    "phone": m["phone"], "lid": m["lid"],
                    "source": "management", **_broker_fields([])}
    return {"allowed": False, "role": ROLE_NONE, "name": "", "phone": "",
            "lid": "", "source": "", **_broker_fields([])}


def broker_account(chat_ids) -> dict:
    """The broker firm(s) of the sender, for SAP reports.

    chat_ids: every id the message came with (@lid and phone jid).
    -> {"ok": True, "name", "firms": [{code, name}, ...]}
       {"ok": False, "reason": "not_broker"}
    Found ONLY by the number he writes from -- nothing he types can
    select another broker. A number linked to several firms gets all of
    them (the report shows them together, broker by broker).
    """
    if isinstance(chat_ids, str):
        chat_ids = [chat_ids]
    firms, seen = [], set()
    for cid in chat_ids or []:
        key = _lid(cid) or _digits(cid)
        if not key or _is_suspended(key):
            continue
        for f in firms_for(key):
            k = f["code"] or f"N:{_norm_name(f['name'])}"
            if k not in seen:
                seen.add(k)
                firms.append(f)
    if not firms:
        return {"ok": False, "reason": "not_broker"}
    return {"ok": True, "name": firms[0]["name"], "firms": firms}


def all_firms(include_off: bool = True) -> list[dict]:
    """Every broker firm in the sheet, once: [{code, name, _key, send}]."""
    out, seen = [], {}
    for b in brokers():
        if not include_off and not b.get("send", True):
            continue
        items = ([(c, firm_name(c, b["name"] if i == 0 else ""))
                  for i, c in enumerate(b["codes"])]
                 if b["codes"] else [("", b["name"])])
        for c, n in items:
            k = c or f"N:{_norm_name(n)}"
            if not n or k in seen:
                if k in seen and b.get("send", True):
                    seen[k]["send"] = True
                continue
            e = {"code": c, "name": n, "_key": _norm_name(n),
                 "send": bool(b.get("send", True))}
            seen[k] = e
            out.append(e)
    return out


def find_broker(query: str) -> dict:
    """A HEAD names a broker ("uttam", "panna lal", "10000001").

    -> {"ok": True, "name", "code"}                     clear match
       {"ok": False, "reason": "ambiguous", "options": [names]}
       {"ok": False, "reason": "no_match"}
    Every sheet row is searched, Send Slip Y or N: Send Slip decides what
    the BROKER may do, not which broker the purchase desk may look up.
    """
    q = _clean(query)
    rows = [f for f in all_firms() if f.get("name")]
    if not q or not rows:
        return {"ok": False, "reason": "no_match"}

    def _out(f):
        return {"ok": True, "name": f["name"], "code": f.get("code", "")}

    digits = re.sub(r"\D", "", q)
    if digits and len(digits) >= 3 and digits == q.replace(" ", ""):
        cn = _norm_code(digits)
        for f in rows:
            if cn and f["code"] == cn:
                return _out(f)
        return {"ok": False, "reason": "no_match"}   # not in sheet: SAP

    nq = _norm_name(q)
    exact = [f for f in rows if f["_key"] == nq]
    if len(exact) == 1:
        return _out(exact[0])
    from rapidfuzz import fuzz
    scored = []
    for f in rows:
        k = f["_key"]
        sc = fuzz.WRatio(nq, k)
        # a typed word that is the START of the name ("uttam", "panna lal")
        if k.startswith(nq) and len(nq) >= 3:
            sc = max(sc, 96)
        elif len(nq) >= 4:
            sc = max(sc, fuzz.partial_ratio(nq, k) - 4)
        scored.append((sc, f))
    scored.sort(key=lambda x: -x[0])
    best, f0 = scored[0]
    second = scored[1][0] if len(scored) > 1 else 0
    if best >= 80 and best - second >= 6:
        return _out(f0)
    opts = [f["name"] for sc, f in scored[:3] if sc >= 60 and sc >= best - 15]
    if opts:
        return {"ok": False, "reason": "ambiguous", "options": opts}
    return {"ok": False, "reason": "no_match"}


def all_identities() -> list[dict]:
    """Everyone who may talk to the bot, with role -- what the bot caches.
    Brokers-sheet members are included as role 'broker'."""
    out, seen = [], set()
    _sus = suspended_ids()
    for u in users():
        role = _role_of(u["role"])
        for v in list(u.get("lids") or []) + list(u.get("phones") or []):
            if v in _sus or (v.isdigit() and len(v) >= 10
                             and v[-10:] in _sus):
                continue          # Send Slip = N overrides the Users row
            if v and v not in seen:
                seen.add(v)
                out.append({"id": v, "role": role, "name": u["name"],
                            "support": is_support(u["role"]),
                            "priority": priority_of(u["role"])})
    for b in brokers():
        if not b.get("send", True):
            continue          # Send Slip = N -> no access, like a stranger
        bn = b["name"] or (firm_name(b["code"]) if b["code"] else "")
        for v in list(b.get("lids") or []) + list(b.get("phones") or []):
            if v and v not in seen:
                seen.add(v)
                out.append({"id": v, "role": ROLE_BROKER, "name": bn,
                            "broker_name": bn})
    for m in management():
        for v in list(m.get("lids") or []) + list(m.get("phones") or []):
            if v and v not in seen:
                seen.add(v)
                out.append({"id": v, "role": ROLE_VIEWER, "name": m["name"]})
    return out
