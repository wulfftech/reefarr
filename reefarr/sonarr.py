"""Sonarr API v3 — only the handful of endpoints we actually need."""

from __future__ import annotations

import concurrent.futures as cf
import datetime as dt
import json
import threading
import time
from dataclasses import dataclass
from urllib.parse import unquote, urlsplit, urlunsplit

import requests

# Sonarr's terminal command states. "completed" means the command ran, not that
# it did anything: a DownloadedEpisodesScan that imported nothing completes too.
# That's why staging.py checks the file, not the status.
_COMMAND_DONE = {"completed", "failed", "aborted", "cancelled", "orphaned"}


@dataclass
class Episode:
    id: int
    series_id: int
    season: int
    number: int
    title: str
    air_date: dt.date | None
    monitored: bool
    has_file: bool
    # Sonarr's scene numbering for this episode, from TheXEM, where one exists.
    # Null on nearly every series — see release_numbers for why it matters.
    scene_season: int | None = None
    scene_number: int | None = None
    # Sonarr guessed the mapping rather than being told it
    scene_unverified: bool = False
    # this episode's own length in minutes, where TVDB has one: a double episode's
    # is twice its series'. None where Sonarr has none (it sends 0)
    runtime: int | None = None

    @property
    def release_numbers(self) -> tuple[int, int]:
        """The season/episode to write in a filename, which is not always ours.

        Sonarr's parser reads a release name the way the scene would, so on a
        series with a scene mapping it takes the `SxxExx` we write as a *scene*
        number and translates it to TVDB. Writing TVDB numbers there means
        writing them twice-translated: We Bare Bears S04E06 came back from
        /parse as S03E45, and every one of those nine episodes was a correct
        match refused at the last step.

        So where Sonarr has a mapping, write the scene numbers and let it
        translate them back to the episode we actually meant. Where it doesn't
        (almost everything), these are None and nothing changes.

        `unverifiedSceneNumbering` is excluded on purpose: that flag means
        Sonarr inferred the mapping rather than being given it, and acting on a
        guess is how you write a filename that matches a different episode
        confidently. The parse check catches that either way — this just keeps
        it from having to.
        """
        if self.scene_unverified:
            return self.season, self.number
        if self.scene_season is None or self.scene_number is None:
            return self.season, self.number
        return self.scene_season, self.scene_number


def _positive(value) -> int | None:
    """A usable episode/season number, or None. Treats 0 and junk as absent."""
    try:
        number = int(value)
    except (TypeError, ValueError):
        return None
    return number if number > 0 else None


def _parse_date(value: str | None) -> dt.date | None:
    if not value:
        return None
    return dt.date.fromisoformat(value[:10])


def has_ended(series: dict | None) -> bool:
    """Whether Sonarr has this series as ended. Its status is continuing, ended,
    upcoming or deleted (gone from TVDB); anything but ended, missing included,
    is read as still running, which is the side that wants less."""
    return str((series or {}).get("status") or "").lower() == "ended"


def _without_login(url: str) -> tuple[str, tuple[str, str] | None]:
    """sonarr.url with any user:password taken out, and the login on its own.

    A proxy with basic auth in front of Sonarr takes its login in sonarr.url.
    requests sends that the way it sends session.auth, and it also keeps it in
    every URL it prepares, so an HTTPError reads "NNN ... for url: <response.url>",
    login and all. That text goes wherever the exception does: the fetch loop's
    traceback every cycle Sonarr fails, staging's "lost track" detail on the
    tracked-series page, which has no login. Taken out here, once, no message
    about any request carries it, whoever prints it.

    Split the way requests splits it: host after the last @, each half
    unescaped, and a user with no password is no login at all, as requests
    sends none for it. So the Authorization header is what it was. An address
    that can't be taken apart is left for requests to refuse as it always has.
    """
    try:
        parts = urlsplit(url)
        user, password = parts.username, parts.password
    except ValueError:  # "[" with no "]" after it
        return url, None
    if user is None:
        return url, None
    bare = urlunsplit(parts._replace(netloc=parts.netloc.rpartition("@")[2]))
    return bare, None if password is None else (unquote(user), unquote(password))


# The library each Sonarr was last fetched as, (when, the series), by
# Sonarr._library_key: one for the whole process. See Sonarr.LIBRARY_TTL.
_LIBRARIES: dict[tuple, tuple[float, list[dict]]] = {}
_LIBRARIES_LOCK = threading.Lock()


class Unreadable(json.JSONDecodeError):
    """Something answered at sonarr.url with a body that can't be read as JSON
    (_json). A JSONDecodeError, so every caller that words a non-JSON answer
    ("Something answered at sonarr.url, and it wasn't Sonarr's API") says this
    the same way, and a ValueError, so every handler that takes requests'
    families takes it."""


def _json(r):
    """r.json(), with every way a body can fail to decode said as one error.

    requests raises its own JSONDecodeError for text that isn't JSON. Two more
    get past it: a body nested too deep (RecursionError, which isn't a
    ValueError at all) and an integer longer than Python will convert (a plain
    ValueError). Both used to be said as "Sonarr didn't answer (...)" with
    advice to check Sonarr was running, when something had answered."""
    try:
        return r.json()
    except json.JSONDecodeError:
        raise
    except (RecursionError, ValueError) as exc:
        raise Unreadable(f"Sonarr's answer couldn't be read ({type(exc).__name__})", "", 0) from None


class Sonarr:
    # How long the library a client fetched is handed back instead of asking
    # again, to that client and to every other one in this process for the same
    # Sonarr (_LIBRARIES): the web builds a client per request, so a cache per
    # client did nothing between requests, and the library fetch was most of what
    # /manage/rows (the live filter) cost, ~0.4 s of ~0.5. Short on purpose: this is "one fetch per page render, per
    # pass of a loop that looks up forty series in a row", not a cache anybody
    # should have to reason about. Ten seconds is longer than either of those
    # and far shorter than the gap between somebody changing something in
    # Sonarr and reloading a page to look at it.
    LIBRARY_TTL = 10.0

    def __init__(self, url: str, api_key: str, timeout: int = 30):
        self.url, login = _without_login(url.rstrip("/"))
        self.timeout = timeout
        self.api_key = api_key
        self.auth = login
        # one session per thread (see `session`), so progress_many's workers
        # never share a connection
        self._sessions = threading.local()

    # ── plumbing ──────────────────────────────────────────────────────────

    @property
    def session(self) -> requests.Session:
        """This thread's session, made on first use.

        requests.Session is not documented as thread-safe, and the answer to
        that is a session per thread rather than a lock around the request: a
        lock would serialise exactly the requests progress_many exists to
        overlap. Each one carries the same key and the same login, so nothing
        about a request depends on which thread makes it, and a pool of eight
        costs eight keep-alive connections to one service on the same host.
        """
        session = getattr(self._sessions, "session", None)
        if session is None:
            session = requests.Session()
            session.headers["X-Api-Key"] = self.api_key
            # a redirect is a wrong sonarr.url and raises: followed, the key goes to whatever
            # host it names, and a command's POST arrives as a GET whose 200 reads as done
            session.max_redirects = 0
            if self.auth is not None:
                session.auth = self.auth
            self._sessions.session = session
        return session

    def _get(self, path: str, **params):
        r = self.session.get(f"{self.url}/api/v3/{path}", params=params, timeout=self.timeout)
        r.raise_for_status()
        return _json(r)

    def _post(self, path: str, payload: dict):
        r = self.session.post(f"{self.url}/api/v3/{path}", json=payload, timeout=self.timeout)
        r.raise_for_status()
        return _json(r)

    # ── series & episodes ─────────────────────────────────────────────────

    def all_series(self) -> list[dict]:
        """The whole library — at most once every LIBRARY_TTL seconds.

        Cached because series_by_tvdb walks it and every caller that does that
        does it in a loop: the index page builds a row per entry in config.yml
        and the fetch loop looks up each one before running it, so the library
        was being pulled down forty times to answer forty questions about the
        one copy of it. It is the largest response Sonarr sends this project.

        Nothing has to invalidate this by hand except add_series, which is the
        only thing here that changes the answer.
        """
        key = self._library_key()
        with _LIBRARIES_LOCK:
            kept = _LIBRARIES.get(key)
        if kept is not None and time.monotonic() - kept[0] < self.LIBRARY_TTL:
            return kept[1]
        library = self._get("series")
        with _LIBRARIES_LOCK:
            _LIBRARIES[key] = (time.monotonic(), library)
        return library

    def _library_key(self) -> tuple:
        # the address and both credentials, so a client with another key or login
        # is never handed a library it couldn't have fetched itself
        return (self.url, self.api_key, self.auth)

    def forget_library(self) -> None:
        """Drop the cached library, after a write that changes what's in it, for
        every client in this process."""
        with _LIBRARIES_LOCK:
            _LIBRARIES.pop(self._library_key(), None)

    def series_by_tvdb(self, tvdb_id: int) -> dict | None:
        for s in self.all_series():
            if s.get("tvdbId") == tvdb_id:
                return s
        return None

    def episodes(self, series_id: int) -> list[Episode]:
        out = []
        for e in self._get("episode", seriesId=series_id):
            out.append(
                Episode(
                    id=e["id"],
                    series_id=e["seriesId"],
                    season=e["seasonNumber"],
                    number=e["episodeNumber"],
                    title=e.get("title") or "",
                    air_date=_parse_date(e.get("airDate")),
                    monitored=bool(e.get("monitored")),
                    has_file=bool(e.get("hasFile")),
                    # Sonarr sends 0 rather than null for "no mapping" on some
                    # versions, and season 0 is specials — neither is a scene
                    # number worth writing, so both read as absent
                    scene_season=_positive(e.get("sceneSeasonNumber")),
                    scene_number=_positive(e.get("sceneEpisodeNumber")),
                    scene_unverified=bool(e.get("unverifiedSceneNumbering")),
                    runtime=_positive(e.get("runtime")),
                )
            )
        return out

    @staticmethod
    def _in_scope(e: Episode, seasons: list[int] | None, today: dt.date,
                  seasons_from: int | None = None, ignore_air_date: bool = False,
                  ended: bool = False) -> bool:
        """Episodes this tool could ever be responsible for. Season 0 is specials.

        Shared by wanted() and progress() so the two can't drift into disagreeing
        about the denominator — "12 of 300" is a lie if the 300 counts rows the
        grabber was never going to look at.

        The two season filters answer different questions and both narrow:
        `seasons` is a fixed set, `seasons_from` is a floor that keeps letting
        new seasons in. A show whose seasons are calendar years wants the floor
        — see SeriesSpec.seasons_from.

        `ignore_air_date` lets an undated episode in. A future one as well, but
        only of a series that has `ended` (has_ended): one still running has
        episodes TVDB has dated ahead, and those are wanted on their day. See
        SeriesSpec.ignore_air_date.
        """
        if e.season == 0:
            return False
        if seasons is not None and e.season not in seasons:
            return False
        if seasons_from is not None and e.season < seasons_from:
            return False
        if e.air_date is None:
            # tvdb doesn't know when it happened, so neither do we, unless the
            # series has said it doesn't matter
            return ignore_air_date
        return e.air_date <= today or (ignore_air_date and ended)

    def wanted(self, series_id: int, seasons: list[int] | None = None,
               seasons_from: int | None = None, ignore_air_date: bool = False,
               ended: bool = False) -> list[Episode]:
        """Monitored, fileless, and already aired. Season 0 is specials — skip them."""
        today = dt.date.today()
        picks = [
            e for e in self.episodes(series_id)
            if self._in_scope(e, seasons, today, seasons_from, ignore_air_date, ended)
            and e.monitored and not e.has_file
        ]
        picks.sort(key=lambda x: (x.season, x.number))
        return picks

    def progress(self, series_id: int, seasons: list[int] | None = None,
                 seasons_from: int | None = None, ignore_air_date: bool = False,
                 ended: bool = False) -> dict:
        """How much of a series is actually on disk — one pass, one request.

        The web UI wants both this and the missing count, and asking for `wanted`
        separately would fetch the same episode list twice.
        """
        today = dt.date.today()
        present = missing = total = 0
        for e in self.episodes(series_id):
            if not self._in_scope(e, seasons, today, seasons_from, ignore_air_date, ended):
                continue
            total += 1
            if e.has_file:
                present += 1
            elif e.monitored:
                missing += 1
        return {"present": present, "missing": missing, "total": total}

    def progress_many(self, jobs: list[tuple], workers: int = 8) -> dict:
        """progress() for several series at once, keyed by series id.

        One request per series is the only way to ask this — Sonarr has no
        library-wide episode endpoint — and a page wanting a count for every
        row was paying for them one behind the other. The requests are what the
        wait is made of, not the counting, so they overlap.

        `jobs` is (series_id, seasons, seasons_from[, ignore_air_date, ended]):
        the arguments progress() takes, because the season window and the
        air-date rule belong to the series and the index page's rows each have
        their own.

        Bounded at `workers`, which is a statement about Sonarr rather than
        about us: eight overlapping reads is less than its own UI makes of it,
        and four hundred would be an outage this page caused. Anything raised
        inside a worker comes back out of the pool — every caller treats a
        Sonarr that failed as one failure for the whole set, because half a set
        of counts in a column is worse than none (see web._with_sonarr_load).
        """
        if not jobs:
            return {}
        if len(jobs) == 1:
            sid, *scope = jobs[0]
            return {sid: self.progress(sid, *scope)}
        out = {}
        pool = cf.ThreadPoolExecutor(max_workers=min(workers, len(jobs)))
        try:
            futures = {pool.submit(self.progress, sid, *scope): sid
                       for sid, *scope in jobs}
            for future in cf.as_completed(futures):
                out[futures[future]] = future.result()
        finally:
            # Not a `with`, which shuts the pool down *waiting*: the first
            # failure was then followed by every job still queued running to
            # completion before the exception left this method. Against a Sonarr
            # that answers /series and then hangs on /episode — a restart, a
            # locked database, a proxy black-holing requests — forty rows at
            # eight workers meant five waves of the 30s timeout, so the page
            # saying "Sonarr didn't answer" took two and a half minutes to say
            # it, and forty doomed requests were aimed at the sick Sonarr on the
            # way. Cancelling can't stop the reads already in flight (nothing
            # can interrupt a blocked socket read), so the wait is one timeout
            # rather than one per wave.
            pool.shutdown(wait=False, cancel_futures=True)
        return out

    def cutoff_unmet_counts(self) -> dict[int, int]:
        """How many episodes of each series are below their quality profile's
        cutoff, keyed by series id.

        There's no per-series cutoff endpoint — only this one, library-wide,
        with no working `seriesId` filter on the Sonarr version this project
        targets (confirmed against a live instance: the filter is
        silently ignored). So this walks the whole thing once and counts.
        """
        counts: dict[int, int] = {}
        page = 1
        page_size = 1000
        while True:
            data = self._get("wanted/cutoff", page=page, pageSize=page_size)
            for record in data.get("records", []):
                sid = record["seriesId"]
                counts[sid] = counts.get(sid, 0) + 1
            if page * page_size >= data.get("totalRecords", 0) or not data.get("records"):
                break
            page += 1
        return counts

    # ── the quality fallback (fallback.py) ────────────────────────────────

    def _paged(self, path: str, **params) -> list[dict]:
        """Every record of a paged endpoint. Its own timeout, because the whole of
        wanted/missing with each series attached is a few thousand records and the
        default 30 seconds is about one page render, not one of these."""
        records: list[dict] = []
        page = 1
        while True:
            r = self.session.get(f"{self.url}/api/v3/{path}",
                                 params={**params, "page": page, "pageSize": 500}, timeout=120)
            r.raise_for_status()
            data = _json(r)
            got = data.get("records") or []
            records += got
            if not got or len(records) >= (data.get("totalRecords") or 0):
                return records
            page += 1

    def missing(self) -> list[dict]:
        """Every monitored episode Sonarr has no file for, each with its series."""
        return self._paged("wanted/missing", monitored="true", includeSeries="true")

    def queued_episode_ids(self) -> set:
        """The episodes something is already downloading."""
        return {r.get("episodeId") for r in self._paged("queue", includeUnknownSeriesItems="false")}

    def releases(self, episode_id: int, timeout: float = 600) -> list[dict]:
        """Sonarr's interactive search for one episode: every release every indexer has, each
        with Sonarr's verdict on it (`rejected`, and `rejections` in its own words). It waits
        on the slowest indexer, which is why the timeout is ten minutes and not thirty seconds."""
        r = self.session.get(f"{self.url}/api/v3/release", params={"episodeId": episode_id},
                             timeout=timeout)
        r.raise_for_status()
        return _json(r)

    def grab(self, release: dict, episode_id: int) -> None:
        """Send one release from that search to the download client, as the Download button
        in Sonarr's own search does. The episode goes with it: the v5 beta falls back to it when
        the cached release has lost track of which episode it was for."""
        r = self.session.post(f"{self.url}/api/v3/release",
                              json={"guid": release.get("guid"), "indexerId": release.get("indexerId"),
                                    "episodeId": episode_id},
                              timeout=120)
        r.raise_for_status()

    def queue(self) -> list[dict]:
        """Every row of Sonarr's download queue, each with its series and episode attached. The
        v5 beta gives one row per episode, so a season pack is a row for each of its episodes,
        all with the one downloadId."""
        return self._paged("queue", includeUnknownSeriesItems="false", includeSeries="true",
                           includeEpisode="true")

    def remove_queued(self, queue_id: int) -> None:
        """Take one download out of the queue as the queue's Remove button does with "Remove
        from client" and "Blocklist release" ticked. Any one row of a pack takes the whole
        download with it. skipRedownload, because whoever calls this searches again itself:
        Sonarr's own search after a blocklist waits on a setting (autoRedownloadFailed)."""
        r = self.session.delete(f"{self.url}/api/v3/queue/{queue_id}",
                                params={"removeFromClient": "true", "blocklist": "true",
                                        "skipRedownload": "true"},
                                timeout=self.timeout)
        r.raise_for_status()

    def blocklist(self) -> list[dict]:
        """Every release on Sonarr's blocklist, each with the episodes it was for. None carries a
        torrent hash (checked on the v5 beta, October 2026): its name and indexer are all there is."""
        return self._paged("blocklist", sortKey="date", sortDirection="descending")

    def imports(self, episode_id: int) -> list[dict]:
        """The most recent imports of one episode, newest first. history/episode is not there on the
        v5 beta; the paged history takes the episode and the event type (3 is an import)."""
        return self._get("history", page=1, pageSize=20, episodeId=episode_id, eventType=3,
                         sortKey="date", sortDirection="descending").get("records") or []

    def search_episodes(self, episode_ids: list[int]) -> dict:
        """Sonarr's automatic search for these episodes, queued as a command: it grabs what its
        own rules take, as the Search button on an episode does."""
        return self._post("command", {"name": "EpisodeSearch", "episodeIds": list(episode_ids)})

    def episode(self, episode_id: int) -> dict:
        return self._get(f"episode/{episode_id}")

    def episode_file(self, file_id: int) -> dict:
        return self._get(f"episodefile/{file_id}")

    def episode_rows(self, series_id: int, images: bool = False) -> list:
        """A series' episodes as Sonarr sends them, for the episode splitter, which reads
        episodeFileId and the rest itself (split/find.py) rather than through Episode. With
        `images`, each carries its pictures too: episode verification reads TVDB's still (the
        "screenshot") from them."""
        if images:
            return self._get("episode", seriesId=series_id, includeImages="true")
        return self._get("episode", seriesId=series_id)

    def episode_files(self, series_id: int) -> list:
        return self._get("episodefile", seriesId=series_id)

    def delete_episode_file(self, file_id: int) -> None:
        """Delete one episode file as Sonarr's own Delete does: the file goes to its recycle bin
        (when it has one set), the episode shows as missing, and nothing is searched for. Episode
        verification's reimport uses it on the original of a file it has put on another episode."""
        r = self.session.delete(f"{self.url}/api/v3/episodefile/{int(file_id)}",
                                timeout=self.timeout)
        r.raise_for_status()

    # ── import ────────────────────────────────────────────────────────────

    def parse(self, release_title: str) -> dict:
        """Ask Sonarr what it makes of a filename before we commit to writing it."""
        return self._get("parse", title=release_title)

    def scan(self, path: str, import_mode: str = "Move") -> dict:
        """Point Sonarr at a finished file. Same code path a torrent import takes.

        Returns the queued command — follow it with wait_for_command, and see
        staging.import_file for why finishing isn't the same as importing.
        """
        return self._post(
            "command",
            {"name": "DownloadedEpisodesScan", "path": path, "importMode": import_mode},
        )

    def command(self, command_id: int) -> dict:
        return self._get(f"command/{command_id}")

    def commands(self) -> list[dict]:
        """Every command Sonarr has queued or running, and those that ended in the last minutes."""
        return self._get("command")

    def import_rejections(self, path: str) -> list[str]:
        """Why Sonarr won't import a file, in its own words.

        A DownloadedEpisodesScan that imports nothing still "completes", and its
        command carries no per-file reason. The manual-import preview does: it
        takes a single file path and lists each rejection ("Not an upgrade for
        existing episode file(s)", ...).
        """
        reasons: list[str] = []
        for item in self._get("manualimport", folder=path, filterExistingFiles="false") or []:
            for rejection in item.get("rejections") or []:
                reason = (rejection.get("reason") or "").strip()
                if reason and reason not in reasons:
                    reasons.append(reason)
        return reasons

    def wait_for_command(self, command_id: int | None, timeout: float, poll: float = 2.0,
                         sleep=time.sleep, clock=time.monotonic) -> dict | None:
        """The command once it has finished, or None if it's still going after
        `timeout` seconds — or there was no command id to follow at all."""
        if command_id is None:
            return None
        deadline = clock() + timeout
        while True:
            state = self.command(command_id)
            if str(state.get("status", "")).lower() in _COMMAND_DONE:
                return state
            if clock() >= deadline:
                return None
            sleep(poll)

    # ── adding a series ───────────────────────────────────────────────────

    def lookup(self, term: str) -> list[dict]:
        """Sonarr's own TVDB search. Used so this project needs no TVDB key.

        Returns records already in the shape POST /series wants, which is the
        other half of why it's worth going through Sonarr: the payload for
        adding a series is the lookup result plus a handful of local fields.
        """
        return self._get("series/lookup", term=term)

    def add_series(self, payload: dict) -> dict:
        """Add one series. The payload is a lookup() record with a quality
        profile, a root folder and addOptions bolted on — see manage.py."""
        created = self._post("series", payload)
        # the library this client has already fetched no longer describes the
        # library. Nothing reads it again inside the add, but the same client
        # answers the rest of the request, and /manage's worklist is filtered
        # against exactly this list — a stale copy would offer the Add button
        # again on the row that was just added.
        self.forget_library()
        return created

    def root_folders(self) -> list[dict]:
        return self._get("rootfolder")

    # ── quality profiles ──────────────────────────────────────────────────

    def quality_profiles(self) -> list[dict]:
        return self._get("qualityprofile")

    def quality_profile_schema(self) -> dict:
        return self._get("qualityprofile/schema")

    def create_quality_profile(self, payload: dict) -> dict:
        return self._post("qualityprofile", payload)
