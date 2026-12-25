"""SaudaSetu local service: broker-message parsing + master matching + SAP OData push.
Same shape as PC1's service so the bot code stays familiar:

    POST /extract     {image_b64}          -> {ok, summary}
    POST /match       {kind, text}         -> {match, score, status}
    GET  /health
"""
from __future__ import annotations
import base64, json, os, re, time

from flask import Flask, jsonify, request

import config, mapper, report_gen, sauda_push
from datetime import datetime, timedelta

app = Flask(__name__)
report_gen.ensure_files()          # auto-create report.txt + folders


@app.get("/alive")
def alive_ep():
    """Instant 'the service is up' -- no SAP, no SQL (used by the launcher)."""
    return jsonify({"ok": True, "service": "sauda"})


@app.get("/sql/status")
def sql_status_ep():
    """Is everything in SQL? waiting = records kept only locally for now."""
    import sauda_store
    pr = sauda_store.probe(force=True)         # a real connection test
    st = report_gen.sync_local_to_sql()
    try:
        import sap_flag_sync
        _sf = sap_flag_sync.status()
    except Exception:
        _sf = {}
    return jsonify({"ok": True, "sql_reachable": pr["ok"], "sql_error": pr["error"],
                    "sap_flags": _sf,
                    "sql_saudas": pr["saudas"], "last_error": sauda_store.LAST_ERROR,
                    "server": f"{config.SAUDA_DB_SERVER},{config.SAUDA_DB_PORT}",
                    "database": config.SAUDA_DB_NAME, "waiting": st["waiting"],
                    "copied_now": st["pushed"], "last_all_in_sql": report_gen._SYNC_STATE["last_ok"],
                    "neon": _neon_status(pr["ok"])})


def _neon_status(sql_ok: bool) -> dict:
    """The Neon standby, for 'status'. Copies back first when SQL is up."""
    try:
        import neon_standby
        import sauda_store
        if not neon_standby.configured():
            return {"configured": False, "setting": neon_standby.setting_text()}
        if sql_ok:
            neon_standby.sync_to_sql(sauda_store)
        d = neon_standby.status()
        d["queued_here"] = neon_standby.waiting_here()
        return d
    except Exception as e:
        return {"configured": True, "reachable": False, "error": f"{type(e).__name__}: {str(e)[:200]}"}


@app.get("/health")
def health():
    v, a = mapper._load_vendors(), mapper._load_areas()
    return jsonify({"ok": True, "service": "sauda",
                    "vendors": len(v), "areas": len(a),
                    "vendor_source": mapper.MASTER_SOURCE["vendors"],
                    "area_source": mapper.MASTER_SOURCE["areas"],
                    "masters_url": config.SAP_ODATA_BASE_URL,
                    "masters_client": config.SAP_ODATA_CLIENT,
                    "push_url": config.SAUDA_PUSH_BASE_URL,
                    "push_client": config.SAUDA_PUSH_CLIENT,
                    "push_premium": config.SAUDA_PUSH_PREMIUM,
                    "sap_target": config.SAP_TARGET,
                    "sap_resolved": config.SAP_RESOLVED,
                    "template": __import__("sauda_parser").TEMPLATE})


@app.get("/contacts/whois")
def contacts_whois():
    """Identify a sender: role + name + broker link. The bot asks this on
    every message (cached its side) to decide what the sender may do."""
    import contacts
    return jsonify({"ok": True,
                    **contacts.who_is(request.args.get("id") or "")})


@app.get("/saudas/by_broker")
def saudas_by_broker():
    """A broker's OWN saudas, newest first -- for `slip` / `prev`."""
    import sauda_store
    code = (request.args.get("code") or "").strip()
    name = (request.args.get("name") or "").strip()
    rows = sauda_store.saudas_for_broker(code, name,
                                         int(request.args.get("limit") or 20))
    if rows is None:                          # SQL down -> today's local file
        rows = [x for x in report_gen.load_saudas()
                if (code and str(x.get("broker_code") or "").lstrip("0") == code.lstrip("0"))
                or (name and str(x.get("broker_name") or "").upper() == name.upper())]
        rows.sort(key=lambda x: (str(x.get("created_at") or ""),
                                 str(x.get("sauda_no") or "")), reverse=True)
    return jsonify({"ok": True, "saudas": rows})


@app.post("/audit/log")
def audit_log():
    """One row per action, from the bot: who (id/name/role), what (kind),
    about which sauda, outcome, duration, and any detail. This is what the
    Audit app displays."""
    b = request.get_json(force=True) or {}
    kind = str(b.pop("kind", "") or "event")[:40]
    report_gen.log_event(kind, b)
    return jsonify({"ok": True})


@app.post("/report/generate")
def report_generate():
    """Build the report for one day (?date=YYYY-MM-DD) or a range
    (date + date_to); returns it base64 with stats for the caption."""
    body = request.get_json(force=True) or {}
    try:
        out = report_gen.generate_pdf_b64(body.get("date") or None,
                                          body.get("date_to") or None)
        report_gen.log_event("report_generated",
                             {"by": body.get("by") or "",
                              "actor_name": body.get("by_name") or "",
                              "actor_role": body.get("role") or "",
                              "stats": out["stats"]})
        return jsonify(out)
    except Exception as e:
        return jsonify({"ok": False, "error": str(e)}), 500


# ------------------------------------------------ broker reports (live SAP) --
def _vendor_code_from_master(name: str) -> str:
    """SAP vendor number for a Brokers-sheet name, from the vendor master
    (the same OData the sauda parser uses). Only a CERTAIN match counts:
    a wrong code would show one broker another broker's POs."""
    try:
        if not mapper._load_vendors():
            return None                       # master not reachable / empty
        m = mapper.match_broker(name) or {}
    except Exception as e:
        print(f"[broker-report] vendor master lookup failed: {e}")
        return None
    row = m.get("match") or {}
    if (row.get("code") and m.get("status") == "accepted"
            and not m.get("ambiguous") and int(m.get("score") or 0) >= 95):
        return str(row["code"])
    return ""


def _master_by_code() -> dict:
    """{code without leading zeros: SAP name} -- {} when no master."""
    try:
        return {str(v.get("code") or "").lstrip("0"): str(v.get("name") or "")
                for v in (mapper._load_vendors() or []) if v.get("code")}
    except Exception as e:
        print(f"[broker-report] vendor master not available: {e}")
        return {}


def _names_close(a: str, b: str) -> bool:
    try:
        from rapidfuzz import fuzz
        return fuzz.token_set_ratio(mapper._normalise(a), mapper._normalise(b)) >= 60
    except Exception:
        return True                       # cannot judge -> do not block


def _resolve_firm(f: dict) -> dict:
    """{name, code} -> {ok, name, vendor_code, code_source}
                    or {ok: False, reason, name, code, why}.

    The Broker Code in the sheet IS the SAP vendor number and is used as
    it is. Two checks guard against a typo in it, because a wrong but
    EXISTING code would show one broker another broker's POs:
      * the code must exist in the SAP vendor master (when it is loaded);
      * SAP's name for that code must resemble the sheet's Broker Name.
    A row with no code falls back to the old name lookup in the master."""
    name = str(f.get("name") or "").strip()
    code = str(f.get("code") or f.get("vendor_code") or "").strip().lstrip("0")
    if code:
        m = _master_by_code()
        if m:
            if code not in m:
                return {"ok": False, "reason": "code_not_in_sap", "name": name,
                        "code": code,
                        "why": f"{name or code}: code {code} is not in the SAP "
                               f"vendor master -- check the Broker Code"}
            if name and not name.startswith("Broker ") and m[code] \
                    and not _names_close(name, m[code]):
                return {"ok": False, "reason": "code_name_mismatch", "name": name,
                        "code": code, "sap_name": m[code],
                        "why": f"{name}: code {code} belongs to '{m[code]}' in "
                               f"SAP -- check the Broker Code"}
            name = name or m[code]
        return {"ok": True, "name": name or f"Broker {code}",
                "vendor_code": code, "code_source": "sheet"}
    if not name:
        return {"ok": False, "reason": "not_broker", "name": "", "code": "",
                "why": "no broker name or code"}
    c = _vendor_code_from_master(name)
    if c is None:
        return {"ok": False, "reason": "master_down", "name": name, "code": "",
                "why": f"{name}: SAP vendor master not reachable"}
    if c:
        return {"ok": True, "name": name, "vendor_code": c,
                "code_source": "sap_vendor_master"}
    return {"ok": False, "reason": "no_code_anywhere", "name": name, "code": "",
            "why": f"{name}: not found in SAP vendor master -- add its Broker "
                   f"Code in the Brokers sheet"}


def _with_code(acct: dict) -> dict:
    """One looked-up broker (Head menu) -> resolved, or the reason."""
    if not acct.get("name") and not acct.get("code") and not acct.get("vendor_code"):
        return acct
    if acct.get("reason") in ("not_broker", "no_match", "ambiguous"):
        return acct
    r = _resolve_firm(acct)
    if r.get("ok"):
        return r
    if r["reason"] in ("code_not_in_sap", "code_name_mismatch"):
        return {**r, "reason": "no_code_anywhere", "detail": r["why"]}
    return r


def _head_lookup(q: str) -> dict:
    """A Head / Viewer names a broker: Brokers sheet (by name or code, any
    Send Slip), then the SAP vendor master (by code, or a CERTAIN name
    match) for a broker who is not in the sheet at all."""
    import contacts
    acct = contacts.find_broker(q)
    if acct.get("reason") != "no_match":
        return _with_code(acct)
    qd = q.replace(" ", "")
    vend = mapper._load_vendors() or []
    if re.fullmatch(r"\d{3,10}", qd):
        want = qd.lstrip("0")
        for v in vend:
            if str(v.get("code") or "").lstrip("0") == want:
                return {"ok": True, "name": v.get("name") or want,
                        "vendor_code": str(v["code"]), "code_source": "sap_vendor_master"}
        return acct
    try:
        m = mapper.match_broker(q) or {}
        row = m.get("match") or {}
        if (row.get("code") and m.get("status") == "accepted"
                and not m.get("ambiguous") and int(m.get("score") or 0) >= 90):
            return {"ok": True, "name": row.get("name") or q,
                    "vendor_code": str(row["code"]), "code_source": "sap_vendor_master"}
    except Exception as e:
        print(f"[broker-report] SAP name lookup failed: {e}")
    return acct


@app.get("/broker/resolve")
def broker_resolve_ep():
    """A Head/Viewer typed a broker name in the menu: who is it (SAP)?"""
    mapper.maybe_refresh()
    q = (request.args.get("q") or "").strip()
    return jsonify(_head_lookup(q))


@app.get("/broker/schedule")
def broker_schedule_ep():
    """For the bot's daily arrival job: when, and to whom.

    ONE entry per PERSON (phone number), with every broker firm that
    number belongs to -- so a number shared by three firms gets ONE
    combined report, and a broker with three numbers gets it on each."""
    t = config.ARRIVAL_SCHEDULE
    on = bool(re.fullmatch(r"\d{1,2}:\d{2}", t))
    rows = _people() if on else []
    return jsonify({"ok": True, "enabled": on, "time": t if on else "none",
                    "gap_sec": config.ARRIVAL_SEND_GAP_SEC, "brokers": rows})


def _people() -> list:
    """ONE entry per PERSON (phone number) with every broker firm of that
    number -- for the 3 pm arrival job and MR LIVE."""
    import contacts
    out: dict = {}
    if True:
        for b in contacts.brokers():
            if not b.get("send", True):
                continue
            firms = ([{"code": c, "name": contacts.firm_name(c, b["name"] if i == 0 else "")}
                      for i, c in enumerate(b["codes"])]
                     if b["codes"] else ([{"code": "", "name": b["name"]}] if b["name"] else []))
            if not firms:
                continue
            for rcp in contacts._recipients([b]):
                k = rcp["phone"][-10:] if rcp["phone"] else rcp["lid"]
                e = out.setdefault(k, {"phone": rcp["phone"], "lid": rcp["lid"],
                                       "firms": []})
                for f in firms:
                    if not any((f["code"] and f["code"] == x["code"])
                               or (not f["code"] and f["name"] == x["name"])
                               for x in e["firms"]):
                        e["firms"].append(f)
    return [{"name": " / ".join(f["name"] for f in e["firms"]), **e}
            for e in out.values()]



# =================================================================== MR LIVE
# When an MR is settled, its Performa Report goes to the broker by itself.
# The bot calls /mr/live/run every MR_LIVE_EVERY_MIN minutes in working
# hours; each newly settled MR is sent ONCE to each number of its broker
# (remembered in mr_live.json, survives restarts), and /mr/live/ack marks
# what really went out -- a failed send is simply tried again next hour.
_MR_LIVE_FILE = config.DATA_DIR / "mr_live.json"
_mr_live_lock = __import__("threading").Lock()


def _mr_live_load() -> dict:
    try:
        d = json.loads(_MR_LIVE_FILE.read_text(encoding="utf-8"))
        return d if isinstance(d, dict) else {}
    except Exception:
        return {}


def _mr_live_save(d: dict) -> None:
    # sent keys: keep 45 days; day logs: keep 10 days -- the file stays small
    cut = (datetime.now() - timedelta(days=45)).strftime("%Y-%m-%d")
    d["sent"] = {k: v for k, v in (d.get("sent") or {}).items() if str(v)[:10] >= cut}
    logs = d.get("days") or {}
    for k in sorted(logs)[:-10]:
        logs.pop(k, None)
    d["days"] = logs
    tmp = _MR_LIVE_FILE.with_suffix(".tmp")
    tmp.parent.mkdir(parents=True, exist_ok=True)
    tmp.write_text(json.dumps(d, ensure_ascii=False, indent=1), encoding="utf-8")
    tmp.replace(_MR_LIVE_FILE)


def _in_live_hours(now=None) -> bool:
    now = now or datetime.now()
    hhmm = now.strftime("%H:%M")
    return config.MR_LIVE_FROM <= hhmm < config.MR_LIVE_TO


@app.get("/mr/live/config")
def mr_live_config_ep():
    return jsonify({"ok": True, "enabled": config.MR_LIVE,
                    "every_min": config.MR_LIVE_EVERY_MIN,
                    "from": config.MR_LIVE_FROM, "to": config.MR_LIVE_TO,
                    "gap_sec": config.ARRIVAL_SEND_GAP_SEC})


@app.post("/mr/live/run")
def mr_live_run_ep():
    """Newly settled MRs per person, as ready-to-send Performa PDFs."""
    import broker_reports as br
    import mr_report
    import uuid
    if not config.MR_LIVE:
        return jsonify({"ok": True, "enabled": False, "jobs": []})
    if not (request.get_json(silent=True) or {}).get("force") and not _in_live_hours():
        return jsonify({"ok": True, "enabled": True, "off_hours": True, "jobs": []})
    today = datetime.now().date()
    with _mr_live_lock:
        st = _mr_live_load()
    first_run = not st
    sent = st.get("sent") or {}
    # the last 3 days: an MR settled after the evening run, or while the PC
    # was off for a day, still goes out (never on the very first run -- no
    # flood on day one). Each MR goes to each number only once.
    d_from = today if first_run else today - timedelta(days=2)
    base_dir = config.DATA_DIR / "broker_reports"
    br.prune(base_dir)
    jobs, problems, sap_down = [], [], 0
    cache: dict = {}
    # ONE SAP call for all brokers (not one per broker): the rows are then
    # shared out by the Broker code -- light on SAP even every hour
    try:
        _all_rows = br.mrs_all(d_from, today)
        for x in _all_rows:
            cache.setdefault(str(x.get("Broker") or "").lstrip("0"), []).append(x)
        _all_ok = True
    except br.ReportError as e:
        _all_ok = False
        problems.append(f"SAP: {str(e).lstrip('⚠ ')}")
    for person in _people():
        pkey = person["phone"][-10:] if person.get("phone") else person.get("lid", "")
        new_rows, firm_groups = [], []
        for f in person["firms"]:
            r = _resolve_firm(f)
            if not r.get("ok"):
                if r.get("reason") != "master_down":
                    problems.append(r.get("why") or f.get("name") or "?")
                continue
            code = r["vendor_code"]
            if not _all_ok:
                sap_down += 1
                continue
            rows = cache.get(str(code).lstrip("0"), [])
            fresh = [x for x in rows
                     if f"{x.get('Mrno')}|{pkey}" not in sent]
            if fresh:
                new_rows += fresh
                firm_groups.append({"name": r["name"], "code": code, "rows": fresh})
        if not new_rows:
            continue
        mrnos = sorted({str(x.get("Mrno")) for x in new_rows})
        out_dir = base_dir / f"live_{uuid.uuid4().hex[:12]}"
        try:
            name = " / ".join(g["name"] for g in firm_groups)
            path, stt = mr_report.build_mr_pdf(new_rows, name, d_from, today, out_dir,
                                               groups=firm_groups if len(firm_groups) > 1 else None)
        except Exception as e:
            problems.append(f"{person.get('name')}: PDF not made ({e})")
            continue
        units = " · ".join(f"{v:,.0f} {u}" for u, v in stt["units"])
        caption = (f"🧾 Performa Report · {len(mrnos)} MR{'s' if len(mrnos) != 1 else ''} just settled"
                   f"\n{', '.join(mrnos)} · {units} · Net Rs {stt['net']:,.2f}")
        jobs.append({"phone": person.get("phone", ""), "lid": person.get("lid", ""),
                     "name": person.get("name", ""), "keys": [f"{m}|{pkey}" for m in mrnos],
                     "mrs": mrnos, "filename": path.name, "pdf_b64": br.b64(path),
                     "codes": [str(g["code"]) for g in firm_groups],
                     "caption": caption})
    if not _all_ok:                                # SAP not answering: next hour
        return jsonify({"ok": False, "reason": "sap", "jobs": [],
                        "message": "SAP not reachable for the MR check", "problems": problems[:10]})
    return jsonify({"ok": True, "enabled": True, "jobs": jobs, "problems": problems[:20],
                    "gap_sec": config.ARRIVAL_SEND_GAP_SEC})


@app.post("/mr/live/ack")
def mr_live_ack_ep():
    """The bot reports what really went out (and what failed)."""
    body = request.get_json(silent=True) or {}
    now = datetime.now()
    day = now.strftime("%Y-%m-%d")
    with _mr_live_lock:
        st = _mr_live_load()
        sent = st.setdefault("sent", {})
        log = st.setdefault("days", {}).setdefault(day, {"sent": [], "failed": []})
        for k in body.get("keys") or []:
            sent[str(k)] = now.strftime("%Y-%m-%d %H:%M")
        if body.get("keys"):
            log["sent"].append({"name": body.get("name", ""), "mrs": body.get("mrs") or [],
                                "at": now.strftime("%H:%M")})
        if body.get("failed"):
            log["failed"].append({"name": body.get("name", ""), "mrs": body.get("mrs") or [],
                                  "why": str(body.get("failed"))[:80]})
        _mr_live_save(st)
    report_gen.log_event("mr_live_sent" if body.get("keys") else "mr_live_failed",
                         {"name": body.get("name"), "mrs": body.get("mrs"), "auto": True,
                          "codes": body.get("codes") or [], "why": body.get("failed")})
    return jsonify({"ok": True})


@app.post("/mr/live/summary")
def mr_live_summary_ep():
    """The day's summary for the Heads -- once a day, after MR_LIVE_TO."""
    day = datetime.now().strftime("%Y-%m-%d")
    with _mr_live_lock:
        st = _mr_live_load()
        if st.get("summary_day") == day:
            return jsonify({"ok": True, "message": ""})
        st["summary_day"] = day
        log = (st.get("days") or {}).get(day) or {"sent": [], "failed": []}
        _mr_live_save(st)
    n_mr = sum(len(x.get("mrs") or []) for x in log["sent"])
    people = len({x.get("name") for x in log["sent"]})
    if not n_mr and not log["failed"]:
        return jsonify({"ok": True, "message": ""})
    msg = (f"🧾 MRs sent today: {n_mr} MR{'s' if n_mr != 1 else ''} to "
           f"{people} broker{'s' if people != 1 else ''}")
    if log["failed"]:
        fl = "; ".join(f"{x.get('name')} ({', '.join(x.get('mrs') or [])})" for x in log["failed"][:6])
        msg += f"\n⚠ Not delivered (tried again next hour): {fl}"
    return jsonify({"ok": True, "message": msg})



def _from_panel(body: dict) -> bool:
    """The web control panel on this PC asks (it has its own login)."""
    return bool(body.get("web_panel")) and request.remote_addr in ("127.0.0.1", "::1")


@app.post("/mr/pending/all")
def mr_pending_all_ep():
    """PENDING MR SETTLEMENT of ALL brokers -- Heads / Viewers / Master Broker."""
    import broker_reports as br
    import contacts
    import pending_mr_report
    import uuid
    body = request.get_json(force=True) or {}
    roles = {contacts.who_is(i).get("role") for i in (body.get("ids") or [])}
    if not roles & {"head", "viewer", "master_broker"} and not _from_panel(body):
        return jsonify({"ok": False, "reason": "not_head",
                        "message": "⚠ Only the purchase desk / management can see all brokers."})
    def _d(v):
        try:
            return datetime.strptime(str(v)[:10], "%Y-%m-%d").date() if v else None
        except ValueError:
            return None
    a, b = _d(body.get("from")), _d(body.get("to"))
    if a and not b:
        b = a
    if b and not a:
        a = b
    today = datetime.now().date()
    if a and a > today:
        return jsonify({"ok": False, "reason": "future", "message": "⚠ That date is in the future."})
    if b and b > today:
        b = today
    try:
        rows = br.mr_pending(None, a, b)
    except br.ReportError as e:
        return jsonify({"ok": False, "reason": "sap", "message": str(e)})
    per_ = (f"{a:%d-%m-%y}" if a == b else f"{a:%d-%m-%y} to {b:%d-%m-%y}") if a else ""
    if not rows:
        return jsonify({"ok": False, "reason": "empty",
                        "message": "ℹ No MRs pending settlement"
                                   + (f" for gatepass {per_}." if per_ else ".")})
    base_dir = config.DATA_DIR / "broker_reports"
    br.prune(base_dir)
    path, st = pending_mr_report.build_pending_mr_pdf(
        rows, "All brokers", base_dir / f"pmr_{uuid.uuid4().hex[:12]}", a, b, all_brokers=True)
    report_gen.log_event("pending_mr_all", {"mrs": st["mrs"], "ids": body.get("ids")})
    return jsonify({"ok": True, "filename": path.name, "pdf_b64": br.b64(path),
                    "caption": (f"⏳ Pending MR Settlement · ALL brokers"
                                + (f" · gatepass {per_}" if per_ else "")
                                + f" · {st['mrs']} MRs · {st['brokers']} brokers"
                                + (f" · oldest {st['oldest']}" if st.get("oldest") else ""))})


@app.post("/mr/all")
def mr_all_ep():
    """ALL MRs settled on the date(s), every broker -- Heads / Management.
    body: {ids: [...], from: "YYYY-MM-DD", to: "YYYY-MM-DD"} (no dates = today)"""
    import broker_reports as br
    import contacts
    import mr_report
    import uuid
    body = request.get_json(force=True) or {}
    roles = {contacts.who_is(i).get("role") for i in (body.get("ids") or [])}
    if not roles & {"head", "viewer", "master_broker"} and not _from_panel(body):
        return jsonify({"ok": False, "reason": "not_head",
                        "message": "⚠ Only the purchase desk / management can see all MRs."})

    def _d(v):
        try:
            return datetime.strptime(str(v)[:10], "%Y-%m-%d").date() if v else None
        except ValueError:
            return None
    today = datetime.now().date()
    a, b = _d(body.get("from")), _d(body.get("to"))
    a = a or b or today
    b = b or a
    if a > b:
        a, b = b, a
    if a > today:
        return jsonify({"ok": False, "reason": "future", "message": "⚠ That date is in the future."})
    b = min(b, today)
    try:
        rows = br.mrs_all(a, b)
    except br.ReportError as e:
        return jsonify({"ok": False, "reason": "sap", "message": str(e)})
    per_ = f"{a:%d-%m-%y}" if a == b else f"{a:%d-%m-%y} to {b:%d-%m-%y}"
    if not rows:
        return jsonify({"ok": False, "reason": "empty",
                        "message": f"ℹ No MRs settled on {per_}." if a == b
                        else f"ℹ No MRs settled from {per_}."})
    base_dir = config.DATA_DIR / "broker_reports"
    br.prune(base_dir)
    out_dir = base_dir / f"all_{uuid.uuid4().hex[:12]}"
    path, st = mr_report.build_mr_pdf(rows, "All brokers", a, b, out_dir)
    brokers = len({str(r.get("Broker") or "") for r in rows})
    units = " · ".join(f"{v:,.0f} {u}" for u, v in st["units"])
    caption = (f"🧾 Performa Report · ALL brokers · settled {per_}\n"
               f"{st['mrs']} MR{'s' if st['mrs'] != 1 else ''} · {brokers} broker"
               f"{'s' if brokers != 1 else ''} · {units} · Net Rs {st['net']:,.2f}")
    report_gen.log_event("mr_all_report", {"from": str(a), "to": str(b), "mrs": st["mrs"],
                                           "ids": body.get("ids")})
    return jsonify({"ok": True, "filename": path.name, "pdf_b64": br.b64(path),
                    "caption": caption})

def _firms_caption(groups: list, fmt) -> str:
    """Per-broker lines under a combined report's caption."""
    if len(groups) <= 1:
        return ""
    return "\n" + "\n".join(f"• {g['name']}: {fmt(g)}" for g in groups)


@app.post("/broker/report")
def broker_report_ep():
    """Pending PO or arrival PDF for the broker who asked.

    body: {kind: "pending"|"arrival", ids: [...sender ids...],
           from: "YYYY-MM-DD"|null, to: "YYYY-MM-DD"|null}
    The broker and his SAP code(s) come ONLY from the Brokers sheet (by the
    sender ids) -- nothing the broker types can select another broker. A
    number linked to several broker firms gets ONE PDF covering all of
    them: combined totals, then each broker in his own section.
    """
    import broker_reports as br
    import contacts
    mapper.maybe_refresh()
    body = request.get_json(force=True) or {}
    kind = str(body.get("kind") or "")
    if kind not in ("pending", "arrival", "mr", "pendmr"):
        return jsonify({"ok": False, "reason": "bad_kind", "message": "⚠ Unknown report."})
    query = str(body.get("broker_query") or "").strip()
    self_service = False
    # for the Audit app: who asked (or "automatic")
    _auto = bool(body.get("scheduled"))
    _asker = {}
    if not _auto:
        for _i in body.get("ids") or []:
            _w = contacts.who_is(_i)
            if _w.get("role"):
                _asker = {"requested_by": _w.get("name") or "", "requested_role": _w.get("role")}
                break
    _who_log = {"auto": _auto, **_asker}
    if body.get("scheduled"):
        # the bot's own daily job: broker(s) named by the Brokers sheet itself
        # (only the local bot can reach this service)
        if request.remote_addr not in ("127.0.0.1", "::1"):
            return jsonify({"ok": False, "reason": "forbidden", "message": "forbidden"})
        firms = [f for f in (body.get("firms") or []) if isinstance(f, dict)]
        if not firms and body.get("broker_name"):
            firms = [{"name": str(body.get("broker_name")), "code": ""}]
        query = ""
    elif query:
        # a HEAD asking for any broker: the asker must really be a Head
        roles = {contacts.who_is(i).get("role") for i in (body.get("ids") or [])}
        if _from_panel(body):
            roles = {"head"}                  # the control panel on this PC
            _who_log = {"auto": False, "requested_by": "Web panel", "requested_role": "head"}
        if not roles & {"head", "viewer", "master_broker"}:
            return jsonify({"ok": False, "reason": "not_head",
                            "message": "⚠ Only the purchase desk can ask for another broker."})
        acct = _head_lookup(query)
        if acct.get("reason") == "ambiguous":
            opts = "\n".join(f"{i + 1}. {n}" for i, n in enumerate(acct["options"]))
            return jsonify({"ok": False, "reason": "ambiguous",
                            "message": f"❓ Which broker?\n{opts}\nSend: *{kind} <fuller name>*"})
        if acct.get("reason") == "no_match":
            return jsonify({"ok": False, "reason": "no_match",
                            "message": f"❓ No broker like '{query[:30]}' in the Brokers sheet or SAP."})
        if acct.get("reason") == "master_down":
            return jsonify({"ok": False, "reason": "master_down",
                            "message": "⚠ SAP vendor master not reachable. Try again later."})
        if not acct.get("ok"):
            return jsonify({"ok": False, "reason": "head_no_code",
                            "message": f"⚠ {acct.get('detail') or acct.get('why') or acct.get('name')}"})
        firms = [{"name": acct["name"], "code": acct["vendor_code"]}]
    else:
        self_service = True
        acct = contacts.broker_account(body.get("ids") or [])
        if not acct.get("ok"):
            report_gen.log_event("broker_report_refused", {"kind": kind, **acct, **_who_log,
                                 "ids": body.get("ids")})
            return jsonify({"ok": False, "reason": acct.get("reason"),
                            "message": "⚠ Reports are for registered brokers only."})
        firms = acct["firms"]

    resolved, bad = [], []
    for f in firms:
        r = _resolve_firm(f)
        (resolved if r.get("ok") else bad).append(r)
    # one entry per SAP code (two sheet rows may name the same firm)
    _u, _seen = [], set()
    for r in resolved:
        if r["vendor_code"] not in _seen:
            _seen.add(r["vendor_code"])
            _u.append(r)
    resolved = _u
    names_all = " / ".join(f.get("name") or f.get("code") or "?" for f in firms)
    heads_note = "; ".join(b["why"] for b in bad
                           if b.get("reason") != "master_down")
    if not resolved:
        b0 = bad[0] if bad else {"reason": "not_broker", "why": ""}
        reason = b0.get("reason")
        if reason in ("code_not_in_sap", "code_name_mismatch"):
            reason = "no_code_anywhere"
        msg = {"no_code_anywhere": "⚠ Your SAP code could not be found. Contact purchase desk.",
               "master_down": "⚠ SAP not reachable. Try again later."}.get(
                   reason, "⚠ Reports are for registered brokers only.")
        if not self_service and b0.get("why"):
            msg = f"⚠ {b0['why']}"
        report_gen.log_event("broker_report_refused", {"kind": kind, "broker": names_all,
                             "reason": reason, "detail": heads_note,
                             "ids": body.get("ids")})
        return jsonify({"ok": False, "reason": reason, "message": msg,
                        "broker": names_all, "detail": heads_note})
    skipped = [b["why"] for b in bad]

    def _d(v):
        try:
            return datetime.strptime(str(v)[:10], "%Y-%m-%d").date() if v else None
        except ValueError:
            return None
    d_from, d_to = _d(body.get("from")), _d(body.get("to"))
    if d_from and d_to and d_from > d_to:
        d_from, d_to = d_to, d_from
    today = datetime.now().date()
    if d_to and d_to > today:
        d_to = today
    if d_from and d_from > today:
        return jsonify({"ok": False, "reason": "future",
                        "message": "⚠ That date is in the future."})
    # pending with no dates: PENDING_PO_START_DATE (.env) up to today
    if kind == "pending":
        if not d_from and not d_to and config.PENDING_PO_START_DATE:
            d_from, d_to = min(config.PENDING_PO_START_DATE, today), today
        elif d_from and not d_to:
            d_to = today
    # every request writes into its OWN folder: two brokers asking for the
    # same dates at the same moment must never share (or swap) a PDF file
    import uuid
    base_dir = config.DATA_DIR / "broker_reports"
    br.prune(base_dir)
    out_dir = base_dir / f"{resolved[0]['vendor_code']}_{uuid.uuid4().hex[:12]}"
    multi = len(resolved) > 1 or bool(skipped)
    title_name = " / ".join(r["name"] for r in resolved)
    t0 = time.time()
    try:
        if kind == "pending":
            import pending_report
            groups = [{"name": r["name"], "code": r["vendor_code"],
                       "rows": br.pending(r["vendor_code"], d_from, d_to)}
                      for r in resolved]
            if not any(g["rows"] for g in groups):
                who_ = f" for {title_name}" if len(resolved) > 1 else ""
                return jsonify({"ok": False, "reason": "empty",
                                "message": (f"ℹ No pending POs{who_}." if not (body.get("from") or body.get("to"))
                                            else f"ℹ No pending POs{who_} in those dates.")
                                + (f"\n⚠ Not included: {'; '.join(skipped)}" if skipped else ""),
                                "warn_heads": heads_note})
            if multi:
                path, st = pending_report.build_pending_pdf(
                    [], title_name, out_dir, d_from, d_to, groups=groups, skipped=skipped)
            else:
                path, st = pending_report.build_pending_pdf(groups[0]["rows"], resolved[0]["name"],
                                                            out_dir, d_from, d_to)
            units = " · ".join(f"{v:,.0f} {u or 'bales'}" for u, v in st.get("units") or [])
            caption = (f"📦 Pending: {st['pos']} PO{'s' if st['pos'] != 1 else ''} · "
                       f"{st['lorries']:,.0f} lorries · {units} · "
                       f"{st['qtl']:,.2f} Qtl")
            caption += _firms_caption(st.get("brokers") or [],
                                      lambda g: (f"{g['pos']} PO{'s' if g['pos'] != 1 else ''} · "
                                                 f"{g['qtl']:,.2f} Qtl") if g["pos"] else "none")
            stats = st
        elif kind == "mr":
            import mr_report
            # no dates: the last MR_DEFAULT_DAYS days; only an end date: that
            # many days up to it; only a start date: up to today
            b = d_to or today
            a = d_from or (b - timedelta(days=config.MR_DEFAULT_DAYS - 1))
            groups = [{"name": r["name"], "code": r["vendor_code"],
                       "rows": br.mrs(r["vendor_code"], a, b)} for r in resolved]
            rows = [x for g in groups for x in g["rows"]]
            if not rows:
                who_ = f" for {title_name}" if len(resolved) > 1 else ""
                msg = (f"ℹ No MRs{who_} settled on {a:%d-%m-%y}." if a == b
                       else f"ℹ No MRs{who_} settled from {a:%d-%m-%y} to {b:%d-%m-%y}.")
                if skipped:
                    msg += f"\n⚠ Not included: {'; '.join(skipped)}"
                return jsonify({"ok": False, "reason": "empty", "message": msg,
                                "warn_heads": heads_note})
            path, st = mr_report.build_mr_pdf(rows, title_name if multi else resolved[0]["name"],
                                              a, b, out_dir,
                                              groups=groups if multi else None,
                                              skipped=skipped)
            per_ = f"{a:%d-%m-%y}" if a == b else f"{a:%d-%m-%y} to {b:%d-%m-%y}"
            units = " · ".join(f"{v:,.0f} {u}" for u, v in st["units"])
            caption = (f"🧾 Performa Report · settled {per_} · {st['mrs']} MR{'s' if st['mrs'] != 1 else ''} · {units}"
                       f" · {st['actual']:,.2f} Qtl · Net Rs {st['net']:,.2f}")
            caption += _firms_caption(groups, lambda g: (
                f"{len({x.get('Mrno') for x in g['rows']})} MRs" if g["rows"] else "none"))
            stats = {k: v for k, v in st.items() if k != "units"}
        elif kind == "pendmr":
            import pending_mr_report
            rows = []
            for r in resolved:
                rows += br.mr_pending(r["vendor_code"], d_from, d_to)
            per_ = ((f"{d_from:%d-%m-%y}" if d_from == d_to else f"{d_from:%d-%m-%y} to {d_to:%d-%m-%y}")
                    if d_from and d_to else "")
            if not rows:
                who_ = f" for {title_name}" if len(resolved) > 1 else ""
                msg = (f"ℹ No MRs pending settlement{who_}"
                       + (f" for gatepass {per_}." if per_ else "."))
                if skipped:
                    msg += f"\n⚠ Not included: {'; '.join(skipped)}"
                return jsonify({"ok": False, "reason": "empty", "message": msg,
                                "warn_heads": heads_note})
            path, st = pending_mr_report.build_pending_mr_pdf(rows, title_name, out_dir,
                                                              d_from, d_to)
            caption = (f"⏳ Pending MR Settlement"
                       + (f" · gatepass {per_}" if per_ else "")
                       + f" · {st['mrs']} MR{'s' if st['mrs'] != 1 else ''}"
                       + (f" · oldest {st['oldest']}" if st.get("oldest") else ""))
            stats = st
        else:
            import arrival_report
            if d_from or d_to:
                a, b = (d_from or d_to), (d_to or d_from)
                per = {r["vendor_code"]: br.arrivals(r["vendor_code"], a, b) for r in resolved}
            elif len(resolved) == 1:
                rows1, a, b = br.latest_arrivals(resolved[0]["vendor_code"])
                per = {resolved[0]["vendor_code"]: rows1}
            else:
                per, a, b = br.latest_arrivals_multi([r["vendor_code"] for r in resolved])
            groups = [{"name": r["name"], "code": r["vendor_code"],
                       "rows": per.get(r["vendor_code"]) or []} for r in resolved]
            rows = [x for g in groups for x in g["rows"]]
            if not rows:
                who_ = f" for {title_name}" if len(resolved) > 1 else ""
                if d_from or d_to:
                    msg = (f"ℹ No arrivals{who_} on {a:%d-%m-%y}." if a == b
                           else f"ℹ No arrivals{who_} from {a:%d-%m-%y} to {b:%d-%m-%y}.")
                else:
                    msg = f"ℹ No arrivals{who_} in the last 1 year."
                if skipped:
                    msg += f"\n⚠ Not included: {'; '.join(skipped)}"
                return jsonify({"ok": False, "reason": "empty", "message": msg,
                                "warn_heads": heads_note})
            if multi:
                path = arrival_report.build_arrival_pdf([], title_name, a, b, out_dir,
                                                        groups=groups, skipped=skipped)
            else:
                path = arrival_report.build_arrival_pdf(rows, resolved[0]["name"], a, b, out_dir)

            def _lor(rs):
                return len({(r.get("Zgpno"), r.get("Lorry")) for r in rs})

            def _units(rs):
                per_u: dict = {}
                for r in rs:                       # bales per unit, as ZRJARRIVAL totals
                    u = str(r.get("Unitm") or "").strip().upper() or "—"
                    try:
                        per_u[u] = per_u.get(u, 0) + float(str(r.get("Nobales") or 0) or 0)
                    except ValueError:
                        pass
                return per_u
            lor = _lor(rows)
            per_u = _units(rows)
            units = " · ".join(f"{v:,.0f} {u}" for u, v in
                               sorted(per_u.items(), key=lambda x: (x[0] != "BL", x[0])))
            per_ = f"{a:%d-%m-%y}" if a == b else f"{a:%d-%m-%y} to {b:%d-%m-%y}"
            caption = (f"🚚 Arrival {per_} · {lor} lorr{'y' if lor == 1 else 'ies'} · {units}")
            caption += _firms_caption(groups, lambda g: (
                f"{_lor(g['rows'])} lorr{'y' if _lor(g['rows']) == 1 else 'ies'}"
                if g["rows"] else "none"))
            stats = {"lorries": lor, "bales": per_u, "from": str(a), "to": str(b),
                     "brokers": [{"name": g["name"], "code": g["code"],
                                  "lorries": _lor(g["rows"])} for g in groups]}
        if skipped:
            caption += f"\n⚠ Not included: {'; '.join(skipped)}"
    except br.ReportError as e:
        report_gen.log_event("broker_report_failed", {"kind": kind, "broker": title_name, **_who_log,
                             "code": ",".join(r["vendor_code"] for r in resolved), "error": e.detail})
        print(f"[broker-report] {kind} for {title_name}: {e.detail}")
        return jsonify({"ok": False, "reason": "sap", "message": e.short,
                        "detail": e.detail,
                        "notify_heads": bool(e.status) or "access" in e.short
                        or "not found" in e.short or "not set up" in e.short})
    except Exception as e:
        import traceback
        traceback.print_exc()
        report_gen.log_event("broker_report_failed", {"kind": kind, "broker": title_name, **_who_log,
                             "code": ",".join(r["vendor_code"] for r in resolved), "error": repr(e)})
        return jsonify({"ok": False, "reason": "error",
                        "message": "⚠ Report failed. Try again later.", "detail": repr(e)})
    report_gen.log_event("broker_report_sent", {"kind": kind, "broker": title_name, **_who_log,
                         "code": ",".join(r["vendor_code"] for r in resolved),
                         "code_source": ",".join(sorted({r.get("code_source", "sheet")
                                                         for r in resolved})),
                         "skipped": skipped, "stats": stats,
                         "ms": int((time.time() - t0) * 1000)})
    return jsonify({"ok": True, "kind": kind, "broker": title_name,
                    "brokers": [r["name"] for r in resolved],
                    "warn_heads": heads_note,
                    "filename": path.name, "pdf_b64": br.b64(path), "caption": caption})


@app.post("/event/log")
def event_log():
    """Global audit events from the bot (report_sent, sauda_pushed...)."""
    body = request.get_json(force=True) or {}
    kind = body.pop("kind", None)
    if not kind:
        return jsonify({"ok": False, "error": "kind missing"}), 400
    report_gen.log_event(str(kind), body)
    return jsonify({"ok": True})


@app.get("/report/recipients")
def report_recipients():
    return jsonify({"ok": True, "recipients": report_gen.recipients(),
                    "file": str(report_gen.RECIPIENTS_FILE)})


@app.post("/sauda/parse")
def sauda_parse():
    """Broker message text -> parsed + master-matched draft sauda."""
    mapper.maybe_refresh()
    body = request.get_json(force=True) or {}
    import sauda_parser
    p = sauda_parser.parse_sauda_message(body.get("text") or "")
    f = p["fields"]
    now = datetime.now()
    draft = {"broker_text": f.get("broker_text"),
             # SAUDA DATE = when the Head forwarded it (system clock).
             "date": now.strftime("%d-%m-%y"),
             "forwarded_at": now.isoformat(timespec="seconds"),
             "broker_date": f.get("date") or f.get("date_raw") or "",
             "price": f.get("price"), "qty_qtl": f.get("qty_qtl"),
             "lorries": f.get("lorries"), "grade": f.get("grade"),
             "delivery_date": f.get("delivery_date"),
             "premium": f.get("premium"),
             "premium_text": f.get("premium_text") or "",
             "mukam_text": f.get("mukam_text")}
    if f.get("broker_text"):
        bm = mapper.match_broker(f["broker_text"]) or {}
        m = bm.get("match") or {}
        draft["broker_code"] = m.get("code")
        draft["broker_name"] = m.get("name")
        draft["broker_status"] = bm.get("status") or "none"
        draft["broker_ambiguous"] = bool(bm.get("ambiguous"))
        draft["broker_score"] = bm.get("score")
    if f.get("mukam_text"):
        # Area/Mukam is free text: SAP spellings where they clearly match,
        # everything else kept exactly as the broker wrote it
        am = mapper.resolve_area_mukams(f["mukam_text"])
        draft["area_code"] = am.get("area_code") or None
        draft["mukam"] = am.get("mukam") or ""
        draft["mukam_as_written"] = am.get("unmatched") or []
    # GRADE -> SAP MATERIAL. A grade alone ("TD5") means nothing to SAP:
    # the material carries the area too, so TD5 from Amtala and TD5 from
    # Purnea are different materials. Resolved the same way PC1 and the
    # Rukka app do, so all three name the same thing.
    if draft.get("grade") and draft.get("area_code"):
        mm = mapper.match_material(draft["grade"], draft["area_code"]) or {}
        m3 = mm.get("match") or {}
        if m3.get("material_code"):
            draft["material_code"] = m3["material_code"]
            draft["material_status"] = mm.get("status")
    errors = []
    if body.get("strict"):
        sf = [x for x in (body.get("sender_firms") or []) if isinstance(x, dict)]
        if not sf and body.get("sender_broker"):
            sf = [{"name": str(body.get("sender_broker")), "code": ""}]
        _pick_own_firm(draft, sf)
        errors = _strict_check(p, f, draft, sf)
    return jsonify({"ok": p["ok"] and not errors, "missing": p["missing"],
                    "errors": errors,
                    "warnings": p.get("warnings") or [],
                    "unknown_lines": p["unknown_lines"], "sauda": draft})


def _pick_own_firm(draft: dict, sender_firms: list) -> None:
    """A broker books for HIS OWN firms, so the name he writes is first
    looked for among the firms of his number, by SAP code. This settles
    names that SAP has more than once (a dotted twin such as "JUTE
    SUPPLIERS." / "JUTE SUPPLIERS", or two vendors with one name): the
    firm registered for his number wins, and the ownership check that
    follows can no longer refuse him for his own firm."""
    bt = str(draft.get("broker_text") or "").strip()
    firms = [x for x in sender_firms or [] if str(x.get("code") or "").strip()]
    if not bt or not firms:
        return
    from rapidfuzz import fuzz
    vend = {str(v["code"]).lstrip("0"): v["name"] for v in mapper._load_vendors()}
    k = mapper._exact_key(bt)
    best, best_score = None, 0
    for fm in firms:
        code = str(fm["code"]).strip().lstrip("0")
        names = [n for n in (vend.get(code), fm.get("name")) if n]
        for n in names:
            if mapper._exact_key(n) == k:
                score = 101                     # exactly as written, dot included
            else:
                score = fuzz.token_sort_ratio(mapper._normalise(n), mapper._normalise(bt))
                if mapper._exact_key(n).endswith(".") != k.endswith("."):
                    score -= 1                  # a dotted twin loses a tie
            if score > best_score:
                best, best_score = (code, vend.get(code) or fm.get("name")), score
    if best and best_score >= 90:
        draft["broker_code"] = best[0]               # same form as match_broker
        draft["broker_name"] = best[1]
        draft["broker_status"] = "accepted"
        draft["broker_ambiguous"] = False
        draft["broker_score"] = 100


def _strict_check(p: dict, f: dict, draft: dict, sender_firms: list) -> list:
    """Everything that would fail in SAP or does not exist in SAP master
    data, as short reasons the SENDER can fix. A request with any of these
    never reaches the purchaser."""
    errs = []
    if p.get("missing"):
        return errs                      # the bot reports "Missing: ..." first
    # ---- broker: must exist in SAP, unambiguously ----
    bt = draft.get("broker_text") or ""
    if not draft.get("broker_code"):
        # brokers are registered by their SAP code in the contacts sheet, so
        # the Sauda Format they get from the menu carries their correct name
        if mapper.inactive_broker(bt):
            # SAP marks this broker NOT IN USE (LFA1 deletion flag)
            errs.append(f"Broker '{bt[:40]}': you are not registered.")
        else:
            errs.append(f"Broker '{bt[:40]}': tap *Sauda Format* in the menu to get your "
                        f"correct broker name.")
    elif draft.get("broker_ambiguous") or (draft.get("broker_score") or 0) < 90:
        errs.append(f"Broker '{bt[:40]}' not clear. Write the full name as in SAP.")
    # ---- a broker may book only for THEMSELVES: any firm his number
    # belongs to in the Brokers sheet (one number may serve several) ----
    if sender_firms and not errs:
        dc = str(draft.get("broker_code") or "").lstrip("0")
        mine = False
        for sfm in sender_firms:
            c = str(sfm.get("code") or "").lstrip("0")
            if c:
                mine = mine or (c == dc)
                continue
            sn = str(sfm.get("name") or "")
            sm = (mapper.match_broker(sn) or {}).get("match") or {}
            if sm.get("code"):
                mine = mine or (str(sm["code"]).lstrip("0") == dc)
            else:
                mine = mine or (mapper._normalise(sn) == mapper._normalise(bt))
        if not mine:
            allowed = " / ".join(x.get("name") or x.get("code") for x in sender_firms)
            errs.append(f"You can send only for {allowed}.")
    # ---- numbers that SAP would take but are surely typos ----
    q = draft.get("qty_qtl") or 0
    lo = draft.get("lorries") or 0
    pr = draft.get("price") or 0
    for w in p.get("warnings") or []:
        if re.search(r"swapped", w, re.I):
            errs.append(f"No. of Lorries ({lo:g}) is more than Quantity ({q:g}). Check both.")
        elif re.search(r"lorries is unusually", w, re.I):
            errs.append(f"No. of Lorries {lo:g} is too high.")
        elif re.search(r"basis price .* too (low|high)", w, re.I):
            errs.append(f"Basis Price (as per SB TD5) {pr:g} looks wrong.")
        elif re.search(r"quantity .* unusually", w, re.I):
            errs.append(f"Quantity {q:g} Qtl is too large.")
    if q and lo and float(lo) != int(lo):
        errs.append("No. of Lorries must be a whole number.")
    # ---- Area / Mukam: one or several ('Bilasipara / Tarabari') ----
    am = mapper.resolve_area_mukams(f.get("mukam_text") or "")
    if not am.get("ok"):
        errs.append(am["error"])
        draft["area_code"], draft["mukam"] = None, None
    else:
        draft["area_code"] = am.get("area_code") or None      # SAP takes one area
        draft["mukam"] = am.get("mukam") or ""
        draft["area_kind"] = am.get("kind") or ""
        draft["area_group"] = " / ".join(
            config.AREA_GROUPS.get(g, g) for g in (am.get("groups") or [am.get("group")]) if g)
        draft["mukams"] = [i["mukam"] for i in am.get("items") or [] if i.get("mukam")]
        # places SAP does not know are kept exactly as the broker wrote them
        draft["mukam_as_written"] = am.get("unmatched") or []
    # ---- Grade: one or several ('TD5 / TD6') -- ANY grade is accepted ----
    # (not checked against SAP; the SAP material is looked up only as extra
    # information and never stops a request)
    gl = mapper.split_grades(draft.get("grade") or "")
    draft.pop("material_code", None)
    if gl:
        draft["grade"] = " / ".join(gl)
        draft["grades"] = gl
        try:
            areas = [i["area_code"] for i in am.get("items") or []
                     if i.get("kind") == "mukam" and i.get("area_code")] if am.get("ok") else []
            mats = []
            for g in gl:
                for ac in areas:
                    mm = mapper.match_material(g, ac) or {}
                    if mm.get("status") == "accepted":
                        mats.append((mm.get("match") or {}).get("material_code"))
                        break
            mats = [m for m in mats if m]
            if mats:
                draft["material_code"] = mats[0]
                draft["material_codes"] = mats
        except Exception:
            pass                                   # extra info only
    # ---- Delivery date ----
    dd = str(draft.get("delivery_date") or "").strip()
    if dd:
        if not re.match(r"^\d{2}-\d{2}-\d{2}$", dd):
            errs.append(f"Delivery Date '{dd[:20]}' not readable. Use dd-mm-yy.")
        elif p.get("delivery_in_past"):
            errs.append(f"Delivery Date {dd} is past. Use today or later.")
    # ---- Premium (optional): Rs per quintal, a plain number ----
    pt = str(draft.get("premium_text") or "").strip()
    if pt:
        pr = draft.get("premium")
        if pr is None:
            errs.append(f"Premium '{pt[:15]}' not readable. Write a number, e.g. 50.")
        elif draft.get("price") and abs(pr) >= float(draft["price"]):
            errs.append(f"Premium {pr:g} is not smaller than the basis price. Check it.")
    return errs


# ------------------------------------------------ housekeeping (local files)
def _housekeeping_loop():
    """Local files older than 7 days go (slips, report PDFs, broker report
    PDFs, OCR scratch, fallback files already safe in SQL). SQL is never
    touched. Runs at start and every 6 hours."""
    import time as _t
    _t.sleep(60)
    while True:
        try:
            report_gen.prune_old_files()
        except Exception as e:
            print(f"[housekeeping] skipped: {e}", flush=True)
        _t.sleep(6 * 3600)


import threading as _thk
_thk.Thread(target=_housekeeping_loop, daemon=True, name="housekeeping").start()


# ------------------------------------------------ booking ledger (idempotency)
# Each WhatsApp request carries a request_key. The FIRST successful SAP
# create for a key is written here before anything else, so a repeated OK
# (bot timed out, bot restarted mid-call, two Heads at once) returns the
# SAME sauda instead of creating a second one in SAP.
import threading as _th
_LEDGER_FILE = config.DATA_DIR / "request_ledger.json"
_ledger_lock = _th.Lock()
_key_locks: dict = {}


def _ledger_read() -> dict:
    for f in (_LEDGER_FILE, _LEDGER_FILE.with_suffix(".bak")):
        try:
            d = json.loads(f.read_text(encoding="utf-8"))
            if isinstance(d, dict):
                return d
        except Exception:
            continue
    return {}


def _ledger_get(key: str):
    with _ledger_lock:
        return _ledger_read().get(key)


def _ledger_put(key: str, sauda: dict) -> None:
    import os as _os
    with _ledger_lock:
        d = _ledger_read()
        d[key] = {**sauda, "_at": datetime.now().isoformat(timespec="seconds")}
        # keep 7 days; keys carry the day first ("YYYY-MM-DD#n#...")
        cutoff = (datetime.now().date().toordinal() - 7)
        for k in list(d):
            try:
                if datetime.strptime(k[:10], "%Y-%m-%d").toordinal() < cutoff:
                    del d[k]
            except Exception:
                pass
        body = json.dumps(d, ensure_ascii=False, default=str)
        _LEDGER_FILE.parent.mkdir(parents=True, exist_ok=True)
        tmp = _LEDGER_FILE.with_suffix(".tmp")
        tmp.write_text(body, encoding="utf-8")
        try:
            _os.replace(tmp, _LEDGER_FILE)
        except Exception:
            _LEDGER_FILE.write_text(body, encoding="utf-8")
        try:
            _LEDGER_FILE.with_suffix(".bak").write_text(body, encoding="utf-8")
        except Exception:
            pass


def _slip_payload(sauda: dict) -> dict:
    try:
        import slip_gen
        p = slip_gen.build_slip(sauda)
        return {"slip_path": str(p),
                "slip_b64": base64.b64encode(p.read_bytes()).decode(),
                "slip_filename": p.name, "slip_error": None}
    except Exception as e:
        print(f"[slip] render failed: {e}")
        return {"slip_path": None, "slip_b64": None, "slip_filename": None,
                "slip_error": str(e)}


@app.post("/sauda/push")
def sauda_push_ep():
    body = request.get_json(force=True) or {}
    key = str(body.get("request_key") or "").strip()
    if not key:
        return _sauda_push_impl(body)
    with _ledger_lock:
        lk = _key_locks.setdefault(key, _th.Lock())
    with lk:                                  # one SAP call per request
        hit = _ledger_get(key)
        if hit and hit.get("uncertain") and not body.get("force"):
            # SAP did not answer last time -- it MAY have created the
            # sauda. Never guess: the Head checks SAP and sends `force`.
            return jsonify({"ok": False, "uncertain": True,
                            "error": hit.get("error") or "no answer from SAP"})
        if hit and hit.get("sauda_no"):
            print(f"[push] {key}: already booked as {hit['sauda_no']} "
                  "-- returning it, no new SAP call")
            return jsonify({"ok": True, "sauda_no": hit["sauda_no"],
                            "created_at": hit.get("created_at"),
                            "duplicate": True, **_slip_payload(hit)})
        return _sauda_push_impl(body, key)


def _sauda_push_impl(body: dict, key: str = ""):
    """Create ONE sauda in SAP, store it, and render the broker slip."""
    sauda = body.get("sauda") or {}
    if not sauda.get("broker_code"):
        return jsonify({"ok": False,
                        "error": "broker not matched to the master"}), 400
    out = sauda_push.push_one(sauda)
    if not out.get("ok"):
        err = str(out.get("error") or "")
        if key and re.search(r"time[d ]?out|timed out|connection|remote|reset|"
                             r"no SaudaNo|max retries", err, re.I):
            try:
                _ledger_put(key, {"uncertain": True, "error": err[:200]})
            except Exception as e:
                print(f"[ledger] {e}")
            out = {**out, "uncertain": True}
        return jsonify(out), 200
    sauda = dict(sauda)
    sauda["sauda_no"] = out["sauda_no"]
    # exact moment of booking, to the second (this IS the sauda date)
    now = datetime.now()
    sauda["created_at"] = now.strftime("%d-%m-%Y %H:%M:%S")
    sauda["booked_at"] = now.isoformat(timespec="seconds")
    sauda["booked_by"] = body.get("by") or ""
    sauda["booked_by_name"] = body.get("by_name") or ""
    if key:
        try:
            _ledger_put(key, sauda)
        except Exception as e:
            print(f"[ledger] {e}")
    slip_path, slip_b64, slip_name, slip_error = None, None, None, None
    try:
        import slip_gen
        p = slip_gen.build_slip(sauda)
        slip_path = str(p)
        slip_b64 = base64.b64encode(p.read_bytes()).decode()
        slip_name = p.name
    except Exception as e:
        slip_error = str(e)
        print(f"[slip] render failed: {e}")
    try:
        report_gen.upsert_sauda(sauda, by=body.get("by") or "",
                                audit=body.get("audit") or [])
    except Exception as e:
        print(f"[store] {e}")
        # The sauda IS in SAP even if local storage failed -- that must
        # never be silent. Log it as its own event so it surfaces in the
        # Audit app and in View Logs, distinct from a normal booking.
        report_gen.log_event("storage_write_failed",
                             {"by": body.get("by") or "",
                              "sauda_no": out["sauda_no"], "outcome": "error",
                              "detail": {"error": str(e)}})
    report_gen.log_event("sauda_pushed",
                         {"by": body.get("by") or "",
                          "stats": {"sauda_no": out["sauda_no"],
                                    "broker": sauda.get("broker_name"),
                                    "qty_qtl": sauda.get("qty_qtl")}})
    # The slip is returned HERE, already rendered, in the SAME response as
    # the SAP confirmation -- the bot no longer makes a second round trip
    # to /sauda/slip to fetch it. That second call used to depend on the
    # storage write (above) having already landed; if SQL was slow, or the
    # write failed, the re-fetch could 404 and the ENTIRE downstream flow
    # (image to the purchaser, auto-send to the broker) was skipped with
    # no explanation to anyone. Handing back the PNG we already have in
    # memory removes that failure mode completely.
    return jsonify({"ok": True, "sauda_no": out["sauda_no"],
                    "slip_path": slip_path, "slip_b64": slip_b64,
                    "slip_filename": slip_name, "slip_error": slip_error,
                    "created_at": sauda["created_at"]})


@app.get("/sauda/slip")
def sauda_slip():
    """Re-render (or fetch) the slip for a sauda number, as base64 PNG."""
    import base64
    no = (request.args.get("no") or "").strip()
    entries = report_gen.load_saudas()
    row = next((e for e in entries if str(e.get("sauda_no")) == no), None)
    if not row:
        # ANY earlier day (and uploaded old slips) -- straight from SQL
        try:
            import sauda_store
            full = sauda_store.get_full(no)
        except Exception:
            full = None
        if full and full.get("is_deleted"):
            when = str(full.get("deleted_at") or "")[:10]
            return jsonify({"ok": False, "deleted": True,
                            "error": f"Sauda {no} was cancelled"
                                     + (f" on {when[8:10]}-{when[5:7]}-{when[2:4]}" if len(when) == 10 else "")
                                     + ". Contact the purchase desk."})
        if full:
            s_ = full.get("summary") or {}
            row = {"sauda_no": no,
                   "broker_name": s_.get("broker_name") or full.get("broker_name"),
                   "broker_code": s_.get("broker_code") or full.get("broker_code"),
                   "date": s_.get("date"),
                   "price": s_.get("price_basis") if s_.get("price_basis") is not None
                   else full.get("price_basis"),
                   "qty_qtl": s_.get("qty_qtl") or full.get("total_qty_qtl"),
                   "lorries": s_.get("lorries") or full.get("total_lorries"),
                   "mukam": s_.get("mukam") or full.get("mukam"),
                   "area_code": s_.get("area_code") or full.get("area_code"),
                   "grade": s_.get("grade") or full.get("grade"),
                   "premium": s_.get("premium"),
                   "material_code": s_.get("material_code") or "",
                   "delivery_date": s_.get("delivery_date") or full.get("delivery_text") or "",
                   "created_at": s_.get("created_at") or full.get("created_at"),
                   "booked_at": s_.get("booked_at") or s_.get("created_at") or full.get("created_at"),
                   "booked_by": s_.get("booked_by") or full.get("chat") or "",
                   "booked_by_name": s_.get("booked_by_name") or "",
                   "broker_date": s_.get("broker_date") or "",
                   "request_no": s_.get("request_no") or "",
                   "by": full.get("chat") or ""}
    if not row:
        return jsonify({"ok": False, "error": f"Sauda {no} not found."})
    import slip_gen
    p = slip_gen.build_slip(row)
    return jsonify({"ok": True, "png_b64":
                    base64.b64encode(p.read_bytes()).decode(),
                    "filename": p.name})


@app.get("/sauda/find")
def sauda_find():
    """Resolve a PARTIAL sauda number -- typically the last 4 digits the
    operator remembers from the slip ("sauda 6789").

    Returns {ok, matches:[...]} newest first. Several saudas can end in the
    same four digits once the number range wraps a block, so the caller is
    given the list rather than a guess.
    """
    q = re.sub(r"\D", "", request.args.get("q") or "")
    if not q:
        return jsonify({"ok": False, "error": "no number given"}), 400
    # A full number can be looked up directly. For a partial one we search
    # the last 18 months, which covers every sauda the mill would still be
    # asked about, then fall back to today's file if storage is offline.
    import datetime as _dt
    rows = []
    if len(q) >= 10:
        one = None
        try:
            import sauda_store
            one = sauda_store.find_by_sauda_no(q)
        except Exception:
            one = None
        if one and one.get("is_deleted"):
            return jsonify({"ok": True, "matches": [], "deleted": [q]})
        if one:
            rows = [one]
    if not rows:
        today = _dt.date.today()
        frm = (today - _dt.timedelta(days=550)).isoformat()
        try:
            import sauda_store
            rows = sauda_store.load_range(frm, today.isoformat()) or []
        except Exception:
            rows = []
        if not rows:
            try:
                rows = report_gen.load_saudas() or []
            except Exception as e:
                return jsonify({"ok": False, "error": str(e)}), 500
    out, seen = [], set()
    for r in rows:
        sm = r.get("summary") if isinstance(r.get("summary"), dict) else r
        no = str(sm.get("sauda_no") or r.get("sauda_no") or "")
        if not no or no in seen:
            continue
        # exact, or ends with what was typed (the usual "last 4 digits")
        if no == q or (len(q) < len(no) and no.endswith(q)):
            seen.add(no)
            out.append({"sauda_no": no,
                        "broker_name": sm.get("broker_name")
                        or r.get("broker_name") or "",
                        "broker_code": str(sm.get("broker_code")
                                           or r.get("broker_code") or ""),
                        "created_at": str(sm.get("created_at")
                                          or r.get("created_at") or ""),
                        "qty_qtl": sm.get("qty_qtl") or r.get("qty_qtl"),
                        "lorries": sm.get("lorries") or r.get("lorries")})
    out.sort(key=lambda x: x.get("created_at") or "", reverse=True)
    return jsonify({"ok": True, "matches": out[:20]})


@app.get("/sauda/lookup")
def sauda_lookup():
    """Integration endpoint: GET /sauda/lookup?no=2627000091
    Returns the stored sauda -- broker, price, quantity, mukam, grade and
    DELIVERY DATE -- so other applications can resolve a Sauda number
    without touching the database. Falls back to today's local file when
    SQL is unreachable."""
    no = (request.args.get("no") or "").strip()
    if not no:
        return jsonify({"ok": False, "error": "pass ?no=<sauda number>"}), 400
    try:
        import sauda_store
        row = sauda_store.find_by_sauda_no(no)
        if row and row.get("is_deleted"):
            return jsonify({"ok": False, "deleted": True,
                            "error": f"sauda {no} is marked deleted",
                            "deleted_at": str(row.get("deleted_at") or "")}), 410
        if row:
            return jsonify({"ok": True, "source": "sql", "sauda": row})
    except Exception as e:
        print(f"[lookup] {e}")
    for s_ in report_gen.load_saudas():          # local fallback (today)
        if str(s_.get("sauda_no")) == no:
            return jsonify({"ok": True, "source": "local", "sauda": s_})
    return jsonify({"ok": False, "error": f"sauda {no} not found"}), 404


@app.get("/contacts/allowed")
def contacts_allowed():
    """THE allowlist. The bot calls this on every message (cached its
    side); the Users sheet of Sauda_Contacts.xlsx is the only source."""
    import contacts
    p = contacts.contacts_path()
    # EVERY identity that may talk to the bot: Users (any role) PLUS the
    # Brokers-sheet members (auto-role broker). Without the brokers here
    # they were refused at the door before the broker flow could greet
    # them -- exactly the silent lock-out this design exists to prevent.
    idents = contacts.all_identities()
    return jsonify({"ok": True, "file": str(p), "exists": p.exists(),
                    "ids": [i["id"] for i in idents],
                    "identities": idents})


@app.post("/contacts/allow")
def contacts_allow():
    """WhatsApp `allow <id>` -> a new row in the Users sheet."""
    import contacts
    b = request.get_json(force=True) or {}
    return jsonify(contacts.add_user(b.get("id") or "", b.get("name") or "",
                                     b.get("role") or ""))


@app.post("/contacts/remove")
def contacts_remove():
    """WhatsApp `remove <id>` -> Active = N on that row."""
    import contacts
    b = request.get_json(force=True) or {}
    return jsonify(contacts.remove_user(b.get("id") or ""))


# ---------------------------------------------------------------- delete --
# A Head (purchase desk) or the Master Broker may delete a sauda that was
# already booked, from WhatsApp. It is a MARK, as in the Database app: the
# row stays with who / when / why, it leaves every total, slip and lookup,
# and the sauda report lists it in its own "Deleted saudas" section.
def _delete_actor(ids):
    import contacts
    for i in ids or []:
        w = contacts.who_is(i)
        if w.get("role") in ("head", "master_broker"):
            return w
    return None


def _sauda_brief(full: dict) -> dict:
    sm = full.get("summary") or {}
    return {"sauda_no": str(full.get("sauda_no") or sm.get("sauda_no") or ""),
            "day": str(full.get("day") or ""),
            "broker_name": full.get("broker_name") or sm.get("broker_name") or "",
            "broker_code": str(full.get("broker_code") or sm.get("broker_code") or ""),
            "qty_qtl": full.get("total_qty_qtl") or sm.get("qty_qtl"),
            "lorries": full.get("total_lorries") or sm.get("lorries"),
            "price": full.get("price_basis") or sm.get("price"),
            "mukam": full.get("mukam") or sm.get("mukam") or "",
            "grade": full.get("grade") or sm.get("grade") or ""}


@app.get("/saudas/recent")
def saudas_recent():
    """Active saudas booked in the last `hours` hours, straight from SQL --
    WhatsApp bookings AND saudas entered from slips / reports / by hand.
    Sauda Details uses it, so it never shows 0 while the database has them."""
    import sauda_store
    hours = int(request.args.get("hours") or 24)
    now = datetime.now()
    try:
        rows = sauda_store.list_saudas((now - timedelta(hours=hours + 24)).date().isoformat(),
                                       now.date().isoformat(), show="active")
    except Exception as e:
        return jsonify({"ok": False, "sql_ok": False, "message": str(e)[:200], "saudas": []})
    out, seen = [], set()
    for r in rows:
        sm = r.get("summary") or {}
        no = str(r.get("sauda_no") or sm.get("sauda_no") or "").strip()
        if not no or no in seen:
            continue
        at = str(sm.get("booked_at") or sm.get("created_at") or r.get("created_at") or "")[:19]
        try:
            t = datetime.fromisoformat(at.replace(" ", "T"))
        except ValueError:
            continue
        if (now - t).total_seconds() > hours * 3600:
            continue
        seen.add(no)
        out.append({"sauda_no": no, "broker_name": r.get("broker_name") or sm.get("broker_name") or "",
                    "broker_code": str(r.get("broker_code") or sm.get("broker_code") or ""),
                    "qty_qtl": r.get("total_qty_qtl") or sm.get("qty_qtl"),
                    "price": r.get("price_basis") or sm.get("price_basis") or sm.get("price"),
                    "booked_at": t.isoformat(timespec="seconds"),
                    "booked_by": sm.get("booked_by_name") or sm.get("booked_by") or r.get("entered_by") or "",
                    "source": r.get("source") or "bot"})
    out.sort(key=lambda x: x["booked_at"])
    return jsonify({"ok": True, "sql_ok": True, "saudas": out})


@app.get("/saudas/deleted")
def saudas_deleted():
    """Sauda numbers marked deleted (no active record left) -- the bot
    marks them in Sauda Details."""
    import sauda_store
    try:
        f = getattr(sauda_store, "deleted_only_nos", None) or sauda_store.deleted_nos
        return jsonify({"ok": True, "nos": sorted(str(x) for x in f())})
    except Exception:
        return jsonify({"ok": True, "nos": []})


@app.post("/sauda/delete/check")
def sauda_delete_check():
    import sauda_store
    b = request.get_json(force=True) or {}
    if not _delete_actor(b.get("ids")):
        return jsonify({"ok": False, "message": "⚠ Only the purchase desk or the Master Broker can delete a sauda."})
    no = re.sub(r"\D", "", str(b.get("no") or ""))
    if len(no) != 10:
        return jsonify({"ok": False, "message": "⚠ Type the 10-digit sauda number, e.g. 2627000019."})
    full = sauda_store.get_full(no) if sauda_store._ok() else None
    if full is None and sauda_store._ok():
        # booked a moment ago while SQL was busy: copy local records first
        try:
            report_gen.sync_local_to_sql()
            full = sauda_store.get_full(no)
        except Exception:
            pass
    if full is None and not sauda_store._ok():
        return jsonify({"ok": False, "message": "⚠ The database is not reachable just now. Try again in a few minutes."})
    if not full:
        return jsonify({"ok": False, "message": f"❓ Sauda {no} not found."})
    if full.get("is_deleted"):
        da = full.get("deleted_at")
        return jsonify({"ok": False, "message": f"ℹ Sauda {no} is already deleted"
                        + (f" ({str(da)[:16]}, by {full.get('deleted_by')})" if da else "") + "."})
    return jsonify({"ok": True, "sauda": _sauda_brief(full)})


@app.post("/sauda/delete")
def sauda_delete():
    import sauda_store
    b = request.get_json(force=True) or {}
    w = _delete_actor(b.get("ids"))
    if not w:
        return jsonify({"ok": False, "message": "⚠ Only the purchase desk or the Master Broker can delete a sauda."})
    no = re.sub(r"\D", "", str(b.get("no") or ""))
    reason = str(b.get("reason") or "").strip()
    if len(no) != 10 or len(reason) < 3:
        return jsonify({"ok": False, "message": "⚠ Sauda number and a reason are needed."})
    full = sauda_store.get_full(no)
    if not full:
        return jsonify({"ok": False, "message": f"❓ Sauda {no} not found."})
    name = w.get("name") or ("Master Broker" if w.get("role") == "master_broker" else "Head")
    # check SAP first: is it already marked deleted in ZSAUDA_MASTER?
    sap_before = {}
    try:
        import sap_flag_sync
        sap_before = sap_flag_sync.read_flag(no)
    except Exception as e:
        sap_before = {"ok": False, "error": str(e)[:160]}
    try:
        r = sauda_store.mark_deleted(no, by=f"{name} (WhatsApp)", requested_by=name,
                                     reason=reason, via="whatsapp")
    except Exception as e:
        return jsonify({"ok": False, "message": f"⚠ Could not delete: {e}"})
    if not r.get("marked"):
        return jsonify({"ok": False, "message": f"ℹ Sauda {no} was already deleted."})
    try:                                   # tell SAP within seconds (DELETED = 'X')
        import sap_flag_sync
        sap_flag_sync.sync_soon()
    except Exception:
        pass
    if sap_before.get("ok") and sap_before.get("deleted") == "X":
        sap_note = "SAP: it was already marked deleted (DELETED = X)."
    elif sap_before.get("ok"):
        sap_note = "SAP: being marked deleted now (DELETED = X)."
    elif sap_before.get("missing"):
        sap_note = "SAP: this sauda number is not in ZSAUDA_MASTER."
    else:
        sap_note = "SAP: not reachable just now -- it will be marked deleted automatically."
    return jsonify({"ok": True, "sauda": _sauda_brief(full), "by": name, "role": w.get("role"),
                    "sap_note": sap_note})


@app.post("/sap/deleted/sync")
def sap_deleted_sync():
    """The 'Sync SAP Deleted flags' button: read SAP for every deleted /
    restored sauda and fix what does not match the database."""
    import sap_flag_sync
    return jsonify({"ok": True, **sap_flag_sync.full_check()})


@app.get("/contacts/broker")
def contacts_broker():
    """Where this broker's slip should go, from the Brokers sheet."""
    import contacts
    name = (request.args.get("name") or "").strip()
    c = contacts.broker_contact(name, request.args.get("code") or "")
    if not c:
        return jsonify({"ok": False, "error": "broker not in the "
                                              "Brokers sheet"}), 404
    return jsonify({"ok": True, "contact": c})


@app.get("/contacts/check")
def contacts_check():
    """Everything the bot can see in the workbook, per sheet, so a Head can
    confirm the setup from WhatsApp instead of guessing why a slip or a
    report did not arrive."""
    import contacts
    p = contacts.contacts_path()
    sheets = []
    try:
        from openpyxl import load_workbook
        wb = load_workbook(p, read_only=True)
        sheets = list(wb.sheetnames)
        wb.close()
    except Exception as e:
        return jsonify({"ok": False, "error": f"cannot open {p.name}: {e}"})
    import datetime as _dt
    try:
        _mtime = _dt.datetime.fromtimestamp(p.stat().st_mtime).strftime(
            "%d-%m-%Y %H:%M:%S")
    except Exception:
        _mtime = ""
    _bad_roles = [{"name": u["name"], "role_text": u["role"]}
                  for u in contacts.users()
                  if contacts._role_of(u["role"]) == contacts.ROLE_NONE]
    return jsonify({
        "ok": True, "file": str(p), "modified": _mtime,
        "bad_roles": _bad_roles, "sheets": sheets,
        "missing_sheets": [x for x in ("Users", "Brokers", "Management")
                           if x not in sheets],
        # NORMALISED role ("head"/"viewer"/"broker"/"none") -- the bot
        # compares it directly, so the raw sheet text ("Head") must not
        # leak out here.
        "users": [{"name": u["name"], "role": contacts._role_of(u["role"]),
                   "role_text": u["role"],
                   "ids": list(u.get("lids") or []) + list(u.get("phones") or [])}
                  for u in contacts.users()],
        "brokers": [{"name": b["name"] or contacts.firm_name(b["code"]),
                     "send": b["send"], "row": b.get("row"),
                     "code": b.get("code") or "",
                     "codes": list(b.get("codes") or []),
                     "firms": [contacts.firm_name(c, b["name"] if i == 0 else "")
                               for i, c in enumerate(b.get("codes") or [])],
                     "ids": list(b.get("phones") or []) + list(b.get("lids") or [])}
                    for b in contacts.brokers()],
        "warnings": list(contacts._cache.get("warnings") or []) + _code_checks(),
        "shared": [{"id": k, "firms": [contacts.firm_name(c) if not c.startswith("N:")
                                       else c[2:] for c in v]}
                   for k, v in (contacts._cache.get("shared") or {}).items()],
        "management": [{"name": m["name"], "time": m["time"],
                        "ids": list(m.get("phones") or []) + list(m.get("lids") or [])}
                       for m in contacts.management()],
    })


def _code_checks() -> list:
    """Every Broker Code in the sheet checked against the SAP vendor
    master: missing codes and codes whose SAP name does not resemble the
    sheet name (a typo there would mix two brokers' reports)."""
    import contacts
    m = _master_by_code()
    if not m:
        return ["ℹ SAP vendor master not loaded -- Broker Codes not verified"]
    out, seen = [], set()
    for b in contacts.brokers():
        for i, c in enumerate(b.get("codes") or []):
            if c in seen:
                continue
            seen.add(c)
            nm = b["name"] if i == 0 else ""
            if c not in m:
                out.append(f"❌ Row {b.get('row')}: code {c} ({nm or 'no name'}) is "
                           f"NOT in the SAP vendor master")
            elif nm and m[c] and not _names_close(nm, m[c]):
                out.append(f"❌ Row {b.get('row')}: code {c} is '{m[c]}' in SAP but the "
                           f"sheet says '{nm}' -- reports for it are refused until fixed")
    return out


@app.get("/contacts/status")
def contacts_status():
    import contacts
    return jsonify({"ok": True, "file": str(contacts.contacts_path()),
                    "exists": contacts.contacts_path().exists(),
                    "users": len(contacts.users()),
                    "brokers": len(contacts.brokers()),
                    "autosend": bool(config.SLIP_AUTOSEND)})


@app.get("/schedule/due")
def schedule_due():
    """Management recipients whose report time has passed today and who
    have not received today's report yet."""
    import scheduler
    return jsonify({"ok": True, "due": scheduler.due(),
                    "today": datetime.now().strftime("%Y-%m-%d")})


@app.post("/schedule/mark")
def schedule_mark():
    import scheduler
    b = request.get_json(force=True) or {}
    rec = scheduler.mark(b.get("jid") or "", bool(b.get("ok")),
                         b.get("error") or "", b.get("day") or None)
    report_gen.log_event(
        "scheduled_report_skipped" if b.get("skipped") else
        "scheduled_report_sent" if b.get("ok") else "scheduled_report_failed",
        {"by": "scheduler", "actor_name": "Scheduler", "actor_role": "system",
         "to": b.get("jid"), "recipient": b.get("name") or "",
         "scheduled_time": b.get("time") or "",
         "attempt": rec.get("attempts"), "error": b.get("error") or "",
         "outcome": ("skipped: " + str(b.get("skipped"))) if b.get("skipped") else
                    "ok" if b.get("ok") else ("gave_up" if rec.get("gave_up") else "retry"),
         "stats": b.get("stats") or {}})
    return jsonify({"ok": True, "record": rec, "gave_up": bool(rec.get("gave_up"))})


@app.get("/schedule/test")
def schedule_test():
    """Send today's report to every Management recipient RIGHT NOW,
    ignoring their configured time -- lets the Head confirm the sheet and
    numbers are correct without waiting for the clock."""
    import contacts
    return jsonify({"ok": True, "recipients": contacts.management()})


@app.get("/schedule/status")
def schedule_status():
    import scheduler
    return jsonify({"ok": True, "recipients": scheduler.status_today()})


@app.get("/push/ping")
def push_ping_ep():
    """Live status of the SAP Sauda OData service (no sauda created)."""
    return jsonify(sauda_push.ping())


# local-only records (kept while SQL was unreachable) -> SQL, every 2 minutes,
# for as long as the service runs (started once, whoever imports the app)
if os.getenv("SAUDA_NO_SQL_SYNC") != "1":
    # a new build / new PC: the working files (open requests, tap cards,
    # what was already sent, contacts) come back from SQL BEFORE the bot
    # starts -- then they are mirrored to SQL whenever they change
    try:
        import state_mirror
        state_mirror.restore_missing()
        state_mirror.merge_requests_from_sql()
        state_mirror.start()
    except Exception as _e:
        print(f"[state] mirror not started: {_e}", flush=True)
    report_gen.start_sql_sync()
    report_gen.start_sql_verify()          # daily: is everything really in SQL?
    try:                                   # SAP ZSAUDA_MASTER-DELETED follows SQL
        import sap_flag_sync
        sap_flag_sync.start()
    except Exception as _e:
        print(f"[sap-deleted] not started: {_e}", flush=True)


@app.post("/sql/verify")
def sql_verify_ep():
    """Run the SQL completeness check now (it also runs every day)."""
    return jsonify(report_gen.verify_sql())


@app.get("/sql/check")
def sql_check_ep():
    """What is in the central database (counts + newest write)."""
    import sauda_store
    try:
        return jsonify({"ok": True, **sauda_store.db_check(),
                        "waiting_local": report_gen.sync_local_to_sql()["waiting"]})
    except Exception as e:
        return jsonify({"ok": False, "error": str(e)}), 200
