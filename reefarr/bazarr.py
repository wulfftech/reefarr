"""Removing a subtitle file through Bazarr, for the verification page's Remove Subtitles.

Episode verification reads the English subtitle file beside a video (verify/dialogue.py). Where
the video is its own episode and that file is another episode's dialogue, the page offers to
remove it. Deleting the file alone would not last: Bazarr fetched it, and its next search for
the episode's missing subtitles would fetch the same one. So the file goes through Bazarr:

- **Blacklisted where Bazarr fetched it.** Bazarr's history for the episode names the provider
  and the provider's id for the subtitles it wrote to that path. Bazarr's blacklist takes those,
  deletes the file, and searches again, never taking that one.
- **Deleted where it did not.** A file Bazarr has no fetch of (put there by hand, or its
  history cleared) is deleted through Bazarr, so Bazarr knows it is gone.

Bazarr's paths are its own mount's, not this container's, so a file is found in Bazarr's
listing of the episode's subtitles by its name, and every path sent back is one Bazarr gave.

Off until Bazarr's address and API key are set, on Settings' Episode Verification tab or as
BAZARR_URL (e.g. http://bazarr:6767) and BAZARR_API_KEY in the environment, which win value by
value, as Plex's do (plexauth.py). Settings keeps them in `.bazarr.json` beside the credentials
file, at mode 0600, never in config.yml: the key is a password to Bazarr, and config.yml is the file
people paste into issues. A page is told whether a key is set and where from, never the key. The
key goes in a header, never a query string.
"""

from __future__ import annotations

import json
import os
import re
import threading
from pathlib import Path, PurePosixPath, PureWindowsPath
from urllib.parse import urlsplit

import requests

from . import statefile

# per connect and per read: Bazarr's blacklist starts its search before it answers
TIMEOUT = (3.0, 60.0)
# Bazarr's answers here are an episode or a page of its history; a body this big is not one
MAX_BODY = 8 * 1024 * 1024
# the history read for an episode's fetch of a file: newest first
HISTORY = 200
_URL = re.compile(r"https?://[A-Za-z0-9.\-]+(?::\d{1,5})?/?")
# Bazarr's API keys are 32 hex characters; anything of letters and digits that long is taken
_KEY = re.compile(r"[A-Za-z0-9]{16,128}")
_lock = threading.Lock()


class BazarrError(Exception):
    """A removal that did not happen, said for the page's log."""


class BazarrUnknown(BazarrError):
    """A removal Bazarr was asked for and never answered: it may have happened."""


def url_ok(url) -> bool:
    """Whether `url` is a bare http(s) server address: no path, no login in it."""
    return isinstance(url, str) and bool(_URL.fullmatch(url))


def key_ok(key) -> bool:
    return isinstance(key, str) and bool(_KEY.fullmatch(key))


def server(url) -> tuple | None:
    """The server an address names, (scheme, host, port), or None for no address. A stored secret
    belongs to one of these: the page that changes the address has no login, so a new one must
    not be sent the secret that was typed for another (vision.py keeps the gate's token to it too)."""
    if not url:
        return None
    try:
        parts = urlsplit(str(url))
        port = parts.port
    except ValueError:  # a port past 65535, a bracket left open: no server, and not another's either
        return "", str(url), None
    return parts.scheme, (parts.hostname or "").lower(), port or {"http": 80, "https": 443}.get(parts.scheme)


def path_for(credentials_file) -> Path:
    """Settings' file for Bazarr: beside the credentials file, on the same volume."""
    return Path(credentials_file).with_name(".bazarr.json")


def _read(path: Path) -> dict:
    """{url, key}, each there only where it is what it should be."""
    raw = statefile.load(path)
    raw = raw if isinstance(raw, dict) else {}
    return {k: raw[k] for k, ok in (("url", url_ok), ("key", key_ok)) if ok(raw.get(k))}


def save(path, url: str | None = None, key: str | None = None) -> None:
    """Keep the address, the key or both; None leaves what is stored, but an address on another
    server forgets a stored key that isn't given again with it (server()). Each must be one url_ok
    or key_ok takes: the caller refuses anything else first."""
    path = Path(path)
    with _lock:
        data = _read(path)
        if url is not None:
            if server(url) != server(data.get("url")):
                data.pop("key", None)
            data["url"] = url.rstrip("/")
        if key is not None:
            data["key"] = key
        path.parent.mkdir(parents=True, exist_ok=True)
        statefile.replace(path, json.dumps(data).encode("utf-8"), mode=0o600)


def clear(path) -> None:
    """Forget the stored address and key. The environment's, if set, still stand."""
    path = Path(path)
    with _lock:
        if _read(path):
            statefile.replace(path, b"{}", mode=0o600)


def _env(env, name: str) -> str:
    return (env.get(name) or "").strip()


def settings(path, env=None) -> dict:
    """{url, key}: the environment's over the file's, value by value; either may be None."""
    env = os.environ if env is None else env
    data = _read(Path(path))
    return {"url": _env(env, "BAZARR_URL") or data.get("url"),
            "key": _env(env, "BAZARR_API_KEY") or data.get("key")}


def status(path, env=None) -> dict:
    """What a page may know: the address and where it is from, whether a key is set and where
    from. Never the key."""
    env = os.environ if env is None else env
    data = _read(Path(path))
    return {"url": _env(env, "BAZARR_URL") or data.get("url") or "",
            "url_from_env": bool(_env(env, "BAZARR_URL")),
            "key_set": bool(_env(env, "BAZARR_API_KEY") or data.get("key")),
            "key_from_env": bool(_env(env, "BAZARR_API_KEY")),
            "stored": bool(data)}


def takes_env_key(path, url, env=None) -> bool:
    """Whether storing `url` would point .env's key at a server it isn't going to now. The key is
    not this page's to send anywhere, so its address is .env's to set too."""
    env = os.environ if env is None else env
    return (bool(_env(env, "BAZARR_API_KEY")) and not _env(env, "BAZARR_URL")
            and server(url) != server(_read(Path(path)).get("url")))


def configured(path, env=None, session=None) -> "Bazarr | None":
    """The Bazarr the environment and Settings name between them, or None where there is no
    address or key, or the address is not a bare server."""
    got = settings(path, env)
    if not got["url"] or not got["key"] or not url_ok(got["url"]):
        return None
    return Bazarr(got["url"], got["key"], session=session)


def _name(path) -> str:
    """A path's last part, whichever separator Bazarr's host uses."""
    if not isinstance(path, str) or not path:
        return ""
    return PureWindowsPath(path).name if "\\" in path else PurePosixPath(path).name


def _flag(value) -> str:
    return "true" if value is True else "false"


class Bazarr:
    def __init__(self, url: str, key: str, session=None):
        self.url = url.rstrip("/")
        self._key = key
        self._session = session or requests.Session()

    def __repr__(self) -> str:
        return f"Bazarr({self.url!r})"

    def _call(self, method: str, path: str, params: dict) -> dict:
        try:
            # a redirect is an answer, not somewhere to go: requests makes a redirected POST a GET,
            # whose 200 would read as done, and takes X-API-KEY along to whatever host it names
            resp = self._session.request(method, f"{self.url}/api/{path}", params=params,
                                         headers={"X-API-KEY": self._key}, timeout=TIMEOUT,
                                         allow_redirects=False)
        except Exception as exc:  # noqa: BLE001 - any failure to reach Bazarr is one failure
            # a change is made before it is answered (the blacklist's search is waited for too), so
            # one that wasn't answered is not one that wasn't made
            failed = BazarrError if method == "GET" else BazarrUnknown
            raise failed(f"Bazarr didn't answer ({type(exc).__name__})") from None
        if resp.status_code in (401, 403):
            raise BazarrError("Bazarr refused the API key")
        if 300 <= resp.status_code < 400:
            raise BazarrError(f"Bazarr's address answers {resp.status_code}, a redirect: set the one "
                              "it redirects to")
        if not 200 <= resp.status_code < 300:
            raise BazarrError(f"Bazarr answered {resp.status_code} to {method} {path}")
        if method != "GET":
            return {}
        if len(resp.content) > MAX_BODY:
            raise BazarrError(f"Bazarr's answer to {path} is too big")
        try:
            body = resp.json()
        except ValueError:
            raise BazarrError(f"Bazarr's answer to {path} isn't JSON") from None
        return body if isinstance(body, dict) else {}

    def _listed(self, episode_ids: list, name: str):
        """(episode id, Bazarr's entry) for the subtitle file called `name` on one of the
        episodes, or None."""
        for eid in episode_ids:
            got = self._call("GET", "episodes", {"episodeid[]": eid}).get("data")
            for ep in got if isinstance(got, list) else []:
                subs = ep.get("subtitles") if isinstance(ep, dict) else None
                for sub in subs if isinstance(subs, list) else []:
                    if isinstance(sub, dict) and _name(sub.get("path")) == name:
                        return eid, sub
        return None

    def _fetched(self, episode_id: int, path: str):
        """Bazarr's newest fetch of the subtitles at `path` for the episode: (provider, id), or
        None."""
        got = self._call("GET", "episodes/history",
                         {"episodeid": episode_id, "start": 0, "length": HISTORY}).get("data")
        for h in got if isinstance(got, list) else []:
            # by name: the episode's history is of its own folder, and a path Bazarr kept before
            # a change of its path mappings is spelled another way
            if not isinstance(h, dict) or _name(h.get("subtitles_path")) != _name(path):
                continue
            provider, subs_id = h.get("provider"), h.get("subs_id")
            if isinstance(provider, str) and provider and isinstance(subs_id, str) and subs_id:
                return provider, subs_id
        return None

    def remove(self, series_id: int, episode_ids: list, name: str) -> str:
        """Remove the subtitle file called `name` beside the video of the episodes (Sonarr's
        ids): "blacklisted" or "deleted". Raises BazarrError where it is not removed, and
        BazarrUnknown where it may have been."""
        found = self._listed(episode_ids, name)
        if found is None:
            raise BazarrError(f"Bazarr doesn't list {name} for the episode")
        eid, sub = found
        path, language = sub.get("path"), sub.get("code2")
        if not isinstance(language, str) or not re.fullmatch(r"[a-z]{2,3}", language):
            raise BazarrError(f"Bazarr gives {name} no language")
        fetched = self._fetched(eid, path)
        if fetched is not None:
            provider, subs_id = fetched
            self._call("POST", "episodes/blacklist",
                       {"seriesid": series_id, "episodeid": eid, "provider": provider,
                        "subs_id": subs_id, "language": language, "subtitles_path": path})
            return "blacklisted"
        self._call("DELETE", "episodes/subtitles",
                   {"seriesid": series_id, "episodeid": eid, "language": language,
                    "forced": _flag(sub.get("forced")), "hi": _flag(sub.get("hi")), "path": path})
        return "deleted"
