"""PC4 -> SAP via OData: create one Sauda per sheet row, get the SAUDA NO
back. Extraction, master matching and pushing all run through
SAP OData -- no UI automation of any kind.

Contract (from the mill's spec): Supplier, Name, Basic (price), No. of
lorries, Unit (always 'QTL'), Mukam (optional), Created-on date
-> returns the generated Sauda No.

Protocol: standard OData V2 write --
    1. GET  <service>/SaudaSet?$top=1   with X-CSRF-Token: Fetch
       (same Session keeps the SAP cookies)
    2. POST <service>/SaudaSet          with the token + JSON body
    3. read d/SaudaNo from the response
    403 "CSRF token validation failed" -> re-fetch token once and retry.
"""
from __future__ import annotations

import json
from datetime import datetime
from typing import Optional

import config


class SaudaPushError(Exception):
    pass


def _session():
    import requests
    try:
        import urllib3
        urllib3.disable_warnings()
    except Exception:
        pass
    import sap_http
    s = sap_http.session()               # allows SAP's legacy TLS renegotiation
    # trust_env=False: ignore HTTP_PROXY/HTTPS_PROXY/NO_PROXY and any
    # .netrc on the machine. A corporate proxy in the environment would
    # intercept the call to the internal SAP host and answer 401/407
    # itself -- which looks exactly like "wrong password" even though the
    # credentials are perfect. SAP here is on the LAN; never proxy it.
    s.trust_env = False
    s.proxies = {"http": None, "https": None}
    s.auth = (config.SAUDA_PUSH_USER, config.SAUDA_PUSH_PASSWORD)
    s.verify = False                      # internal self-signed cert
    s.headers.update({"Accept": "application/json"})
    return s


def _auth_detail(r) -> str:
    """Turn a 401 into something actionable. SAP puts the real reason in
    the body or in sap-* headers; a locked user and a wrong password both
    return 401, so we name both."""
    body = ""
    try:
        body = (r.text or "")[:300]
    except Exception:
        pass
    low = body.lower()
    if "locked" in low or "gesperrt" in low:
        return ("user is LOCKED in SAP -- unlock it in SU01 on the push "
                "system (client {}) and reset the failed-logon counter"
                .format(config.SAUDA_PUSH_CLIENT))
    if "password" in low and "expired" in low:
        return ("password EXPIRED -- log in to SAP GUI once as this user "
                "on the push system and set a new one, then update .env")
    return ""


def _base_url() -> str:
    return config.SAUDA_PUSH_BASE_URL.rstrip("/")


def _client_param() -> dict:
    return ({"sap-client": config.SAUDA_PUSH_CLIENT}
            if config.SAUDA_PUSH_CLIENT else {})


def _csrf_candidates() -> list:
    """Where to ask for a CSRF token, best first.

    IMPORTANT: do NOT use the ENTITY SET for this. Our service implements
    CREATE_ENTITY only, so a GET on SaudaSet answers **501 Not
    Implemented** -- which is correct SAP behaviour, not an error, but it
    used to abort the push. The SERVICE ROOT and $metadata are provided by
    the Gateway framework itself and always answer, so the token can be
    fetched from them regardless of which entity operations exist.
    """
    b = _base_url()
    return [f"{b}/", f"{b}/$metadata", f"{b}/{config.SAUDA_PUSH_ENTITYSET}"]


def _fetch_csrf(s) -> str:
    last = None
    for url in _csrf_candidates():
        try:
            r = s.get(url, params=_client_param(),
                      headers={"X-CSRF-Token": "Fetch"}, timeout=30)
        except Exception as e:
            last = f"{type(e).__name__}: {e}"
            continue
        tok = (r.headers.get("x-csrf-token")
               or r.headers.get("X-CSRF-Token"))
        if tok and tok.lower() != "required":
            return tok
        # A token often comes back even with a non-200 body; only treat
        # real auth/service problems as fatal.
        if r.status_code in (401, 403, 404):
            extra = _auth_detail(r) if r.status_code == 401 else ""
            if r.status_code == 401:
                why = (f"401 Unauthorized as user "
                       f"'{config.SAUDA_PUSH_USER}' on client "
                       f"{config.SAUDA_PUSH_CLIENT}")
                why += (f" -- {extra}" if extra else
                        " -- these credentials are not valid ON THIS "
                        "SYSTEM. Check SU01: does the user exist here, is "
                        "it LOCKED? Verify with GW_CLIENT 'Switch User'.")
            elif r.status_code == 403:
                why = ("403 Forbidden -- the user lacks the service "
                       "authorisation (PFCG: R3TR IWSG "
                       "ZSAUDA_WPSRV_SRV_0001).")
            else:
                why = ("404 Not Found -- service inactive "
                       "(/IWFND/MAINT_SERVICE + SICF).")
            raise SaudaPushError(why)
        last = f"HTTP {r.status_code} without a CSRF token"
    raise SaudaPushError(
        f"could not obtain a CSRF token ({last}). The service answered but "
        f"returned no token -- check /IWFND/ERROR_LOG.")


def _parse_date(d: Optional[str]) -> datetime:
    """Slip dates arrive as DD-MM-YY / DD-MM-YYYY / DD/MM/YYYY / ISO.
    Unparseable -> today."""
    raw = str(d or "").strip().replace("/", "-").replace(".", "-")
    for fmt in ("%d-%m-%Y", "%d-%m-%y", "%Y-%m-%d"):
        try:
            return datetime.strptime(raw, fmt)
        except ValueError:
            continue
    return datetime.now()


def _dats(d: Optional[str]) -> str:
    """DeliveryDate is Edm.String MaxLength 8 in the service (a CHAR8
    date), NOT Edm.DateTime -- so it goes as plain "YYYYMMDD", never as
    /Date(ms)/. Free-form text ("after puja") sends an empty string
    rather than a wrong date; the words are kept in SQL and on the slip."""
    raw = str(d or "").strip()
    if not raw:
        return ""
    t = raw.replace("/", "-").replace(".", "-")
    for f in ("%d-%m-%Y", "%d-%m-%y", "%Y-%m-%d", "%d %b %Y", "%d %b %y"):
        try:
            dt = datetime.strptime(t, f)
            if dt.year < 100:
                dt = dt.replace(year=2000 + dt.year)
            return dt.strftime("%Y%m%d")
        except ValueError:
            continue
    return ""


def _edm_date(d: Optional[str]) -> str:
    """SaudaDate is Edm.DateTime in the service (DDIC import maps DATS ->
    Edm.DateTime). OData V2 JSON REQUIRES the /Date(milliseconds)/ form --
    posting a plain "20260721" string raises exactly the 400
    CX_SY_CONVERSION_NO_DATE_TIME 'Conversion error for property
    SaudaDate' seen in GW_CLIENT. Midnight UTC of the slip date."""
    import calendar
    dt = _parse_date(d)
    ms = calendar.timegm((dt.year, dt.month, dt.day, 0, 0, 0)) * 1000
    return f"/Date({ms})/"


def _num(v, default: float = 0.0) -> float:
    """Tolerant numeric parse: OCR/typed values may carry commas,
    currency marks or units ("18,000", "Rs.7150", "200 qtl")."""
    if v is None:
        return default
    if isinstance(v, (int, float)):
        return float(v)
    import re as _re
    t = _re.sub("[\u2212\u2013\u2014\u2012\ufe63\uff0d\u2010\u2011]", "-", str(v).replace(",", ""))
    t = _re.sub(r"(?<![\d.])-\s+(?=\d)", "-", t)
    m = _re.search(r"-?\d+(?:\.\d+)?", t)
    return float(m.group()) if m else default


def _row_payload(sheet: dict, row: dict) -> dict:
    """Map one sheet row onto ZSAUDA_MASTER's ACTUAL columns (SE11:
    ZSAUDA_MASTER, 27 fields). Property names are the SEGW-cased column
    names -- nothing invented:

        SAUDA_NO   NUMC 10   key, generated by SAP (we never send it)
        GJAHR      NUMC 4    key, fiscal year
        BROKER_CODE LIFNR    supplier
        BROKER_NAME NAME1_GP name
        SAUDA_DATE  DATS     sheet date
        BASIC       CURR13.2 price basis
        CURRENCY    WAERS    INR
        NO_OF_LORRY INT2     lorries
        UNIT        ZZUNIT   'QTL' only
        AREA        ZAREA_DE_CODE  area code   (optional)
        MUKAM       ZMUKAM_DE_DESC mukam name  (optional)
        WERKS       WERKS_D  plant
        TOTALBALES  INT4     quantity in quintals
        CROP        CHAR1 / PREMIUM / REMARKS ... left to SAP defaults
    """
    # TOTALBALES is INT4 in ZSAUDA_MASTER, so a decimal quintal figure
    # (480.5) cannot be stored exactly. Round HALF-UP (predictable, not
    # Python's banker's rounding) and record the loss so the operator and
    # the audit trail can see it -- silent truncation of a quantity is
    # never acceptable.
    from decimal import Decimal, ROUND_HALF_UP
    qty = _num(row.get("quantity_qtl"))
    qty_int = int(Decimal(str(qty)).quantize(Decimal("1"),
                                             rounding=ROUND_HALF_UP))
    if abs(qty - qty_int) > 1e-9:
        row["_qty_rounded_from"] = qty
    # Types follow the DDIC-imported entity exactly:
    #   NUMC/CHAR/CUKY -> Edm.String (JSON string)
    #   CURR           -> Edm.Decimal (JSON string with decimals)
    #   INT2/INT4      -> Edm.Int16/Int32 (JSON number)
    #   DATS           -> Edm.DateTime (JSON "/Date(ms)/")
    return {
        "Gjahr":       _fiscal_year(sheet.get("date")),
        "BrokerCode":  str(row.get("broker_code") or ""),
        "BrokerName":  str(row.get("broker_name") or "")[:35],
        "SaudaDate":   _edm_date(sheet.get("date")),
        "Basic":       f"{_num(sheet.get('price_basis')):.2f}",
        "Currency":    config.SAUDA_PUSH_CURRENCY,
        "NoOfLorry":   int(_num(row.get("lorries"))),
        "Unit":        "QTL",                      # contract: only QTL
        "Totalbales":  qty_int,                    # quintals (INT4)
        # AREA column on the sheet holds a MUKAM name and is OPTIONAL --
        # both stay blank when nothing was written / matched. WERKS and
        # CROP are NOT sent at all: SAP keeps its own defaults.
        "Area":        str(row.get("area_code") or "")[:5],
        # several mukams: "BILASIPARA / TARABARI" -> "BILASIPARA/TARABARI" (SAP: 20 chars)
        "Mukam":       str(row.get("area_name") or "").replace(" / ", "/")[:20],
        # every property is Nullable="false" in the service, so send them
        # all -- an empty string where we have no value.
        "DeliveryDate": _dats(row.get("delivery_date")
                              or sheet.get("delivery_date")),
        # Premium exists only in the new service (ZSAUDA_BOOKING_SRV);
        # the old ZSAUDA_WPSRV_SRV would reject an unknown property.
        **({"Premium": f"{_num(row.get('premium') or sheet.get('premium') or 0):.2f}"}
           if config.SAUDA_PUSH_PREMIUM else {}),
    }


def _fiscal_year(d) -> str:
    """GJAHR is a key field. Indian fiscal year: April-March, labelled by
    its STARTING calendar year (e.g. 21-07-2026 -> 2026;
    15-02-2027 -> 2026)."""
    dt = _parse_date(d)
    return str(dt.year if dt.month >= 4 else dt.year - 1)


def _extract_sauda_no(resp_json: dict) -> str:
    d = resp_json.get("d") or {}
    return str(d.get("SaudaNo") or d.get("SaudaNumber")
               or d.get("SAUDA_NO") or "").lstrip("0") or ""


def ping() -> dict:
    """Is the Sauda OData service reachable, authorised and CSRF-ready?
    GET + token fetch ONLY -- never creates a sauda.

    Note: a 501 from the ENTITY SET is normal here (the service
    implements create only), so the check is done against the service
    root / $metadata, which the Gateway framework always serves.
    """
    out = {"ok": False, "url": _base_url(), "client": config.SAUDA_PUSH_CLIENT,
           "detail": ""}
    if "PASTE" in (config.SAUDA_PUSH_PASSWORD or "") \
            or not config.SAUDA_PUSH_PASSWORD:
        out["detail"] = ("SAUDA_PUSH_PASSWORD not set in .env -- the push "
                         "system needs its own password")
        return out
    try:
        s = _session()
        tok = _fetch_csrf(s)          # raises SaudaPushError with detail
        out["ok"] = bool(tok)
        out["detail"] = ("reachable, authorised, CSRF ok"
                         if tok else "no CSRF token")
    except SaudaPushError as e:
        out["detail"] = str(e)
    except Exception as e:
        out["detail"] = f"unreachable: {type(e).__name__}: {e}"
    return out


def push_sauda(sheet: dict) -> dict:
    """POST every row; returns
        {"ok": bool, "results": [{sl, broker, sauda_no | error}],
         "pushed": n, "failed": n}
    Rows without a broker code are skipped with an explicit error (the
    bot's OK-gate normally prevents this)."""
    rows = [r for r in (sheet.get("rows") or []) if isinstance(r, dict)]
    if not rows:
        return {"ok": False, "results": [],
                "pushed": 0, "failed": 0, "error": "no rows to push"}
    s = _session()
    try:
        token = _fetch_csrf(s)
    except Exception as e:
        return {"ok": False, "results": [], "pushed": 0,
                "failed": len(rows), "error": str(e)}
    url = f"{_base_url()}/{config.SAUDA_PUSH_ENTITYSET}"
    results, pushed = [], 0
    for row in rows:
        sl = row.get("sl")
        if row.get("sauda_no"):
            # created on a previous attempt -- NEVER push twice
            results.append({"sl": sl, "broker": row.get("broker_name"),
                            "sauda_no": str(row["sauda_no"])})
            pushed += 1
            continue
        if not row.get("broker_code"):
            results.append({"sl": sl, "broker": row.get("broker_name"),
                            "error": "no broker code (not in master)"})
            continue
        body = _row_payload(sheet, row)
        try:
            r = s.post(url, params=_client_param(), json=body, timeout=60,
                       headers={"X-CSRF-Token": token,
                                "Content-Type": "application/json"})
            if r.status_code == 403:          # stale token: refresh once
                token = _fetch_csrf(s)
                r = s.post(url, params=_client_param(), json=body,
                           timeout=60,
                           headers={"X-CSRF-Token": token,
                                    "Content-Type": "application/json"})
            if r.status_code in (200, 201):
                no = _extract_sauda_no(r.json())
                if no:
                    row["sauda_no"] = no
                    results.append({"sl": sl,
                                    "broker": row.get("broker_name"),
                                    "sauda_no": no})
                    pushed += 1
                else:
                    results.append({"sl": sl,
                                    "broker": row.get("broker_name"),
                                    "error": "created but no SaudaNo in "
                                             "response"})
            else:
                msg = ""
                try:
                    msg = (((r.json().get("error") or {}).get("message")
                            or {}).get("value") or "")
                except Exception:
                    msg = r.text[:200]
                results.append({"sl": sl, "broker": row.get("broker_name"),
                                "error": f"HTTP {r.status_code}: {msg}"})
        except Exception as e:
            results.append({"sl": sl, "broker": row.get("broker_name"),
                            "error": str(e)})
    failed = len(results) - pushed
    return {"ok": failed == 0 and pushed > 0, "results": results,
            "pushed": pushed, "failed": failed}


def push_one(sauda: dict) -> dict:
    """Push ONE sauda from a broker message. Wraps the proven multi-row pusher so the CSRF
    handling, retry-safety, type mapping and diagnostics are identical.
    Returns {ok, sauda_no, error}."""
    sheet = {"price_basis": sauda.get("price"),
             "date": sauda.get("date"),
             "rows": [{"sl": 1,
                       "broker_code": sauda.get("broker_code"),
                       "broker_name": sauda.get("broker_name"),
                       "lorries": sauda.get("lorries"),
                       "quantity_qtl": sauda.get("qty_qtl"),
                       "area_code": sauda.get("area_code"),
                       "area_name": sauda.get("mukam"),
                       "delivery_date": sauda.get("delivery_date"),
                       "premium": sauda.get("premium")}]}
    out = push_sauda(sheet)
    res = (out.get("results") or [{}])[0]
    return {"ok": bool(out.get("ok") and res.get("sauda_no")),
            "sauda_no": res.get("sauda_no"),
            "error": res.get("error") or out.get("error") or ""}



def list_saudas(d_from, d_to) -> list | None:
    """Saudas in SAP (ZSAUDA_MASTER via SaudaSet) with SaudaDate in the
    period -- also those created in SAP itself (ZMM_SAUDA), not only via
    WhatsApp. None when SAP cannot answer (or the read is not built yet),
    so the report falls back to what SaudaSetu stored."""
    import config as _c
    base = (_c.SAUDA_PUSH_BASE_URL or "").rstrip("/")
    if not base:
        return None
    flt = (f"SaudaDate ge datetime'{d_from}T00:00:00' and "
           f"SaudaDate le datetime'{d_to}T00:00:00'")
    params = {"$filter": flt, "$format": "json"}
    if _c.SAUDA_PUSH_CLIENT:
        params["sap-client"] = _c.SAUDA_PUSH_CLIENT
    try:
        s = _session()
        r = s.get(f"{base}/{_c.SAUDA_PUSH_ENTITYSET}", params=params, timeout=60)
        if r.status_code != 200:
            print(f"[report] SAP sauda list: HTTP {r.status_code} (read not available)")
            return None
        d = r.json().get("d", {})
        return d.get("results", []) if isinstance(d, dict) else list(d or [])
    except Exception as e:
        print(f"[report] SAP sauda list failed: {e}")
        return None
