"""PC4_Sauda mapper: broker + area matching against the SAME masters PC1
uses (vendor_master / area_master via OData, file fallback), plus per-row
enrichment of the extracted sauda sheet.

Matching conventions carried over from the challan project:
  * _normalise: lowercase, punctuation -> space, '&' == 'and', collapse
    whitespace  (punctuation/case never cost score points)
  * broker: fuzzy >= 72 against vendor names, else no match
  * area: text may be an AREA CODE (SB001) or a MUKAM name -> resolved to
    {area_code, mukam}; optional, empty stays empty
"""
from __future__ import annotations
import csv, json, os, re
from datetime import datetime
from functools import lru_cache
from pathlib import Path
from typing import Optional

from rapidfuzz import fuzz, process

import config

# --------------------------------------------------------------- masters --
def _odata_fetch(entity: str) -> list[dict]:
    """GET every row of an OData entity set -- built to match PC1's proven
    client exactly (sap_live.py):
      * $top=5000 AND __next pagination  -- OData V2 pages at ~100 rows by
        default, so without this the master would be SILENTLY TRUNCATED and
        brokers past the first page would never match.
      * Accept: application/json header, basic auth, SSL verify off for the
        internal self-signed cert.
    `entity` may be a tuple of candidate names (SAP naming differs between
    entity sets, e.g. VendorSet vs AREASet); the first that answers wins.
    Returns [] on any failure so the cache fallback takes over.
    """
    names = (entity,) if isinstance(entity, str) else tuple(entity)
    base = (config.SAP_ODATA_BASE_URL or "").strip().rstrip("/")
    if not base:
        print("[masters] SAP_ODATA_BASE_URL not set")
        return []
    try:
        import requests
        from requests.auth import HTTPBasicAuth
    except Exception as e:
        print(f"[masters] requests unavailable: {e}")
        return []

    verify_ssl = str(getattr(config, "SAP_ODATA_VERIFY_SSL", "")).strip() \
        .lower() in ("1", "true", "yes")
    if not verify_ssl:
        try:
            import urllib3
            urllib3.disable_warnings()
        except Exception:
            pass
    auth = HTTPBasicAuth(config.SAP_ODATA_USER, config.SAP_ODATA_PASSWORD) \
        if config.SAP_ODATA_USER else None
    client_param = (f"&sap-client={config.SAP_ODATA_CLIENT}"
                    if config.SAP_ODATA_CLIENT else "")

    last_err = None
    for name in names:
        url = f"{base}/{name}?$format=json&$top=5000{client_param}"
        out: list[dict] = []
        pages = 0
        try:
            while url:
                pages += 1
                import sap_http
                r = sap_http.session().get(url, auth=auth, timeout=60,
                                 headers={"Accept": "application/json"},
                                 verify=verify_ssl)
                r.raise_for_status()
                data = r.json()
                d = data.get("d", data)
                out.extend(d.get("results", d.get("value", [])))
                url = d.get("__next") or data.get("@odata.nextLink")
                if pages > 50:
                    break
            if out:
                print(f"[masters] {name}: {len(out)} rows from SAP OData")
                return out
            last_err = "0 rows"
        except Exception as e:
            last_err = e
            continue
    print(f"[masters] OData {'/'.join(names)} unavailable ({last_err}); "
          f"falling back to cache")
    return []


# ---------------------------------------------------------- local cache --
# SAP OData is the SINGLE SOURCE OF TRUTH for brokers and areas. Nothing is
# ever typed or copied by hand. To survive a SAP/network outage, every
# SUCCESSFUL fetch is mirrored to a cache file automatically; if OData is
# unreachable later, the last known-good masters are used (and the age is
# reported). No manual file copying is needed at any point.
_VENDOR_CACHE = config.DATA_DIR / "vendor_master_cache.json"
_AREA_CACHE = config.DATA_DIR / "area_master_cache.json"
_MATERIAL_CACHE = config.DATA_DIR / "material_master_cache.json"

MASTER_SOURCE = {"vendors": "unknown", "areas": "unknown"}
# Masters marked NOT IN USE in SAP (kept apart, only for a clear message):
#   VendorSet  Loevm = X        -> broker blocked (LFA1-LOEVM, deletion flag)
#   AREASet    Active = N / No  -> mukam not in use (ZMUKAM_MASTER-ACTIVE)
# When SAP does not send these fields yet, everything counts as in use.
INACTIVE = {"vendors": [], "areas": []}


def _flag_set(v) -> bool:
    """LOEVM: 'X' (or Y/1/TRUE) = marked for deletion / not in use."""
    return str(v or "").strip().upper() in ("X", "Y", "YES", "1", "TRUE")


def _is_inactive(v) -> bool:
    """ACTIVE: only an explicit no counts (a blank means 'not set' -> in use)."""
    return str(v or "").strip().upper() in ("N", "NO", "0", "FALSE", "INACTIVE", "-")


def _save_cache(path, rows: list[dict]) -> None:
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(
            {"saved_at": datetime.now().isoformat(timespec="seconds"),
             "rows": rows}, ensure_ascii=False), encoding="utf-8")
        os.replace(tmp, path)
    except Exception as e:
        print(f"[masters] cache write failed ({path.name}): {e}")


def _read_cache(path) -> tuple[list[dict], str]:
    try:
        blob = json.loads(path.read_text(encoding="utf-8"))
        rows = blob.get("rows") or []
        return (rows if isinstance(rows, list) else [],
                str(blob.get("saved_at") or "?"))
    except Exception:
        return [], ""


def _read_any_file(path) -> list[dict]:
    """Optional manual override file. Accepts .json, .csv or .xlsx (the
    format PC1 keeps its masters in) -- purely a convenience; normal
    operation never needs it."""
    try:
        p = Path(path)
        if not p.exists():
            for alt in (p.with_suffix(".json"), p.with_suffix(".csv"),
                        p.with_suffix(".xlsx")):
                if alt.exists():
                    p = alt
                    break
            else:
                return []
        if p.suffix.lower() == ".json":
            data = json.loads(p.read_text(encoding="utf-8"))
            return data if isinstance(data, list) else []
        if p.suffix.lower() == ".csv":
            with open(p, encoding="utf-8-sig") as f:
                return list(csv.DictReader(f))
        if p.suffix.lower() in (".xlsx", ".xlsm"):
            import openpyxl
            ws = openpyxl.load_workbook(p, read_only=True,
                                        data_only=True).active
            it = ws.iter_rows(values_only=True)
            hdr = [str(h or "").strip().lower() for h in next(it, [])]
            return [dict(zip(hdr, r)) for r in it]
    except Exception as e:
        print(f"[masters] optional file {path} unreadable: {e}")
    return []


def _pick(row: dict, *names):
    """Fetch a value by any of several possible column names."""
    for n in names:
        for k, v in row.items():
            if str(k).strip().lower() == n.lower() and v not in (None, ""):
                return str(v).strip()
    return ""


@lru_cache(maxsize=1)
def _load_vendors() -> list[dict]:
    """Broker/vendor master -- OData VendorSet first, cache on failure."""
    rows = _odata_fetch(("VendorSet", "VENDORSet"))
    if rows:
        # SAP field names taken from PC1's working client: Lifnr +
        # Namecombined (NOT Name1 -- that returns blank and silently
        # empties the whole master).
        out = [{"code": _pick(r, "Lifnr", "code", "vendor_code").lstrip("0"),
                "name": _pick(r, "Namecombined", "Name1", "name",
                              "vendor_name"),
                "_off": config.MASTERS_CHECK_ACTIVE
                        and _flag_set(_pick(r, "Loevm", "LOEVM", "loevm"))}
               for r in rows]
        out = [r for r in out if r["code"] and r["name"]]
        # brokers marked not in use (LOEVM = X) can no longer be booked
        INACTIVE["vendors"] = [{"code": r["code"], "name": r["name"]} for r in out if r["_off"]]
        out = [{"code": r["code"], "name": r["name"]} for r in out if not r["_off"]]
        if INACTIVE["vendors"]:
            print(f"[masters] vendors: {len(INACTIVE['vendors'])} marked not in use (LOEVM) -- left out")
        if out:
            MASTER_SOURCE["vendors"] = "SAP OData (live)"
            _save_cache(_VENDOR_CACHE, out)
            return out
    cached, when = _read_cache(_VENDOR_CACHE)
    if cached:
        MASTER_SOURCE["vendors"] = f"cache from {when} (SAP unreachable)"
        print(f"[masters] vendors: using cache saved {when}")
        return cached
    manual = _read_any_file(config.VENDOR_MASTER_FILE)
    out = [{"code": _pick(r, "code", "Lifnr", "vendor_code").lstrip("0"),
            "name": _pick(r, "name", "Name1", "vendor_name")}
           for r in manual]
    out = [r for r in out if r["code"] and r["name"]]
    MASTER_SOURCE["vendors"] = "local file" if out else "NONE"
    if not out:
        print("[masters] WARNING: no vendor master available "
              "(SAP unreachable and no cache yet)")
    return out


@lru_cache(maxsize=1)
def _load_materials() -> list[dict]:
    """Material master -- OData MaterialSet first, cache on failure.

    A grade on its own ("TD5") is not what SAP stores: the material code
    carries the AREA too, so the same grade from Amtala and from Purnea
    are different materials. PC1 and the Rukka app have always resolved
    this; SaudaSetu was showing the bare grade off the broker's message,
    which cannot be matched against anything.
    """
    rows = _odata_fetch(("MaterialSet", "MATERIALSet"))
    if rows:
        out = [{"material_code": _pick(r, "Matnr", "material_code", "code"),
                "area_code": _pick(r, "Aeszn", "area_code", "area")}
               for r in rows]
        out = [r for r in out if r["material_code"]]
        if out:
            MASTER_SOURCE["materials"] = "SAP OData (live)"
            _save_cache(_MATERIAL_CACHE, out)
            return out
    cached, when = _read_cache(_MATERIAL_CACHE)
    if cached:
        MASTER_SOURCE["materials"] = f"cache from {when} (SAP unreachable)"
        return cached
    MASTER_SOURCE["materials"] = "NONE"
    return []


def _area_short(area_code: str) -> str:
    """SB001 -> SB1, NR012 -> NR12: the form used inside material codes."""
    a = str(area_code or "").strip().upper()
    m = re.match(r"^([A-Z]{2})0*(\d+)$", a)
    return f"{m.group(1)}{m.group(2)}" if m else a


def match_material(grade: str, area_code: str) -> Optional[dict]:
    """(grade, area) -> SAP material code, e.g. TD5 + SB007 -> J-SB7-TD5.

    Material codes follow a fixed pattern, so the code is BUILT and then
    confirmed against the master rather than fuzzy-searched. If the master
    is unreachable the built code is still returned, marked for review --
    a sensible answer the operator can check beats a blank field.
    """
    g = re.sub(r"[^A-Z0-9]", "", str(grade or "").upper())
    if not g:
        return None
    short = _area_short(area_code)
    if not short:
        return None
    want = f"J-{short}-{g}"
    rows = _load_materials()
    if rows:
        by_code = {str(r["material_code"]).upper(): r for r in rows}
        hit = by_code.get(want.upper())
        if hit:
            return {"match": hit, "score": 100, "status": "accepted"}
        # the grade may be written slightly differently (TD-5, TD 5);
        # look for the same area with a grade that normalises the same
        for code, r in by_code.items():
            parts = code.split("-")
            if len(parts) == 3 and parts[1].upper() == short \
                    and re.sub(r"[^A-Z0-9]", "", parts[2]) == g:
                return {"match": r, "score": 95, "status": "accepted"}
        return {"match": {"material_code": want, "area_code": area_code},
                "score": 70, "status": "review"}
    return {"match": {"material_code": want, "area_code": area_code},
            "score": 60, "status": "review"}


@lru_cache(maxsize=1)
def _load_areas() -> list[dict]:
    """Area/mukam master -- OData AreaSet first, cache on failure."""
    # The entity is AREASet (capitals) -- "AreaSet" 404s.
    rows = _odata_fetch(("AREASet", "AreaSet"))
    if rows:
        out = [{"area_code": _pick(r, "AreaCode", "area_code"),
                "mukam": _pick(r, "MukamDesc", "Mukam", "mukam",
                               "area_name"),
                "area_group": _pick(r, "AreaGrp", "area_group"),
                "_off": config.MASTERS_CHECK_ACTIVE
                        and _is_inactive(_pick(r, "Active", "ACTIVE", "active"))}
               for r in rows]
        out = [r for r in out if r["area_code"] or r["mukam"]]
        # mukams not in use (ACTIVE = N) can no longer be booked
        INACTIVE["areas"] = [{"area_code": r["area_code"], "mukam": r["mukam"]}
                             for r in out if r["_off"]]
        out = [{k: v for k, v in r.items() if k != "_off"} for r in out if not r["_off"]]
        if INACTIVE["areas"]:
            print(f"[masters] areas: {len(INACTIVE['areas'])} mukam(s) not in use (ACTIVE) -- left out")
        if out:
            MASTER_SOURCE["areas"] = "SAP OData (live)"
            _save_cache(_AREA_CACHE, out)
            return out
    cached, when = _read_cache(_AREA_CACHE)
    if cached:
        MASTER_SOURCE["areas"] = f"cache from {when} (SAP unreachable)"
        print(f"[masters] areas: using cache saved {when}")
        return cached
    manual = _read_any_file(config.AREA_MASTER_FILE)
    out = [{"area_code": _pick(r, "area_code", "AreaCode"),
            "mukam": _pick(r, "mukam", "Mukam", "area_name")}
           for r in manual]
    out = [r for r in out if r["area_code"] or r["mukam"]]
    MASTER_SOURCE["areas"] = "local file" if out else "NONE"
    if not out:
        print("[masters] WARNING: no area master available "
              "(SAP unreachable and no cache yet)")
    return out


def refresh_masters() -> None:
    for f in (_load_vendors, _load_areas, _load_materials):
        clear = getattr(f, "cache_clear", None)
        if clear:
            clear()


_MASTERS_AT = {"t": 0.0}


def maybe_refresh(max_age: int = 6 * 3600) -> None:
    """Masters are cached in memory for speed. Re-read them from SAP every
    `max_age` seconds, and at once whenever a master came back EMPTY (SAP
    was down when it was first read) -- otherwise a new broker, mukam or
    grade in SAP stays unknown until the app is restarted."""
    import time as _t
    now = _t.time()
    stale = now - _MASTERS_AT["t"] > max_age
    empty = False
    if not stale:
        try:
            empty = not (_load_vendors() and _load_areas())
        except Exception:
            empty = True
    if stale or empty:
        try:
            refresh_masters()
        except Exception as e:            # never let a refresh break a request
            print(f"[masters] refresh failed: {e}")
        _MASTERS_AT["t"] = now


# ------------------------------------------------------------- normalise --
_PUNCT_RE = re.compile(r"[^\w\s]")
_WS_RE    = re.compile(r"\s+")


# Cursive/handwriting misreads observed on real sauda khatta sheets and
# challan slips. Applied PER WORD to BOTH sides before scoring, so a
# misread never costs score. Every right-hand value must exist in the
# vendor master -- these map a mistake onto a REAL spelling, they never
# invent one. (Ported from the challan matcher, which has had far more
# live sheets through it.)
_OCR_ALIASES = {
    # "TRADERS" appears in dozens of broker names; the loopy cursive 'a'
    # is read as 'e' or dropped entirely.
    "treaders": "traders", "treader": "trader", "trders": "traders",
    "treders": "traders", "tradrs": "traders", "tradars": "traders",
    "tarders": "traders", "tradeing": "trading", "treading": "trading",
    "tradng": "trading",
    # "ENTERPRISE(S)" -- the second 'e' and the 'r' get mangled constantly
    "enterprice": "enterprise", "enterprices": "enterprises",
    "entreprise": "enterprise", "entreprises": "enterprises",
    "enterprize": "enterprise", "enterprizes": "enterprises",
    "entarprise": "enterprise", "enterpries": "enterprise",
    # "SUPPLIERS" / "INDUSTRIES" / "UDYOG"
    "suplier": "supplier", "supliers": "suppliers",
    "suppler": "supplier", "supplers": "suppliers",
    "industies": "industries", "industies": "industries",
    "udyoug": "udyog", "udhyog": "udyog", "udyoq": "udyog",
    # Specific broker names seen misread on live sheets
    "roshon": "example", "navratan": "navaratan", "navrathan": "navaratan",
    "navaratna": "navaratan", "iqebal": "iquebal", "iqubal": "iquebal",
    "pramood": "pramod", "parmod": "pramod", "promod": "pramod",
    "shivm": "shivam", "sivam": "shivam", "shiwam": "shivam",
    "dugor": "dugar", "duger": "dugar", "duqar": "dugar",
    "bajaz": "bajaj", "bajai": "bajaj", "jazu": "jaju", "jaiu": "jaju",
    # Honorific-ish and structural words
    "bros": "brothers", "bro": "brothers",
    # cursive 'g' <-> 'q' is the single most common letter confusion
    "aqency": "agency", "aqencies": "agencies",
}

# Salutations, not part of the firm's name.
_HONORIFIC_RE = re.compile(
    r"^(?:m\s*/?\s*s|ms|mr|mrs|miss|shri|sri|smt|messrs|late|lt)\s+",
    re.IGNORECASE)


def _dehon(t: str) -> str:
    """Strip leading salutations ("M/S EXAMPLE TRADERS" -> "example
    traders"). Runs twice for stacked forms like "M/s Shri ..."."""
    out = t
    for _ in range(2):
        nxt = _HONORIFIC_RE.sub("", out)
        if nxt == out:
            break
        out = nxt
    return out.strip()


def _normalise(s: str) -> str:
    """Lowercase, '&' -> 'and', punctuation -> space, collapse spaces,
    then swap OCR misreads word by word. Applied identically to the query
    and to every master name, so punctuation, casing and known handwriting
    confusions cost nothing."""
    if not s:
        return ""
    s = str(s).lower().replace("&", " and ")
    s = _PUNCT_RE.sub(" ", s)
    s = _WS_RE.sub(" ", s).strip()
    return " ".join(_OCR_ALIASES.get(w, w) for w in s.split())


# identity-verified index cache (same pattern as PC1: id() keys are only
# trusted when the stored list object IS the current one)
_IDX_CACHE: dict = {}


def _norm_index(rows: list, key: str) -> dict:
    ck = (id(rows), key)
    hit = _IDX_CACHE.get(ck)
    if hit is not None and hit[0] is rows:
        return hit[1]
    built = {}
    for r in rows:
        k = _normalise(r.get(key, ""))
        if k:
            built[k] = r
    if len(_IDX_CACHE) > 16:
        _IDX_CACHE.clear()
    _IDX_CACHE[ck] = (rows, built)
    return built


# --------------------------------------------------------------- matching --
# Words that identify a KIND of firm, not WHICH firm. They are shared by
# dozens of master names, so they must never be the reason two names are
# considered the same. Live failures that forced this list:
#   "Pramod Kr Jain"   matched PANNA LAL JAIN & SONS  (shared JAIN)
#   "Shivam Enterprise" matched ROSHAN ENTERPRISE     (shared ENTERPRISE)
#   "Jute Suppliers"   matched NAVIN JUTE SUPPLIER    (shared JUTE)
_GENERIC_WORDS = {
    "ENTERPRISE", "ENTERPRISES", "TRADING", "TRADERS", "TRADER",
    "JUTE", "SUPPLIER", "SUPPLIERS", "SUPPLY", "SUPPLIES",
    "COMPANY", "CO", "CORPORATION", "CORP", "SONS", "SON", "BROTHERS",
    "BROS", "AGENCY", "AGENCIES", "INDUSTRIES", "INDUSTRY", "UDYOG",
    "PVT", "PRIVATE", "LTD", "LIMITED", "HUF", "AND", "THE",
    "ASSOCIATES", "ENTERPRISERS", "MERCHANT", "MERCHANTS", "STORE",
    "STORES", "BUSINESS", "GROUP", "SALES", "MARKETING", "EXPORTS",
    "EXPORT", "IMPEX", "INTERNATIONAL", "FIBRE", "FIBER",
}

# Common Indian name abbreviations that are NOT plain initials.
_ABBREV_HINTS = {"KR": "KUMAR", "KUM": "KUMAR", "PD": "PRASAD",
                 "CH": "CHANDRA", "BROS": "BROTHERS", "LT": "LATE"}


def _tok_eq(a: str, b: str) -> bool:
    """Are two name words the same word? Tolerates the plural/spelling
    drift that broke exact matching: ENTERPRISE == ENTERPRISES,
    SUPPLIER == SUPPLIERS, NAVRATAN ~ NAVARATAN."""
    if a == b:
        return True
    if len(a) >= 4 and len(b) >= 4:
        if a.rstrip("S") == b.rstrip("S"):
            return True
        if fuzz.ratio(a, b) >= 88:
            return True
    return False


def _tok_abbrev(short: str, word: str) -> bool:
    """Does a short query token stand for this master word?
    'KR' -> KUMAR, 'PD' -> PRASAD, 'N' -> NAVRATAN, 'SH' -> SHIVAM.
    Requires the same first letter AND the abbreviation's letters to
    appear IN ORDER inside the word ('kr' fits k-u-m-a-r)."""
    if not short or not word or short[0] != word[0]:
        return False
    if _ABBREV_HINTS.get(short.upper()) == word.upper():
        return True
    it = iter(word)
    return all(ch in it for ch in short)


def _exact_key(s: str) -> str:
    return re.sub(r"\s+", " ", str(s or "").strip()).upper()


def _exact_vendor(text: str) -> Optional[dict]:
    """The one active vendor whose SAP name is exactly `text` (case and
    spacing ignored, punctuation such as a final dot respected); else None.
    When no name is exact, a name differing only by a final dot is taken
    if it is the only such vendor."""
    k = _exact_key(text)
    if not k:
        return None
    vendors = _load_vendors()
    hits = [v for v in vendors if _exact_key(v["name"]) == k]
    if len(hits) == 1:
        return hits[0]
    if not hits:
        bare = k.rstrip(". ")
        hits = [v for v in vendors if _exact_key(v["name"]).rstrip(". ") == bare]
        undotted = [v for v in hits if not _exact_key(v["name"]).endswith(".")]
        if len(undotted) == 1:            # written without the dot -> the undotted firm
            return undotted[0]
    return None


def match_broker(text: str) -> Optional[dict]:
    """Vendor-master match built for how brokers are actually written on
    the sheet: initials/abbreviations + name ("N.R. Dugar" for NAVRATAN
    DUGAR, "Pramod Kr Jain" for PRAMOD KUMAR JAIN).

    DATABASE VALUES ONLY. Two passes; when neither is confident the row
    stays ⚠ EMPTY for the operator, because a wrong broker silently
    pushed to SAP is far worse than a blank one.

    Pass 1 -- STRUCTURED: every long query word must be present in the
    master name (plural/spelling tolerant) and every short token must
    abbreviate one of its words, matched left-to-right in order.

    Pass 2 -- GUARDED FUZZY: a candidate is eligible only if it shares a
    DISTINCTIVE word with the query. Generic trade words (ENTERPRISE,
    JUTE, TRADING, SONS, HUF...) do not make two firms the same, which
    is exactly what produced the three live mismatches above.
    """
    # EXACT NAME FIRST, dot included. Normalising throws punctuation away,
    # so "JUTE SUPPLIERS" and its dotted twin "JUTE SUPPLIERS." (a
    # different vendor) look the same to the fuzzy passes below. A name
    # written exactly as in SAP must win.
    exact = _exact_vendor(text)
    if exact:
        return {"match": exact, "score": 100, "status": "accepted", "ambiguous": False}
    q = _normalise(text)
    if not q:
        return None
    q_tokens = [t for t in q.split() if t]
    if not q_tokens:
        return None
    q_long = [t for t in q_tokens if len(t) >= 3]
    q_short = [t for t in q_tokens if len(t) < 3]
    q_distinct = [t for t in q_long if t.upper() not in _GENERIC_WORDS]
    if not q_distinct and len(q_tokens) < 2:
        return None            # "Enterprise" alone names no firm
    vendors = _load_vendors()

    # ---------------- Pass 0: whole-name agreement (STRICT) ------------
    # The challan matcher's workhorse: when the operator wrote essentially
    # the whole name, letter-level agreement is the most reliable signal
    # there is. Two views of the same comparison:
    #   (a) token view   -- "example traders" vs "example traders"
    #   (b) condensed    -- letters only, so "S.S.KAYAL & SON'S (H.U.F)"
    #                       and "SS Kayal and Sons HUF" collapse alike
    # Threshold 95: at that level the letters themselves must agree, so a
    # different firm cannot slip through.
    idx = _norm_index(vendors, "name")
    q_deh = _dehon(q)
    # token_sort_ratio, NOT WRatio: WRatio falls back to PARTIAL ratio when
    # the strings differ in length, so "tapan ch roy traders" scored 95+
    # against the SHORTER "TAPAN ROY TRADERS" and beat the correct
    # "TAPAN CHANDRA ROY TRADERS". token_sort_ratio is order-insensitive
    # but length-sensitive: a dropped word costs score, as it must.
    deh_idx = {}
    for k, row_ in idx.items():
        deh_idx.setdefault(_dehon(k), row_)
    def _all_tokens_explained(qt_list, cand_norm: str) -> bool:
        """Every word the operator wrote must correspond to something in
        the master name. Without this the whole-name pass still preferred
        the SHORTER row: "Suresh Ku Mishra" scored 95+ against SURESH
        MISHRA, silently dropping the 'Ku' that identifies KUMAR."""
        ct = [t for t in cand_norm.split() if t]
        for qt in qt_list:
            if not any(_tok_eq(qt, c) or (len(qt) <= 4 and _tok_abbrev(qt, c))
                       for c in ct):
                return False
        return True

    for probe, table in ((q, idx), (q_deh, deh_idx)):
        if not probe:
            continue
        probe_tokens = [t for t in probe.split() if t]
        for cand, sc, _ in process.extract(
                probe, list(table.keys()), scorer=fuzz.token_sort_ratio,
                limit=5):
            if sc < 90:          # operator-set threshold: 90%
                break
            if _all_tokens_explained(probe_tokens, cand):
                return {"match": table[cand], "score": int(sc),
                        "status": "accepted", "ambiguous": False}
    cidx = {}
    for k, row_ in idx.items():
        cidx.setdefault(_dehon(k).replace(" ", ""), row_)
    q_cond = q_deh.replace(" ", "")
    if q_cond:
        # 97 not 95: at 95 a two-letter drop ("sureshKUmishra" ->
        # "sureshmishra") still scored 95.8 and won. 97 keeps the genuine
        # punctuation cases (S.S.KAYAL & SON'S (H.U.F) == SS Kayal and
        # Sons HUF scores 100) while rejecting a missing word.
        # Condensed = letters only, so punctuation and spacing cost
        # nothing ("S.S.KAYAL & SON'S (H.U.F)" == "SS Kayal and Sons HUF").
        # 97, not 90: this pass compares LETTERS ONLY, so it must be near-
        # identical. At 90 "tapanchroytraders" matched the shorter
        # "tapanroytraders" (93.75) -- a different firm. The token guard
        # below is the second line of defence.
        for cand, sc, _ in process.extract(q_cond, list(cidx.keys()),
                                           scorer=fuzz.ratio, limit=5):
            if sc < 97:
                break
            cand_norm = _dehon(_normalise(cidx[cand]["name"]))
            if _all_tokens_explained([t for t in q_deh.split() if t],
                                     cand_norm):
                return {"match": cidx[cand], "score": int(sc),
                        "status": "accepted", "ambiguous": False}

    # ---------------- Pass 1: structured, in order ----------------
    scored = []
    for r in vendors:
        c_tokens = [t for t in _normalise(r["name"]).split() if t]
        if not c_tokens:
            continue
        pos, pts, unmatched, first_ok = 0, 0, 0, True
        for k, qt in enumerate(q_tokens):
            hit, gain = -1, 0
            for ci in range(pos, len(c_tokens)):
                ct = c_tokens[ci]
                if _tok_eq(qt, ct):                 # whole word
                    hit, gain = ci, 3
                    break
                if len(qt) <= 4 and _tok_abbrev(qt, ct):   # KR -> KUMAR
                    hit, gain = ci, 2
                    break
            if hit < 0:
                unmatched += 1
                if k == 0:
                    first_ok = False
            else:
                pts += gain
                pos = hit + 1
        if not first_ok:
            continue
        # EVERY distinctive word the operator wrote must be accounted
        # for. Without this, PRAMOD is dropped and only JAIN matches.
        missing_distinct = [
            t for t in q_distinct
            if not any(_tok_eq(t, ct) or _tok_abbrev(t, ct)
                       for ct in c_tokens)]
        if missing_distinct:
            continue
        # ...and the master must not ADD a distinctive name of its own
        # (that is how "Jute Suppliers" became NAVIN JUTE SUPPLIER).
        extra_distinct = [
            ct for ct in c_tokens
            if len(ct) >= 3 and ct.upper() not in _GENERIC_WORDS
            and not any(_tok_eq(ct, qt) or
                        (len(qt) <= 4 and _tok_abbrev(qt, ct))
                        for qt in q_tokens)]
        if q_distinct and len(extra_distinct) > 1:
            continue          # too much unexplained name
        if not q_distinct:
            # Wholly generic query ("Jute Suppliers"): the master name
            # must contain NOTHING extra -- not even initials -- or we
            # would be inventing a firm ("R.M ENTERPRISES" for
            # "Enterprise", "NAVIN JUTE SUPPLIER" for "Jute Suppliers").
            extra_any = [ct for ct in c_tokens
                         if not any(_tok_eq(ct, qt) or
                                    (len(qt) <= 4 and _tok_abbrev(qt, ct))
                                    for qt in q_tokens)]
            if extra_any:
                continue
        extra = len(c_tokens) - len(q_tokens) + unmatched
        # unmatched FIRST: "Tapan Ch Roy" must prefer TAPAN CHANDRA ROY
        # (Ch explains CHANDRA) over TAPAN ROY (Ch explains nothing).
        scored.append(((unmatched, -pts, len(extra_distinct), extra), r))
    if scored:
        scored.sort(key=lambda x: x[0])
        best_key, best_row = scored[0]
        tied = sum(1 for k, _ in scored if k == best_key)
        score = 100 if best_key[0] == 0 and best_key[3] <= 0 else (
            95 if best_key[0] == 0 else 90)
        return {"match": best_row, "score": score,
                "status": "accepted" if tied == 1 else "review",
                "ambiguous": tied > 1}

    # ---------------- Pass 2: fuzzy among DISTINCTIVE sharers ----------
    if not q_distinct:
        return None            # nothing distinctive to anchor on
    idx = {}
    for r in vendors:
        c_norm = _normalise(r["name"])
        c_tokens = [t for t in c_norm.split() if t]
        # EVERY distinctive word must be there -- sharing only some of
        # them is what turned "Pramod Kr Jain" into PANNA LAL JAIN & SONS
        # (they share JAIN and nothing else). Pass 2 exists to absorb
        # SPELLING drift, not to accept a different firm.
        has_all_distinct = all(
            any(_tok_eq(qt, ct) or (len(qt) <= 4 and _tok_abbrev(qt, ct))
                for ct in c_tokens)
            for qt in q_distinct)
        if not has_all_distinct:
            continue
        idx[c_norm] = r
    if not idx:
        return None
    best = process.extractOne(q, list(idx.keys()),
                              scorer=fuzz.WRatio, score_cutoff=90)
    if best is None:
        return None
    row = idx[best[0]]
    return {"match": row, "score": int(best[1]),
            "status": "accepted" if best[1] >= 90 else "review",
            "ambiguous": best[1] < 90}


def match_area(text: str) -> Optional[dict]:
    """AREA column: an area code (SB001) or a mukam name. DATABASE VALUES
    ONLY -- unmatched text yields None and the field stays empty."""
    raw = str(text or "").strip()
    if not raw:
        return None
    areas = _load_areas()
    up = raw.upper().replace(" ", "")
    for a in areas:                             # exact area-code hit
        if a["area_code"].upper() == up:
            return {"match": a, "score": 100, "status": "accepted"}
    idx = _norm_index(areas, "mukam")
    best = process.extractOne(_normalise(raw), list(idx.keys()),
                              scorer=fuzz.WRatio, score_cutoff=72)
    if best is None:
        return None
    row = idx[best[0]]
    return {"match": row, "score": int(best[1]),
            "status": "accepted" if best[1] >= 85 else "review"}


# ---------------------------------------------------------------- enrich --
def _num(v, integer=False):
    if v in (None, ""):
        return None
    try:
        m = re.search(r"\d+(?:\.\d+)?", str(v).replace(",", ""))
        if not m:
            return None
        f = float(m.group(0))
        return int(f) if integer else round(f, 2)
    except Exception:
        return None


def enrich(extraction: dict) -> dict:
    """Row-by-row master matching + numeric hygiene. Skips fully blank
    rows; keeps the raw broker text with a review flag when unmatched so
    the operator can correct it on WhatsApp."""
    out = {
        "price_basis": _num(extraction.get("price_basis")),
        "date": str(extraction.get("date") or "").strip() or None,
        "rows": [],
        "extraction_notes": extraction.get("extraction_notes") or "",
    }
    for raw in extraction.get("rows") or []:
        if not isinstance(raw, dict):
            continue
        broker_txt = str(raw.get("broker") or "").strip()
        lorries = _num(raw.get("lorries"), integer=True)
        qty = _num(raw.get("quantity_qtl"))
        area_txt = str(raw.get("area") or "").strip()
        if not (broker_txt or lorries or qty):
            continue                            # blank line noise
        bm = match_broker(broker_txt) if broker_txt else None
        am = match_area(area_txt) if area_txt else None
        out["rows"].append({
            "sl": len(out["rows"]) + 1,
            "broker_code": (bm or {}).get("match", {}).get("code")
                            if bm and bm.get("match") else None,
            "broker_name": (bm["match"]["name"] if bm and bm.get("match")
                            else broker_txt),   # raw kept, flagged below
            "broker_status": (bm or {}).get("status") or "none",
            # two master names fit the written initials equally well ->
            # shown as ❓ so the operator can confirm before OK
            "broker_ambiguous": bool((bm or {}).get("ambiguous")),
            "broker_text": broker_txt,          # what was written
            "lorries": lorries,
            "quantity_qtl": qty,
            # DATABASE VALUES ONLY for area (optional field): unmatched
            # or blank -> empty
            "area_code": (am or {}).get("match", {}).get("area_code")
                          if am and am.get("match") else None,
            "area_name": (am or {}).get("match", {}).get("mukam")
                          if am and am.get("match") else None,
        })
    n = len(out["rows"])
    out["total_lorries"] = sum(r["lorries"] or 0 for r in out["rows"]) or None
    out["total_qty_qtl"] = round(
        sum(r["quantity_qtl"] or 0 for r in out["rows"]), 2) or None
    out["row_count"] = n
    return out


# ------------------------------------------------------- Area / Mukam --
# The broker may write an AREA (one of the five groups, by name, initials
# or a plain region word) or a MUKAM (checked against the SAP area master).
AREA_ALIASES = {
    "SB": ["sb", "south bengal", "s bengal", "southbengal", "bengal",
           "west bengal", "wb", "s b"],
    "SN": ["sn", "semi northern", "semi north", "seminorthern",
           "semi nothern", "semi nr", "s n"],
    "LA": ["la", "lower assam", "l assam", "lowerassam", "assam", "l a"],
    "BR": ["br", "bihar", "b r"],
    "NR": ["nr", "northern", "north", "north bengal", "nothern", "n r"],
}


def _area_word(t: str) -> str | None:
    n = re.sub(r"[^a-z ]+", " ", str(t or "").lower())
    n = re.sub(r"\s+", " ", n).strip()
    if not n:
        return None
    for code, al in AREA_ALIASES.items():
        if n in al or n.replace(" ", "") in (a.replace(" ", "") for a in al):
            return code
    names = {v.lower(): k for k, v in config.AREA_GROUPS.items()}
    hit = process.extractOne(n, list(names), scorer=fuzz.ratio,
                             score_cutoff=88)
    return names[hit[0]] if hit else None


def resolve_area_mukam(text: str) -> dict:
    """-> {ok, kind: 'mukam'|'area', area_code, mukam, group, error}.

    'Bhatpara' -> mukam (SAP area master); 'South Bengal' / 'SB' / 'Bengal'
    -> area group SB. 'Bhatpara, South Bengal' is checked for agreement.
    Anything that is neither is refused with the reason -- never guessed.
    """
    raw = str(text or "").strip()
    if not raw:
        return {"ok": True, "kind": "", "area_code": "", "mukam": "", "group": ""}
    code = _area_word(raw)
    if code:
        return {"ok": True, "kind": "area", "area_code": code, "mukam": "",
                "group": code}
    parts = [raw] + [x.strip() for x in re.split(r"[,/()\-]+", raw) if x.strip()]
    want_group = None
    for ptxt in parts[1:]:
        want_group = want_group or _area_word(ptxt)
    for ptxt in parts:
        if _area_word(ptxt):
            continue
        m = match_area(ptxt)
        if m and m.get("score", 0) >= 88:
            row = m["match"]
            grp = str(row.get("area_code") or "")[:2].upper()
            if want_group and grp and grp != want_group:
                return {"ok": False, "error":
                        f"Mukam {row.get('mukam')} is in "
                        f"{config.AREA_GROUPS.get(grp, grp)}, not "
                        f"{config.AREA_GROUPS.get(want_group, want_group)}."}
            return {"ok": True, "kind": "mukam",
                    "area_code": row.get("area_code") or "",
                    "mukam": row.get("mukam") or "", "group": grp}
    off = inactive_mukam(raw)
    if off:
        return {"ok": False, "error": f"Mukam {off} is not in use in SAP."}
    return {"ok": False, "error":
            f"Area/Mukam '{raw[:30]}' not found. Use South Bengal, Semi "
            f"Northern, Lower Assam, Bihar, Northern (SB/SN/LA/BR/NR) or a "
            f"valid mukam."}


def inactive_broker(text: str) -> str:
    """The SAP name if `text` is a broker marked not in use (LOEVM), else ''."""
    from rapidfuzz import fuzz, process
    lst = INACTIVE.get("vendors") or []
    t = str(text or "").strip()
    if not lst or not t:
        return ""
    d = re.sub(r"\D", "", t)
    if d and len(d) >= 5 and d == t.replace(" ", ""):
        hit = [v for v in lst if v["code"].lstrip("0") == d.lstrip("0")]
        return hit[0]["name"] if hit else ""
    names = {_normalise(v["name"]): v["name"] for v in lst}
    h = process.extractOne(_normalise(t), list(names), scorer=fuzz.token_sort_ratio,
                           score_cutoff=92)
    return names[h[0]] if h else ""


def inactive_mukam(text: str) -> str:
    """The SAP mukam if `text` is a mukam not in use (ACTIVE = N), else ''."""
    from rapidfuzz import fuzz, process
    lst = [a["mukam"] for a in INACTIVE.get("areas") or [] if a.get("mukam")]
    t = str(text or "").strip().upper()
    if not lst or not t:
        return ""
    h = process.extractOne(t, lst, scorer=fuzz.ratio, score_cutoff=90)
    return h[0] if h else ""


# ------------------------------------------- several mukams / grades at once
_LIST_SPLIT = r"\s*(?:/|,|;|&|\+|\band\b|\bor\b|\|)\s*"


def resolve_area_mukams(text: str) -> dict:
    """Area/Mukam is FREE TEXT: whatever the broker writes is accepted.
    Each place that clearly matches SAP (a mukam or an area word) is
    written the SAP way and carries its area code; anything else -- a
    misspelling, a place SAP does not know, a mukam not in use -- is kept
    exactly as the broker wrote it, with no area code. Never an error."""
    raw = re.sub(r"\s+", " ", str(text or "")).strip()
    strict = _resolve_area_mukams_strict(raw)
    if strict.get("ok"):
        return strict
    toks = [t.strip(" .-") for t in re.split(_LIST_SPLIT, raw, flags=re.I) if t.strip(" .-")] or [raw]
    items = []
    for t in toks:
        g = _area_word(t)
        r = resolve_area_mukam(t) if not g else {"ok": True, "kind": "area", "area_code": g, "mukam": "", "group": g}
        if r.get("ok") and r.get("kind") in ("mukam", "area"):
            it = {k: r.get(k, "") for k in ("kind", "area_code", "mukam", "group")}
        else:
            it = {"kind": "text", "area_code": "", "mukam": t, "group": ""}
        if it["kind"] == "area" and len(toks) > 1 and any(x != t and not _area_word(x) for x in toks):
            continue                    # an area word beside places is only a hint
        if (it["mukam"], it["area_code"]) not in [(i["mukam"], i["area_code"]) for i in items]:
            items.append(it)
    coded = [i for i in items if i.get("area_code")]
    said = [g for g in (_area_word(t) for t in toks) if g]
    if not coded and said:              # 'Bhatpara, Lower Assam': keep the area the broker named
        items[0] = dict(items[0], area_code=said[0], group=said[0])
        coded = [items[0]]
    first = coded[0] if coded else items[0]
    return {"ok": True, "items": items, "as_written": True,
            "unmatched": [i["mukam"] for i in items if i["kind"] == "text"],
            "kind": first["kind"], "area_code": first.get("area_code", ""),
            "group": first.get("group", ""),
            "mukam": " / ".join(i["mukam"] for i in items if i["mukam"]) or raw,
            "groups": list(dict.fromkeys(i["group"] for i in items if i["group"]))}


def _resolve_area_mukams_strict(text: str) -> dict:
    """'Bilasipara / Tarabari', 'Bhatpara, Kankinara & Naihati', 'SB / LA'
    -> every place checked against SAP.  {ok, items:[{kind, area_code,
    mukam, group}], area_code (first), mukam ('A / B'), groups, error}.
    An area word next to mukams ('Bhatpara, South Bengal') is a check, not
    a place of its own. Nothing is guessed: one unknown place = an error
    that names it."""
    raw = str(text or "").strip()
    if not raw:
        return {"ok": True, "items": [], "area_code": "", "mukam": "", "kind": "", "group": ""}
    one = resolve_area_mukam(raw)
    toks = [t.strip(" .-") for t in re.split(_LIST_SPLIT, raw, flags=re.I) if t.strip(" .-")]
    if len(toks) <= 1:
        if not one.get("ok"):
            return one
        it = {k: one.get(k, "") for k in ("kind", "area_code", "mukam", "group")}
        return dict(one, items=[it] if it["kind"] else [])
    groups_said = [g for g in (_area_word(t) for t in toks) if g]
    places = [t for t in toks if not _area_word(t)]
    items, bad = [], []
    for t in places:
        r = resolve_area_mukam(t)
        if not r.get("ok") or r.get("kind") != "mukam":
            bad.append(t)
            continue
        if groups_said and r.get("group") and r["group"] not in groups_said:
            return {"ok": False, "error":
                    f"Mukam {r['mukam']} is in {config.AREA_GROUPS.get(r['group'], r['group'])}, "
                    f"not {' / '.join(config.AREA_GROUPS.get(g, g) for g in groups_said)}."}
        if r["mukam"] not in [i["mukam"] for i in items]:
            items.append({"kind": "mukam", "area_code": r["area_code"],
                          "mukam": r["mukam"], "group": r["group"]})
    if bad:
        off = [b for b in bad if inactive_mukam(b)]
        if off:
            return {"ok": False, "error":
                    f"Mukam {', '.join(inactive_mukam(b) for b in off[:3])} is not in use in SAP."}
        return {"ok": False, "error":
                f"Mukam {', '.join(repr(b) for b in bad[:3])} not found in SAP. "
                "Write each mukam as in SAP, separated by / or ,"}
    if not items:                       # only area words: 'SB / LA'
        items = [{"kind": "area", "area_code": g, "mukam": "", "group": g}
                 for g in dict.fromkeys(groups_said)]
    return {"ok": True, "items": items,
            "kind": items[0]["kind"], "area_code": items[0]["area_code"],
            "group": items[0]["group"],
            "mukam": " / ".join(i["mukam"] for i in items if i["mukam"]),
            "groups": list(dict.fromkeys(i["group"] for i in items if i["group"]))}


def split_grades(text: str) -> list[str]:
    """'TD5 / TD6', 'TD5,TD6', 'TD5 & TD6', 'TD-5 and TD-6', 'TD5/6'
    -> ['TD5', 'TD6'] (letters carried over to a bare number)."""
    out, prefix = [], ""
    for t in re.split(_LIST_SPLIT, str(text or ""), flags=re.I):
        g = re.sub(r"[^A-Z0-9]", "", t.upper())
        if not g:
            continue
        m = re.match(r"^([A-Z]+)", g)
        if m:
            prefix = m.group(1)
        elif prefix:                       # 'TD5/6' -> TD6
            g = prefix + g
        if g not in out:
            out.append(g)
    return out


def similar_grades(g: str, grades: list[str], n: int = 8) -> list[str]:
    """Grades that look like g (same letters first) -- for a helpful error."""
    lead = re.match(r"^[A-Z]+", g or "")
    lead = lead.group(0) if lead else ""
    same = [x for x in grades if lead and x.startswith(lead)]
    if same:
        return same[:n]
    hits = process.extract(g, grades, scorer=fuzz.ratio, limit=n) if grades else []
    return [h[0] for h in hits]


def valid_grades() -> list[str]:
    """Every grade present in the SAP material master (J-SB7-TD5 -> TD5)."""
    out = set()
    for r in _load_materials() or []:
        parts = str(r.get("material_code") or "").upper().split("-")
        if len(parts) == 3 and parts[2]:
            out.add(re.sub(r"[^A-Z0-9]", "", parts[2]))
    return sorted(out)
