"""What happened last time each configured series was run, for the web UI.

Keyed by tvdb_id (as a string — JSON forces that anyway). Every entry is
overwritten wholesale the next time that series is processed: this is "what
happened last run", not a history log, so a Result that stopped happening
(fixed, or the episode finally got grabbed) doesn't linger here forever.

Same atomic-write pattern as probecache.py/cataloguecache.py: write beside
the real file, then os.replace, so a crash mid-write leaves the old status
intact instead of a half-written one nothing can load.
"""

from __future__ import annotations

import datetime as dt
import json
from pathlib import Path

from . import statefile

# a result's detail can carry Sonarr's reasons for refusing a file, joined
DETAIL_CHARS = 1000
# a season, or an episode within it, as the loop writes them: five digits at most
NUMBER_MAX = 99999


def _row(raw) -> dict | None:
    """One episode's result as the tracked-series page draws it, or None where it
    is not one. A row needs the three things the page cannot draw without: a
    season and an episode number (formatted with %02d, and sorted) and a status
    (counted, and hashed). The rest is text, or is left as nothing, and
    `requeued` is only ever a real true, as the writer only writes it where it is
    so."""
    if not isinstance(raw, dict):
        return None
    season = statefile.whole(raw.get("season"), 0, NUMBER_MAX)
    number = statefile.whole(raw.get("number"), 0, NUMBER_MAX)
    status = statefile.text(raw.get("status"), 40)
    if season is None or number is None or not status:
        return None
    row = {
        "season": season,
        "number": number,
        "episode_title": statefile.text(raw.get("episode_title")) or "",
        "status": status,
        "strategy": statefile.text(raw.get("strategy")) or "",
        "detail": statefile.text(raw.get("detail"), DETAIL_CHARS) or "",
        "release": statefile.text(raw.get("release")) or "",
    }
    if raw.get("requeued") is True:
        row["requeued"] = True
    # when this episode first had this status, run after run (StatusStore.record)
    since = statefile.stamp(raw.get("since"))
    if since is not None:
        row["since"] = since
    return row


def _series(raw) -> dict | None:
    """One series' last run, or None where it is not one."""
    if not isinstance(raw, dict):
        return None
    results = raw.get("results")
    rows = (_row(r) for r in results) if isinstance(results, list) else ()
    return {
        "last_run": statefile.stamp(raw.get("last_run")),
        "skip_reason": statefile.text(raw.get("skip_reason")),
        "results": [row for row in rows if row is not None],
    }


def _stuck(raw) -> dict | None:
    """A file the staging sweep couldn't get Sonarr to take, or None. It is
    named by its file, which is drawn."""
    if not isinstance(raw, dict) or not isinstance(raw.get("file"), str):
        return None
    return {"file": statefile.text(raw["file"], 255),
            "detail": statefile.text(raw.get("detail"), DETAIL_CHARS) or ""}


class StatusStore:
    def __init__(self, path: str | Path):
        self.path = Path(path)
        self._data: dict[str, dict] = self._load()

    def _load(self) -> dict[str, dict]:
        """The file as {tvdb id: that series' last run} and the one "_staging" row,
        each held to the shape the pages draw it in.

        Missing on first run, or corrupt because something died mid-write: starting
        from nothing is safe; starting from garbage isn't. And "[[[[..." nested
        too deep to decode is a RecursionError from json.loads, which is neither
        OSError nor ValueError, and this runs in Runner.__init__, so it stopped
        every cycle until somebody deleted the file. Empty costs the web UI's
        last-run column until each series is next processed.

        A file that decodes is read entry by entry, not trusted whole. The index
        page formats every result's season and number, counts its status and sorts
        its seasons, so one row with a word for a season would be a 500 on the page
        that says whether tonight's episodes landed. An entry or a row that isn't
        one is left out, and the rest is kept. save() writes back what is here,
        so the next run's save replaces the file with the part of it that was
        usable.
        """
        raw = statefile.load(self.path)
        if not isinstance(raw, dict):
            return {}
        data: dict[str, dict] = {}
        for key, value in raw.items():
            if key == self._STAGING_KEY:
                stuck = value.get("stuck") if isinstance(value, dict) else None
                rows = (_stuck(r) for r in stuck) if isinstance(stuck, list) else ()
                data[key] = {"checked": statefile.stamp(value.get("checked")) if isinstance(value, dict) else None,
                             "stuck": [row for row in rows if row is not None]}
            elif statefile.id_key(key):
                entry = _series(value)
                if entry is not None:
                    data[key] = entry
        return data

    def record(self, tvdb_id: int, results: list, skip_reason: str | None = None) -> None:
        """Called once per configured series per run() — see runner.py. skip_reason
        is set instead of results when the series was never searched at all (not in
        Sonarr, or unmonitored there) — those are worth surfacing too, not just
        silently absent from the file — and when it raised: "failed: TypeError: ..."
        (Runner._series_failed), because the episodes it would have had rows for
        are not known.

        Each row carries `since`: when this episode first had this status, run
        after run. A rejection the loop meets every hour is the same rejection,
        and the page says how long it has stood, which is what tells a refusal
        somebody has to look at from one the next upload will clear. A row whose
        episode had the same status last time keeps that row's `since`; one that
        didn't starts now. A row from before `since` was kept has none, and its
        record's last run is the earliest time it is known to have stood.
        """
        now = dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")
        stood = self._stood(tvdb_id)
        self._data[str(tvdb_id)] = {
            "last_run": now,
            "skip_reason": skip_reason,
            "results": [
                {
                    "season": r.season,
                    "number": r.number,
                    "episode_title": r.episode_title,
                    "status": r.status,
                    "strategy": r.strategy,
                    "detail": r.detail,
                    "release": r.release,
                    "since": stood.get((r.season, r.number, r.status)) or now,
                    # only where it's so, so every other row reads as it did
                    **({"requeued": True} if r.requeued else {}),
                }
                for r in results
            ],
        }

    def _stood(self, tvdb_id: int) -> dict:
        """(season, number, status) to the `since` each of this series' rows has
        now, before record() writes over them."""
        earlier = self._data.get(str(tvdb_id))
        if not isinstance(earlier, dict) or not isinstance(earlier.get("results"), list):
            return {}
        return {(row.get("season"), row.get("number"), row.get("status")): row.get("since") or earlier.get("last_run")
                for row in earlier["results"] if isinstance(row, dict)}

    def merge(self, tvdb_id: int, results: list, episodes) -> None:
        """Fetch this now's record: the rows of `episodes` (season, number) replaced by
        `results`, which can be none of them (Sonarr has stopped wanting one), and the
        series' other rows kept as its last run left them. With no earlier record it
        is record()."""
        earlier = self._data.get(str(tvdb_id))
        if not isinstance(earlier, dict) or not isinstance(earlier.get("results"), list):
            self.record(tvdb_id, results)
            return
        asked = {tuple(e) for e in episodes}
        kept = [row for row in earlier["results"]
                if not (isinstance(row, dict) and (row.get("season"), row.get("number")) in asked)]
        self.record(tvdb_id, results)
        self._data[str(tvdb_id)]["results"] = kept + self._data[str(tvdb_id)]["results"]

    def get(self, tvdb_id: int) -> dict | None:
        return self._data.get(str(tvdb_id))

    # Files the staging sweep couldn't get Sonarr to take, under a key no tvdb_id
    # can collide with. They belong to no one series once the episode has stopped
    # being wanted (it got a file elsewhere, or the name no longer matches), so
    # they'd otherwise show up nowhere but the log — see staging.py.
    _STAGING_KEY = "_staging"

    def record_staging(self, stuck: list[dict]) -> None:
        self._data[self._STAGING_KEY] = {
            "checked": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"),
            "stuck": stuck,
        }

    def staging(self) -> list[dict]:
        entry = self._data.get(self._STAGING_KEY)
        return list(entry.get("stuck") or []) if isinstance(entry, dict) else []

    def save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        statefile.replace(self.path, json.dumps(self._data).encode("utf-8"))
