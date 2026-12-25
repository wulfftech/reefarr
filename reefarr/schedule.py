"""When the fetch loop last ran, and when it means to go again.

Same shape of problem as progress.py — the web UI is a separate container and
can only learn any of this from a file on the shared /config volume — but the
opposite lifetime. A progress snapshot describes a moment and is worthless the
instant it stops being written. This describes an *intention*, and an intention
that stopped being updated is the interesting case: a `next_run` that quietly
slid into the past is exactly how the UI notices nobody is home. So there is no
staleness gate here. The timestamps say what they say, and the reader decides
what to make of them (see web/__init__.py's `_schedule`).

Every write merges into whatever is already on disk instead of replacing it,
because more than one thing writes here — the daemon between cycles, and any
one-shot `reefarr run` somebody types by hand. A manual run should record
that it ran without erasing the daemon's next_run, which it knows nothing about.
"""

from __future__ import annotations

import datetime as dt
import json
import logging
import os
from pathlib import Path

from . import statefile

log = logging.getLogger(__name__)


def _now() -> dt.datetime:
    return dt.datetime.now(dt.timezone.utc)


def _iso(when: dt.datetime) -> str:
    return when.isoformat(timespec="seconds")


# an --interval in seconds. A century of them is longer than any loop runs, and
# the strip draws it as `interval // 60` minutes
INTERVAL_LIMIT = 100 * 365 * 24 * 3600


def read(path: str | Path) -> dict | None:
    """The schedule as last written, or None if nothing has written one.

    Anything unusable counts as nothing written: missing, truncated, not UTF-8,
    not a dict, or nested too deep to decode — a RecursionError from json.loads
    on "[[[[...", which is neither OSError nor ValueError. Schedule.__init__
    reads through here as the first thing cmd_run does, so it would be the daemon
    failing to start, and every page that draws the schedule a 500. The next
    _merge writes over it.

    A dict is kept field by field, and only the fields the writer has: a field
    of the wrong type is left out, which is what the strip draws when the loop
    hasn't written it. `interval` is the one that matters: the strip is on every
    page and does `interval // 60`, so a string there would be a 500 on all of them.
    Every write merges what this returns into the file, so what a hostile file
    held is not written back.
    """
    raw = statefile.load(path)
    if not isinstance(raw, dict):
        return None
    kept = {
        "state": statefile.text(raw.get("state"), 20),
        "scope": statefile.text(raw.get("scope")),
        "started": statefile.stamp(raw.get("started")),
        "last_run": statefile.stamp(raw.get("last_run")),
        "next_run": statefile.stamp(raw.get("next_run")),
        "updated": statefile.stamp(raw.get("updated")),
        "interval": statefile.whole(raw.get("interval"), 1, INTERVAL_LIMIT),
    }
    return {key: value for key, value in kept.items() if value is not None}


class Schedule:
    """The fetch loop's side. Two events worth recording: a cycle started, and
    a cycle ended with the next one this far away.
    """

    def __init__(self, path: str | Path, interval: int | None = None):
        self.path = Path(path)
        self.interval = interval
        self._data: dict = read(path) or {}

    def starting(self, scope: str = "") -> None:
        """A cycle just began. `scope` names what it covers when it isn't the
        whole config — a single series pulled forward by the web UI's "run now".
        """
        self._merge(state="running", scope=scope, started=_iso(_now()))

    def sleeping(self, seconds: float | None = None) -> None:
        """A cycle just ended. `seconds` is how long until the next one; None
        means "don't claim to know", which is a one-shot run's honest answer and
        leaves any next_run the daemon wrote alone.
        """
        now = _now()
        fields = {"state": "sleeping", "scope": "", "last_run": _iso(now)}
        if seconds is not None:
            fields["next_run"] = _iso(now + dt.timedelta(seconds=seconds))
        self._merge(**fields)

    def _merge(self, **fields) -> None:
        self._data.update(fields, updated=_iso(_now()))
        if self.interval is not None:
            self._data["interval"] = self.interval
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            statefile.replace(self.path, json.dumps(self._data).encode("utf-8"))
        except OSError as exc:
            # a schedule nobody can write is a cosmetic problem in a web UI, not
            # a reason to stop grabbing episodes
            log.debug("could not write schedule: %s", exc)
