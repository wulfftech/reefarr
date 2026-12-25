"""Run this one now — a note from the web UI to the fetch loop.

The only channel that points that way. The web container has no staging mount
and no business downloading anything (see docker-compose.yml), so its "run now"
button cannot run anything: it can only leave a note where the fetch loop will
find it. The loop looks between cycles, every few seconds (__main__._wait).

Keyed by tvdb_id, so pressing the button twice queues one run, not two.

Both containers read-modify-write this file with no lock between them. The
window is the microseconds either side of os.replace and the worst case is one
lost press of a button a human pressed — which is why take() re-reads before
deleting, and removes only the exact keys it claimed. A request that lands
while a run is being claimed survives instead of being tidied away unseen.

One key is not a series: EVERY, the strip's Run now, which asks for the next
cycle to start now. It sits in the same file so that every write of a series'
note carries it along and every claim of the series' notes leaves it where it
is: only take_every() takes it, and the loop asks for it in two places (the
wait, and the top of each cycle). Pressed twice it is still one key.
"""

from __future__ import annotations

import datetime as dt
import json
import logging
import threading
from pathlib import Path

from . import statefile

log = logging.getLogger(__name__)
# held over each read-change-write of the file: two presses at once are two of the web UI's threads
_lock = threading.RLock()

# The key a run of every series is asked for under. Not digits, so it is never
# a series' key (statefile.id_key keeps only those), and _entries leaves it out
# of what pending() and take() hand over.
EVERY = "every"


def _load(path: str | Path) -> dict:
    """The file as {tvdb id: {"title", "requested"}}, both text, for every key
    that is a tvdb id, and {"requested"} under EVERY if a run of every series
    is asked for. Nothing else.

    Nothing has ever asked for a run, or something died mid-write, or somebody
    edited it: an empty queue is the safe reading of all three. What is read
    here is what every caller writes back (request() and take() both store what
    they load), so a hostile entry is not carried from one write to the next:
    the next press of "Run now" replaces the file with what is left. Until then
    the file stays exactly where it is, and nothing is logged: the loop polls
    this every few seconds.

    "[[[[..." nested too deep to decode is a RecursionError from json.loads,
    which would end the process at every start until somebody deleted the file,
    take() being in the loop's wait, outside every try. It reads as empty here
    like the rest.
    """
    raw = statefile.load(path)
    if not isinstance(raw, dict):
        return {}
    notes = {}
    for key, value in raw.items():
        if statefile.id_key(key):
            value = value if isinstance(value, dict) else {}
            notes[key] = {"title": statefile.text(value.get("title")) or "",
                          "requested": statefile.stamp(value.get("requested")) or ""}
            episodes = _episodes(value.get("episodes"))
            if episodes:
                notes[key]["episodes"] = episodes
        elif key == EVERY:
            # read like a series' note: the key is the ask, and a value that
            # isn't the page's {"requested": ...} is an ask with no time to it
            value = value if isinstance(value, dict) else {}
            notes[EVERY] = {"requested": statefile.stamp(value.get("requested")) or ""}
    return notes


# How many episodes one series' request may name before it is a run of the series:
# a page that posted more than this is asking for the whole thing anyway.
MAX_EPISODES = 50


def _episodes(value) -> list[list[int]] | None:
    """A request's episodes as [[season, number], ...], sorted and once each, or None:
    a request with none (or none that are a pair of whole numbers) runs the series."""
    if not isinstance(value, list):
        return None
    pairs = {(s, n) for s, n in (v for v in value if isinstance(v, list) and len(v) == 2)
             if statefile.whole(s) is not None and statefile.whole(n) is not None}
    if not pairs or len(pairs) > MAX_EPISODES:
        return None
    return [list(p) for p in sorted(pairs)]


def _store(path: str | Path, data: dict) -> bool:
    """Whether it was written. take() needs to know: see there. Through
    statefile.replace, because the web container and the loop both write it."""
    path = Path(path)
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        statefile.replace(path, json.dumps(data).encode("utf-8"))
    except OSError as exc:
        log.warning("could not write run requests: %s", exc)
        return False
    return True


def _entries(data: dict) -> list[dict]:
    """The file's contents as a list, oldest request first. `data` is _load's, so
    every key in it is a tvdb id and every value has both fields as text (which
    is what makes the sort safe: a request stamped with a number, beside one
    stamped with a word, is a TypeError)."""
    out = []
    for key, value in data.items():
        if key == EVERY:
            continue
        tvdb_id = int(key)
        out.append({
            "tvdb_id": tvdb_id,
            "title": value["title"] or f"tvdb {tvdb_id}",
            "requested": value["requested"],
            # the episodes asked for, as (season, number), or None for the series
            "episodes": [tuple(p) for p in value["episodes"]] if value.get("episodes") else None,
        })
    return sorted(out, key=lambda r: r["requested"])


# ── the web UI's side ────────────────────────────────────────────────────


def request(path: str | Path, tvdb_id: int, title: str = "",
            episode: tuple[int, int] | None = None) -> None:
    """Ask for a run of one series, or of one episode of it (Fetch this now).
    Overwrites any earlier ask for that series, so an impatient double-click costs
    one run and one timestamp. An episode is added to the ones already asked for;
    a run of the series asked for already, or now, covers every episode, so it
    stands as a run of the series.
    """
    with _lock:
        data = _load(path)
        earlier = data.get(str(tvdb_id))
        note = {"title": title,
                "requested": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")}
        if episode is not None and (earlier is None or earlier.get("episodes")):
            asked = (earlier or {}).get("episodes") or []
            episodes = _episodes(asked + [list(episode)])
            if episodes:
                note["episodes"] = episodes
        data[str(tvdb_id)] = note
        _store(path, data)


def request_many(path: str | Path, picked: list[tuple[int, str]]) -> None:
    """Ask for a run of each of these series, (tvdb id, title) each: the
    tracked-series page's ticked rows, run together. What request() writes for
    each, in one write, so a series already asked for is still asked for once,
    one asked for an episode is now asked for whole (a run of the series covers
    the episode), and a run of every series waiting beside them stays."""
    if not picked:
        return
    with _lock:
        data = _load(path)
        stamp = dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")
        for tvdb_id, title in picked:
            data[str(tvdb_id)] = {"title": title, "requested": stamp}
        _store(path, data)


def request_every(path: str | Path) -> None:
    """Ask for a run of every series: the fetch loop starts its next cycle now
    rather than when its clock says (see __main__._wait). Pressed again before
    the loop has taken it, nothing changes, the time included: one ask, and
    the page says how long it has waited."""
    with _lock:
        data = _load(path)
        if EVERY in data:
            return
        data[EVERY] = {"requested": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")}
        _store(path, data)


def pending(path: str | Path) -> list[dict]:
    """What's been asked for and not yet picked up, series by series. A run of
    every series isn't one of them: see every_asked()."""
    return _entries(_load(path))


def every_asked(path: str | Path) -> str | None:
    """When a run of every series was asked for, if one is waiting: the time,
    or "" for an ask whose time can't be read. None for none."""
    note = _load(path).get(EVERY)
    return None if note is None else note["requested"]


# ── the fetch loop's side ────────────────────────────────────────────────


def take(path: str | Path) -> list[dict]:
    """Claim every outstanding request, oldest first, and clear them.

    Nothing is claimed that couldn't be cleared. With /config full or mounted
    read-only the same request came back from every take(), and the loop asks
    after every series: it ran that one again after each run of it, so the
    cycle never ended, and between cycles it ran every poll. Left where it is,
    it runs once the file can be written, which is the lesser failure.

    A run of every series is left where it is: it is a cycle, not a series a
    cycle can run between two others, and take_every() is its one claimer.
    """
    with _lock:
        claimed = {key: note for key, note in _load(path).items() if key != EVERY}
        if not claimed:
            return []
        # re-read rather than writing back {}: anything that arrived since the read
        # above is somebody else's request, and it hasn't been run
        remaining = {k: v for k, v in _load(path).items() if k not in claimed}
        if not _store(path, remaining):
            return []
        return _entries(claimed)


def take_every(path: str | Path) -> bool:
    """Claim a run of every series, if one is asked for: True when there was one
    and it is cleared. The series' notes beside it stay for take().

    False for one that couldn't be cleared, for the reason take() gives: the
    wait ends early on a True, and an ask nothing can clear would end every wait
    at its first poll, a cycle after a cycle with no hour between. Left where it
    is, it is a run of every series at the next cycle the clock starts.
    """
    with _lock:
        if EVERY not in _load(path):
            return False
        remaining = {k: v for k, v in _load(path).items() if k != EVERY}
        return _store(path, remaining)
