"""Small jobs for the server setup.

    python -m webapp.tools password    set the panel password (base64 on stdin)
    python -m webapp.tools check       can this machine reach SAP and SQL?
"""
import base64
import socket
import sys
from urllib.parse import urlsplit


def password() -> int:
    from webapp import server
    try:
        pw = base64.b64decode(sys.stdin.read().strip().lstrip("\ufeff"), validate=True).decode("utf-8")
    except ValueError:
        print("The password could not be read.")
        return 1
    if len(pw) < server.MIN_PASSWORD:
        print(f"Use at least {server.MIN_PASSWORD} characters.")
        return 1
    server.set_password(pw)
    print("The panel password is set.")
    return 0


def check() -> int:
    import config

    def line(name, host, port):
        if not host:
            print(f"  {name}: not set up")
            return
        try:
            socket.create_connection((host, int(port)), timeout=8).close()
            print(f"  {name}: yes")
        except (OSError, ValueError) as e:
            print(f"  {name}: NO ({e}). Check the VPN or firewall of this server.")
    u = urlsplit(config.SAUDA_PUSH_BASE_URL)
    line(f"SAP {config.SAP_TARGET}", u.hostname, u.port or 443)
    line("SQL Server", config.SAUDA_DB_SERVER, config.SAUDA_DB_PORT)
    return 0


if __name__ == "__main__":
    job = {"password": password, "check": check}.get(sys.argv[1] if len(sys.argv) > 1 else "")
    if not job:
        sys.exit(__doc__)
    sys.exit(job())
