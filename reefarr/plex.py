"""Links from the verification page to each episode in Plex, to play it.

Plex's web app opens an episode at
`https://app.plex.tv/desktop/#!/server/<machine id>/details?key=/library/metadata/<rating key>`,
where Play is one click. The rating key is Plex's own id for the episode, so it has to be asked of
the server: the show by its TVDB id among the show libraries' Guids, then the show's episodes by
season and number. Plex reads the library through its own mount, so a file's path is no use here.

Off until Reefarr is signed in to Plex from Settings (plexauth.py), which finds the account's
server too, or PLEX_URL (the server, e.g. http://192.0.2.20:32400) and PLEX_TOKEN are in the
environment, which win. Neither is ever in config.yml: the token is a password to the Plex account,
and config.yml is the file people paste into issues. The token goes in a header, never a query
string, so no URL that might be logged carries it.

A page must never wait long on Plex. A look-up runs on a thread of its own against a wall clock;
the page waits for it a few seconds and is drawn without links if it isn't back, and what it finds
is kept for the next draw. A failure is kept too, for less long, so a server that is down costs
one wait every few minutes rather than one a page.
"""

from __future__ import annotations

import logging
import os
import re
import threading
import time
from pathlib import Path
from urllib.parse import quote

import requests

from . import plexauth

log = logging.getLogger(__name__)

# how long a page waits for a look-up before it is drawn without links
WAIT = 4.0
# per connect and per read, for each of the look-up's requests
TIMEOUT = (3.0, 10.0)
# how long a show's episodes are kept, and how long a failure is
KEPT = 600.0
FAILED_KEPT = 120.0
# Plex's answer is bounded by its library, but a body this big is not one
MAX_BODY = 64 * 1024 * 1024
WEB = "https://app.plex.tv/desktop/#!/server/{server}/details?key={key}"
_URL = re.compile(r"https?://[A-Za-z0-9.\-]+(?::\d{1,5})?/?")
_KEY = re.compile(r"\d{1,12}")
_MACHINE = re.compile(r"[A-Za-z0-9]{1,64}")


class Links:
    """The look-up for whichever server and token are set as a page is drawn: the environment's
    over the signed-in account's (plexauth.account). A change of either starts a look-up afresh;
    none, or a URL that is not a bare http(s) server address (no path, no login in it), is no
    links."""

    def __init__(self, account_file, env=None, session=None):
        self.path = Path(account_file)
        self.env = os.environ if env is None else env
        self._session = session
        self._lock = threading.Lock()
        self._key = None
        self._plex = None

    def __repr__(self) -> str:
        return f"Links({str(self.path)!r})"

    def episodes(self, tvdb, wait: float = WAIT) -> dict:
        got = plexauth.account(self.path, self.env)
        url, token = got["url"], got["token"]
        if not url or not token:
            return {}
        if not _URL.fullmatch(url):
            log.warning("the Plex server's address is not one like http://host:32400: no Plex links")
            return {}
        key = (url.rstrip("/"), token)
        with self._lock:
            if self._key != key:
                self._key, self._plex = key, Plex(*key, session=self._session)
            found = self._plex
        return found.episodes(tvdb, wait)


def link(server: str, key: str) -> str:
    """Plex's web app on one episode."""
    return WEB.format(server=server, key=quote(f"/library/metadata/{key}", safe=""))


class Plex:
    def __init__(self, url: str, token: str, session=None, clock=time.monotonic):
        self.url = url
        self._token = token
        self._session = session or requests.Session()
        self._clock = clock
        self._lock = threading.Lock()
        # tvdb id: (when, {(season, episode): link} or None for a failure)
        self._shows: dict = {}
        self._running: dict = {}

    def __repr__(self) -> str:
        # the token is never part of how the object is shown
        return f"Plex({self.url!r})"

    # ── what the page asks ─────────────────────────────────────────────────

    def episodes(self, tvdb: int | None, wait: float = WAIT) -> dict:
        """{(season, episode): link} for the show with this TVDB id: what is kept, else what a
        look-up finds within `wait` seconds, else what was kept before it went stale, else nothing
        (and the look-up goes on, for the next draw). Never raises."""
        if not isinstance(tvdb, int) or isinstance(tvdb, bool) or tvdb <= 0:
            return {}
        with self._lock:
            kept = self._shows.get(tvdb)
            if kept is not None:
                when, found = kept
                if self._clock() - when < (KEPT if found is not None else FAILED_KEPT):
                    return found or {}
            worker = self._running.get(tvdb)
            if worker is None:
                worker = threading.Thread(target=self._fill, args=(tvdb,), daemon=True)
                self._running[tvdb] = worker
                worker.start()
        worker.join(wait)
        with self._lock:
            kept = self._shows.get(tvdb)
            return (kept[1] or {}) if kept is not None else {}

    def _fill(self, tvdb: int) -> None:
        try:
            found = self._look_up(tvdb)
        except Exception as exc:  # anything at all: the page goes on without links
            log.warning("Plex look-up for tvdb %s failed: %s", tvdb, type(exc).__name__)
            found = None
        with self._lock:
            self._shows[tvdb] = (self._clock(), found)
            self._running.pop(tvdb, None)

    # ── the server ─────────────────────────────────────────────────────────

    def _get(self, path: str, **params) -> dict:
        resp = self._session.get(f"{self.url}{path}", params=params or None, timeout=TIMEOUT,
                                 allow_redirects=False,
                                 headers={"Accept": "application/json", "X-Plex-Token": self._token})
        if resp.status_code != 200:
            raise RuntimeError(f"HTTP {resp.status_code}")
        if len(resp.content) > MAX_BODY:
            raise RuntimeError("answer too big")
        body = resp.json()
        box = body.get("MediaContainer") if isinstance(body, dict) else None
        if not isinstance(box, dict):
            raise RuntimeError("no MediaContainer")
        return box

    def _look_up(self, tvdb: int) -> dict:
        """{(season, episode): link}; {} for a show Plex hasn't got."""
        server = str(self._get("/identity").get("machineIdentifier") or "")
        if not _MACHINE.fullmatch(server):
            raise RuntimeError("no machine identifier")
        want = f"tvdb://{tvdb}"
        show = None
        for section in _list(self._get("/library/sections"), "Directory"):
            if section.get("type") != "show" or not _KEY.fullmatch(str(section.get("key"))):
                continue
            for s in _list(self._get(f"/library/sections/{section['key']}/all", type=2,
                                     includeGuids=1), "Metadata"):
                if any(isinstance(g, dict) and g.get("id") == want for g in _list(s, "Guid")):
                    show = str(s.get("ratingKey"))
                    break
            if show is not None:
                break
        if show is None or not _KEY.fullmatch(show):
            return {}
        found = {}
        for e in _list(self._get(f"/library/metadata/{show}/allLeaves"), "Metadata"):
            season, number, key = e.get("parentIndex"), e.get("index"), str(e.get("ratingKey"))
            if isinstance(season, int) and isinstance(number, int) and _KEY.fullmatch(key):
                found[(season, number)] = link(server, key)
        return found


def _list(box: dict, name: str) -> list:
    got = box.get(name) if isinstance(box, dict) else None
    return [x for x in got if isinstance(x, dict)] if isinstance(got, list) else []
