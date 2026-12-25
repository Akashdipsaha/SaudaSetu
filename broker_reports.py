"""Broker reports from SAP, live: pending POs and daily arrivals.

OData V2 services (built in SEGW):
  ZPENDING_PO_SRV  / PendingPOSet   filter Brokercode (+ Purchaseorderdate)
  ZDAILY_ARRIVAL_SRV / ArrivalSet   filter Broker + Gatedate (<= 92 days)

Everything here is READ-ONLY. The broker code always comes from the
Brokers sheet (contacts.broker_account), never from the message text.
"""
from __future__ import annotations

import base64
import threading
import time
from datetime import date, datetime, timedelta

import config

ARRIVAL_MAX_WINDOW = 92          # days per SAP call (the service's own limit)
ARRIVAL_MAX_RANGE = 366          # longest range a broker may ask for
_CACHE_SECONDS = 90              # same question again within 90 s -> reuse

_cache: dict = {}
_locks: dict = {}
_glock = threading.Lock()


class ReportError(Exception):
    """A failure the broker should hear about in one short line."""

    def __init__(self, short: str, detail: str = "", status: int = 0):
        super().__init__(detail or short)
        self.short = short
        self.detail = detail or short
        self.status = status


def _sap_message(r) -> str:
    """The human text inside an OData V2 error body (JSON or XML)."""
    try:
        j = r.json()
        return str(j["error"]["message"]["value"])
    except Exception:
        pass
    import re
    m = re.search(r"<message[^>]*>(.*?)</message>", r.text or "", re.S)
    return (m.group(1).strip() if m else (r.text or "").strip())[:300]


# ---------------------------------------------------------------- SAP ----
def _session():
    import requests
    try:
        import urllib3
        urllib3.disable_warnings()
    except Exception:
        pass
    import sap_http
    s = sap_http.session()                    # SAP legacy-TLS safe
    s.trust_env = False                       # never go through a proxy
    s.proxies = {"http": None, "https": None}
    s.auth = (config.BROKER_REPORTS_USER, config.BROKER_REPORTS_PASSWORD)
    s.verify = str(config.SAP_ODATA_VERIFY_SSL).lower() in ("1", "true", "yes")
    s.headers.update({"Accept": "application/json"})
    return s


def _get(service: str, entity: str, flt: str, timeout: int = 150) -> list:
    """GET <root>/<service>/<entity>?$filter=...  -> list of result dicts."""
    import requests
    root = (config.BROKER_REPORTS_ODATA_ROOT or "").rstrip("/")
    if not root:
        raise ReportError("⚠ Reports not set up.",
                          "BROKER_REPORTS_ODATA_ROOT is empty")
    url = f"{root}/{service}/{entity}"
    params = {"$filter": flt, "$format": "json"}
    if config.BROKER_REPORTS_CLIENT:
        params["sap-client"] = config.BROKER_REPORTS_CLIENT
    last = None
    for attempt in range(3):                  # 2 retries on network / 5xx
        try:
            r = _session().get(url, params=params, timeout=timeout)
        except requests.exceptions.Timeout:
            # no retry: a second 150 s wait helps nobody
            raise ReportError("⚠ SAP is slow right now. Try again in a few minutes.",
                              f"timeout after {timeout}s: {url}")
        except requests.exceptions.RequestException as e:
            last = ReportError("⚠ SAP not reachable. Try again later.",
                               f"{type(e).__name__}: {e}")
        else:
            if r.status_code == 200:
                try:
                    d = r.json().get("d", {})
                except ValueError:
                    raise ReportError("⚠ SAP sent an unreadable answer.",
                                      r.text[:300])
                return d.get("results", d if isinstance(d, list) else [])
            body = f"{_sap_message(r)} | {url} | {flt}"
            if r.status_code in (401, 403):
                raise ReportError("⚠ The report could not be fetched from SAP right now. Our team has been informed -- please try again later.",
                                  f"HTTP {r.status_code} (user "
                                  f"{config.BROKER_REPORTS_USER}): {body}")
            if r.status_code == 404:
                raise ReportError("⚠ Report service not found in SAP.",
                                  f"HTTP 404 {url}: {body}")
            if r.status_code < 500:
                raise ReportError("⚠ SAP refused the request.",
                                  f"HTTP {r.status_code}: {body}",
                                  status=r.status_code)
            last = ReportError("⚠ SAP error. Try again later.",
                               f"HTTP {r.status_code}: {body}")
        time.sleep(2 * (attempt + 1))
    raise last


def _code10(code: str) -> str:
    c = "".join(ch for ch in str(code or "") if ch.isdigit())
    return c.zfill(10) if c else ""


def _edm(d: date) -> str:
    return f"datetime'{d:%Y-%m-%d}T00:00:00'"


def odate(v) -> date | None:
    """OData V2 '/Date(1727136000000)/' -> date."""
    if v in (None, ""):
        return None
    if isinstance(v, date):
        return v
    s = str(v)
    if "/Date(" in s:
        try:
            ms = int(s.split("/Date(")[1].split(")")[0].split("+")[0].split("-")[0])
            return (datetime(1970, 1, 1) + timedelta(milliseconds=ms)).date()
        except (ValueError, IndexError):
            return None
    for f in ("%Y-%m-%d", "%Y%m%d", "%d-%m-%Y", "%d.%m.%Y"):
        try:
            return datetime.strptime(s[:10], f).date()
        except ValueError:
            pass
    return None


def _locked(key: str):
    with _glock:
        return _locks.setdefault(key, threading.Lock())


def _cached(key: tuple, fn):
    """One SAP call per identical question at a time; reuse for 90 s."""
    now = time.time()
    hit = _cache.get(key)
    if hit and now - hit[0] < _CACHE_SECONDS:
        return hit[1]
    with _locked(repr(key)):
        hit = _cache.get(key)
        if hit and time.time() - hit[0] < _CACHE_SECONDS:
            return hit[1]
        val = fn()
        _cache[key] = (time.time(), val)
        if len(_cache) > 300:                     # keep memory flat
            for k in sorted(_cache, key=lambda k: _cache[k][0])[:100]:
                _cache.pop(k, None)
        return val


# ------------------------------------------------------------ pending ----
def pending(code: str, d_from: date | None = None,
            d_to: date | None = None) -> list:
    c = _code10(code)
    if not c:
        raise ReportError("⚠ Your SAP code is not set. Contact purchase desk.")
    flt = f"Brokercode eq '{c}'"
    if d_from:
        flt += f" and Purchaseorderdate ge {_edm(d_from)}"
    if d_to:
        flt += f" and Purchaseorderdate le {_edm(d_to)}"
    return _cached(("pending", c, d_from, d_to),
                   lambda: _get(config.PENDING_PO_SERVICE, "PendingPOSet", flt))


# ------------------------------------------------------------ arrival ----
_range_ok = {"arrival": True}      # learnt once: does SAP take ge/le on Gatedate?


def _arrival_window(c: str, a: date, b: date) -> list:
    """Arrivals in [a, b]. One call with ge/le. If SAP refuses the range
    form (400), fall back to one call per day ('eq' works everywhere) for
    windows up to 31 days, and remember that for the next requests."""
    if _range_ok["arrival"]:
        flt = (f"Broker eq '{c}' and Gatedate ge {_edm(a)}"
               f" and Gatedate le {_edm(b)}")
        try:
            return _get(config.ARRIVAL_SERVICE, "ArrivalSet", flt)
        except ReportError as e:
            if e.status != 400:
                raise
            print(f"[broker-report] SAP refused the date range "
                  f"({e.detail}); switching to one call per day")
            _range_ok["arrival"] = False
    days = (b - a).days + 1
    if days > 31:
        raise ReportError("⚠ SAP accepts max 31 days here. Ask a shorter range.",
                          f"per-day mode, asked {days} days", status=400)
    out = []
    for i in range(days):
        d = a + timedelta(days=i)
        out += _get(config.ARRIVAL_SERVICE, "ArrivalSet",
                    f"Broker eq '{c}' and Gatedate eq {_edm(d)}")
    return out


def arrivals(code: str, d_from: date, d_to: date) -> list:
    """All arrivals in [d_from, d_to]; long ranges in 92-day windows."""
    c = _code10(code)
    if not c:
        raise ReportError("⚠ Your SAP code is not set. Contact purchase desk.")
    if d_from > d_to:
        d_from, d_to = d_to, d_from
    if (d_to - d_from).days + 1 > ARRIVAL_MAX_RANGE:
        raise ReportError("⚠ Longest range is 1 year.")

    def run():
        out, seen = [], set()
        a = d_from
        while a <= d_to:
            b = min(d_to, a + timedelta(days=ARRIVAL_MAX_WINDOW - 1))
            for r in _arrival_window(c, a, b):
                # never trust the window blindly: a row outside the asked
                # dates (or without a gate date) is not part of the answer
                gd = odate(r.get("Gatedate"))
                if gd is None or not (d_from <= gd <= d_to):
                    continue
                k = (r.get("Zgpno"), r.get("Subgr"), r.get("Item"))
                if k not in seen:
                    seen.add(k)
                    out.append(r)
            a = b + timedelta(days=1)
        return out
    return _cached(("arrival", c, d_from, d_to), run)


def latest_arrivals(code: str, days: int | None = None) -> tuple[list, date, date]:
    """'arrival' with no date: the latest N days that HAD arrivals.

    Looks back 30 days first, then 92, then a year. Returns the rows of the
    latest N arrival days and the period they cover. Empty -> ([], a, b).
    """
    n = days or config.ARRIVAL_LATEST_DAYS
    today = date.today()
    for back in (30, 92, 365):
        a = today - timedelta(days=back - 1)
        rows = arrivals(code, a, today)
        days_with = sorted({odate(r.get("Gatedate")) for r in rows} - {None},
                           reverse=True)
        if days_with:
            keep = set(days_with[:n])
            sel = [r for r in rows if odate(r.get("Gatedate")) in keep]
            return sel, min(keep), max(keep)
    return [], today - timedelta(days=364), today


def latest_arrivals_multi(codes: list[str], days: int | None = None
                          ) -> tuple[dict, date, date]:
    """'arrival' with no date for SEVERAL brokers (one number, many firms):
    the latest N days on which ANY of them had arrivals, so every broker's
    section covers the SAME period. -> ({code: rows}, a, b)."""
    n = days or config.ARRIVAL_LATEST_DAYS
    today = date.today()
    for back in (30, 92, 365):
        a = today - timedelta(days=back - 1)
        per = {c: arrivals(c, a, today) for c in codes}
        days_with = sorted({odate(r.get("Gatedate")) for rs in per.values()
                            for r in rs} - {None}, reverse=True)
        if days_with:
            keep = set(days_with[:n])
            return ({c: [r for r in rs if odate(r.get("Gatedate")) in keep]
                     for c, rs in per.items()}, min(keep), max(keep))
    return {c: [] for c in codes}, today - timedelta(days=364), today


def mrs(code: str, d_from: date, d_to: date) -> list:
    """MR lines of one broker SETTLED in [d_from, d_to] (92-day calls) --
    the same MRs the mill's MR print gives for those settlement dates."""
    c = _code10(code)
    if not c:
        raise ReportError("⚠ Your SAP code is not set. Contact purchase desk.")
    if d_from > d_to:
        d_from, d_to = d_to, d_from
    if (d_to - d_from).days + 1 > ARRIVAL_MAX_RANGE:
        raise ReportError("⚠ Longest range is 1 year.")

    def run():
        out, seen = [], set()
        a = d_from
        while a <= d_to:
            b = min(d_to, a + timedelta(days=ARRIVAL_MAX_WINDOW - 1))
            flt = f"Broker eq '{c}' and Settldate ge {_edm(a)} and Settldate le {_edm(b)}"
            for r in _get(config.MR_SERVICE, config.MR_ENTITYSET, flt):
                md = odate(r.get("Settldate"))           # settled in the range only
                if md is None or not (d_from <= md <= d_to):
                    continue
                k = (r.get("Mrno"), r.get("Item"))
                if k not in seen:
                    seen.add(k)
                    out.append(r)
            a = b + timedelta(days=1)
        return out
    return _cached(("mr", c, d_from, d_to), run)




PENDMR_MAX_DAYS = 366


def mr_pending(code: str | None = None, d_from: date | None = None,
               d_to: date | None = None) -> list:
    """PENDING MR SETTLEMENT: MRs made but not settled yet, one line per MR.
    code = one broker; None = ALL brokers.
    Dates = GATEPASS dates (the day the lorry came in) -- SAP selects the
    gate entries of those days and their MRs, exactly as ZMM_MR_REG_MILL
    "Pending MR Settlement"; each line's gatepass date is checked again
    here. No dates = everything pending (SAP: the last 365 days)."""
    if d_from and d_to and d_from > d_to:
        d_from, d_to = d_to, d_from
    if d_from and (date.today() - d_from).days > PENDMR_MAX_DAYS - 1:
        raise ReportError("⚠ Gatepass dates: the longest range back is 1 year.")
    flt = "Settled eq ''"
    if code:
        c = str(code).strip()
        c = c.zfill(10) if c.isdigit() else c
        flt += f" and Broker eq '{c}'"
    # SAP selects by GATEPASS date (as ZMM_MR_REG_MILL "Pending MR Settlement")
    if d_from:
        flt += f" and Gatedate ge {_edm(d_from)}"
    if d_to:
        flt += f" and Gatedate le {_edm(d_to)}"

    def run():
        out, seen = [], set()
        for r in _get(config.MR_SERVICE, config.MR_ENTITYSET, flt):
            k = r.get("Mrno")
            if k in seen:
                continue
            # belt and braces: an MR SAP sent back that IS settled is dropped
            if str(r.get("Settled") or "").upper() == "X":
                continue
            if d_from or d_to:
                gd = odate(r.get("Gatedate")) or odate(r.get("Mrdate"))
                if gd is None or (d_from and gd < d_from) or (d_to and gd > d_to):
                    continue                          # gatepass outside the dates
            seen.add(k)
            out.append(r)
        out.sort(key=lambda r: (odate(r.get("Gatedate")) or odate(r.get("Mrdate")) or date.min,
                                str(r.get("Mrno"))))
        return out
    return _cached(("mr_pending", code or "*", d_from, d_to), run)


MR_ALL_MAX_DAYS = 31


def mrs_all(d_from: date, d_to: date) -> list:
    """MR lines of ALL brokers settled in [d_from, d_to] (7-day calls) --
    for Heads / Management: the whole day's settled MRs, any broker."""
    if d_from > d_to:
        d_from, d_to = d_to, d_from
    if (d_to - d_from).days + 1 > MR_ALL_MAX_DAYS:
        raise ReportError(f"⚠ For all brokers the longest range is {MR_ALL_MAX_DAYS} days.")

    def run():
        out, seen = [], set()
        a = d_from
        while a <= d_to:
            b = min(d_to, a + timedelta(days=6))
            flt = f"Settldate ge {_edm(a)} and Settldate le {_edm(b)}"
            for r in _get(config.MR_SERVICE, config.MR_ENTITYSET, flt):
                md = odate(r.get("Settldate"))
                if md is None or not (d_from <= md <= d_to):
                    continue
                k = (r.get("Mrno"), r.get("Item"))
                if k not in seen:
                    seen.add(k)
                    out.append(r)
            a = b + timedelta(days=1)
        return out
    return _cached(("mr_all", d_from, d_to), run)

def b64(path) -> str:
    return base64.b64encode(open(path, "rb").read()).decode()


def prune(folder, days: int = 7) -> None:
    """Delete generated PDFs older than `days` (they are re-made on demand)."""
    try:
        cut = time.time() - days * 86400
        for f in folder.rglob("*.pdf"):
            if f.stat().st_mtime < cut:
                f.unlink()
        for d in folder.iterdir():
            if d.is_dir() and not any(d.iterdir()):
                d.rmdir()
    except Exception:
        pass
