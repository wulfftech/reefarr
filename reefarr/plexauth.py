"""Signing Reefarr in to Plex, for the verification page's links (plex.py).

Plex's sign-in for apps, the one Overseerr and Tautulli use, so the password is never typed into
Reefarr: Reefarr asks plex.tv for a PIN, sends the browser to app.plex.tv with it, the account
holder signs in there and approves "Reefarr", and plex.tv hands the PIN's token to Reefarr when it
asks again. Reefarr then shows in the account's authorised devices as one of its own, which can be
removed there without touching anything else.

With the token, plex.tv lists the account's servers: the first the account owns with a LAN
connection is the one the links are for, by that address and port. Nothing to type.

The account is kept in its own file beside the credentials file, at mode 0600: credentials.py
keeps user names and passwords and drops anything else on every save. The file holds the client
identifier Reefarr signs in as (made once, so the device stays one device), the token and the
server. PLEX_URL and PLEX_TOKEN in the environment win over it, as a login in .env wins over the
settings page: a value set by whoever owns the host is not overridden by whoever can reach an
unauthenticated LAN page.

What this module will not do is hand the token to a template: status() says whether there is one,
the server's name, and where it came from.
"""

from __future__ import annotations

import json
import logging
import os
import re
import threading
import uuid
from pathlib import Path
from urllib.parse import urlencode

import requests

from . import statefile

log = logging.getLogger(__name__)

PLEX_TV = "https://plex.tv"
APP = "https://app.plex.tv/auth#?"
PRODUCT = "Reefarr"
TIMEOUT = (5.0, 15.0)
# how long a sign-in started here may take to finish: plex.tv's PINs last about as long
PIN_LIFE = 15 * 60
_CLIENT = re.compile(r"[A-Za-z0-9\-]{8,64}")
_CODE = re.compile(r"[A-Za-z0-9]{1,64}")
_TOKEN = re.compile(r"[A-Za-z0-9_\-]{8,256}")
_MACHINE = re.compile(r"[A-Za-z0-9]{1,64}")
_HOST = re.compile(r"[A-Za-z0-9.\-]{1,253}|\[[0-9A-Fa-f:]{2,39}\]")
_lock = threading.Lock()


def path_for(credentials_file) -> Path:
    """The account's file: beside the credentials file, on the same volume."""
    return Path(credentials_file).with_name(".plex.json")


def _read(path: Path) -> dict:
    """{client_id, token, server}, each there only where it is what it should be."""
    raw = statefile.load(path)
    raw = raw if isinstance(raw, dict) else {}
    out = {}
    if isinstance(raw.get("client_id"), str) and _CLIENT.fullmatch(raw["client_id"]):
        out["client_id"] = raw["client_id"]
    if isinstance(raw.get("token"), str) and _TOKEN.fullmatch(raw["token"]):
        out["token"] = raw["token"]
    server = _server(raw.get("server"))
    if server is not None and "token" in out:
        out["server"] = server
    return out


def _server(raw) -> dict | None:
    if not isinstance(raw, dict):
        return None
    name, url, machine = raw.get("name"), raw.get("url"), raw.get("machine")
    if not (isinstance(name, str) and isinstance(url, str) and isinstance(machine, str)):
        return None
    if not _MACHINE.fullmatch(machine) or not url.startswith("http://"):
        return None
    return {"name": name[:100], "url": url, "machine": machine}


def _write(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    statefile.replace(path, json.dumps(data).encode("utf-8"), mode=0o600)


def client_id(path: Path) -> str:
    """The identifier Reefarr signs in as, made once and kept."""
    with _lock:
        data = _read(path)
        if "client_id" not in data:
            data["client_id"] = str(uuid.uuid4())
            _write(path, data)
        return data["client_id"]


def account(path: Path, env=None) -> dict:
    """{url, token}: the server's address and the token, the environment's over the file's; either
    may be None."""
    env = os.environ if env is None else env
    data = _read(Path(path))
    url = (env.get("PLEX_URL") or "").strip() or (data.get("server") or {}).get("url")
    token = (env.get("PLEX_TOKEN") or "").strip() or data.get("token")
    return {"url": url or None, "token": token or None}


def status(path: Path, env=None) -> dict:
    """What a page may know: whether Reefarr is signed in, to which server, and whether .env says
    so instead. Never the token."""
    env = os.environ if env is None else env
    data = _read(Path(path))
    return {"from_env": bool((env.get("PLEX_TOKEN") or "").strip()),
            "signed_in": "token" in data,
            "server": (env.get("PLEX_URL") or "").strip() or (data.get("server") or {}).get("name")}


def clear(path: Path) -> None:
    """Sign out: the token and the server go, the client identifier stays."""
    with _lock:
        data = _read(path)
        if "token" not in data:
            return
        _write(path, {k: v for k, v in data.items() if k == "client_id"})
    log.info("signed out of Plex")


# ── plex.tv ────────────────────────────────────────────────────────────────────


def _headers(client: str, token: str | None = None) -> dict:
    h = {"Accept": "application/json", "X-Plex-Product": PRODUCT, "X-Plex-Client-Identifier": client}
    if token:
        h["X-Plex-Token"] = token
    return h


def _json(resp):
    if resp.status_code not in (200, 201):
        raise RuntimeError(f"HTTP {resp.status_code}")
    return resp.json()


def start(path: Path, session=None) -> dict:
    """A new PIN: {id, code}. Raises where plex.tv doesn't give one."""
    session = session or requests
    got = _json(session.post(f"{PLEX_TV}/api/v2/pins", params={"strong": "true"},
                             headers=_headers(client_id(path)), timeout=TIMEOUT, allow_redirects=False))
    pin, code = (got.get("id"), got.get("code")) if isinstance(got, dict) else (None, None)
    if not (isinstance(pin, int) and not isinstance(pin, bool) and pin > 0
            and isinstance(code, str) and _CODE.fullmatch(code)):
        raise RuntimeError("no PIN")
    return {"id": pin, "code": code}


def auth_url(path: Path, code: str, forward: str) -> str:
    """Where the browser signs in and approves Reefarr, then comes back to `forward`."""
    return APP + urlencode({"clientID": client_id(path), "code": code,
                            "context[device][product]": PRODUCT, "forwardUrl": forward})


def finish(path: Path, pin: dict, session=None) -> bool:
    """Ask plex.tv for the PIN's token and, with one, keep it and the account's server. False
    where the PIN hasn't been approved; raises where plex.tv can't be asked."""
    session = session or requests
    client = client_id(path)
    got = _json(session.get(f"{PLEX_TV}/api/v2/pins/{int(pin['id'])}", params={"code": pin["code"]},
                            headers=_headers(client), timeout=TIMEOUT, allow_redirects=False))
    token = got.get("authToken") if isinstance(got, dict) else None
    if not (isinstance(token, str) and _TOKEN.fullmatch(token)):
        return False
    server = None
    try:
        server = _own_server(_json(session.get(
            f"{PLEX_TV}/api/v2/resources", params={"includeHttps": "1"},
            headers=_headers(client, token), timeout=TIMEOUT, allow_redirects=False)))
    except Exception as exc:  # signed in, with no server to link to yet
        log.warning("Plex servers could not be listed: %s", type(exc).__name__)
    with _lock:
        data = {k: v for k, v in _read(path).items() if k == "client_id"}
        data["token"] = token
        if server is not None:
            data["server"] = server
        _write(path, data)
    log.info("signed in to Plex%s", f", server {server['name']}" if server else "")
    return True


def _own_server(resources) -> dict | None:
    """{name, url, machine}: the first server the account owns with a LAN connection, by its
    address and port over plain http (a .plex.direct name needs DNS the LAN may not give)."""
    for r in resources if isinstance(resources, list) else []:
        if not isinstance(r, dict) or not r.get("owned") is True:
            continue
        if "server" not in str(r.get("provides") or "").split(","):
            continue
        machine = r.get("clientIdentifier")
        if not (isinstance(machine, str) and _MACHINE.fullmatch(machine)):
            continue
        for c in r.get("connections") if isinstance(r.get("connections"), list) else []:
            if not isinstance(c, dict) or c.get("local") is not True or c.get("relay") is True:
                continue
            address, port = c.get("address"), c.get("port")
            if (isinstance(address, str) and _HOST.fullmatch(address) and isinstance(port, int)
                    and not isinstance(port, bool) and 0 < port < 65536):
                return {"name": str(r.get("name") or "Plex")[:100], "url": f"http://{address}:{port}",
                        "machine": machine}
    return None
