"""Torrents left behind in one qBittorrent category.

Reefarr's other queue checks work through Sonarr, which knows only what it grabbed. A program that
hands qBittorrent torrents of its own, and removes them itself once it has dealt with them, leaves
nothing in Sonarr's queue when it fails to: the torrent just stays. ReadMeABook, beside the arr
stack since 2026-12-03, is the case this was written for. It adds torrents in the category
`readmeabook` with no share limit and removes one only once Audiobookshelf has matched the book,
so a book that never matches seeds for good on the scratch disk.

This asks qBittorrent for one category and says which torrents have been there too long, in two
kinds: finished that long ago and still there, and added that long ago and still not finished. It
reads and nothing else. The one request is a GET of /api/v2/torrents/info; what to do about a
torrent is the operator's, in qBittorrent or in the program that added it.

No login is sent. qBittorrent has to let this container in without one (its subnet whitelist, which
can cover the arr stack's network).

`fallback.Daemon` runs it, writes what it found into .fallback.json, and the web UI reads it there.
"""

from __future__ import annotations

import datetime as dt
import math
from types import SimpleNamespace

import requests

PATH = "/api/v2/torrents/info"
TIMEOUT = 30
# "finished" is done and still there; "unfinished" is not done
KINDS = ("finished", "unfinished")
# qBittorrent's states for a torrent it holds to be finished (stoppedUP is 5.x's pausedUP).
# While it rechecks one, progress is how far the recheck has got, and with every file set to
# "do not download" it is 0, so the state is believed as well as the progress.
FINISHED_STATES = frozenset({"uploading", "stalledUP", "forcedUP", "queuedUP", "pausedUP",
                             "stoppedUP", "checkingUP"})


class Refused(Exception):
    """qBittorrent answered, and not with the list. Carries the status the way requests' own
    errors do, so fallback.failed can say it."""

    def __init__(self, status: int | None = None):
        super().__init__("qBittorrent did not give the list")
        self.response = SimpleNamespace(status_code=status)


class NotAList(Refused):
    """A 200 whose body is no list of torrents: something else answering at that address."""


def fetch(url: str, category: str) -> list:
    """Every torrent qBittorrent has in `category`.

    Anything but a 200 with a list is raised, because an empty list means "nothing is left
    behind" and nothing else may be read as that. A redirect is not followed: a proxy in front of
    qBittorrent would answer it with a login page and a 200."""
    answer = requests.get(f"{url}{PATH}", params={"category": category}, timeout=TIMEOUT,
                          allow_redirects=False)
    if answer.status_code != 200:
        raise Refused(answer.status_code)
    body = answer.json()
    if not isinstance(body, list):
        raise NotAList()
    return body


def _moment(value, now: dt.datetime) -> dt.datetime | None:
    """One of qBittorrent's Unix times, or None where it is none. A download that hasn't finished
    has -1 for its completion, and older versions had other stand-ins (0, a negative offset,
    4294967295), so only a time from 1970 to a day past now is one."""
    if type(value) is not int or not 0 < value <= now.timestamp() + 86400:
        return None
    return dt.datetime.fromtimestamp(value, dt.timezone.utc)


def _torrent(entry: dict, now: dt.datetime) -> dict | None:
    """One torrent as the check reads it, or None where it can't be aged or named."""
    added = _moment(entry.get("added_on"), now)
    progress = entry.get("progress")
    if (added is None or isinstance(progress, bool) or not isinstance(progress, (int, float))
            or not math.isfinite(progress) or progress < 0):
        return None
    name, torrent_hash = entry.get("name"), entry.get("hash")
    torrent_hash = torrent_hash if isinstance(torrent_hash, str) else ""
    name = name if isinstance(name, str) and name.strip() else torrent_hash
    if not name:
        return None
    size, state = entry.get("size"), entry.get("state")
    state = state if isinstance(state, str) else ""
    # never amount_left, which is 0 for a magnet that hasn't got its metadata
    done = progress >= 1 or state in FINISHED_STATES
    finished = _moment(entry.get("completion_on"), now) if done else None
    return {"hash": torrent_hash, "name": name, "kind": KINDS[0] if done else KINDS[1],
            "added": added, "finished": finished,
            "percent": 100 if done else min(99, int(progress * 100)),
            "state": state,
            "size": size if type(size) is int and size >= 0 else None}


def since(row: dict) -> dt.datetime:
    """What a torrent's age is counted from: when it finished, for one that has and says when,
    and when it was added otherwise. A book that took a week to arrive and arrived an hour ago
    is not left behind."""
    return row["finished"] or row["added"]


def find(torrents: list, category: str, now: dt.datetime,
         hours: float) -> tuple[list[dict], int]:
    """The torrents in `category` that have been there `hours` or longer, the longest first, and
    how many entries couldn't be read.

    The category is checked here too, exactly: a Web API that ignored the parameter would answer
    with every torrent it has. The unread count is kept and said, because an entry dropped without
    a word looks the same as a category with nothing left in it."""
    rows, unread = [], 0
    limit = dt.timedelta(hours=hours)
    for entry in torrents:
        theirs = entry.get("category") if isinstance(entry, dict) else None
        if isinstance(theirs, str) and theirs != category:
            continue
        row = _torrent(entry, now) if isinstance(theirs, str) else None
        if row is None:
            unread += 1
        elif now - since(row) >= limit:
            rows.append(row)
    rows.sort(key=since)
    return rows, unread
