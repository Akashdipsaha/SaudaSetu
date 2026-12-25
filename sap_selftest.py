"""Standalone SAP connectivity self-test for PC4.

Run it on the Sauda PC when the push says 401/403/404:

    SaudaMaster\\SaudaMaster.exe --selftest        (built app)
    python sap_selftest.py                        (from source)

It tries the push service several ways and tells you exactly which
variable is wrong -- credentials, client, service, or authorisation.
"""
from __future__ import annotations
import sys

import config


def _try(label: str, url: str, user: str, pwd: str, params: dict) -> dict:
    import requests
    from requests.auth import HTTPBasicAuth
    try:
        import urllib3
        urllib3.disable_warnings()
    except Exception:
        pass
    import sap_http
    s = sap_http.session()              # legacy TLS allowed, never proxied
    s.trust_env = False                 # never proxy the LAN SAP host
    s.proxies = {"http": None, "https": None}
    try:
        r = s.get(url, auth=HTTPBasicAuth(user, pwd), params=params,
                  headers={"Accept": "application/json",
                           "X-CSRF-Token": "Fetch"},
                  timeout=25, verify=False)
        tok = r.headers.get("x-csrf-token") or r.headers.get("X-CSRF-Token")
        return {"label": label, "status": r.status_code,
                "token": bool(tok), "body": (r.text or "")[:200]}
    except Exception as e:
        return {"label": label, "status": None, "token": False,
                "body": f"{type(e).__name__}: {e}"}


def main() -> int:
    base = config.SAUDA_PUSH_BASE_URL.rstrip("/")
    ent = config.SAUDA_PUSH_ENTITYSET
    user = config.SAUDA_PUSH_USER
    pwd = config.SAUDA_PUSH_PASSWORD
    cl = config.SAUDA_PUSH_CLIENT

    print("=" * 66)
    print("PC4 SAP PUSH SELF-TEST")
    print("=" * 66)
    print(f"URL    : {base}/{ent}")
    print(f"User   : {user}")
    print(f"Client : {cl}")
    print(f"Pwd    : {'*' * len(pwd or '')} ({len(pwd or '')} chars)")
    if pwd != (pwd or "").strip():
        print("  !! password has LEADING/TRAILING SPACES in .env -- remove them")
    print("-" * 66)

    tests = [
        _try("1. service root + CSRF (what the bot uses)", f"{base}/",
             user, pwd, {"sap-client": cl}),
        _try("2. $metadata", f"{base}/$metadata", user, pwd,
             {"sap-client": cl}),
        _try("3. service root WITHOUT sap-client", f"{base}/", user, pwd,
             {}),
        _try("4. entity set GET (501 here is NORMAL: create-only service)",
             f"{base}/{ent}", user, pwd, {"$top": "1", "sap-client": cl}),
        _try("5. deliberately WRONG password (control)", f"{base}/",
             user, "definitely-not-the-password", {"sap-client": cl}),
    ]
    for t in tests:
        good = (t["status"] == 200) or (t["token"]) or \
               (t["label"].startswith("4.") and t["status"] == 501)
        print(f"[{'OK ' if good else 'ERR'}] {t['label']}: HTTP {t['status']}"
              f"{'  (CSRF token received)' if t['token'] else ''}")
        if not good and t["body"]:
            print(f"        SAP said: {t['body'][:160]}")
    print("-" * 66)

    root, meta, noclient, entset, ctrl = tests
    if root["token"]:
        print("VERDICT: push path is WORKING (CSRF token obtained). "
              "A 501 on test 4 is expected and harmless -- the service "
              "implements CREATE only, which is all the bot needs.")
        print("  -> If WhatsApp still fails, restart SaudaMaster so it "
              "re-reads .env, then type 'status'.")
    elif root["status"] == 401 and ctrl["status"] == 401:
        print("VERDICT: 401 for BOTH the real and a fake password -- SAP "
              "rejects this USER outright.")
        print(f"  -> SU01 on the push system (client {cl}): does user "
              f"'{user}' exist? Is it LOCKED from earlier failed tries?")
        if noclient["token"]:
            print("  -> NOTE: test 3 (no sap-client) got a token: the user "
                  f"exists but NOT in client {cl}. Fix SAUDA_PUSH_CLIENT.")
    elif root["status"] == 401:
        print("VERDICT: the password is wrong for this system (the fake "
              "password behaved differently). Reset in SU01 / update .env.")
    elif root["status"] == 403:
        print("VERDICT: credentials fine, AUTHORISATION missing. PFCG: add "
              "R3TR IWSG ZSAUDA_WPSRV_SRV_0001 to the user's role.")
    elif root["status"] == 404 or meta["status"] == 404:
        print("VERDICT: service not active here -- /IWFND/MAINT_SERVICE "
              "-> Add Service, then SICF activate.")
    elif root["status"] is None:
        print("VERDICT: cannot reach the host at all -- network/VPN/"
              "firewall to " + base.split('/')[2])
    else:
        print(f"VERDICT: unexpected HTTP {root['status']}. Check "
              "/IWFND/ERROR_LOG and ST22.")
    print("=" * 66)
    return 0


if __name__ == "__main__":
    sys.exit(main())
