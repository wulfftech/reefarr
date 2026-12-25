"""A video somebody pasted in, pointed at an episode by hand.

The gap this fills is the one no source can. An episode that exists on the
internet but not on any channel it would be sane to configure: Mr Men's
"Mr Dizzy" is the worked example — the official channel carries 27 of that
series' 28 episodes and has never carried that one, and the only upload of it
sits on a stranger's channel that would drag two hundred unrelated videos in
behind it the moment it became a source.

So this is not a source and is deliberately not shaped like one. It enumerates
nothing, no scan ever sees it, it has no `sources:` entry and it never runs on
its own. One URL, one episode, once, because a person asked for it.

It ends where a manual import into Sonarr ends: a file in the library. Nothing
is written per-series and nothing reaches the status cache, because an entry
there is a claim about what a *source* found for a series, and no source found
this. The person did.

What is kept is a short list of outcomes, and that is not a history. Without it
a download that failed after the reader navigated away says nothing anywhere a
person would look — the container log and a gap in Sonarr are the alternatives.
It holds the last few results, oldest dropped, and answers one question: did
the thing I asked for work.

The queue exists because the web container cannot download. It has no staging
mount, deliberately (see docker-compose.yml), so like "Run now" before it this
can only leave a note where the fetch loop will find it. The file handling
below copies runrequest.py on purpose: the same read-modify-write with no lock
between two containers, the same care in take(), and the same assumption that
the file may have been hand-edited into anything at all.

That queue is not the download queue (downloads.py), and with the download
queue on the two meet. A grab the loop claims from here still goes through
every check in runner.grab_manual, and then, instead of downloading inside
the poll that claimed it, becomes a manual entry in the download queue: in
past a full queue, first in line, paced by its address's host and killed at
the cap like anything else there. So the grab is out of this file the moment
it's claimed and in that one until it finishes, and its final outcome comes
back here from the pump when it ends (record(), below).
"""

from __future__ import annotations

import datetime as dt
import json
import logging
import math
import os
import re
import signal
import subprocess
import sys
import threading
from pathlib import Path
from urllib.parse import urlsplit

from . import matcher, statefile, ytdlopts

log = logging.getLogger(__name__)
# held over each read-change-write of the queue: two presses at once are two of the web UI's threads
_queue_lock = threading.RLock()

# How many finished grabs to keep. Enough to still be there when somebody comes
# back to the page after a grab that took a few minutes, and nowhere near
# enough to be mistaken for a record of anything.
MAX_OUTCOMES = 10


# What a pasted address has to be before anything is done with it.
#
# Shorter than config.web_url's list and for a different reason. That one
# guards an href on a page with no auth in front of it; this one guards a URL
# that is about to be handed to yt-dlp *and* rendered as a link, so it wants
# both halves — but a login in it is the caller's own business here, unlike a
# Sonarr address, because this is a video somebody is fetching for themselves.
# It is still refused: a URL with credentials in it would be echoed back onto
# the page and sit in the queue file in clear.
#
# Here rather than in the web package, which is where it was written: this
# module owns the file those addresses are written to, and the fetch loop,
# which reads them back, has no business importing Flask to check one. The web
# checks a paste with it, and downloads.py holds every download queue entry's
# address to it on every read of .downloads.json, which is hand-editable too.
#
# The three characters urlsplit silently drops from anywhere in a string before
# parsing it, so an address carrying one parses as a different address than the
# one submitted. config.py refuses them for the same reason and keeps its own
# copy; a private name from there is not this module's to borrow.
_GRAB_STRIPS = ("\t", "\r", "\n")
_GRAB_URL_MAX = 2048
_GRAB_CHARS = re.compile(r"^[A-Za-z0-9\-._~:/?#\[\]@!$&'()*+,;=%]+$")


def check_url(value) -> tuple[str, str]:
    """A pasted video address, or a refusal. At most one is ever non-empty.

    Nothing here echoes the value into the refusal, the discipline config.py
    keeps for the same reason: a message quoting the address would quote
    whatever was in it.
    """
    if not isinstance(value, str):
        return "", "that isn't an address"
    value = value.strip()
    if not value:
        return "", "paste the address of a video first"
    if len(value) > _GRAB_URL_MAX:
        return "", f"that address is longer than {_GRAB_URL_MAX} characters"
    if any(c in value for c in _GRAB_STRIPS):
        return "", "that address has a tab or a line break in it"
    try:
        parts = urlsplit(value)
    except ValueError:
        return "", "that isn't an address"
    if parts.scheme.casefold() not in ("http", "https"):
        return "", "that has to be an http:// or https:// address"
    if "@" in parts.netloc:
        return "", "that address has a login in it — paste the plain link"
    if not parts.hostname:
        return "", "that address has no site in it"
    if not _GRAB_CHARS.match(value):
        return "", "that address has a character in it that doesn't belong in one"
    return value, ""


# A video id and an extractor name, as the only two shapes they are ever
# allowed to be. Both come off hidden form fields on a page with no auth, and
# both end up inside a filename — the staging ledger's key, the download's temp
# name, and the release group Sonarr records. yt-dlp's ids and extractor keys
# are this alphabet and nothing else, so an allow-list costs nothing and a
# deny-list would have to think about "/", "..", "$", "%", "~" and NUL
# separately. naming.sanitise() and downloader both defend themselves as well:
# the queue file is hand-editable and the fetch loop reads it, so refusing on
# the form is the first of three answers rather than the only one. Here beside
# check_url, and for the same reason: the web's form checks with it, and so
# does the loop's side of the download queue (downloads.validate_entry, and
# runner.grab_manual before it hands a grab over), neither of which should
# need the web package to do it. Those two use fullmatch(), not match(): "$"
# matches before a trailing newline, so match() lets "abc\n" through.
HANDLE = re.compile(r"^[A-Za-z0-9_-]{1,128}$")


def _blank() -> dict:
    return {"queue": {}, "outcomes": []}


# A season or an episode number is written in five digits at most (the queue's
# own key is), and nothing past it is one that Sonarr numbers.
SLOT_MAX = 99999
# a queue key key_for makes is 21 characters; one somebody typed is allowed to
# differ, and is not allowed to be a page
KEY_CHARS = 100
# an outcome's detail can carry Sonarr's reasons for refusing a file, joined
DETAIL_CHARS = 1000
# a yt-dlp format selector is held to 200 by ytdlopts, and a player client name
# is a word; a block with a value past that isn't one the page wrote
YTDL_CHARS = 200


def _grab(raw) -> dict | None:
    """One queued grab as the loop and the page use it, or None where it is not one.

    What has to be right is what the loop cannot do without: an address that
    passes the check a paste passes, a series, a season and an episode. The
    fetch loop's wait formats the last two as numbers outside every try, so a
    word there would end the process with the queue already cleared, and the grab
    would be lost with it. Everything else is optional, and a field of
    the wrong type is left out, which is what a grab queued without it reads as
    (Runner.grab_manual takes each with .get). The fields are the ones
    web.grab_queue writes and no others.
    """
    if not isinstance(raw, dict):
        return None
    url, refused = check_url(raw.get("url"))
    tvdb_id = statefile.whole(raw.get("tvdb_id"), 1, statefile.ID_MAX)
    season = statefile.whole(raw.get("season"), 0, SLOT_MAX)
    episode = statefile.whole(raw.get("episode"), 0, SLOT_MAX)
    if refused or None in (tvdb_id, season, episode):
        return None
    grab = {"url": url, "tvdb_id": tvdb_id, "season": season, "episode": episode}
    for name in ("series_title", "episode_title", "video_title"):
        if isinstance(raw.get(name), str):
            grab[name] = statefile.text(raw[name])
    # the two ids that end up inside a filename, held to the alphabet the form
    # holds them to. The form writes "" for a video id it could not use, and that
    # is a value: the loop falls back to the address
    for name in ("video_id", "source"):
        value = raw.get(name)
        if isinstance(value, str) and (value == "" or HANDLE.fullmatch(value)):
            grab[name] = value
    for name in ("duration", "height"):
        value = statefile.number(raw.get(name))
        if value is not None:
            grab[name] = value
    for name in ("vcodec", "acodec"):
        if isinstance(raw.get(name), str):
            grab[name] = statefile.text(raw[name], 40)
    if "has_drm" in raw:
        # anything but a JSON false is a refusal: a flag that is unclear is the one to be careful
        # with, and null, 0, "" and [] are as unclear as "no". The page only ever writes a bool
        grab["has_drm"] = raw["has_drm"] is not False
    if isinstance(raw.get("ytdl"), dict):
        try:
            ytdl = ytdlopts.clean(raw["ytdl"])
        except Exception:
            ytdl = {}
        # clean() bounds a format selector and takes a client name of any length
        grab["ytdl"] = ytdl if all(len(v) <= YTDL_CHARS for v in ytdl.values()) else {}
    requested = statefile.stamp(raw.get("requested"))
    if requested is not None:
        grab["requested"] = requested
    return grab


def _outcome(raw) -> dict | None:
    """One recorded outcome as the page draws it, or None where it is not a
    mapping. Each field the page draws is held to its type (the season and
    episode it formats as numbers, the rest as text) and a field that is not
    that is left out. Any other field is kept while it is plain, a string or a
    flag, so that what record() is handed is what comes back."""
    if not isinstance(raw, dict):
        return None
    outcome = {}
    for name, value in raw.items():
        if not isinstance(name, str) or len(name) > 40:
            continue
        if name in ("season", "episode"):
            value = statefile.whole(value, 0, SLOT_MAX)
        elif name == "at":
            value = statefile.stamp(value)
        elif name == "detail":
            value = statefile.text(value, DETAIL_CHARS)
        elif name == "state":
            value = statefile.text(value, 40)
        elif name in ("url", "series_title", "episode_title", "release") or isinstance(value, str):
            value = statefile.text(value)
        elif not isinstance(value, bool):
            value = None
        if value is not None:
            outcome[name] = value
    return outcome


def _load(path: str | Path) -> dict:
    """The file, with both halves guaranteed to be the right shape.

    Every arm returns something usable rather than raising: nothing has ever
    been grabbed, something died mid-write, or a person edited the file — an
    empty queue is the safe reading of all three, and the alternative is a page
    that 500s because of a state file it only wanted to show.

    "[[[[..." nested too deep to decode is a RecursionError from json.loads,
    which is neither OSError nor ValueError. take() runs in the loop's wait
    straight after runrequest.take, outside every try, so it would end the
    process at every start until somebody deleted the file; pending_keyed() and
    outcomes() feed the manual-grab pages, which would 500. The file stays where
    it is until the next queue() or record() reads it as empty and writes over
    the top, like a truncated one.

    The *entries* are read, not just the containers. A queue that is a dict of
    nonsense would fail one layer further in, which is worse than failing here:
    pending_keyed() would call `g.get(...)` on a string and 500 the page, and
    take() would do it after having already written the cleared file, so every
    grab it had just claimed would be gone. This file is hand-editable and
    written by another container, so "it is a dict" is not the same claim as
    "its values are grabs". See _grab and _outcome for what each has to be.
    """
    raw = statefile.load(path)
    if not isinstance(raw, dict):
        return _blank()
    queue, outcomes = raw.get("queue"), raw.get("outcomes")
    grabs = {}
    for key, value in (queue.items() if isinstance(queue, dict) else ()):
        grab = _grab(value) if isinstance(key, str) and 0 < len(key) <= KEY_CHARS else None
        if grab is not None:
            grabs[key] = grab
    # the newest are last, and MAX_OUTCOMES is all that is ever written
    kept = (_outcome(o) for o in (outcomes[-MAX_OUTCOMES:] if isinstance(outcomes, list) else ()))
    return {"queue": grabs, "outcomes": [o for o in kept if o is not None]}


def _store(path: str | Path, data: dict) -> bool:
    """Whether it was written. take() needs to know — see there. Through
    statefile.replace, because the web container and the loop both write it."""
    path = Path(path)
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        statefile.replace(path, json.dumps(data, indent=1).encode("utf-8"))
    except OSError as exc:
        log.warning("could not write manual grabs: %s", exc)
        return False
    return True


def _now() -> str:
    return dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")


def key_for(tvdb_id: int, season: int, episode: int) -> str:
    """One queue slot per episode, so asking twice costs one grab.

    Keyed by the episode rather than by the URL because the episode is what the
    person is trying to fill. Pasting a second link for the same gap is somebody
    changing their mind about which video to use, and the later answer is the
    one they meant — the same reasoning as runrequest keying by series.
    """
    return f"{int(tvdb_id)}:{int(season)}:{int(episode)}"


# ── the web UI's side ────────────────────────────────────────────────────


def queue(path: str | Path, grab: dict) -> str | None:
    """Ask for one video to be fetched into one episode slot.

    Returns the key it is queued under, or None when the file would not take
    the write. None is not a detail: /config full or read-only leaves nothing
    queued, and a caller that said "Queued" over it was promising a fetch that
    the loop had no way to know about.

    `grab` carries everything the loop needs and nothing it would have to look
    up again: the URL, which episode, what to call the file, and the yt-dlp
    options that were proven to work when the URL was probed. That last one is
    not a convenience. The client that answers for a given video is discovered
    at probe time (see probe_clients), and a loop that had to rediscover it
    would be making the same requests again to reach the same answer — or a
    different one, and download something the page never showed anybody.
    """
    with _queue_lock:
        data = _load(path)
        key = key_for(grab["tvdb_id"], grab["season"], grab["episode"])
        data["queue"][key] = {**grab, "requested": _now()}
        return key if _store(path, data) else None


def pending_keyed(path: str | Path) -> list[tuple[str, dict]]:
    """What is waiting, oldest first, each with the key it sits under in the file.

    The key is the file's, not one rebuilt from the grab's fields. The queue is
    hand-editable and written by another container, so an entry can sit under
    a key key_for() would not make for it, and forget() pops by the file's key.
    A Drop it button carrying the rebuilt one would miss, and the page would say
    the loop had picked up a grab that was still queued.
    """
    return sorted(_load(path)["queue"].items(),
                  key=lambda kv: str(kv[1].get("requested") or ""))


def outcomes(path: str | Path) -> list[dict]:
    """What happened to the last few, newest first.

    Reversed rather than sorted on the timestamp. `at` is written to the second
    and several grabs finish inside one — a queue of three short videos always
    does — and Python's sort is stable even reversed, so equal timestamps came
    back in the order they were appended, which is oldest first. Exactly
    backwards, and only on the runs with more than one result to show.

    The list is appended to and never reordered, so its own order is the
    truthful one and the timestamp is only ever displayed.
    """
    return list(reversed(_load(path)["outcomes"]))


# What forget() says happened. Three outcomes, because the page has three
# different true things to tell the operator and a bool can only carry two.
DROPPED = "dropped"          # the key was queued, and is out of the file
ABSENT = "absent"            # nothing by that key: claimed by the loop, or never queued
UNWRITABLE = "unwritable"    # it is queued and the file would not take the change


def forget(path: str | Path, key: str) -> str:
    """Drop one queued grab that hasn't been claimed yet. Says what happened.

    The loop never sees it, so this is the only way to take back a paste with a
    typo in it before the next poll — otherwise the answer is to wait for it to
    fail and then queue the right one.

    The answer is the point of the return value. The page draws, the loop's
    take() claims the grab a few seconds later, and the Drop it button is
    pressed after that: the key is no longer in the queue, nothing is removed,
    and the grab is downloading. A caller that reported "dropped" for that would
    be telling the operator a download that is running had been cancelled.

    DROPPED means this call took the key out of the file and the file was
    written. ABSENT is a key that wasn't there, and nothing is written for it.
    UNWRITABLE is the reverse of the lie above and just as bad: the key is there,
    /config is full or read-only, the write failed, and the grab is still
    queued. take() will not claim what it cannot clear, so it waits for the
    file to take a write again and is fetched at the poll after that. Folding
    that into ABSENT would tell the operator the loop had taken it when
    nothing had.

    The lock is this process's, and the loop is another one. If its
    take() claims the queue between this call's load and its store, this call
    still saw the key, writes its own copy over take()'s, and says DROPPED for a
    grab that is downloading (and can bring back one that take() cleared). The
    window is the length of one small file write, against the seconds the page
    can be left open, which is what the return value is for; it is narrower, not
    closed.

    `key` is only ever looked up. It comes from a form field on a page with no
    auth, and a dict lookup with any string in it, however long or however
    odd, is a miss and not a path.
    """
    with _queue_lock:
        data = _load(path)
        if data["queue"].pop(key, None) is None:
            return ABSENT
        return DROPPED if _store(path, data) else UNWRITABLE


# ── the fetch loop's side ────────────────────────────────────────────────


def take(path: str | Path) -> list[dict]:
    """Claim everything queued and clear it, oldest first.

    Nothing is claimed that couldn't be cleared, for the reason runrequest.take
    gives at length: with /config unwritable the same grab came back from every
    poll, and a download that repeats every few seconds is worse than one that
    waits for the mount to come back.
    """
    with _queue_lock:
        claimed = _load(path)
        if not claimed["queue"]:
            return []
        # re-read rather than writing back an empty queue: anything that arrived
        # since the read above is somebody else's ask and has not been run
        fresh = _load(path)
        fresh["queue"] = {k: v for k, v in fresh["queue"].items() if k not in claimed["queue"]}
        if not _store(path, fresh):
            return []
        return sorted(claimed["queue"].values(), key=lambda g: str(g.get("requested") or ""))


def record(path: str | Path, outcome: dict) -> None:
    """Note what became of one grab, keeping the last MAX_OUTCOMES.

    Read-modify-write against the live file rather than against whatever take()
    read, because minutes can pass between the two — a download runs in
    between — and anything queued in that window has to survive being told
    about an unrelated result.

    Two callers. The fetch loop's poll records what run_manual returned. With
    the download queue on, a grab handed to it finishes long after that poll,
    so the pump records its final outcome as well, when the entry ends
    (grabbed, unimported, failed, refused, killed or cancelled), with the
    same fields grab_manual's outcomes carry. The pump only runs between
    Runners, never while the poll's Runner is working, so the two never race
    each other; the web's queue() and forget() can still land in between,
    which is what re-reading the live file is for.
    """
    with _queue_lock:
        data = _load(path)
        data["outcomes"] = (data["outcomes"] + [{**outcome, "at": _now()}])[-MAX_OUTCOMES:]
        # no banner for this one: the grab has already run and only the outcomes list
        # is lost, so the log is the place, and _store's own line doesn't say which file
        if not _store(path, data):
            log.warning("could not record a manual grab's outcome in %s: it will be missing "
                        "from Recently", path)


# ── reaching the video at all ────────────────────────────────────────────

# Which YouTube innertube clients to ask, in order. The default is first
# because when it answers there is nothing to choose between them, and it is
# the one every configured source already uses.
#
# This list exists because the default is refused for a great many older
# uploads and does not say so in a way anybody would recognise. Measured on the
# videos this feature was written for: the default returns "This video is not
# available" — which reads as a video that has been taken down — while android
# returns the title, the duration and four formats for the same URL, every
# time. web, web_safari, web_embedded, ios and mweb are reachable but carry no
# format the selector takes, so they fail differently and are worth trying
# before giving up.
#
# A source configured in config.yml gets to state its own player_client and
# this does not override it: the fallback only runs from the paste box, where
# there is no source to have configured anything. See ytdlopts.
PLAYER_CLIENTS = ("", "android", "web_safari", "ios", "tv")


def probe_clients(url: str, timeout: float | None = None) -> tuple[dict | None, dict, str]:
    """Probe `url`, trying each client until one answers.

    Returns (info, the yt-dlp options that worked, the last refusal). The
    options come back so they can be stored with the grab and used again at
    download time — the client that answers is a fact about the video, and
    rediscovering it later means making the same requests again to reach the
    same answer, or a different one, and fetching something the page never
    showed anybody.

    `timeout` is yt-dlp's socket_timeout for each client's probe, and it bounds
    silence only: a caller somebody is waiting on wants probe_within, which puts
    a wall clock over all of them.
    """
    from .sources.base import probe_or_reason  # local: keeps the queue half import-light

    reason = ""
    for client in PLAYER_CLIENTS:
        stored = {"player_client": client} if client else {}
        info, refused = probe_or_reason(url, ytdlopts.resolve(stored), timeout=timeout)
        if info is not None:
            return info, stored, ""
        reason = refused or reason
    return None, {}, reason or "nothing could be read from that address"


def probe_logged_in(url: str, timeout: float | None, login: dict) -> tuple[dict | None, dict, str]:
    """probe_clients for a 10 episode given the 10 login: the same triple, from
    one probe with yt-dlp's default client and `login` (sources.episode_login's
    options) as its options.

    One, not a probe per client. A player client is YouTube's alone, so the
    others would ask 10 the same thing four more times, and each probe is a
    YoutubeDL of its own that logs in again wherever yt-dlp's token cache is
    empty: with a wrong password stored, that is five refused logins a paste,
    which is how an account gets locked. The stored options that come back are
    {} (the default client), never the login: they go onto the page and into
    the grab, and the download looks the login up again for itself.
    """
    from .sources.base import probe_or_reason  # local, as in probe_clients

    info, refused = probe_or_reason(url, login, timeout=timeout)
    if info is not None:
        return info, {}, ""
    return None, {}, refused or "nothing could be read from that address"


# What one paste may cost the web process, for the box a person is looking at.
#
# The per-client figure is the one the Settings page's playability check
# already uses for the same reason (playability.SOCKET_TIMEOUT: the runner
# keeps yt-dlp's 20 because nobody is waiting on it, and somebody is waiting on
# this). It is a bound on silence and no more: docs/save-checks.md has a probe whose every
# read stalls at about three of them on YouTube, the watch page and one API
# call, so a client that is genuinely dead costs about thirty seconds by itself
# and five of them a couple of minutes, which is the page spinning that this
# exists to end.
#
# The total is what a person will actually wait, and it is 45 because of what
# the far end of it is. A reverse proxy in front of this page gives up on a
# response at its own minute (nginx's proxy_read_timeout), and past that the
# reader gets the proxy's error page instead of ours, saying nothing about what
# happened; 45 leaves the answer room to arrive. A healthy paste is seconds
# even when the default client refuses and android answers (the case the
# fallback list exists for: two probes, one refused fast), so the budget only
# ever bites on an address that is not answering, and one more full stalled
# client (thirty seconds) still fits inside it after a refusal or two. It is
# the whole life of the child, so it also pays for starting one: a second or so
# to import yt-dlp, which a healthy paste can afford.
PROBE_SOCKET_TIMEOUT = 10
PROBE_BUDGET = 45

# How many look-ups may be running at once, for every paste together, and how
# much one of them may hold.
#
# Why a process and not a thread. A probe on a thread that is left to end when
# its own call does, past the budget, bounds the wait and nothing else: a host
# that answers 200 and then streams a body without end never goes quiet (so
# socket_timeout never trips), yt-dlp's generic extractor buffers the whole of
# it in memory, and the stop flag is only read between clients. The abandoned
# thread grows the web process by about six megabytes a second for as long as
# the host keeps sending, which is for good, and six such pastes take every
# place and never give one back. Nothing can stop a thread from outside. The
# way that looks like it could, CPython's PyThreadState_SetAsyncExc, lands at
# any bytecode boundary, including between a lock's acquire() and the try that
# releases it, and a lock leaked that way in this process is a hang for every
# thread that wants it (the logging handler's is one, and the probe logs after
# each refused client). So the probe runs in a child that can be killed, as
# the download queue's downloads are, for the reason fetchone.py gives for
# theirs: a process is the only thing that can be stopped.
#
# The child is asked for, and answers with, a handful of fields (see
# _CARRIED) and not the info dict, which is what made a pipe look expensive:
# the page uses the title, the length, the date, the id, the format and the DRM
# flag, so the whole of the answer is a few hundred bytes of JSON.
#
# What that makes a limit. A killed child gives everything back, its memory and
# its sockets, so a place taken is a place free again when the budget runs out,
# and six hostile pastes cost the page a minute of turning people away at the
# most, not a restart. What one child may hold while it lives is bounded twice:
# by the budget (a stream that never stops is cut off at 45 seconds, whatever it
# has sent), and, where the kernel says how big a process is (/proc, so on the
# container), by MAX_CHILD_MEMORY, which the child watches itself and dies of
# past. Four places at half a gigabyte each is what a hostile LAN page can cost
# the box, for as long as it keeps pasting, and the web process itself holds
# none of it.
#
# It is still something a page can do on purpose. This UI has no auth and no
# CSRF token, by design, so any page in a browser on the LAN can POST /grab/look
# with an address on a host it controls, MAX_PROBES times over, and keep doing
# it, and every honest paste is turned away as busy while it does. That is a
# lockout of this one page, which ends when the pasting does.
#
# The series form's source checks take these places too (validate.check_within).
# Each runs in the same kind of child for the same reason, and what the places
# bound is the web container's memory, whatever its children are for: one count
# keeps that at MAX_PROBES children of MAX_CHILD_MEMORY each, where a count each
# would be two bounds that add up. So the lockout reaches the series form as
# well: while a page keeps every place full, a source's check is not started,
# and its row warns that other checks are running (validate._unstarted). That
# is a warning, so the save is not turned away: Save anyway saves the source
# unchecked.
MAX_PROBES = 4
MAX_CHILD_MEMORY = 512 * 1024 * 1024
_ALARM_MAX = 2**31 - 1  # signal.alarm takes a C int

# the child's exit codes, for the two things the page says differently. Anything
# else that is not 0 is a look-up that fell over.
CHILD_TOO_BIG = 3

# every look-up or source check that has a child running, and the lock that
# makes "check the cap, take a place" a single step (web is threaded: without it
# thirty simultaneous pastes all see room)
_running = 0
_running_lock = threading.Lock()


def take_place() -> tuple[bool, int]:
    """One of the MAX_PROBES places, taken if one is free: whether it was, and
    how many were running when it was asked. A place taken is given back with
    give_place, however what it was taken for ends."""
    global _running
    with _running_lock:
        running = _running
        if running >= MAX_PROBES:
            return False, running
        _running += 1
        return True, running


def give_place() -> None:
    global _running
    with _running_lock:
        _running -= 1


# What the page reads off a probe, and all the child sends back. Kept to what
# _grab_carry and grab_look in web/ use, so a field added there is added here,
# and small enough to be what it is: strings cut, nothing nested. The reason
# beside them is cut to statefile.REASON_CHARS (see _parse_answer).
_CARRIED = ("title", "id", "duration", "height", "vcodec", "acodec", "has_drm",
            "upload_date", "extractor_key")
_MAX_FIELD = 1000


class ProbeFailed(Exception):
    """The look-up itself fell over: the child could not be started, died, or
    sent back something that is not an answer. `reason` is the words for the
    page.

    Not a refusal. Nothing that was pasted was read and judged, so the page
    must not blame it; a refusal is a triple with the reason in it, and this is
    the fault being in the look-up, which is a 5xx.
    """

    def __init__(self, reason: str):
        super().__init__(reason)
        self.reason = reason


class ProbeTimedOut(Exception):
    """The probe did not finish inside the budget, or was not started.

    `busy` is the second: MAX_PROBES are already running, so this one was never
    made. Either way nothing was learned about the video, and the page must not
    say it was refused.
    """

    def __init__(self, busy: bool = False):
        super().__init__("still stuck" if busy else "timed out")
        self.busy = busy


def _host_of(url: str) -> str:
    """The host alone, for a log line: a pasted address can carry a query with
    a token in it, and the log is read by more people than the paste was."""
    try:
        return urlsplit(url).hostname or "?"
    except ValueError:
        return "?"


def _slim(info: dict) -> dict:
    """The fields the page reads, of a type it can carry, cut to a length.

    A title comes off somebody else's page, and yt-dlp holds the page anyway,
    so its size is the host's to pick. Nothing here is trusted to be small.
    """
    out = {}
    for key in _CARRIED:
        value = info.get(key)
        if isinstance(value, str):
            out[key] = value[:_MAX_FIELD]
        elif isinstance(value, (bool, int, float)):
            out[key] = value
    return out


def answer_probe(url: str, timeout: float | None, credentials_file: str | None = None) -> dict:
    """probe_clients, as the JSON-able answer the child sends back.

    `credentials_file` is where the 10 login is kept, sent by a web process
    with manual_grab.tenplay_login on, and None otherwise. The login is read
    here, in the child, and only for an address that is exactly a 10
    episode's (sources.episode_login); any other address is probed as it
    always was, with nothing looked up. What the child says about a probe
    that logged in is redacted against the login before it is logged or sent.

    probe_or_reason catches DownloadError and nothing else, so a redirect to a
    scheme yt-dlp will not follow (RequestError, from a host that answers 302
    with Location: file:///etc/passwd) would end the child with status 1 and
    read as a fault in the look-up. That one is the address's doing: yt-dlp's
    own exceptions carry a message written for a person, and it is a refusal
    like any other, worded and capped as a refused probe's is.

    Anything else is not something the host said. A missing yt_dlp, a full or
    read-only temp directory, a bug in an extractor, running out of memory:
    turning those into a refusal would tell the reader the address is bad when
    it is the look-up that is broken, on every paste. They propagate, the child
    ends non-zero with its traceback in the container log (never on the page),
    and the parent raises ProbeFailed.
    """
    from . import sources  # local, as in probe_clients

    login = sources.episode_login(url, credentials_file)
    try:
        if login:
            info, stored, reason = probe_logged_in(url, timeout, login)
        else:
            info, stored, reason = probe_clients(url, timeout=timeout)
    except Exception as exc:  # noqa: BLE001 narrowed just below
        if not type(exc).__module__.startswith("yt_dlp"):
            raise
        from .sources.base import failure_reason, masked_traceback  # local, as in probe_clients

        # the traceback, by hand: its last line is the exception's text, and
        # yt-dlp's text repeats the pasted address, query and all
        log.warning("grab look-up for %s: the probe raised\n%s", _host_of(url),
                    ytdlopts.redact(masked_traceback(exc, url), login))
        info, stored, reason = None, {}, failure_reason(exc, url, login)
    return {"info": _slim(info) if info is not None else None,
            "stored": stored, "reason": reason}


def _parse_answer(raw: bytes) -> tuple[dict | None, dict, str] | None:
    """What a child wrote, as probe_clients' triple, or None if it is not one.

    The child is this program, but it is a process reading a hostile page, and
    what it says is checked as though somebody else wrote it. Its reason is
    failure_reason's, which made it with the limit and the cut used here
    (statefile.cut to REASON_CHARS), so a real one comes through as it was sent,
    the ellipsis of a long one included; the cut is for one that is not real.
    """
    try:
        data = json.loads(raw)
    except ValueError:
        return None
    if not isinstance(data, dict):
        return None
    info, stored, reason = data.get("info"), data.get("stored"), data.get("reason")
    if (info is not None and not isinstance(info, dict)) or not isinstance(stored, dict) \
            or not isinstance(reason, str):
        return None
    client = stored.get("player_client")
    return (_slim(info) if info is not None else None,
            {"player_client": client} if client in PLAYER_CLIENTS and client else {},
            statefile.cut(reason, statefile.REASON_CHARS))


def _child_argv() -> list[str]:
    """How the child is started: the pump's way of starting fetch-one, and a
    seam for a test to put a stand-in there."""
    return [sys.executable, "-m", "reefarr", "probe-one"]


def _kill(proc: subprocess.Popen) -> None:
    """End a child this call started, and everything it started.

    By the child's own pid and never by name. It is unreaped here, so the kernel
    still holds its number and, with it, its process group's (start_new_session
    made it a group leader): the signal cannot reach anybody else's. Where
    there are no process groups (Windows, which only ever runs this in
    development) it is the child alone, and the child has no children.
    """
    try:
        if hasattr(os, "killpg"):
            os.killpg(proc.pid, signal.SIGKILL)
        else:
            proc.kill()
    except (ProcessLookupError, PermissionError):
        pass        # already gone
    except OSError:
        log.debug("grab look-up: couldn't kill a probe child", exc_info=True)


def start_child(argv: list[str]) -> subprocess.Popen:
    """Start a child that can be killed whole: the look-up's, and the series
    form's source check's (validate.check_within). OSError if it can't be.

    stdout is the answer, so it is a pipe, and so is stdin, for the request.
    stderr is the container's own, where yt-dlp's warnings and the child's last
    words go. Its own session and process group, so that the kill (_kill) takes
    whatever it started."""
    return subprocess.Popen(argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=None,
                            start_new_session=True, close_fds=True)


def wait_or_kill(proc: subprocess.Popen, request: bytes, budget: float,
                 what: str) -> tuple[int | None, bytes]:
    """Hand a child from start_child its request and wait `budget` seconds for
    it to end: its exit status and what it wrote on stdout, or (None, b"") when
    it was still going and has been killed.

    However this ends, an exception in here included, no child of ours outlives
    the call: it is killed if it is running, its pipe is drained and its pid
    collected. `what` names it in the one line logged if even that fails."""
    try:
        try:
            out, _ = proc.communicate(request, timeout=budget)
        except subprocess.TimeoutExpired:
            _kill(proc)
            return None, b""
    finally:
        if proc.poll() is None:
            _kill(proc)
        try:
            proc.communicate(timeout=10)
        except (subprocess.TimeoutExpired, ValueError, OSError):
            log.warning("%s did not go away after being killed", what)
    return proc.returncode, out


def _ask_child(url: str, timeout: float, budget: float,
               credentials_file=None) -> tuple[dict | None, dict, str]:
    request = {"url": url, "timeout": timeout, "lifetime": budget + 10}
    if credentials_file is not None:
        # where the 10 login is, never the login: the child reads it there
        # itself, and only for a 10 episode's address. Left out while the
        # switch is off, so the request is then the one it always was
        request["credentials_file"] = str(credentials_file)
    payload = json.dumps(request).encode()
    try:
        proc = start_child(_child_argv())
    except OSError as exc:
        log.warning("grab look-up for %s could not start a probe: %s", _host_of(url), exc)
        raise ProbeFailed("the look-up could not be started; the log says why") from None
    code, out = wait_or_kill(proc, payload, budget, "grab look-up: a probe child")
    if code is None:
        log.warning("grab look-up for %s gave up after %gs and its probe was killed.",
                    _host_of(url), budget)
        raise ProbeTimedOut()
    if code == CHILD_TOO_BIG:
        log.warning("grab look-up for %s was stopped: the probe grew past %d MiB.",
                    _host_of(url), MAX_CHILD_MEMORY // (1024 * 1024))
        raise ProbeFailed("that address sent more than a look-up will hold, "
                          "so it was not read")
    answer = _parse_answer(out) if code == 0 else None
    if answer is None:
        log.warning("grab look-up for %s: the probe ended with status %s and no usable answer.",
                    _host_of(url), code)
        raise ProbeFailed("the look-up stopped before it had an answer; the log says why")
    return answer


def probe_within(url: str, timeout: float | None = None, budget: float | None = None,
                 credentials_file=None) -> tuple[dict | None, dict, str]:
    """probe_clients under a wall clock, for a caller somebody is waiting on.

    yt-dlp's socket_timeout is a bound on one read going quiet. A name that
    never resolves, a server that answers a byte at a time and one that never
    stops answering all sit outside it, so the bound that holds is this one:
    the probe runs in a child process, the caller waits for it `budget`
    seconds over every client together, and past that the child is killed
    (see MAX_PROBES for why a process and not a thread) and ProbeTimedOut is
    raised. What it answers is probe_clients' triple, with an info dict cut
    down to what the page reads (see _CARRIED).

    A triple with no info is a refusal: something read the address and said
    no. A look-up that could not be made, died, or came back with nothing
    usable is ProbeFailed instead, because nothing was refused and the page
    must not say something was.

    `credentials_file` is sources.manual_login_file's answer: where the 10
    login is while manual_grab.tenplay_login is on, None while it's off. It
    goes to the child as a path, and the child decides from the address
    whether to read it (answer_probe).
    """
    timeout = PROBE_SOCKET_TIMEOUT if timeout is None else timeout
    budget = PROBE_BUDGET if budget is None else budget

    taken, running = take_place()
    if not taken:
        log.warning("grab look-up for %s was not started: %d look-ups and source checks are "
                    "already running, which is the most allowed. A look-up ends when its answer "
                    "comes or its %gs is up.", _host_of(url), running, PROBE_BUDGET)
        raise ProbeTimedOut(busy=True)
    try:
        return _ask_child(url, timeout, budget, credentials_file)
    finally:
        give_place()


def probe_child_main(stdin=None) -> int:
    """`reefarr probe-one`: one look-up, in a process of its own.

    The request is a line of JSON on stdin and the answer is one line of JSON
    on stdout, and nothing else is ever on stdout: the real stdout is moved
    aside before anything runs and fd 1 is pointed at stderr (answer_stream),
    so a library that prints (or a C extension that writes to fd 1) lands in
    the container log instead of in the answer.

    It is made to end whatever the parent does. The parent kills its process
    group at the budget; if the parent is itself gone, an alarm ends this, and
    a watch on its own size ends it past MAX_CHILD_MEMORY. Nothing here can
    hold a lock anybody else wants: it is a process, and ending it ends all of
    it.

    Whatever stdin holds, a request that is not one ends with exit 2, a line on
    stderr and nothing on stdout, before anything is moved or started.
    `credentials_file` may be left out (a request from before it existed) and
    is otherwise text or null.
    """
    stream = stdin if stdin is not None else sys.stdin.buffer
    try:
        request = json.loads(stream.read(65536))
        url, timeout, lifetime = request["url"], request["timeout"], request["lifetime"]
        credentials_file = request.get("credentials_file")
        if not isinstance(url, str) or not isinstance(timeout, (int, float)) \
                or not isinstance(lifetime, (int, float)) \
                or not (credentials_file is None or isinstance(credentials_file, str)):
            raise TypeError("wrong types")
        # json.loads hands back inf for 1e999 and NaN for NaN, neither of which
        # can be a clock; isfinite raises OverflowError for an int too big for a float
        if not math.isfinite(timeout) or not math.isfinite(lifetime):
            raise ValueError("not a finite number")
    # RecursionError: 60,000 "[" in a row is a valid start to a JSON array
    except (ValueError, KeyError, TypeError, OverflowError, RecursionError):
        print("probe-one: no usable request on stdin", file=sys.stderr)
        return 2

    answer_out = answer_stream(lifetime)
    result = answer_probe(url, timeout, credentials_file=credentials_file)
    answer_out.write(json.dumps(result).encode())
    answer_out.flush()
    return 0


def answer_stream(lifetime: float):
    """Where a child's answer goes, and nothing else does. probe-one and the
    series form's source check (validate.check_child_main) each ask for it once
    they have a request they can use.

    The real stdout is kept for the answer, and fd 1 is pointed at stderr from
    here on. The two things that end a child whatever its parent does start
    here too: an alarm a second past `lifetime`, for a parent that is itself
    gone, and the watch on its own size past MAX_CHILD_MEMORY."""
    answer_out = os.fdopen(os.dup(1), "wb")
    os.dup2(2, 1)
    if hasattr(signal, "SIGALRM"):
        # a lifetime past a C int is an alarm that never comes anyway
        signal.alarm(min(max(1, int(lifetime) + 1), _ALARM_MAX))
    guard_memory(MAX_CHILD_MEMORY)
    return answer_out


def _rss_bytes() -> int | None:
    """How big this process is right now, or None where it can't be told."""
    try:
        with open("/proc/self/statm", "rb") as fh:
            return int(fh.read().split()[1]) * os.sysconf("SC_PAGE_SIZE")
    except (OSError, ValueError, IndexError, AttributeError):
        return None


def guard_memory(limit: int, interval: float = 0.25, rss=_rss_bytes,
                 die=os._exit, stop: threading.Event | None = None) -> threading.Thread | None:
    """End this process if it grows past `limit`, checked every `interval`.

    For the child only, which is why ending the process is the whole answer:
    there is no state to leave consistent. It is what stands between a host that
    streams a page without end and the memory of the box before the budget runs
    out, the budget being a clock and a fast link filling a lot in 45 seconds.
    Where there is no /proc there is no guard, and the clock is what is left.

    The child never passes `stop`: the guard lives as long as the process. A
    test does, to end the watch it started, and the wait is on the event rather
    than time.sleep so that a test which patches the global clock never has a
    guard's ticks land on it.
    """
    if rss() is None:
        return None
    stop = stop if stop is not None else threading.Event()

    def watch() -> None:
        while not stop.is_set():
            used = rss()
            if used is not None and used > limit:
                sys.stderr.write(f"probe-one: past {limit // (1024 * 1024)} MiB, stopping\n")
                sys.stderr.flush()
                die(CHILD_TOO_BIG)
                return
            stop.wait(interval)

    thread = threading.Thread(target=watch, name="probe-memory-guard", daemon=True)
    thread.start()
    return thread


# ── guessing what it is ──────────────────────────────────────────────────


def _phrase(needle: str, haystack: str) -> bool:
    """Is one title sitting inside the other, whole?

    The strongest signal available here and the cheapest. A re-uploader writes
    "Mr Men, Mr Dizzy", which carries the series name and the episode name as
    phrases; a ratio alone cannot tell that apart from two titles that merely
    share their common words, and on a library with both "Mr Men" and "The Mr
    Men Show" in it the ratios come out within 0.02 of each other while the
    phrase test separates them outright.
    """
    return bool(needle) and matcher.normalise(needle) in matcher.normalise(haystack)


def rank_series(video_title: str, library: list[dict]) -> list[dict]:
    """Sonarr's series, most likely first.

    Every series in the library, not a filtered shortlist: this is a guess
    offered to somebody who can see the video and is about to correct it, and a
    shortlist that happens to exclude the right answer is worse than a long
    list that merely puts it second. The page renders the lot.
    """
    def score(series: dict) -> tuple:
        title = series.get("title") or ""
        return (
            _phrase(title, video_title),
            matcher.names_series(video_title, title),
            matcher.title_ratio(video_title, title),
        )

    return sorted(library, key=lambda s: (score(s), (s.get("title") or "").casefold()),
                  reverse=True)


def rank_episodes(video_title: str, episodes: list) -> list:
    """One series' episodes, most likely first.

    No threshold anywhere. fuzzy_threshold is the bar for letting a *run* act
    on a title unsupervised, and nothing here is unsupervised — the best guess
    is shown next to the video's own name for somebody to agree with. Holding
    it to the unsupervised bar would offer nothing at all for exactly the
    titles this feature exists to handle: "Mr Men, Mr Dizzy" against "Mr Dizzy"
    scores 0.696, which is a clear answer to a human and below the line a run
    is allowed to act on alone.
    """
    def score(ep) -> tuple:
        title = getattr(ep, "title", "") or ""
        return (
            _phrase(title, video_title),
            matcher.title_ratio(video_title, title),
        )

    return sorted(episodes, key=lambda e: (score(e), -e.season, -e.number), reverse=True)
