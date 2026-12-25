"""What each download came to, for the last fortnight: the tracked-series page's
"imported in the last 24 hours".

The status cache can't say it. It is "what happened last run", and an episode that
landed has no row in the run after, because Sonarr has stopped wanting it. With the
download queue on, the run that matched an episode only ever wrote `queued`: the
download ends later, in a child the pump reaps, and the queue keeps the last thirty
of those (downloads.MAX_RECENT), about a day and a half at twenty a day. So
neither file can answer "what landed since yesterday", and this one is kept for it.

One event per download that ended: imported, unimported (Sonarr won't take the
file), failed, killed (over the download cap twice) or refused (stopped before
anything was downloaded). Not the waits (queued, budget) and not the no-matches:
those repeat every hour, and are the latest run's to say, which the status cache
does. A cancel is somebody's own choice and isn't one.

Written where a download ends: an inline one's in Runner._fulfil and
Runner.grab_manual, a queued one's in Pump._end. That is the fetch loop, and also
a one-shot `reefarr run` beside it, which downloads inline in a process of its
own. So each write holds statefile.held (an flock beside the file) while it reads
the file afresh, adds its event, drops what is older than KEEP_DAYS or past
MAX_EVENTS, and replaces the file (statefile.replace): two writers at once wait
for each other rather than the later losing the earlier's event. Neither the
Runner nor the pump holds a copy of this file to write back over the other's.
The web UI only reads it.

Beside the status cache, as the staging ledger is (staging.ledger_path says why):
no config key of its own.
"""

from __future__ import annotations

import datetime as dt
import json
import logging
from pathlib import Path

from . import statefile

log = logging.getLogger(__name__)

VERSION = 1

# what an event can say a download came to
OUTCOMES = ("imported", "unimported", "failed", "killed", "refused")
# the ones that are not an episode landing: the page's "didn't land"
NOT_LANDED = ("unimported", "failed", "killed", "refused")


def outcome_of(state: str) -> str | None:
    """What the loop's word for how a download ended (a Result's status, a queue
    entry's last state, a manual grab's) is as an event here, or None for one
    that isn't a download ending (a wait, a no-match, a cancel). The loop's
    words are these but for "grabbed", which is "imported" here: what the page
    counts is an episode landing, and a grab is how it got there."""
    if state == "grabbed":
        return "imported"
    return state if state in NOT_LANDED else None

# Fourteen days is a fortnight of the page's 24 hours, which is what each row's
# strip on that page draws, a bar a day (web._days). At twenty
# or so downloads a day it is a few hundred events and well under a megabyte; the
# cap is for a library that downloads far more, so the file stays one quick read
# on every load of the page.
KEEP_DAYS = 14
MAX_EVENTS = 2000

# a season, or an episode within it: as the status cache keeps them
NUMBER_MAX = 99999
TITLE_CHARS = 200
SOURCE_CHARS = 64
ORIGIN_CHARS = 20
DETAIL_CHARS = statefile.REASON_CHARS


def path_for(cfg) -> Path:
    """Where the history lives, for a given config: beside the status cache, so a
    test that points status_cache at a temp dir keeps this there too, and the web
    UI and the loop can't name it differently."""
    return Path(cfg.status_cache).with_name(".history.json")


def _when(value) -> dt.datetime | None:
    """An aware timestamp, or None. A stamp with no zone is no stamp here: the
    page subtracts it from an aware now."""
    said = statefile.stamp(value, aware=True)
    return dt.datetime.fromisoformat(said) if said is not None else None


def _event(raw) -> dict | None:
    """One event as the page draws it, or None where it is not one. It needs the
    four things the page can't do without: when, which series, which episode and
    what it came to. The rest is text, or nothing."""
    if not isinstance(raw, dict):
        return None
    at = _when(raw.get("at"))
    tvdb_id = statefile.whole(raw.get("tvdb_id"), 1, statefile.ID_MAX)
    season = statefile.whole(raw.get("season"), 0, NUMBER_MAX)
    number = statefile.whole(raw.get("number"), 0, NUMBER_MAX)
    outcome = raw.get("outcome")
    if at is None or tvdb_id is None or season is None or number is None or outcome not in OUTCOMES:
        return None
    return {
        "at": raw["at"],
        "tvdb_id": tvdb_id,
        "series_title": statefile.text(raw.get("series_title"), TITLE_CHARS) or "",
        "season": season,
        "number": number,
        "episode_title": statefile.text(raw.get("episode_title"), TITLE_CHARS) or "",
        "outcome": outcome,
        "source": statefile.text(raw.get("source"), SOURCE_CHARS) or "",
        "origin": statefile.text(raw.get("origin"), ORIGIN_CHARS) or "",
        "detail": statefile.text(raw.get("detail"), DETAIL_CHARS) or "",
    }


def load(path: str | Path) -> dict:
    """{"started": when the file was begun, or None, "events": [...], oldest first}.

    Missing, unreadable or not JSON reads as no history and no start, which the
    page draws as nothing counted yet: not as zero imported, which would be a claim.
    A file that reads is taken event by event; one that isn't one is left out and
    the rest are kept. Never raises, and never writes.
    """
    raw = statefile.load(path)
    if not isinstance(raw, dict):
        return {"started": None, "events": []}
    events = raw.get("events")
    rows = (_event(e) for e in events) if isinstance(events, list) else ()
    return {"started": statefile.stamp(raw.get("started"), aware=True),
            "events": [e for e in rows if e is not None]}


def _kept(events: list[dict], now: dt.datetime) -> list[dict]:
    """The events still inside KEEP_DAYS, at most the newest MAX_EVENTS."""
    horizon = now - dt.timedelta(days=KEEP_DAYS)
    return [e for e in events if _when(e["at"]) >= horizon][-MAX_EVENTS:]


def record(path: str | Path, *, tvdb_id: int, series_title: str, season: int, number: int,
           episode_title: str, outcome: str, source: str = "", origin: str = "",
           detail: str = "", now: dt.datetime | None = None) -> None:
    """Add one event and write the file. OSError if it can't be written, and
    ValueError for an outcome that isn't one: a caller's mistake, not the file's.

    A file that can't be read starts again from this event, with `started` now:
    the page then counts from here and says so, rather than counting from a start
    the events before it no longer back up."""
    if outcome not in OUTCOMES:
        raise ValueError(f"not an outcome: {outcome!r}")
    now = now or dt.datetime.now(dt.timezone.utc)
    event = {
        "at": now.isoformat(timespec="seconds"),
        "tvdb_id": tvdb_id, "series_title": series_title or "",
        "season": season, "number": number, "episode_title": episode_title or "",
        "outcome": outcome, "source": source or "", "origin": origin or "",
        "detail": statefile.cut(" ".join((detail or "").split()), DETAIL_CHARS),
    }
    with statefile.held(path):
        held = load(path)
        started = held["started"] or now.isoformat(timespec="seconds")
        doc = {"version": VERSION, "started": started, "events": _kept(held["events"] + [event], now)}
        statefile.replace(path, json.dumps(doc).encode("utf-8"))


def note(path: str | Path, **event) -> None:
    """record(), for a caller in the middle of a download: logged and let go if
    it fails. Losing an event costs one line of the page's count; failing a grab
    over it would cost the grab."""
    try:
        record(path, **event)
    except Exception as exc:
        log.warning("couldn't add to the download history at %s: %s", Path(path).name, exc)


def within(history: dict, now: dt.datetime, hours: int = 24) -> list[dict]:
    """The events of the last `hours`, oldest first."""
    since = now - dt.timedelta(hours=hours)
    return [e for e in history["events"] if _when(e["at"]) > since]
