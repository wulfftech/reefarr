"""Logins for sources that need one. Deliberately not config.yml.

config.yml is the file people hand-edit, paste into issues, and copy between
boxes. The Sonarr API key has always been kept out of it for exactly that reason
(see Config.load), and a streaming subscription's password deserves the same
treatment. So credentials live in their own file next to the caches, on the
/config volume both containers already mount, at mode 0600.

Two ways in, and the order matters:

  1. the environment — CURIOSITYSTREAM_USERNAME / CURIOSITYSTREAM_PASSWORD in
     the .env beside docker-compose.yml, same as SONARR_API_KEY. This is the
     path for somebody who runs the box and would rather not type a password
     into a web page at all.
  2. this file, written by the settings page.

The environment wins. A value set by whoever owns the host should not be
silently overridden by whoever can reach an unauthenticated LAN page, and the
settings page says so on screen when it finds one.

What this module will not do is hand a password back out to a template. get()
exists for the code that builds a yt-dlp option dict; the web layer asks
status() instead, which answers "is one set, and from where" and nothing else.
"""

from __future__ import annotations

import json
import logging
import os
import threading
from pathlib import Path

from . import providers, statefile

log = logging.getLogger(__name__)

# service name -> the pair of environment variables that override the file, off
# the provider reference (providers.toml). Keyed by the same name yt-dlp's
# extractor uses for netrc (_NETRC_MACHINE), so there's one spelling of
# "curiositystream" across the project.
ENV_VARS: dict[str, tuple[str, str]] = {
    p.login.service: p.login.env for p in providers.PROVIDERS.values() if p.login is not None}


def _login(raw) -> dict | None:
    """One service's stored login, or None where it is not one: a user name and a
    password, both text and both there. Half a login is no login, which get()
    said already; a value of another type is not text a source can log in with."""
    if not isinstance(raw, dict):
        return None
    username, password = raw.get("username"), raw.get("password")
    if all(isinstance(v, str) and v for v in (username, password)):
        return {"username": username, "password": password}
    return None


def _read(path: Path) -> dict:
    """The file as {service: login}, for every service that has a real one.

    Missing on first run, or corrupt because something died mid-write. Either way
    this is "no credentials", which fails the same clear way as never having set
    any. Exception rather than OSError and ValueError, for "[[[[..." nested too
    deep to decode: json.loads raises RecursionError, and the settings page, the
    add form and every CuriosityStream download would raise it until somebody
    deletes the file. A save writes over it like any other, and writes back only
    what was usable, so a service with no login in it is not carried from one save to
    the next.

    A login is handed on whole, whatever its length: half of a password is a wrong
    one, and a wrong login is what locks an account.
    """
    raw = statefile.load(path)
    if not isinstance(raw, dict):
        return {}
    logins = ((service, _login(entry)) for service, entry in raw.items()
              if isinstance(service, str) and 0 < len(service) <= 64)
    return {service: login for service, login in logins if login is not None}


def _write(path: Path, data: dict) -> None:
    """Same replace-on-write as the caches, plus a mode the caches don't need.

    0600 is set on the temp file *before* anything is written to it, so the
    password is never on disk world-readable even momentarily.
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    # the mode is given as the file is made, not chmod'ed afterwards: chmod leaves a window
    statefile.replace(path, json.dumps(data).encode("utf-8"), mode=0o600)


def get(path: str | Path, service: str) -> dict | None:
    """{"username": ..., "password": ...} for one service, or None.

    The only caller that should want this is the one assembling yt-dlp options.
    Anything rendering a page wants status().
    """
    env_user, env_password = ENV_VARS.get(service, ("", ""))
    username = os.environ.get(env_user) if env_user else None
    password = os.environ.get(env_password) if env_password else None
    if username and password:
        return {"username": username, "password": password}

    entry = _read(Path(path)).get(service)
    if not isinstance(entry, dict):
        return None
    username, password = entry.get("username"), entry.get("password")
    if not username or not password:
        # half a login is no login. Storing one is possible via a hand-edit;
        # acting on one means yt-dlp attempting a login that cannot succeed.
        return None
    return {"username": username, "password": password}


def status(path: str | Path, service: str) -> dict:
    """What a page may know: whether a login is set, who it's for, where it came
    from. Never the password.
    """
    creds = get(path, service)
    if creds is None:
        return {"set": False, "username": "", "from_env": False}
    env_user, env_password = ENV_VARS.get(service, ("", ""))
    from_env = bool(env_user and os.environ.get(env_user) and os.environ.get(env_password))
    return {"set": True, "username": creds["username"], "from_env": from_env}


# Held by save() and clear() from their read to their write. Each writes the whole file back
# from what it read, and the web container serves requests on threads: two saves at once (two
# services' logins, or one saved while another is forgotten) both read the same file and the
# second write puts back what the first had taken out, a login gone without a word. In-process is
# enough, because nothing but the web container writes this file.
_lock = threading.Lock()


def save(path: str | Path, service: str, username: str, password: str) -> None:
    path = Path(path)
    with _lock:
        data = _read(path)
        data[service] = {"username": username, "password": password}
        _write(path, data)
    log.info("stored credentials for %s (user %s)", service, username)


def clear(path: str | Path, service: str) -> None:
    path = Path(path)
    with _lock:
        data = _read(path)
        if data.pop(service, None) is None:
            return
        _write(path, data)
    log.info("cleared stored credentials for %s", service)
