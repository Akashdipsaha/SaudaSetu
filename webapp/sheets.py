"""Edit Sauda_Contacts.xlsx row by row from the browser.

The workbook stays the single source of truth and keeps its formatting.
A row is addressed by its Excel row number plus a fingerprint of what the
browser saw, so a change made in Excel meanwhile is never overwritten.
"""
from __future__ import annotations
import hashlib
import threading

import contacts

LOCK = threading.Lock()
FIXED = {
    contacts.SHEET_USERS: ["name", "phone", "lid", "role", "active"],
    contacts.SHEET_MGMT: ["name", "phone", "lid", "time", "active"],
}
SHEETS = {"users": contacts.SHEET_USERS, "brokers": contacts.SHEET_BROKERS,
          "management": contacts.SHEET_MGMT}
BROKER_KINDS = ["code", "name", "phone", "lid", "send", "codes_x", "lids_x", "phones_x", "remarks"]
ROLES = ["Head", "Head1", "Head2", "Head3", "Viewer", "Support", "Broker", "Master Broker"]


class SheetError(Exception):
    pass


def _layout(wb, sheet: str) -> tuple[int, dict]:
    """(header row, {field: 1-based column})"""
    if sheet not in wb.sheetnames:
        raise SheetError(f"The sheet '{sheet}' is missing from the workbook.")
    if sheet == contacts.SHEET_BROKERS:
        hdr, cols = contacts._broker_columns(wb)
        return hdr, {k: i + 1 for k, i in cols.items()}
    hdr = 0
    for i, row in enumerate(wb[sheet].iter_rows(min_row=1, max_row=15, values_only=True), 1):
        if row and contacts._clean(row[0]).lower() == "name":
            hdr = i
            break
    return hdr, {k: i + 1 for i, k in enumerate(FIXED[sheet])}


def _text(field: str, v) -> str:
    if field == "time":
        return contacts._parse_hhmm(v) or contacts._clean(v)
    return contacts._clean(v)


def _finger(vals: dict) -> str:
    return hashlib.sha1("\x1f".join(f"{k}={vals[k]}" for k in sorted(vals)).encode()).hexdigest()[:16]


def _row(ws, r: int, cols: dict) -> dict:
    return {k: _text(k, ws.cell(row=r, column=c).value) for k, c in cols.items()}


def _is_note(vals: dict) -> bool:
    n = (vals.get("name") or "").lower()
    return n.startswith("example") or len(n) > 60


def _open():
    from openpyxl import load_workbook
    p = contacts.contacts_path()
    if not p.exists():
        import make_contacts_template
        make_contacts_template.build(p)
    return p, load_workbook(p)


def read(which: str) -> dict:
    sheet = SHEETS[which]
    with LOCK:
        p, wb = _open()
    hdr, cols = _layout(wb, sheet)
    ws, rows = wb[sheet], []
    for r in range(hdr + 1, ws.max_row + 1):
        vals = _row(ws, r, cols)
        if not any(vals.values()) or _is_note(vals):
            continue
        flag = "send" if which == "brokers" else "active"
        rows.append({"row": r, "finger": _finger(vals), **vals,
                     "on": contacts._yes(vals.get(flag), default=True),
                     "access": contacts._role_of(vals["role"]) if which == "users" else ""})
    return {"rows": rows, "fields": list(cols), "file": p.name, "roles": ROLES}


def _validate(which: str, v: dict) -> dict:
    err = {}
    if which == "brokers":
        if not v.get("name") and not v.get("code"):
            err["name"] = "Enter a broker name or code."
        for k in ("code", "codes_x"):
            if contacts._codes_list(v.get(k))[1]:
                err[k] = "Broker codes are digits only, separated by commas."
    elif not v.get("name"):
        err["name"] = "Enter a name."
    for k in ("phone", "phones_x"):
        for part in contacts._cell_parts(v.get(k)):
            if part.strip() and not 10 <= len("".join(c for c in part if c.isdigit())) <= 15:
                err[k] = "Use the country code and number, for example 919800000001."
    for k in ("lid", "lids_x"):
        parts = [x for x in contacts._cell_parts(v.get(k)) if x.strip()]
        if len(contacts._lid_list(v.get(k))) < len({x.strip() for x in parts}):
            err[k] = "Paste the whole id, for example 10000000000001@lid."
    if which != "brokers" and not err and not v.get("phone") and not v.get("lid"):
        err["phone"] = "Enter a phone number or a WhatsApp @lid."
    if which == "users" and contacts._role_of(v.get("role")) == contacts.ROLE_NONE:
        err["role"] = "Choose a role."
    if which == "management":
        t = contacts._parse_hhmm(v.get("time"))
        if t:
            v["time"] = t
        else:
            err["time"] = "Enter a time as HH:MM."
    if len(v.get("name") or "") > 60 or ":" in (v.get("name") or "")[:30]:
        err["name"] = "Keep the name under 60 characters, without a colon."
    return err


def _save(p, wb):
    tmp = p.with_name(p.stem + ".saving.xlsx")
    wb.save(tmp)
    try:
        tmp.replace(p)
    except OSError:
        tmp.unlink(missing_ok=True)
        raise SheetError(f"{p.name} is open in Excel. Close it, then save again.")
    contacts._cache["stat"] = None


def write(which: str, values: dict, row: int | None, finger: str, backup) -> dict:
    """Add (row=None) or change one row."""
    sheet = SHEETS[which]
    with LOCK:
        p, wb = _open()
        hdr, cols = _layout(wb, sheet)
        ws = wb[sheet]
        v = {k: str(values.get(k) or "").strip() for k in cols if k in values}
        if row is not None:
            now = _row(ws, row, cols)
            if row <= hdr or _finger(now) != finger:
                raise SheetError("This row was changed in the workbook meanwhile. "
                                 "The list has been reloaded, so please edit it again.")
            v = {**now, **v}
        err = _validate(which, v)
        if err:
            return {"ok": False, "errors": err}
        if row is None:
            row = next((r for r in range(hdr + 1, ws.max_row + 2)
                        if not any(_row(ws, r, cols).values())), ws.max_row + 1)
        backup(p)
        for k, val in v.items():
            c = ws.cell(row=row, column=cols[k], value=val or None)
            if val[:1] == "=":
                c.data_type = "s"            # text, never a formula
            if k not in ("name", "role", "active", "send", "remarks"):
                c.number_format = "@"        # ids stay text, never 9.19E+11
        _save(p, wb)
    return {"ok": True, "row": row}


def delete(which: str, row: int, finger: str, backup) -> dict:
    sheet = SHEETS[which]
    with LOCK:
        p, wb = _open()
        hdr, cols = _layout(wb, sheet)
        ws = wb[sheet]
        if row <= hdr or _finger(_row(ws, row, cols)) != finger:
            raise SheetError("This row was changed in the workbook meanwhile. "
                             "The list has been reloaded, so please try again.")
        backup(p)
        for c in cols.values():
            ws.cell(row=row, column=c).value = None   # the reader skips blank rows
        _save(p, wb)
    return {"ok": True}
