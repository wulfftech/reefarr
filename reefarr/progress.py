"""What the fetch loop is doing right now, so the web UI can say so.

The two halves of this project are separate containers (see docker-compose.yml)
sharing only the /config volume, so "what's downloading" has to travel as a
file. Written on every state change, and at most once a second while bytes are
moving — yt-dlp's progress hook fires far more often than that and this lives on
the same volume as config.yml.

None of it is durable state. It's a snapshot of a moment, and the moment passes:
statuscache.py is where anything worth keeping goes. Staleness is deliberately
left for the reader to notice, because a container killed mid-download cannot
tidy up after itself and the file it leaves behind would claim to be downloading
forever. is_stale() is how the UI decides nobody's home.

What it reports is deliberately wider than downloading. A cycle spends most of
its time listing sources, probing and matching titles, and a page that only
lights up for bytes in flight looks identical during all of that to a page whose
fetch loop has died. So the snapshot carries the series and stage too, and gets
rewritten often enough that going quiet means something.

It describes the Run, and only the Run: the series it is on, the stage, and
the one download it is making itself. With the download queue on, a Run hands
its matches to the queue and downloads nothing itself, unless the queue it has
is one that isn't admitting (switched off with work still in it, or a read-only
view: a one-shot run's, or the loop's while a pump it wanted couldn't be
opened), when it downloads inline exactly as before and that is
the download this file shows. The queue's own downloads never write here. Each
runs in a process of its own and writes its own report under .downloads.d
(downloads.py), and the web reads those beside this file, which is how the
strip can say a Run is listing one series while two downloads carry on beside
it. A file here that says "idle" means the Run is idle, not the fetch loop.

One honest caveat on `percent`: a `bv*+ba` format downloads video and audio as
separate files, so yt-dlp's hook reports each of them from 0 to 100 in turn.
This reports the stream in front of it rather than pretending to know the total
in advance — video dwarfs audio, so it's close, but it can visibly go backwards
once per grab.
"""

from __future__ import annotations

import datetime as dt
import json
import logging
import os
import time
from pathlib import Path

from . import statefile

log = logging.getLogger(__name__)

# how long after the last write a "downloading" claim stops being believable.
# generous next to the one-second write interval: a machine under load can be
# slow without being dead, and calling a live download stale is the worse error.
STALE_AFTER_SECONDS = 90

# a run only ever appends here, so it needs a ceiling
_MAX_COMPLETED = 25


def _now() -> str:
    return dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")


# max_per_run is a count of downloads in one run, and the snapshot only draws it
BUDGET_LIMIT = 10 ** 9


def read(path: str | Path) -> dict | None:
    """The current snapshot, or None if there isn't a usable one.

    Missing, truncated, not UTF-8, not a dict, or nested too deep to decode. The
    last is a RecursionError from json.loads on "[[[[...", which is neither
    OSError nor ValueError, and GET / and every open tab's /progress.json poll
    both come through here: each would be a bare 500, every few seconds, until
    somebody deleted the file. As no snapshot, the next run's first write
    replaces it.

    What comes back is rebuilt field by field, so a snapshot that is a dict
    still can't hand the page a value it can't draw. A field of the wrong type
    reads as None (the strip already draws every one of them as absent), text
    is cut and free of lone surrogates, and a number is finite and in range. It
    is the poll's own answer as well as the page's, so a NaN that got through
    would be a body JSON.parse refuses, and every open tab would stop painting.

    `updated` is the one stamp that has to say its zone. is_stale subtracts it
    from an aware now, and a stamp with none ("2026-09-29T10:00:00", a date
    alone) is a TypeError there, in GET / and in the poll. A file this program
    wrote is always UTC, so one without is a hand edit and reads as no time at
    all, which is stale: the strip shows the loop idle until its next write.
    """
    raw = statefile.load(path)
    return _snapshot(raw) if isinstance(raw, dict) else None


def _current(raw: dict) -> dict:
    size = statefile.number
    return {
        "series": statefile.text(raw.get("series")),
        "tvdb_id": statefile.whole(raw.get("tvdb_id"), 0, statefile.ID_MAX),
        "ident": statefile.text(raw.get("ident")),
        "episode_title": statefile.text(raw.get("episode_title")),
        "release": statefile.text(raw.get("release")),
        "started": statefile.stamp(raw.get("started")),
        # the rule every percent a page draws is held to, the queue's included
        "percent": statefile.percent(raw.get("percent")),
        "downloaded_bytes": size(raw.get("downloaded_bytes")),
        "total_bytes": size(raw.get("total_bytes")),
        "speed": size(raw.get("speed")),
        "eta": size(raw.get("eta")),
    }


def _finished(raw: dict) -> dict:
    ok = raw.get("ok")
    return {
        "series": statefile.text(raw.get("series")),
        "ident": statefile.text(raw.get("ident")),
        "episode_title": statefile.text(raw.get("episode_title")),
        "ok": ok if isinstance(ok, bool) else None,
        "at": statefile.stamp(raw.get("at")),
    }


def _snapshot(raw: dict) -> dict:
    current, completed = raw.get("current"), raw.get("completed")
    return {
        "updated": statefile.stamp(raw.get("updated"), aware=True),
        "state": statefile.text(raw.get("state"), 20),
        "series": statefile.text(raw.get("series")),
        "stage": statefile.text(raw.get("stage")),
        "budget_remaining": statefile.whole(raw.get("budget_remaining"), -BUDGET_LIMIT, BUDGET_LIMIT),
        "current": _current(current) if isinstance(current, dict) else None,
        # the newest, which is the end: the writer appends and cuts the front
        "completed": [_finished(row) for row in completed[-_MAX_COMPLETED:] if isinstance(row, dict)]
                     if isinstance(completed, list) else [],
    }


def is_stale(snapshot: dict | None, now: dt.datetime | None = None) -> bool:
    """True when a snapshot claims to be downloading but stopped saying so.

    Anything unparseable counts as stale — a missing or corrupt timestamp is not
    evidence that a download is alive.
    """
    if not snapshot:
        return True
    try:
        updated = dt.datetime.fromisoformat(snapshot["updated"])
    except (KeyError, TypeError, ValueError):
        return True
    now = now or dt.datetime.now(dt.timezone.utc)
    return (now - updated).total_seconds() > STALE_AFTER_SECONDS


class Progress:
    def __init__(self, path: str | Path, min_interval: float = 1.0):
        self.path = Path(path)
        self.min_interval = min_interval
        self._last_write = 0.0
        self._current: dict | None = None
        self._completed: list[dict] = []
        self._budget: int | None = None
        self._series: str | None = None
        self._stage: str = ""

    # ── the runner's side ────────────────────────────────────────────────

    def start_run(self, budget: int | None = None) -> None:
        self._current = None
        self._completed = []
        self._budget = budget
        self._series = None
        self._stage = ""
        self._write(force=True)

    def start_series(self, series: str) -> None:
        """Now working on this show. Most of a run downloads nothing at all —
        it lists, probes and matches — so without this the page has no way to
        tell a working loop from a stopped one."""
        self._series = series
        self._stage = ""
        self._write(force=True)

    def stage(self, text: str) -> None:
        """What that show is up to: "listing youtube", "probing 12/25". Throttled
        like everything else, so calling it in a loop is fine — and calling it
        often is the point, because a snapshot that stops being written reads as
        nobody-home after STALE_AFTER_SECONDS."""
        self._stage = text
        self._write()

    def set_budget(self, budget: int | None) -> None:
        self._budget = budget

    def start_download(self, series: str, tvdb_id: int, ident: str,
                       episode_title: str, release: str) -> None:
        self._current = {
            "series": series,
            "tvdb_id": tvdb_id,
            "ident": ident,
            "episode_title": episode_title,
            "release": release,
            "started": _now(),
            "percent": None,
            "downloaded_bytes": None,
            "total_bytes": None,
            "speed": None,
            "eta": None,
        }
        self._write(force=True)

    def hook(self, d: dict) -> None:
        """yt-dlp progress_hooks entry. Called constantly; writes rarely."""
        if self._current is None:
            return
        if d.get("status") == "downloading":
            total = d.get("total_bytes") or d.get("total_bytes_estimate")
            done = d.get("downloaded_bytes")
            self._current.update(
                downloaded_bytes=done,
                total_bytes=total,
                speed=d.get("speed"),
                eta=d.get("eta"),
                percent=round(done / total * 100, 1) if total and done is not None else None,
            )
            self._write()
        elif d.get("status") == "finished":
            # one stream of possibly several is done; the next one restarts at 0
            self._current.update(percent=100.0, speed=None, eta=0)
            self._write(force=True)

    def finish_download(self, ok: bool) -> None:
        if self._current is not None:
            self._completed.append({
                "series": self._current["series"],
                "ident": self._current["ident"],
                "episode_title": self._current["episode_title"],
                "ok": ok,
                "at": _now(),
            })
            del self._completed[:-_MAX_COMPLETED]
        self._current = None
        self._write(force=True)

    def idle(self) -> None:
        self._current = None
        self._series = None
        self._stage = ""
        self._write(force=True)

    # ── writing ──────────────────────────────────────────────────────────

    def _write(self, force: bool = False) -> None:
        now = time.monotonic()
        if not force and now - self._last_write < self.min_interval:
            return
        self._last_write = now
        payload = {
            "updated": _now(),
            # three states, not two: a run spends most of its time listing and
            # matching, which is neither downloading nor idle
            "state": "downloading" if self._current else ("running" if self._series else "idle"),
            "series": self._series,
            "stage": self._stage,
            "budget_remaining": self._budget,
            "current": self._current,
            "completed": self._completed,
        }
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            statefile.replace(self.path, json.dumps(payload).encode("utf-8"))
        except OSError as exc:
            # a progress file nobody can write is not a reason to abandon a
            # download that is otherwise going fine
            log.debug("could not write progress: %s", exc)
