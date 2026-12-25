"""Parse the fixed-format broker message that the purchaser forwards.

The brokers were given ONE template to send:

    ---MANDATORY---
    1. Broker Name:
    2. Basis Price (as per SB TD5):
    3. Quantity (in QTL):
    4. No. of Lorries:
    ---OPTIONAL---
    5. Area/Mukam:
    6. Grade:
    7. Delivery Date:
    8. Premium:

Real forwarded messages never look that tidy. They arrive with WhatsApp
forward headers, quoted ">" prefixes, missing numbering, "Rs." and units
typed into the values, blank optional lines, extra blank lines, emoji, and
the labels lightly reworded ("Basis Rate", "Qty", "Lorry"). This parser is
LABEL-DRIVEN rather than position-driven so all of that is tolerated, and
it reports precisely which mandatory field is missing instead of guessing.
"""
from __future__ import annotations
import re
from datetime import datetime

# label -> canonical field. Matched on a normalised (lowercase, punctuation
# stripped) version of the text BEFORE the first colon, so "3. Basis Price"
# and "Basis price" and "*Basis Price*" all land on the same field.
_LABELS = {
    "broker name": "broker", "broker": "broker", "party": "broker",
    "party name": "broker", "brokername": "broker",
    "date": "date", "sauda date": "date", "date of sauda": "date",
    "basis price": "price", "basis rate": "price", "price basis": "price",
    "basis price as per sb td5": "price", "basis price as per sb td 5": "price",
    "basis price as per sb td": "price", "basis price sb td": "price",
    "basis price as per sbtd": "price", "basis price as per sb": "price",
    "basis price sb td5": "price", "basis price as per sbtd5": "price",
    "basic price": "price", "price": "price", "rate": "price",
    "basis": "price",
    "quantity in qtl": "qty", "quantity": "qty", "qty": "qty",
    "qty in qtl": "qty", "quantity qtl": "qty", "qtl": "qty",
    "quantity in qtl in qtl": "qty",        # "Quantity (in QTL)" doubled
    "qty in quintals": "qty", "quantity in quintals": "qty",
    "no of lorries": "lorries", "no of lorry": "lorries",
    "number of lorries": "lorries", "lorries": "lorries", "lorry": "lorries",
    "no of trucks": "lorries", "trucks": "lorries",
    "mukam": "mukam", "area": "mukam", "station": "mukam",
    "area mukam": "mukam", "mukam area": "mukam", "area or mukam": "mukam",
    "mukam or area": "mukam", "areamukam": "mukam",
    "grade": "grade", "quality": "grade", "grade quality": "grade",
    "delivery date": "delivery", "deliverydate": "delivery",
    "delivery": "delivery", "delivery by": "delivery",
    "premium": "premium", "prem": "premium", "premium rs": "premium",
    "premium per qtl": "premium", "premium amount": "premium",
}

_MANDATORY = ["broker", "date", "price", "qty", "lorries"]
_FIELD_LABEL = {
    "broker": "Broker Name", "date": "Date", "price": "Basis Price (as per SB TD5)",
    "qty": "Quantity in QTL", "lorries": "No. of Lorries",
    "mukam": "Area/Mukam", "grade": "Grade", "delivery": "Delivery Date",
    "premium": "Premium",
}

_SECTION_RE = re.compile(r"^[\s\-*_=~]*(mandatory|optional)[\s\-*_=~]*$",
                         re.IGNORECASE)


# Invisible characters that WhatsApp and phone keyboards inject and that
# would otherwise corrupt a label. The agreed template itself contains a
# WORD JOINER (U+2060) before "Grade" -- copied from the message the
# brokers were given -- so this is not hypothetical.
_INVISIBLE = ("\u200b", "\u200c", "\u200d", "\u200e", "\u200f",
              "\u2060", "\ufeff", "\u00ad")


def _clean_line(ln: str) -> str:
    """Strip invisible characters, quote markers, bullets, list numbers
    and WhatsApp bold marks."""
    s = str(ln or "")
    for ch in _INVISIBLE:
        s = s.replace(ch, "")
    s = s.replace("\u00a0", " ")            # non-breaking space
    s = re.sub(r"^[\s>»|]+", "", s)            # quoted-forward prefixes
    s = re.sub(r"^[\-\*\u2022\u25cf\u25aa\u2023]+\s*", "", s)   # bullets
    s = re.sub(r"^\s*\(?\d{1,2}\s*[\.\)\-:]\s*", "", s)         # "3." / "3)"
    return s.strip()


def _fuzzy_label(norm: str) -> str | None:
    """Map a mistyped label onto a real field. "Boker Name", "Basis Pric",
    "Quantiy in QTL", "No of Lorrys" all reach the right field. Only
    applied AFTER the exact table misses, and only above 82% so a label
    never lands on the wrong field."""
    if not norm or len(norm) < 3:
        return None
    try:
        from rapidfuzz import fuzz, process
    except Exception:
        return None
    hit = process.extractOne(norm, list(_LABELS.keys()),
                             scorer=fuzz.token_sort_ratio, score_cutoff=82)
    return _LABELS[hit[0]] if hit else None


def _norm_label(s: str) -> str:
    s = str(s or "")
    for ch in _INVISIBLE:
        s = s.replace(ch, "")
    s = re.sub(r"[*_~`]", "", s).strip().lower()
    s = re.sub(r"[^a-z ]+", " ", s)
    return re.sub(r"\s+", " ", s).strip()


_WORD_NUM = {
    "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6,
    "seven": 7, "eight": 8, "nine": 9, "ten": 10, "eleven": 11,
    "twelve": 12, "fifteen": 15, "twenty": 20, "thirty": 30, "forty": 40,
    "fifty": 50, "sixty": 60, "seventy": 70, "eighty": 80, "ninety": 90,
    "hundred": 100, "onehundred": 100, "twohundred": 200,
    "thousand": 1000,
}


_MINUS_RE = re.compile("[\u2212\u2013\u2014\u2012\ufe63\uff0d\u2010\u2011]")


def _num(v, allow_float=True):
    """Pull a number out of anything an operator might type.

    'Rs. 7,150/-' -> 7150 · '120.50 qtl' -> 120.5 · '4 nos' -> 4 ·
    '1 200' -> 1200 (a number split by a stray space) · 'ten' -> 10 ·
    '13560=' / '13560.' / '@13560' -> 13560.  None when there is no
    number at all.
    """
    if v is None:
        return None
    t = str(v)
    for ch in _INVISIBLE:
        t = t.replace(ch, "")
    t = t.replace(",", "").replace("\u00a0", " ").strip()
    # a MINUS can arrive as any dash a phone keyboard makes (− – — ‒ ﹣ －),
    # with a space after it ("- 100"), in brackets "(-)100", or as a word
    t = _MINUS_RE.sub("-", t)
    t = re.sub(r"\(\s*-\s*\)\s*", "-", t)
    t = re.sub(r"\b(?:minus|less)\s*", "-", t, flags=re.I)
    t = re.sub(r"(?<![\d.])-\s+(?=\d)", "-", t)

    # spelled out ("ten lorries") -- check BEFORE the digit search so a
    # stray digit elsewhere in the value cannot win
    w = re.sub(r"[^a-z]", "", t.lower())
    if w and w in _WORD_NUM:
        x = float(_WORD_NUM[w])
        return x if allow_float else int(round(x))

    # a number split by spaces: "1 200" is one number, but "100 nos" is
    # a number plus a unit -- so only join when BOTH sides are digits.
    t = re.sub(r"(?<=\d)[ ](?=\d)", "", t)
    m = re.search(r"-?\d+(?:\.\d+)?", t)
    if not m:
        return None
    x = float(m.group())
    return x if allow_float else int(round(x))


_MONTHS = {
    "jan": 1, "january": 1, "feb": 2, "febr": 2, "february": 2,
    "mar": 3, "march": 3, "apr": 4, "april": 4, "may": 5,
    "jun": 6, "june": 6, "jul": 7, "july": 7, "aug": 8, "august": 8,
    "sep": 9, "sept": 9, "september": 9, "oct": 10, "october": 10,
    "nov": 11, "november": 11, "dec": 12, "december": 12,
}


def _parse_date(v: str):
    """Read a date written ANY reasonable way and return
    ('DD-MM-YY', datetime, note).  `note` is a human warning when the
    value had to be interpreted, or "" when it was unambiguous.

    Handled: 14/08/2026 · 14-08-26 · 14.8.26 · 2026-08-14 · 2026/08/14 ·
    14 Aug 2026 · 14th August 26 · Aug 14 2026 · 14082026 · 140826 ·
    and US-style 08/14/2026 (detected because 14 cannot be a month).
    Day-first is assumed otherwise, matching how the mill writes dates.
    """
    raw = str(v or "").strip()
    if not raw:
        return None, None, ""
    t = raw.lower()
    for ch in _INVISIBLE:
        t = t.replace(ch, "")
    t = re.sub(r"\b(\d+)(st|nd|rd|th)\b", r"\1", t)      # 14th -> 14
    t = re.sub(r"[,\.\\/]+", "-", t)
    t = re.sub(r"\s+", " ", t).strip(" -")

    def _mk(d, m, y, note=""):
        if y < 100:
            y += 2000
        try:
            return (datetime(y, m, d).strftime("%d-%m-%y"),
                    datetime(y, m, d), note)
        except ValueError:
            return None, None, ""

    # ---- month by NAME, either order ----
    m = re.match(r"^(\d{1,2})[- ]([a-z]{3,9})[- ](\d{2,4})$", t)
    if m and m.group(2) in _MONTHS:
        return _mk(int(m.group(1)), _MONTHS[m.group(2)], int(m.group(3)))
    m = re.match(r"^([a-z]{3,9})[- ](\d{1,2})[- ](\d{2,4})$", t)
    if m and m.group(1) in _MONTHS:
        return _mk(int(m.group(2)), _MONTHS[m.group(1)], int(m.group(3)))

    # ---- all-numeric, separated ----
    m = re.match(r"^(\d{1,4})-(\d{1,2})-(\d{1,4})$", t)
    if m:
        a, b, c = (int(x) for x in m.groups())
        if a > 31:                                  # 2026-08-14
            return _mk(c, b, a)
        if a > 12 and b <= 12:                      # 14-08-26 day first
            return _mk(a, b, c)
        if b > 12 and a <= 12:                      # 08-14-26 US order
            return _mk(b, a, c,
                       "month/day order looked American — read as "
                       f"{b:02d}-{a:02d}")
        # Both <= 12, so strictly ambiguous -- but the mill writes DD/MM
        # without exception and the parsed date is shown on the draft for
        # the operator to see. Flagging every ordinary date as "ambiguous"
        # was pure noise, so day-first is applied silently.
        return _mk(a, b, c)

    # ---- compact: 14082026 / 140826 ----
    m = re.match(r"^(\d{8})$", t)
    if m:
        d, mo, y = int(t[:2]), int(t[2:4]), int(t[4:])
        if mo > 12 and d <= 12:                     # YYYYMMDD
            return _mk(int(t[6:]), int(t[4:6]), int(t[:4]))
        return _mk(d, mo, y, "read 8 digits as DDMMYYYY")
    m = re.match(r"^(\d{6})$", t)
    if m:
        return _mk(int(t[:2]), int(t[2:4]), int(t[4:]),
                   "read 6 digits as DDMMYY")
    return None, None, ""


def parse_sauda_message(text: str) -> dict:
    """Returns
        {ok, fields{...}, missing[...], unknown_lines[...], raw}
    `ok` is True only when every mandatory field is present AND numeric
    fields parsed. Never raises."""
    out = {"ok": False, "fields": {}, "missing": [], "warnings": [],
           "unknown_lines": [], "raw": str(text or "")}
    fields: dict = {}
    for ln in str(text or "").splitlines():
        line = _clean_line(ln)
        if not line or _SECTION_RE.match(line):
            continue
        if ":" not in line:
            # tolerate "Broker Name - Example Traders"
            m = re.match(r"^(.{2,30}?)\s+[-\u2013]\s+(.+)$", line)
            if not m:
                if len(line) > 2:
                    out["unknown_lines"].append(line)
                continue
            label_raw, value = m.group(1), m.group(2)
        else:
            label_raw, value = line.split(":", 1)
        nl = _norm_label(label_raw)
        key = (_LABELS.get(nl)
               or ("price" if re.match(r"(basis|base|basic) (pri|rate)", nl) else None)
               or _fuzzy_label(nl))
        if nl.startswith("mill"):
            continue        # a leftover "Mill:" line from an old copy of the format: ignored
        if not key:
            if line.strip():
                out["unknown_lines"].append(line)
            continue
        value = re.sub(r"[*_~`]", "", value).strip()
        if value and key not in fields:      # first occurrence wins
            fields[key] = value

    f: dict = {}
    warn: list[str] = []
    f["broker_text"] = fields.get("broker") or ""
    disp, dt, note = _parse_date(fields.get("date"))
    f["date"] = disp
    f["_date_obj"] = dt
    f["date_raw"] = fields.get("date") or ""
    if note:
        warn.append(note)
    f["price"] = _num(fields.get("price"))
    f["qty_qtl"] = _num(fields.get("qty"))
    lor = _num(fields.get("lorries"), allow_float=False)
    f["lorries"] = int(lor) if lor is not None else None
    f["mukam_text"] = fields.get("mukam") or ""
    f["grade"] = fields.get("grade") or ""
    # Premium (optional): Rs per quintal on top of the basis price
    f["premium_text"] = fields.get("premium") or ""
    f["premium"] = _num(fields.get("premium")) if fields.get("premium") else None
    d_disp, d_obj, d_note = _parse_date(fields.get("delivery"))
    f["delivery_date"] = d_disp or (fields.get("delivery") or "")
    if d_note:
        warn.append("delivery " + d_note)

    missing = []
    if not f["broker_text"]:
        missing.append(_FIELD_LABEL["broker"])
    # The typed Date is NOT mandatory any more: the sauda date is the
    # moment the Head forwards the message (system clock). What the broker
    # typed is kept as broker_date for reference; if it is unreadable we
    # only warn.
    # The Date line is no longer part of the format (the sauda date is the
    # moment the Head forwards it). Older messages may still carry one --
    # it is read and kept as broker_date for reference, never required, and
    # an unreadable one is not worth a warning any more.
    for k in ("price", "qty", "lorries"):
        key = {"price": "price", "qty": "qty_qtl", "lorries": "lorries"}[k]
        if f[key] is None:
            missing.append(_FIELD_LABEL[k])
    # sanity: a lorry count of 0 or a negative quantity is a typo, not data
    if f["lorries"] is not None and f["lorries"] <= 0:
        missing.append(_FIELD_LABEL["lorries"] + " (must be 1 or more)")
    if f["qty_qtl"] is not None and f["qty_qtl"] <= 0:
        missing.append(_FIELD_LABEL["qty"] + " (must be more than 0)")
    if f["price"] is not None and f["price"] <= 0:
        missing.append(_FIELD_LABEL["price"] + " (must be more than 0)")

    # ---- PLAUSIBILITY: flag what looks like a slip of the finger ----
    # These never block. The purchaser sees them on the draft and types
    # OK only when the numbers are right -- a warning costs a glance, a
    # silent wrong sauda costs a real contract.
    q, lo, pr = f.get("qty_qtl"), f.get("lorries"), f.get("price")
    if lo is not None and q is not None and lo > q:
        warn.append(f"lorries ({lo:g}) is MORE than quantity ({q:g}) — "
                    "are these two swapped?")
    if lo is not None and lo > 500:
        warn.append(f"{lo:g} lorries is unusually high — check it")
    if pr is not None and pr < 100:
        warn.append(f"basis price {pr:g} looks too low — was it meant to "
                    "be in thousands?")
    if pr is not None and pr > 200000:
        warn.append(f"basis price {pr:g} looks too high — check it")
    if q is not None and q > 100000:
        warn.append(f"quantity {q:g} Qtl is unusually large — check it")
    if dt is not None:
        from datetime import timedelta
        today = datetime.now()
        if dt > today + timedelta(days=30):
            warn.append(f"the sauda date {f['date']} is in the FUTURE")
        elif dt < today - timedelta(days=365):
            warn.append(f"the sauda date {f['date']} is over a year old")
    # DELIVERY DATE must be today or later. The sauda date IS today (the
    # moment of forwarding), so compare against today rather than the
    # broker's typed date -- that line is no longer part of the format, so
    # the old comparison never ran at all.
    if d_obj is not None:
        _today0 = datetime.now().replace(hour=0, minute=0, second=0,
                                         microsecond=0)
        if d_obj < _today0:
            warn.append(f"the delivery date {f['delivery_date']} is BEFORE "
                        f"today — it must be today or later")
            out["delivery_in_past"] = True
    g = f.get("grade") or ""
    if g and len(g) > 20:
        warn.append(f'grade "{g[:20]}…" looks too long — check it')

    out["fields"] = f
    out["missing"] = missing
    out["warnings"] = warn
    out["ok"] = not missing
    return out


TEMPLATE = (
    "---MANDATORY---\n"
    "1. Broker Name:\n"
    "2. Basis Price (as per SB TD5):\n"
    "3. Quantity (in QTL):\n"
    "4. No. of Lorries:\n"
    "---OPTIONAL---\n"
    "5. Area/Mukam:\n"
    "6. Grade:\n"
    "7. Delivery Date:\n"
    "8. Premium:"
)
