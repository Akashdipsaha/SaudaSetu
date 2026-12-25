"""One HTTPS session for every SAP call (masters, sauda push, broker reports,
self-test).

Why: SAP's ICM on sap-prd / sap-dev still uses TLS *legacy
renegotiation*. OpenSSL 3 (current Python on Windows and Linux) refuses it
with "UNSAFE_LEGACY_RENEGOTIATION_DISABLED" -- the call never reaches SAP.
This session allows it (OP_LEGACY_SERVER_CONNECT), plus the older ciphers
such servers offer, for SAP hosts only. The certificate is internal /
self-signed, so it is not verified (same as before). Proxies from the
environment are ignored: SAP is on the company network.
"""
from __future__ import annotations

import ssl

import requests
from requests.adapters import HTTPAdapter


def _context() -> ssl.SSLContext:
    ctx = ssl.create_default_context()
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE
    ctx.options |= getattr(ssl, "OP_LEGACY_SERVER_CONNECT", 0x4)
    try:
        ctx.set_ciphers("DEFAULT:@SECLEVEL=1")      # older SAP cipher suites
    except ssl.SSLError:
        pass
    return ctx


class _SapTLS(HTTPAdapter):
    def init_poolmanager(self, *args, **kwargs):
        kwargs["ssl_context"] = _context()
        return super().init_poolmanager(*args, **kwargs)

    def proxy_manager_for(self, *args, **kwargs):
        kwargs["ssl_context"] = _context()
        return super().proxy_manager_for(*args, **kwargs)


def session() -> requests.Session:
    try:
        import urllib3
        urllib3.disable_warnings()
    except Exception:
        pass
    s = requests.Session()
    s.trust_env = False                      # never proxy the SAP host
    s.proxies = {"http": None, "https": None}
    s.verify = False                         # internal certificate
    s.mount("https://", _SapTLS())
    return s
