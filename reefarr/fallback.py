"""The quality fallback: an x264 for an episode that has waited long enough for an x265.

For a Sonarr with a release profile that requires x265 (or HEVC) in every release name. That is a hard gate with no time in it: an episode nobody re-encodes is never grabbed at all,
however good the x264 releases of it are and however long they have been sitting there. Sonarr
has no "after N days, take something else" (checked against v4 and the v5 beta, October 2026),
and a delay profile can't express it either, because the release profile rejects the x264 long
before any delay is weighed.

So this does it from outside. Once a day it asks Sonarr which monitored episodes are missing,
keeps the ones that aired between `grace_days` and `window_days` ago, and runs Sonarr's own
interactive search for each. If Sonarr would take a release it is grabbed. If not, a release is
taken only when the *only* thing Sonarr held against it is that required term: every other rule
(size, language, seeders, the blocklist, the quality profile) still applies, because Sonarr
already applied them and said so in the same answer. The profiles score x265 above x264 and set
their cutoff there, so when an x265 does turn up Sonarr replaces the x264 itself; this only
follows each grab far enough to say so on the page.

It never takes a season pack or a multi-episode release. Importing one writes over every episode
in it, some of which are likely to be x265 already, and Sonarr's import does not re-check the
release profile.

It runs in a container of its own (`reefarr fallback`, the reefarr-fallback service), not
inside the fetch loop: one interactive search asks every indexer and takes about a minute, so a
run is most of an hour, and the fetch loop deliberately exits once a day to pick up a new yt-dlp.

The same container also clears torrents stuck at "downloading metadata", when
`clear_metadata_stalls` is on (see `clear_stalls`), and replaces downloads stalled with no
progress when Sonarr has a release it would take instead, when `clear_stalled_downloads` is on
(see `clear_stalled`). And it lists torrents left behind in one qBittorrent category, when
`leftover_torrents.enabled` is on, which asks qBittorrent and changes nothing (leftovers.py).

What it is doing goes to `.fallback.json` beside config.yml, written by this process alone and
read by the web UI's Quality fallback page. "Run now" on that page leaves `.fallback-asks.json`
for this process to find, the same way the page's other buttons leave notes for the fetch loop.
"""

from __future__ import annotations

import datetime as dt
import json
import logging
import os
import re
import time
from pathlib import Path

from . import leftovers, statefile
from .config import Config
from .sonarr import Sonarr

log = logging.getLogger(__name__)

# Sonarr's own words for a release a release profile's "must contain" turned down. The term
# itself follows ("... required terms: /\b([xh].?265|hevc)\b/i"), so `gate_only` also wants
# 265 in it: a second release profile with a different required term is not this one.
GATE = "Does not contain one of the required terms"
# the same pattern as the x265 (HEVC) custom format, for naming what was grabbed
X265 = re.compile(r"(?i)\b[xh]\.?265\b|\bHEVC\b")

# between two searches. The public indexers rate-limit, and one of them already does
SEARCH_PAUSE = 5
# one interactive search waits on every indexer, and a slow one holds the answer up
SEARCH_TIMEOUT = 600
# how long a grab is followed, to "imported" and then to "replaced by an x265"
FOLLOW_DAYS = 180

# while waiting: how often to look for a "run now", and how often to re-read config.yml, which
# the Settings page writes while this runs
POLL = 5
RELOAD = 60
# How long the file can go unwritten while something is still writing it: once a RELOAD while
# the container waits, and after every search while it runs, where one search can take its whole
# SEARCH_TIMEOUT. Past it, the Quality fallback page says the container isn't answering, and
# Docker's health check (health.py) calls it unhealthy.
QUIET = dt.timedelta(minutes=15)

# how much of each list the file keeps
GRABS_KEPT = 200
EPISODES_KEPT = 500
LOG_KEPT = 200
CLEARED_KEPT = 100
# left-behind torrents, the longest left; the counts beside them are of all there were
LEFTOVERS_KEPT = 200
# how many of one check's new ones get a log line each before the rest are one line
LEFTOVERS_SAID = 10

# Sonarr's own words for a qBittorrent torrent in `metaDL`, a magnet that has not got its metadata
# yet (QBittorrent.cs in Sonarr, and a queue on the v5 beta, October 2026). The first comes
# with status "queued", the second, with DHT off, as a warning, and the status is required too.
# Matched exactly: a reworded Sonarr makes this find nothing, which is the side to fail on when
# what follows removes downloads.
METADATA = ("qBittorrent is downloading metadata",
            "qBittorrent cannot resolve magnet link with DHT disabled")
# how often the queue is looked at for them, while the fallback waits for its next run or is off
STALL_EVERY = dt.timedelta(minutes=5)

# Sonarr's words for a qBittorrent torrent in `stalledDL`: it has its metadata and nobody to fetch
# the rest from. Matched exactly, for METADATA's reason.
STALLED = ("The download is stalled with no connections",)
# How Sonarr's search words every rejection it makes because of what is already in its queue
# ("Release in queue already meets cutoff", "Release in queue is of equal or higher preference"):
# the ones the stalled download itself causes, and so the ones that go once it is removed.
IN_QUEUE = "Release in queue"
# a stalled download with no release to replace it is searched for again after this
STALL_LOOK_AGAIN = dt.timedelta(hours=24)
# Sonarr's interactive search takes from seconds to a minute, so a check makes this many at most
STALL_SEARCHES = 5
CLEARED_KINDS = ("metadata", "stalled")
# A stalled download this far done is left to finish. Replaced, it can lose its
# episode to a release whose seeders turn out to be the indexers' fiction.
NEAR_DONE = 90
# An episode replaced this many times with nothing imported since the first is left alone: by then
# the releases that are left are as dead as the ones that went.
REPLACEMENTS = 2
# how many episodes' counts the file keeps, the newest
STALL_EPISODES_KEPT = 500
# An episode's magnets that never got their metadata are cleared this many times, and then none for
# METADATA_AGAIN after the first: with the VPN or DHT down no magnet gets any, and each search only
# finds the next one to blocklist.
METADATA_REMOVALS = 2
METADATA_AGAIN = dt.timedelta(days=7)
# a name that is nothing but a torrent hash, as qBittorrent shows a magnet before its metadata
HASH_NAME = re.compile(r"[0-9a-f]{40}")
# what a queue row says while its download is getting on with it, or is done and being imported
HEALTHY = ("queued", "paused", "downloading", "completed")

STATES = ("off", "idle", "running")
KINDS = ("x265", "x264")
# what one episode came to on the last run. "grace" is still inside its grace period, and the
# rest are past it: grabbed (or would be, on a dry run), nothing usable, already downloading,
# held over by the grab cap, or the search failed
OUTCOMES = ("grace", "grabbed", "would-grab", "nothing", "queued", "deferred", "error")
COUNTERS = ("past_grace", "in_grace", "searched", "grabbed_x265", "grabbed_x264", "nothing",
            "errors")
TRIGGERS = ("schedule", "asked", "by hand")


def _now() -> dt.datetime:
    return dt.datetime.now(dt.timezone.utc)


def _iso(when: dt.datetime) -> str:
    return when.astimezone(dt.timezone.utc).isoformat(timespec="seconds")


def _when(value) -> dt.datetime | None:
    try:
        when = dt.datetime.fromisoformat(value)
    except (TypeError, ValueError):
        return None
    return when if when.tzinfo else when.replace(tzinfo=dt.timezone.utc)


def quiet(state: dict, now: dt.datetime) -> bool:
    """Whether the file, as read() gives it, has gone unwritten for longer than QUIET, or
    was never written: nothing is there to run the fallback."""
    updated = _when(state.get("updated"))
    return updated is None or now - updated > QUIET


def asks_path(path: str | Path) -> Path:
    """Where the web UI leaves "run now", named from the state file as .downloads-asks.json is
    from .downloads.json, so moving one moves both."""
    path = Path(path)
    return path.with_name(path.name.removesuffix(".json") + "-asks.json")


# ── deciding ─────────────────────────────────────────────────────────────────


def code(episode: dict) -> str:
    """S07E01, or what can be said of it when Sonarr left a number out."""
    season, number = episode.get("seasonNumber"), episode.get("episodeNumber")
    if isinstance(season, int) and isinstance(number, int):
        return f"S{season:02d}E{number:02d}"
    return "S??E??"


def single_episode(release: dict, episode_id: int) -> bool:
    """This episode and nothing else. A season pack or a two-parter would be imported over
    episodes that may already be x265, and the import doesn't look at the release profile."""
    mapped = release.get("mappedEpisodeInfo") or []
    return (not release.get("fullSeason") and len(mapped) == 1
            and isinstance(mapped[0], dict) and mapped[0].get("id") == episode_id)


def gate_only(rejections) -> bool:
    """Turned down for the x265 term and for nothing else."""
    return (bool(rejections) and isinstance(rejections, list)
            and all(isinstance(r, str) and r.startswith(GATE) and "265" in r for r in rejections))


def _rank(release: dict) -> tuple:
    # quality first, then Sonarr's custom-format score, then how well seeded: the order Sonarr's
    # own DownloadDecisionComparer weighs the first two in
    def num(key):
        value = release.get(key)
        return value if isinstance(value, (int, float)) and not isinstance(value, bool) else 0
    return num("qualityWeight"), num("customFormatScore"), num("seeders")


def best(releases: list[dict]) -> dict:
    return max(releases, key=_rank)


def choose(releases: list[dict], episode_id: int) -> tuple[dict | None, list[dict]]:
    """The release to grab for this episode, or None, and the single-episode releases it was
    chosen from (for saying why not). One Sonarr would take beats one it turned down for the
    x265 term alone, however much better the second looks."""
    own = [r for r in releases if isinstance(r, dict) and single_episode(r, episode_id)]
    accepted = [r for r in own if not r.get("rejected")]
    fallback = [r for r in own if r.get("rejected") and gate_only(r.get("rejections"))]
    pool = accepted or fallback
    return (best(pool) if pool else None), own


def why_not(own: list[dict], total: int) -> str:
    """Why nothing was grabbed, in a line: what came back, and what Sonarr said most often.

    Numbers are taken out before counting, so "3.1 GB is larger than 2.9 GB" and "3.4 GB is
    larger than 2.9 GB" are one reason seen twice. The x265 term is left out: every release
    on this page was turned down for it, so saying so says nothing."""
    if not own:
        if not total:
            return "no release of this episode at all"
        return (f"no release of this episode on its own ({total} results, all other episodes, "
                "packs or other shows)")
    reasons: dict[str, int] = {}
    for release in own:
        for reason in release.get("rejections") or []:
            if isinstance(reason, str) and not reason.startswith(GATE):
                key = re.sub(r"\d+(?:\.\d+)?", "#", reason)
                reasons[key] = reasons.get(key, 0) + 1
    top = sorted(reasons.items(), key=lambda kv: -kv[1])[:3]
    said = "; ".join(f"{n}× {reason}" for reason, n in top) or "turned down for the x265 term"
    return f"{len(own)} release{'' if len(own) == 1 else 's'}, none usable: {said}"


def split(missing: list[dict], now: dt.datetime, grace_days: float, window_days: float,
          skip_profiles: set[int]) -> tuple[list[dict], list[dict]]:
    """The missing episodes still inside their grace period, and the ones past it but inside the
    window, newest first. Anything older is left alone on purpose: a Sonarr can be missing
    thousands of episodes that aired years ago, and a fallback that swept those would be a
    library-wide re-grab nobody asked for."""
    grace, window = [], []
    for episode in missing:
        if not isinstance(episode, dict):
            continue
        aired = _when(episode.get("airDateUtc"))
        series = episode.get("series") if isinstance(episode.get("series"), dict) else {}
        if aired is None or series.get("qualityProfileId") in skip_profiles:
            continue
        age = (now - aired).total_seconds() / 86400
        if 0 <= age < grace_days:
            grace.append(episode)
        elif grace_days <= age <= window_days:
            window.append(episode)
    window.sort(key=lambda e: _when(e.get("airDateUtc")), reverse=True)
    return grace, window


def is_x265(episode_file: dict) -> bool:
    """Whether the file Sonarr holds for an episode is x265, by any of the three things that can
    say so: its custom-format score, its name, or the codec Sonarr read out of it."""
    media = episode_file.get("mediaInfo") if isinstance(episode_file.get("mediaInfo"), dict) else {}
    codec = media.get("videoCodec")
    score = episode_file.get("customFormatScore")
    return ((isinstance(score, int) and not isinstance(score, bool) and score > 0)
            or bool(X265.search(str(episode_file.get("relativePath") or "")))
            or (isinstance(codec, str) and codec.upper() in ("X265", "HEVC", "H265")))


def failed(exc: Exception) -> str:
    """An exception as a page may show it: its type, and Sonarr's status where there was one.
    Never str(exc), which quotes the address, and the address can carry a proxy login."""
    response = getattr(exc, "response", None)
    status = getattr(response, "status_code", None)
    return f"{type(exc).__name__}{f' {status}' if isinstance(status, int) else ''}"


# ── when ─────────────────────────────────────────────────────────────────────


def next_run_after(now: dt.datetime, run_at: str) -> dt.datetime:
    """The next `run_at` (HH:MM, this container's local time) strictly after `now`.

    Worked out on the naive local clock and only then given its offset, so a run due on the
    far side of a daylight-saving change gets that day's offset and not today's."""
    hour, minute = (int(part) for part in run_at.split(":"))
    local = now.astimezone().replace(tzinfo=None)
    due = local.replace(hour=hour, minute=minute, second=0, microsecond=0)
    if due <= local:
        due += dt.timedelta(days=1)
    return due.astimezone()


# ── the file ─────────────────────────────────────────────────────────────────


def _count(value) -> int | None:
    return statefile.whole(value, 0, statefile.ID_MAX)


def _run(raw) -> dict | None:
    if not isinstance(raw, dict):
        return None
    started = statefile.stamp(raw.get("started"), aware=True)
    if started is None:
        return None
    run = {"started": started,
           "finished": statefile.stamp(raw.get("finished"), aware=True),
           "trigger": raw.get("trigger") if raw.get("trigger") in TRIGGERS else None,
           "dry_run": raw.get("dry_run") is True,
           "note": statefile.text(raw.get("note"), statefile.REASON_CHARS) or ""}
    for key in COUNTERS:
        run[key] = _count(raw.get(key)) or 0
    return run


def _grab(raw) -> dict | None:
    if not isinstance(raw, dict):
        return None
    at = statefile.stamp(raw.get("at"), aware=True)
    episode_id = statefile.whole(raw.get("episode_id"), 1, statefile.ID_MAX)
    kind = raw.get("kind") if raw.get("kind") in KINDS else None
    release = statefile.text(raw.get("release"))
    if at is None or episode_id is None or kind is None or release is None:
        return None
    return {"at": at, "episode_id": episode_id, "kind": kind, "release": release,
            "series": statefile.text(raw.get("series")) or "",
            "code": statefile.text(raw.get("code"), 20) or "",
            "quality": statefile.text(raw.get("quality"), 60) or "",
            "size": statefile.whole(raw.get("size"), 0, statefile.NUMBER_MAX),
            "indexer": statefile.text(raw.get("indexer"), 100) or "",
            "dry_run": raw.get("dry_run") is True,
            "imported": statefile.stamp(raw.get("imported"), aware=True),
            "x265": statefile.stamp(raw.get("x265"), aware=True)}


def _episode(raw) -> dict | None:
    if not isinstance(raw, dict):
        return None
    episode_id = statefile.whole(raw.get("episode_id"), 1, statefile.ID_MAX)
    outcome = raw.get("outcome") if raw.get("outcome") in OUTCOMES else None
    if episode_id is None or outcome is None:
        return None
    return {"episode_id": episode_id, "outcome": outcome,
            "series": statefile.text(raw.get("series")) or "",
            "code": statefile.text(raw.get("code"), 20) or "",
            "title": statefile.text(raw.get("title")) or "",
            "aired": statefile.stamp(raw.get("aired"), aware=True),
            "allowed": statefile.stamp(raw.get("allowed"), aware=True),
            "detail": statefile.text(raw.get("detail"), statefile.REASON_CHARS) or "",
            "checked": statefile.stamp(raw.get("checked"), aware=True)}


def _line(raw) -> dict | None:
    if not isinstance(raw, dict):
        return None
    at = statefile.stamp(raw.get("at"), aware=True)
    line = statefile.text(raw.get("line"), statefile.REASON_CHARS)
    return {"at": at, "line": line} if at is not None and line is not None else None


def _cleared(raw) -> dict | None:
    if not isinstance(raw, dict):
        return None
    at = statefile.stamp(raw.get("at"), aware=True)
    release = statefile.text(raw.get("release"))
    if at is None or release is None:
        return None
    return {"at": at, "release": release,
            "series": statefile.text(raw.get("series")) or "",
            "codes": statefile.text(raw.get("codes"), 40) or "",
            "added": statefile.stamp(raw.get("added"), aware=True),
            "indexer": statefile.text(raw.get("indexer"), 100) or "",
            "searched": raw.get("searched") is True,
            "detail": statefile.text(raw.get("detail"), statefile.REASON_CHARS) or "",
            # a row written before stalled downloads were cleared says no kind, and is a metadata one
            "kind": raw.get("kind") if raw.get("kind") in CLEARED_KINDS else "metadata",
            "why": statefile.text(raw.get("why"), statefile.REASON_CHARS) or ""}


def _watched(raw) -> dict | None:
    if not isinstance(raw, dict):
        return None
    sizeleft = statefile.whole(raw.get("sizeleft"), 0, statefile.NUMBER_MAX)
    since = statefile.stamp(raw.get("since"), aware=True)
    if sizeleft is None or since is None:
        return None
    return {"sizeleft": sizeleft, "since": since,
            "looked": statefile.stamp(raw.get("looked"), aware=True)}


def _episode_count(raw) -> dict | None:
    if not isinstance(raw, dict):
        return None
    replaced = statefile.whole(raw.get("replaced"), 1, 1000)
    first = statefile.stamp(raw.get("first"), aware=True)
    return {"replaced": replaced, "first": first} if replaced is not None and first else None


def _episode_counts(raw) -> dict:
    """Each episode's replacements by the stalled check, by episode id as text. An entry that can't
    be read is left out, which only starts that episode's count again."""
    if not isinstance(raw, dict):
        return {}
    out = {}
    for key, value in raw.items():
        entry = _episode_count(value)
        if isinstance(key, str) and key.isdigit() and len(key) <= 10 and entry is not None:
            out[key] = entry
    return out


def _watch(raw) -> dict:
    """The stalled downloads being timed, by download id. An entry that can't be read is left
    out, which only restarts that download's clock."""
    if not isinstance(raw, dict):
        return {}
    out = {}
    for key, value in raw.items():
        name, entry = statefile.text(key, 100), _watched(value)
        if name and entry is not None:
            out[name] = entry
    return out


def _metadata_watch(raw) -> dict:
    """When each download was first seen at "downloading metadata", by download id. An entry that
    can't be read is left out, which only restarts that download's clock."""
    out = {}
    for key, value in raw.items() if isinstance(raw, dict) else ():
        name, since = statefile.text(key, 100), statefile.stamp(value, aware=True)
        if name and since is not None:
            out[name] = since
    return out


def _leftover(raw) -> dict | None:
    if not isinstance(raw, dict):
        return None
    name = statefile.text(raw.get("name"))
    kind = raw.get("kind") if raw.get("kind") in leftovers.KINDS else None
    added = statefile.stamp(raw.get("added"), aware=True)
    if not name or kind is None or added is None:
        return None
    return {"hash": statefile.text(raw.get("hash"), 100) or "", "name": name, "kind": kind,
            "added": added, "finished": statefile.stamp(raw.get("finished"), aware=True),
            "percent": statefile.whole(raw.get("percent"), 0, 100),
            "state": statefile.text(raw.get("state"), 40) or "",
            "size": statefile.whole(raw.get("size"), 0, statefile.NUMBER_MAX)}


def _rows(raw, read, limit: int) -> list[dict]:
    if not isinstance(raw, list):
        return []
    return [row for row in (read(item) for item in raw[:limit]) if row is not None]


def read(path: str | Path) -> dict:
    """The file as last written, a field at a time.

    Read like every state file here: missing, truncated, not JSON or the wrong shape is
    nothing written, a value of the wrong kind is no value, and a row with something wrong in
    the fields that make it a row (a grab with no episode or no release) is left out while its
    neighbours stay. Never raises, never rewrites the file. Every stamp must say its zone,
    because the page subtracts each from an aware now.

    The fallback process reads its own file back through here when it starts, so what a
    hostile edit put in it is not written back."""
    raw = statefile.load(path)
    raw = raw if isinstance(raw, dict) else {}
    return {"state": raw.get("state") if raw.get("state") in STATES else None,
            "progress": statefile.text(raw.get("progress"), statefile.REASON_CHARS) or "",
            "next_run": statefile.stamp(raw.get("next_run"), aware=True),
            "updated": statefile.stamp(raw.get("updated"), aware=True),
            "run": _run(raw.get("run")),
            "grabs": _rows(raw.get("grabs"), _grab, GRABS_KEPT),
            "episodes": _rows(raw.get("episodes"), _episode, EPISODES_KEPT),
            "log": _rows(raw.get("log"), _line, LOG_KEPT),
            "cleared": _rows(raw.get("cleared"), _cleared, CLEARED_KEPT),
            "stall_watch": _watch(raw.get("stall_watch")),
            "stall_episodes": _episode_counts(raw.get("stall_episodes")),
            "metadata_watch": _metadata_watch(raw.get("metadata_watch")),
            "metadata_episodes": _episode_counts(raw.get("metadata_episodes")),
            "stalls_checked": statefile.stamp(raw.get("stalls_checked"), aware=True),
            "leftovers": _rows(raw.get("leftovers"), _leftover, LEFTOVERS_KEPT),
            "leftovers_category": statefile.text(raw.get("leftovers_category")) or "",
            "leftovers_checked": statefile.stamp(raw.get("leftovers_checked"), aware=True),
            "leftovers_total": _count(raw.get("leftovers_total")) or 0,
            "leftovers_finished": _count(raw.get("leftovers_finished")) or 0,
            "leftovers_unread": _count(raw.get("leftovers_unread")) or 0,
            "leftovers_failed": _line(raw.get("leftovers_failed"))}


class Store:
    """The fallback process's side of the file: everything it says, written as it happens, so the
    page can follow a run that takes most of an hour."""

    def __init__(self, path: str | Path, clock=_now):
        self.path = Path(path)
        self.clock = clock
        self.data = read(path)
        run = self.data["run"]
        if run is not None and run["finished"] is None:
            # the process went while a run was going (a restart, a deploy). Said, so the page
            # doesn't go on showing a run that nothing is running
            run["finished"] = _iso(self.clock())
            run["note"] = run["note"] or "stopped part way: the container restarted"
        self.data["state"] = None

    def save(self) -> None:
        self.data["updated"] = _iso(self.clock())
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            statefile.replace(self.path, json.dumps(self.data).encode("utf-8"))
        except OSError as exc:
            # the grabs still happen; it's the page that goes without
            log.warning("could not write %s: %s", self.path.name, exc)

    def say(self, line: str) -> None:
        log.info("%s", line)
        self.data["log"] = (self.data["log"] + [{"at": _iso(self.clock()), "line": line}])[-LOG_KEPT:]
        self.save()

    # off() and idle() write every time, though nothing in them may have changed: the Daemon
    # calls one of them each RELOAD, and that write is how the page tells a container that is
    # waiting from one that has stopped (web._FALLBACK_QUIET)

    def off(self) -> None:
        self.data.update(state="off", progress="", next_run=None)
        self.save()

    def idle(self, next_run: dt.datetime) -> None:
        self.data.update(state="idle", progress="", next_run=_iso(next_run))
        self.save()

    def begin(self, trigger: str, dry_run: bool) -> None:
        self.data.update(state="running", progress="asking Sonarr what's missing", episodes=[])
        self.data["run"] = {"started": _iso(self.clock()), "finished": None, "trigger": trigger,
                            "dry_run": dry_run, "note": "", **{key: 0 for key in COUNTERS}}
        self.save()

    def progress(self, text: str) -> None:
        self.data["progress"] = text
        self.save()

    def count(self, **counts) -> None:
        self.data["run"].update(counts)
        self.save()

    def bump(self, key: str) -> None:
        self.data["run"][key] += 1
        self.save()

    def episode(self, episode: dict, outcome: str, detail: str = "",
                allowed: dt.datetime | None = None) -> None:
        series = episode.get("series") if isinstance(episode.get("series"), dict) else {}
        row = {"episode_id": episode.get("id"), "outcome": outcome,
               "series": str(series.get("title") or ""), "code": code(episode),
               "title": str(episode.get("title") or ""), "aired": episode.get("airDateUtc"),
               "allowed": _iso(allowed) if allowed else None, "detail": detail[:statefile.REASON_CHARS],
               "checked": _iso(self.clock())}
        rows = [r for r in self.data["episodes"] if r["episode_id"] != row["episode_id"]]
        self.data["episodes"] = (rows + [row])[-EPISODES_KEPT:]
        self.save()

    def grabbed(self, episode: dict, release: dict, kind: str, dry_run: bool) -> None:
        series = episode.get("series") if isinstance(episode.get("series"), dict) else {}
        quality = ((release.get("quality") or {}).get("quality") or {}).get("name")
        size = release.get("size")
        row = {"at": _iso(self.clock()), "episode_id": episode.get("id"), "kind": kind,
               "release": str(release.get("title") or ""), "series": str(series.get("title") or ""),
               "code": code(episode), "quality": str(quality or ""),
               "size": size if isinstance(size, int) and not isinstance(size, bool) else None,
               "indexer": str(release.get("indexer") or ""), "dry_run": dry_run,
               "imported": None, "x265": None}
        self.data["grabs"] = ([row] + self.data["grabs"])[:GRABS_KEPT]
        self.save()

    def cleared(self, item: dict, searched: bool, detail: str, kind: str = "metadata",
                why: str = "") -> None:
        row = {"at": _iso(self.clock()), "release": item["release"], "series": item["series"],
               "codes": item["codes"], "added": _iso(item["added"]), "indexer": item["indexer"],
               "searched": searched, "detail": detail[:statefile.REASON_CHARS], "kind": kind,
               "why": why[:statefile.REASON_CHARS]}
        self.data["cleared"] = ([row] + self.data["cleared"])[:CLEARED_KEPT]
        self.save()

    def stalls_checked(self) -> None:
        self.data["stalls_checked"] = _iso(self.clock())
        self.save()

    def _watching(self, category: str) -> None:
        """What was found in one category says nothing about another."""
        if self.data["leftovers_category"] != category:
            self.data.update(leftovers=[], leftovers_category=category, leftovers_checked=None,
                             leftovers_total=0, leftovers_finished=0, leftovers_unread=0,
                             leftovers_failed=None)

    def leftovers_found(self, category: str, found: list[dict], unread: int) -> list[dict]:
        """One check's answer, in place of the last. Returns the rows kept that weren't in the
        last one as the same kind, which is what the log has still to say."""
        self._watching(category)
        before = {(r["hash"] or r["name"], r["kind"]) for r in self.data["leftovers"]}
        rows = [{**r, "added": _iso(r["added"]),
                 "finished": _iso(r["finished"]) if r["finished"] else None}
                for r in found[:LEFTOVERS_KEPT]]
        rows = [row for row in map(_leftover, rows) if row is not None]
        self.data.update(leftovers=rows, leftovers_total=len(found),
                         leftovers_finished=sum(r["kind"] == "finished" for r in found),
                         leftovers_unread=unread, leftovers_checked=_iso(self.clock()),
                         leftovers_failed=None)
        self.save()
        return [r for r in rows if (r["hash"] or r["name"], r["kind"]) not in before]

    def leftovers_not_checked(self, category: str, why: str) -> bool:
        """A check that failed. The last list stays, with when it was made, and the failure beside
        it, dated from when it began. Whether this is news: not the same failure as last time."""
        self._watching(category)
        last = self.data["leftovers_failed"]
        news = last is None or last["line"] != why
        if news:
            self.data["leftovers_failed"] = {"at": _iso(self.clock()), "line": why}
        self.save()
        return news

    def finish(self, note: str = "") -> None:
        self.data["run"].update(finished=_iso(self.clock()), note=note[:statefile.REASON_CHARS])
        self.data.update(state="idle", progress="")
        self.save()


# ── the web UI's note ────────────────────────────────────────────────────────


def ask(path: str | Path) -> bool:
    """"Run now", from the page. Whether it was written. Through statefile.replace, like
    take(), because the web container writes the note and the fallback clears it."""
    path = asks_path(path)
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        statefile.replace(path, json.dumps({"asked": _iso(_now())}).encode("utf-8"))
    except OSError as exc:
        log.warning("could not write %s: %s", path.name, exc)
        return False
    return True


def asked(path: str | Path) -> str | None:
    """When "run now" was pressed, if nothing has picked it up yet."""
    raw = statefile.load(asks_path(path))
    return statefile.stamp(raw.get("asked"), aware=True) if isinstance(raw, dict) else None


def take(path: str | Path) -> bool:
    """Claim a "run now", if there is one. Claimed only once it's cleared: a note that can't be
    cleared would be a run after every run, for good, so it waits for a writable /config."""
    if asked(path) is None:
        return False
    try:
        statefile.replace(asks_path(path), b"{}")
    except OSError:
        return False
    return True


# ── a run ────────────────────────────────────────────────────────────────────


def follow(sonarr, store: Store, now: dt.datetime) -> None:
    """Each recent grab on to "imported", and each x264 one on to the x265 that replaced it.
    A grab whose episode Sonarr can't be asked about is left for the next run."""
    changed = False
    for grab in store.data["grabs"]:
        if grab["dry_run"] or grab["x265"] or (grab["imported"] and grab["kind"] == "x265"):
            continue
        at = _when(grab["at"])
        if at is None or (now - at).days > FOLLOW_DAYS:
            continue
        try:
            episode = sonarr.episode(grab["episode_id"])
            if not episode.get("hasFile") or not episode.get("episodeFileId"):
                continue
            held = sonarr.episode_file(episode["episodeFileId"])
        except Exception:  # noqa: BLE001 - asked again next run
            continue
        added = statefile.stamp(held.get("dateAdded"), aware=True) or _iso(now)
        if not grab["imported"]:
            grab["imported"] = added
            changed = True
        if grab["kind"] == "x264" and is_x265(held):
            grab["x265"] = added
            changed = True
            store.say(f"{grab['series']} {grab['code']}: an x265 replaced the x264")
    if changed:
        store.save()


def _profile_ids(sonarr, names: list[str], store: Store) -> set[int]:
    profiles = {str(p.get("name") or "").casefold(): p.get("id") for p in sonarr.quality_profiles()}
    unknown = [name for name in names if name.casefold() not in profiles]
    if unknown:
        store.say(f"fallback.skip_profiles names {', '.join(unknown)}, which Sonarr has no "
                  "quality profile called")
    return {profiles[name.casefold()] for name in names if name.casefold() in profiles}


def run(cfg, sonarr, store: Store, trigger: str, *, dry_run: bool = False,
        pause: float = SEARCH_PAUSE, wait=time.sleep) -> None:
    """One pass over the episodes past their grace period. A search that fails is that
    episode's error and the rest go on; Sonarr not answering the first questions ends the run."""
    spec = cfg.fallback
    store.begin(trigger, dry_run)
    store.say(f"run started ({trigger}{', dry run: nothing is grabbed' if dry_run else ''})")
    now = store.clock()
    note = ""
    try:
        follow(sonarr, store, now)
        skip = _profile_ids(sonarr, spec.skip_profiles, store)
        missing = sonarr.missing()
        queued = sonarr.queued_episode_ids()
        grace, window = split(missing, now, spec.grace_days, spec.window_days, skip)
        store.count(in_grace=len(grace), past_grace=len(window))
        for episode in grace:
            aired = _when(episode.get("airDateUtc"))
            store.episode(episode, "grace", allowed=aired + dt.timedelta(days=spec.grace_days))
        grabs = 0
        for i, episode in enumerate(window, 1):
            series = episode.get("series") or {}
            label = f"{series.get('title') or 'a series'} {code(episode)}"
            store.progress(f"searching {i} of {len(window)}: {label}")
            if episode.get("id") in queued:
                store.episode(episode, "queued", "already downloading")
                continue
            if grabs >= spec.max_grabs:
                store.episode(episode, "deferred", f"the cap of {spec.max_grabs} grabs a run was "
                                                   "reached; the next run looks again")
                continue
            try:
                results = sonarr.releases(episode["id"])
                store.bump("searched")
                chosen, own = choose(results if isinstance(results, list) else [], episode["id"])
                if chosen is None:
                    store.bump("nothing")
                    store.episode(episode, "nothing", why_not(own, len(results)))
                else:
                    kind = "x265" if X265.search(str(chosen.get("title") or "")) else "x264"
                    if not dry_run:
                        sonarr.grab(chosen, episode["id"])
                    grabs += 1
                    store.grabbed(episode, chosen, kind, dry_run)
                    store.bump(f"grabbed_{kind}")
                    size = chosen.get("size")
                    gb = f", {size / 1e9:.2f} GB" if isinstance(size, int) and size > 0 else ""
                    store.episode(episode, "would-grab" if dry_run else "grabbed",
                                  f"{kind}: {chosen.get('title')}{gb}")
                    store.say(f"{label}: {'would grab' if dry_run else 'grabbed'} {kind} "
                              f"{chosen.get('title')}{gb}")
            except Exception as exc:  # noqa: BLE001 - one episode's failure is that episode's
                log.warning("search for %s failed", label, exc_info=True)
                store.bump("errors")
                store.episode(episode, "error", f"the search failed: {failed(exc)}")
                store.say(f"{label}: the search failed: {failed(exc)}")
            if i < len(window):
                wait(pause)
    except Exception as exc:  # noqa: BLE001 - said on the page, and the process goes on
        log.warning("the run stopped", exc_info=True)
        store.bump("errors")
        note = f"the run stopped: {failed(exc)}"
        store.say(note)
    run_ = store.data["run"]
    store.finish(note)
    store.say(f"run finished: {run_['past_grace']} past the grace period, {run_['in_grace']} in "
              f"it, {run_['grabbed_x265']} x265 and {run_['grabbed_x264']} x264 grabbed, "
              f"{run_['nothing']} with nothing usable, {run_['errors']} errors")


# ── downloads stuck at "downloading metadata" ────────────────────────────────


def _id(value) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def _codes(codes: list[str]) -> str:
    """One episode's code, or the first and last of a pack's."""
    codes = sorted(set(codes))
    return codes[0] if len(codes) == 1 else f"{codes[0]}–{codes[-1]}"


def stalled(queue, now: dt.datetime, minutes: float) -> list[dict]:
    """The downloads in Sonarr's queue that have sat at "downloading metadata" for longer than
    `minutes`, oldest first, one each however many episode rows Sonarr gives it.

    Only a torrent in Sonarr's queue with one of METADATA's messages, a grab time and an episode.
    A row with no grab time has no age, and one with no episode has nothing to search for
    again: both are left where they are. So is a stalled torrent that has its metadata and no
    seeds, and one qBittorrent says has lost its files: those are other problems."""
    found: dict[str, dict] = {}
    for row in queue if isinstance(queue, list) else []:
        if not isinstance(row, dict):
            continue
        queue_id, episode_id = _id(row.get("id")), _id(row.get("episodeId"))
        added = _when(row.get("added")) if isinstance(row.get("added"), str) else None
        if (queue_id is None or episode_id is None or added is None
                or str(row.get("protocol") or "").lower() != "torrent"
                or str(row.get("status") or "").lower() not in ("queued", "warning")
                or row.get("errorMessage") not in METADATA
                or (now - added).total_seconds() <= minutes * 60):
            continue
        series = row.get("series") if isinstance(row.get("series"), dict) else {}
        episode = row.get("episode") if isinstance(row.get("episode"), dict) else {}
        key = str(row.get("downloadId") or f"queue {queue_id}")
        item = found.setdefault(key, {
            "download_id": key, "queue_id": queue_id, "added": added,
            "release": str(row.get("title") or ""), "series": str(series.get("title") or ""),
            "indexer": str(row.get("indexer") or ""), "episode_ids": [], "code_list": []})
        if episode_id not in item["episode_ids"]:
            item["episode_ids"].append(episode_id)
            item["code_list"].append(code(episode))
    items = sorted(found.values(), key=lambda item: item["added"])
    for item in items:
        item["episode_ids"].sort()
        item["codes"] = _codes(item.pop("code_list"))
    return items


def how_long(age: dt.timedelta) -> str:
    minutes = int(age.total_seconds() // 60)
    if minutes < 120:
        return f"{minutes} minutes"
    if minutes < 48 * 60:
        return f"{minutes // 60} hours"
    return f"{minutes // (24 * 60)} days"


def clear_stalls(sonarr, store: Store, now: dt.datetime, minutes: float, *, dry_run: bool,
                 said: set) -> None:
    """Every download stalled() finds that has been seen so for `minutes`: out of qBittorrent and
    onto Sonarr's blocklist in one call, then a search for its episodes, so Sonarr grabs another
    release of them. The blocklist is what stops that search taking the same dead magnet again.

    Timed from when it was first seen at "downloading metadata" and not from the grab: one that
    waited its turn in qBittorrent has had no time to find a peer. An episode cleared
    METADATA_REMOVALS times is left alone until METADATA_AGAIN after the first of them.

    Whatever Sonarr grabbed is cleared, not only the fallback's grabs: a magnet with no peers is
    as stuck whoever sent it. A failed removal is said once and the download tried again next
    time; it is not searched for, since the dead one would still be in the queue. A dry run says
    once what it would remove and removes nothing. `said` is the Daemon's, and holds what has been
    said once already. Sonarr not answering for the queue itself is the caller's to say."""
    found = stalled(sonarr.queue(), now, 0)
    before = store.data["metadata_watch"]
    watch = {}
    for item in found:
        since = before.get(item["download_id"])
        watch[item["download_id"]] = since if (_when(since) or now) < now else _iso(now)
    store.data["metadata_watch"] = watch
    counts = store.data["metadata_episodes"] = {
        key: count for key, count in store.data["metadata_episodes"].items()
        if dt.timedelta(0) <= now - (_when(count["first"]) or now) < METADATA_AGAIN}
    for item in found:
        if now - _when(watch[item["download_id"]]) < dt.timedelta(minutes=minutes):
            continue
        label = f"{item['series'] or 'a series'} {item['codes']}"
        sat = f"stuck downloading metadata for {how_long(now - item['added'])}"
        episodes = [str(e) for e in item["episode_ids"]]
        spent = [counts[e] for e in episodes if e in counts and counts[e]["replaced"] >= METADATA_REMOVALS]
        if spent:
            if ("left", item["download_id"]) not in said:
                said.add(("left", item["download_id"]))
                again = min(_when(count["first"]) for count in spent) + METADATA_AGAIN
                store.say(f"{label}: left alone, {sat}: {METADATA_REMOVALS} releases of it already "
                          f"removed; none is before {_iso(again)[:10]}")
            continue
        if dry_run:
            if item["download_id"] not in said:
                said.add(item["download_id"])
                store.say(f"{label}: would remove {item['release']}, {sat} (dry run)")
            continue
        try:
            sonarr.remove_queued(item["queue_id"])
        except Exception as exc:  # noqa: BLE001 - that download's, tried again next time
            log.warning("removing %s from Sonarr's queue failed", label, exc_info=True)
            if ("remove", item["download_id"]) not in said:
                said.add(("remove", item["download_id"]))
                store.say(f"{label}: could not remove {item['release']} from Sonarr's queue: "
                          f"{failed(exc)}")
            continue
        for e in episodes:
            counts.setdefault(e, {"replaced": 0, "first": _iso(now)})["replaced"] += 1
        for e in sorted(counts, key=lambda e: counts[e]["first"])[:-STALL_EPISODES_KEPT]:
            del counts[e]
        try:
            sonarr.search_episodes(item["episode_ids"])
            searched, detail = True, "blocklisted, searching again"
        except Exception as exc:  # noqa: BLE001 - removed all the same, and said so
            log.warning("the search for %s failed", label, exc_info=True)
            searched, detail = False, f"blocklisted, but the search failed: {failed(exc)}"
        store.cleared(item, searched, detail)
        store.say(f"{label}: removed {item['release']}, {sat}; {detail}")
    store.stalls_checked()


# ── downloads stalled with no progress ───────────────────────────────────────


def stalled_downloads(queue, now: dt.datetime, hours: float,
                      watch: dict) -> tuple[list[dict], dict]:
    """The stalled downloads due a look, longest without progress first, and the watch as it
    stands after this queue.

    The watch is each stalled download's size left and since when it has been that: a drop
    restarts the clock, and so does a rise (a recheck or a re-add is not the download that sat).
    A download first seen now is timed from now, since nothing says how long it really sat. One
    no longer stalled, or gone, drops out, so if it stalls again its clock starts again. Due means
    past `hours` with no progress and not looked at in the last STALL_LOOK_AGAIN.

    Only a torrent with STALLED's message, a download id, a grab time, a size left and one
    episode. A pack is left alone: a release to replace it is a different search."""
    rows: dict[str, list[dict]] = {}
    for row in queue if isinstance(queue, list) else []:
        if not isinstance(row, dict):
            continue
        download_id = row.get("downloadId")
        sizeleft = row.get("sizeleft")
        if (_id(row.get("id")) is None or _id(row.get("episodeId")) is None
                or not isinstance(download_id, str) or not download_id
                or not isinstance(row.get("added"), str) or _when(row.get("added")) is None
                or _id(sizeleft) is None or sizeleft < 0
                or str(row.get("protocol") or "").lower() != "torrent"
                or str(row.get("status") or "").lower() != "warning"
                or row.get("errorMessage") not in STALLED):
            continue
        rows.setdefault(download_id, []).append(row)
    found, kept = [], {}
    for download_id, group in rows.items():
        if len({row["episodeId"] for row in group}) != 1:
            continue
        row = group[0]
        sizeleft = row["sizeleft"]
        before = watch.get(download_id) if isinstance(watch, dict) else None
        if before is None or before["sizeleft"] != sizeleft:
            entry = {"sizeleft": sizeleft, "since": _iso(now), "looked": None}
        else:
            entry = dict(before)
        kept[download_id] = entry
        since, looked = _when(entry["since"]), _when(entry["looked"])
        if since is None or now - since < dt.timedelta(hours=hours):
            continue
        if looked is not None and now - looked < STALL_LOOK_AGAIN:
            continue
        series = row.get("series") if isinstance(row.get("series"), dict) else {}
        episode = row.get("episode") if isinstance(row.get("episode"), dict) else {}
        size = row.get("size")
        done = (1 - sizeleft / size) if _id(size) is not None and size > 0 else 0
        found.append({"download_id": download_id, "queue_id": row["id"],
                      "added": _when(row["added"]), "since": since,
                      "release": str(row.get("title") or ""), "series": str(series.get("title") or ""),
                      "indexer": str(row.get("indexer") or ""), "episode_ids": [row["episodeId"]],
                      "codes": code(episode), "percent": max(0, min(100, int(done * 100)))})
    found.sort(key=lambda item: item["since"])
    return found, kept


def release_name(title) -> str:
    """A release's name with each indexer's spelling of it taken out: lower case, tracker tags in
    square brackets dropped, and every run of punctuation one space. "Salt.and.Pepper.Quiz.Night.
    S09E05.1080p.x265-GRPTWO" from one indexer and "Salt and Pepper Quiz Night S09E05 1080p x265 GRPTWO"
    from another are the same torrent, and Sonarr, matching its blocklist by name and indexer,
    grabbed the second the moment the first was blocklisted."""
    text = re.sub(r"\[[^\]]*\]", " ", str(title or "")).lower()
    return " ".join(re.sub(r"[^0-9a-z]+", " ", text).split())


def dead_names(blocklist) -> dict[int, set[str]]:
    """The names on Sonarr's blocklist, by episode: what has been tried and removed, from whichever
    indexer, by this or by hand."""
    out: dict[int, set[str]] = {}
    for entry in blocklist if isinstance(blocklist, list) else []:
        if not isinstance(entry, dict) or not isinstance(entry.get("episodeIds"), list):
            continue
        name = release_name(entry.get("sourceTitle")) if isinstance(entry.get("sourceTitle"), str) else ""
        if not name:
            continue
        for episode_id in entry["episodeIds"]:
            if _id(episode_id) is not None:
                out.setdefault(episode_id, set()).add(name)
    return out


def alternatives(releases, item: dict, dead=frozenset()) -> list[dict]:
    """The releases from Sonarr's search that it would take once the stalled one is out of its
    queue: this episode alone, a release other than the stalled one and other than everything
    `dead` names (the blocklist's names for the episode), and turned down for nothing but what is
    in the queue. The same release is the same name, however an indexer spells it (release_name),
    or the same hash. Everything else Sonarr holds against a release (seeders, size, the x265
    term) still rules it out."""
    episode_id = item["episode_ids"][0]
    own = release_name(item["release"])
    out = []
    for release in releases if isinstance(releases, list) else []:
        if not isinstance(release, dict) or not single_episode(release, episode_id):
            continue
        name = release_name(release.get("title"))
        if (name == own or name in dead
                or str(release.get("infoHash") or "").upper() == item["download_id"].upper()):
            continue
        rejections = release.get("rejections") or []
        if all(isinstance(r, str) and r.startswith(IN_QUEUE) for r in rejections):
            out.append(release)
    return out


def _seeders(release: dict) -> int:
    value = release.get("seeders")
    return value if _id(value) is not None else 0


def healthy_others(queue) -> dict[int, set[str]]:
    """The download ids of each episode's healthy downloads in Sonarr's queue: no error, nothing
    Sonarr is warning about. A stalled download with one of these beside it has already been
    replaced, by this check when its removal failed after the grab, or by hand."""
    out: dict[int, set[str]] = {}
    for row in queue if isinstance(queue, list) else []:
        if not isinstance(row, dict) or _id(row.get("episodeId")) is None:
            continue
        download_id = row.get("downloadId")
        if (isinstance(download_id, str) and download_id and not row.get("errorMessage")
                and str(row.get("status") or "").lower() in HEALTHY
                and str(row.get("trackedDownloadStatus") or "ok").lower() == "ok"):
            out.setdefault(row["episodeId"], set()).add(download_id)
    return out


def clear_stalled(sonarr, store: Store, now: dt.datetime, hours: float, *, dry_run: bool,
                  said: set) -> None:
    """Every stalled download stalled_downloads() says is due, up to STALL_SEARCHES of them: a
    search for its episode, and only if that finds an alternative, the best of them grabbed, and
    then the stalled one out of qBittorrent and onto the blocklist. Not Sonarr's own search: on the
    box (2026-10-28) that grabbed the release just removed, listed by another indexer, for four
    episodes of five. With nothing to replace it, or a grab Sonarr won't take, the download stays,
    because a stalled download is still the only chance of that episode, and it is looked at again
    a day later. One with a healthy download of its episode beside it is only removed. A dry run
    searches and says what it would grab and remove. Sonarr not answering for the queue itself is
    the caller's to say."""
    queue = sonarr.queue()
    due, watch = stalled_downloads(queue, now, hours, store.data["stall_watch"])
    store.data["stall_watch"] = watch
    others = healthy_others(queue)
    counts = store.data["stall_episodes"]
    # read once a check, and only when something is due: a blocklist that can't be read ends the
    # check, since without it a dead release can't be told from a live one
    dead = dead_names(sonarr.blocklist()) if due else {}
    for item in due[:STALL_SEARCHES]:
        label = f"{item['series'] or 'a series'} {item['codes']}"
        sat = (f"stalled {how_long(now - item['since'])} with no progress at "
               f"{item['percent']}%")
        watch[item["download_id"]]["looked"] = _iso(now)
        episode_id = item["episode_ids"][0]
        if HASH_NAME.fullmatch(release_name(item["release"])):
            store.say(f"{label}: left alone, {sat}: it has no release name to tell it from another "
                      "listing of the same torrent")
            continue
        if item["percent"] >= NEAR_DONE:
            store.say(f"{label}: left alone, {sat}: close enough to finishing to wait for")
            continue
        if others.get(episode_id, set()) - {item["download_id"]}:
            if dry_run:
                store.say(f"{label}: would remove {item['release']}, {sat}: another download of it "
                          "is in Sonarr's queue (dry run)")
            elif _remove_stalled(sonarr, store, item, label, said):
                del watch[item["download_id"]]
                _replaced(store, item, label, sat, "blocklisted, another download of it is in "
                                                   "Sonarr's queue")
            continue
        count = counts.get(str(episode_id))
        if count is not None and count["replaced"] >= REPLACEMENTS:
            try:
                history = sonarr.imports(episode_id)
            except Exception as exc:  # noqa: BLE001 - that episode's, looked at again tomorrow
                log.warning("Sonarr's history for %s could not be read", label, exc_info=True)
                store.say(f"{label}: left alone, {sat}: Sonarr's history could not be read: "
                          f"{failed(exc)}")
                continue
            imported = [r for r in history if isinstance(r, dict)
                        and (_when(r.get("date")) or now) > (_when(count["first"]) or now)]
            if not imported:
                store.say(f"{label}: left alone, {sat}: replaced "
                          f"{'twice' if count['replaced'] == 2 else str(count['replaced']) + ' times'} "
                          f"since {count['first'][:10]} and nothing imported")
                continue
            counts.pop(str(episode_id))
        try:
            found = alternatives(sonarr.releases(episode_id), item, dead.get(episode_id, set()))
        except Exception as exc:  # noqa: BLE001 - that download's, looked at again tomorrow
            log.warning("the search for %s failed", label, exc_info=True)
            store.say(f"{label}: the search for another release failed: {failed(exc)}")
            continue
        if not found:
            store.say(f"{label}: left alone, {sat}: Sonarr has no other release of it that it "
                      "would take")
            continue
        # releases, not listings: one torrent on three indexers is one more chance, not three
        names = len({release_name(r.get("title")) for r in found})
        why = (f"{sat}; {names} other release{'' if names == 1 else 's'}, best "
               f"{max(_seeders(r) for r in found)} seeders")
        chosen = best(found)
        grabbed = f"{chosen.get('title')} ({_seeders(chosen)} seeders)"
        if dry_run:
            store.say(f"{label}: would grab {grabbed} and remove {item['release']}, {why} (dry run)")
            continue
        try:
            sonarr.grab(chosen, episode_id)
        except Exception as exc:  # noqa: BLE001 - that download's, looked at again tomorrow
            log.warning("grabbing a replacement for %s failed", label, exc_info=True)
            store.say(f"{label}: left alone, {sat}: Sonarr would not grab {chosen.get('title')}: "
                      f"{failed(exc)}")
            continue
        count = counts.setdefault(str(episode_id), {"replaced": 0, "first": _iso(now)})
        count["replaced"] += 1
        if len(counts) > STALL_EPISODES_KEPT:
            newest = sorted(counts, key=lambda key: counts[key]["first"], reverse=True)
            store.data["stall_episodes"] = counts = {key: counts[key] for key in newest[:STALL_EPISODES_KEPT]}
        # the grab is in the queue from here on, so a stalled one left there is only removed when
        # it is next looked at (healthy_others)
        if _remove_stalled(sonarr, store, item, label, said, f"grabbed {chosen.get('title')}, but "):
            del watch[item["download_id"]]
            _replaced(store, item, label, why, f"blocklisted, grabbed {grabbed}")
    store.stalls_checked()


def _remove_stalled(sonarr, store: Store, item: dict, label: str, said: set, before: str = "") -> bool:
    """The stalled download out of qBittorrent and onto Sonarr's blocklist; a failure is said once
    for that download."""
    try:
        sonarr.remove_queued(item["queue_id"])
        return True
    except Exception as exc:  # noqa: BLE001 - that download's, tried again tomorrow
        log.warning("removing %s from Sonarr's queue failed", label, exc_info=True)
        if ("remove", item["download_id"]) not in said:
            said.add(("remove", item["download_id"]))
            store.say(f"{label}: {before}could not remove {item['release']} from Sonarr's queue: "
                      f"{failed(exc)}")
        return False


def _replaced(store: Store, item: dict, label: str, why: str, detail: str) -> None:
    store.cleared(item, True, detail, kind="stalled", why=why)
    store.say(f"{label}: removed {item['release']}, {why}; {detail}")


# ── torrents left behind in a qBittorrent category ───────────────────────────


def check_leftovers(spec, ask, store: Store, now: dt.datetime) -> None:
    """One look at `spec.category` (leftovers.py), written down. `ask(url, category)` is what asks
    qBittorrent. Nothing it raises is quoted or logged with its traceback: requests' messages
    carry the address."""
    try:
        found, unread = leftovers.find(ask(spec.url, spec.category), spec.category, now, spec.hours)
    except Exception as exc:  # noqa: BLE001 - qBittorrent not answering; looked at again later
        why = failed(exc)
        log.debug("the check for left-behind torrents failed: %s", why)
        if store.leftovers_not_checked(spec.category, why):
            store.say(f"the check for left-behind torrents failed: {why}")
        return
    new = store.leftovers_found(spec.category, found, unread)
    age = f"{spec.hours:g} hour{'' if spec.hours == 1 else 's'}"
    for row in new[:LEFTOVERS_SAID]:
        what = (f"finished over {age} ago and still there" if row["kind"] == "finished"
                else f"added over {age} ago and not finished")
        store.say(f"left behind in {spec.category}: {row['name']}, {what}")
    if len(new) > LEFTOVERS_SAID:
        store.say(f"left behind in {spec.category}: {len(new) - LEFTOVERS_SAID} more, listed on "
                  "the Quality fallback page")


# ── the process ──────────────────────────────────────────────────────────────


class Daemon:
    """The reefarr-fallback container: once a day at `run_at`, or when the page asks.

    config.yml is read again every RELOAD seconds, because the Settings page changes it while
    this runs; one that won't load is said once and the last good one goes on, as the fetch loop
    does. Off is a state of its own, written to the file, so the page can say "off" and not
    "next run tomorrow". A "run now" pressed while it's off is cleared, not saved up for the
    moment it's switched on.

    `step` is one turn: one read of config.yml, then either a run or up to RELOAD seconds of
    waiting for one. The time it waits for is kept from turn to turn, so the turn that wakes just
    after it can't work out the next one as tomorrow's and skip today's."""

    def __init__(self, config_path, cfg: Config, *, dry_run: bool = False, clock=_now,
                 sleep=time.sleep, sonarr_for=None, pause: float = SEARCH_PAUSE,
                 qbittorrent=leftovers.fetch):
        self.config_path = config_path
        self.cfg = cfg
        self.dry_run = dry_run
        self.clock = clock
        self.sleep = sleep
        self.sonarr_for = sonarr_for or (lambda c: Sonarr(c.sonarr_url, c.sonarr_api_key))
        self.pause = pause
        self.store = Store(cfg.fallback_file, clock=clock)
        self.due: dt.datetime | None = None
        self.due_for: str | None = None
        self.refused: str | None = None
        # the two queue checks: when they are next due, what they have said once already, and
        # each one's last failure said, so Sonarr down for an hour is one line and not twelve
        self.stalls_due: dt.datetime | None = None
        self.stalls_said: set = set()
        self.stalls_failed: dict[str, str] = {}
        # the look at qBittorrent for left-behind torrents: what asks it, and when it is next due
        self.qbittorrent = qbittorrent
        self.leftovers_due: dt.datetime | None = None

    def _reload(self) -> None:
        try:
            self.cfg = Config.load(self.config_path)
            self.refused = None
        except (SystemExit, Exception) as exc:  # noqa: B014 - SystemExit isn't an Exception
            if str(exc) != self.refused:
                self.refused = str(exc)
                log.error("config.yml could not be re-read (%s): carrying on with the last good one", exc)

    def stalls(self) -> None:
        """The queue checks that are switched on, if STALL_EVERY has passed since the last time:
        magnets stuck at "downloading metadata", then downloads stalled with no progress. Not
        during a run, which holds this process for most of an hour: what is grabbed in one is
        looked at once it is over."""
        spec = self.cfg.fallback
        now = self.clock()
        checks = [(name, check, limit) for name, on, check, limit in (
            ("stuck", spec.clear_metadata_stalls, clear_stalls, spec.metadata_minutes),
            ("stalled", spec.clear_stalled_downloads, clear_stalled, spec.stalled_hours)) if on]
        if not checks:
            self.stalls_due = None
            return
        if self.stalls_due is not None and now < self.stalls_due:
            return
        self.stalls_due = now + STALL_EVERY
        for name, check, limit in checks:
            try:
                check(self.sonarr_for(self.cfg), self.store, now, limit,
                      dry_run=self.dry_run or self.cfg.dry_run, said=self.stalls_said)
            except Exception as exc:  # noqa: BLE001 - Sonarr not answering; looked at again later
                log.warning("the check for %s downloads failed", name, exc_info=True)
                line = f"the check for {name} downloads failed: {failed(exc)}"
                if line != self.stalls_failed.get(name):
                    self.stalls_failed[name] = line
                    self.store.say(line)
                continue
            self.stalls_failed.pop(name, None)

    def look_for_leftovers(self) -> None:
        """qBittorrent's category looked at, if it is switched on and STALL_EVERY has passed since
        the last time. Whatever `fallback:` says, and on a dry run too, since it only reads. Not
        during a run, as the queue checks aren't."""
        spec = getattr(self.cfg, "leftovers", None)
        now = self.clock()
        if spec is None or not spec.enabled:
            self.leftovers_due = None
            return
        if self.leftovers_due is not None and now < self.leftovers_due:
            return
        self.leftovers_due = now + STALL_EVERY
        check_leftovers(spec, self.qbittorrent, self.store, now)

    def step(self) -> str:
        self._reload()
        self.stalls()
        self.look_for_leftovers()
        spec = self.cfg.fallback
        if not spec.enabled:
            self.store.off()
            take(self.cfg.fallback_file)
            self.due = None
            self.sleep(RELOAD)
            return "off"
        if self.due is None or self.due_for != spec.run_at:
            self.due, self.due_for = next_run_after(self.clock(), spec.run_at), spec.run_at
        self.store.idle(self.due)
        trigger, waited = None, 0.0
        while trigger is None:
            if take(self.cfg.fallback_file):
                trigger = "asked"
            elif self.clock() >= self.due:
                trigger = "schedule"
            elif waited >= RELOAD:
                return "waiting"
            else:
                self.sleep(POLL)
                waited += POLL
        self.due = None
        try:
            run(self.cfg, self.sonarr_for(self.cfg), self.store, trigger,
                dry_run=self.dry_run or self.cfg.dry_run, pause=self.pause, wait=self.sleep)
        except Exception as exc:  # noqa: BLE001 - one bad run must not end the process
            log.exception("the fallback run failed")
            if self.store.data["run"] is not None:
                self.store.finish(f"the run failed: {type(exc).__name__}")
        return trigger

    def forever(self) -> None:
        self.store.say("started")
        while True:
            self.step()
