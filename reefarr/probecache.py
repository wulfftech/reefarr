"""Persistent cache of yt-dlp probe results.

A probe teaches us a video's air date, duration and codecs — none of that changes
after the fact, so a successful probe is worth keeping forever. A failure (private,
deleted, region-locked) might not be permanent, so it gets retried, just not on
every single run: see probe_retry_days in Config. Without this, an episode no
source will ever have gets re-probed hourly, forever, for nothing.

Keyed "{source}:{candidate_id}" — the id alone isn't safe to assume unique across
sources — with the source's yt-dlp options mixed in when it has any. See cache_key.
"""

from __future__ import annotations

import datetime as dt
import json
import logging
from pathlib import Path

from . import statefile, ytdlopts
from .sources.base import says_drm, says_try_later, unusable_phrase

log = logging.getLogger(__name__)


def cache_key(source: str, cand_id: str, opts: dict | None = None) -> str:
    """The cache slot for one candidate, under one set of yt-dlp options.

    Options belong in the key because a probe result is only true of the client
    that made it. Every ZeeKay candidate is cached as "probe failed" under the
    default player client, and the retry window is a week — so without this,
    setting `player_client: android` on that source would go on reporting those
    week-old failures instead of trying the client that works.

    A source with no options of its own gets the bare key, unchanged, so
    introducing this doesn't invalidate a single existing entry.
    """
    tag = ytdlopts.fingerprint(opts)
    return f"{source}:{cand_id}#{tag}" if tag else f"{source}:{cand_id}"


def clean_reason(value: object) -> str | None:
    """A reason as one bounded line of text, or None if it is not one.

    Cut to statefile.REASON_CHARS by statefile.cut, which is the limit and the
    cut sources.base.failure_reason makes a reason with, so a reason that came
    from there is already one line and short enough, and is kept as it is: a
    reason is never shortened twice. The cut is for one that did not come from
    there. Bounded because the file is hand-editable and a value that is read
    back should have a size, not because anything shows it whole: the only
    things that read a reason are says_drm and unusable_phrase, and what a row
    shows of it is that phrase.
    """
    if not isinstance(value, str):
        return None
    # one line, so a reason is never more than a line if something does print it
    text = " ".join(value.split())
    if not text:
        return None
    return statefile.cut(text, statefile.REASON_CHARS)


# "source:id#tag": a source's name, a video's id and the fingerprint of the
# options it was probed under. Every id a source lists is short; this is for a key
# that isn't one of them.
KEY_CHARS = 300
# a codec is a name and a profile: "avc1.640028", "mp4a.40.2"
CODEC_CHARS = 60
# a duration in seconds or a height in pixels: a hundred and fifteen days, and
# nothing listed comes near it
MEDIA_MAX = 10 ** 7
# How far ahead of today a failure may say it was probed. It is written from
# date.today(), the container's own date, so a change of TZ between two runs
# moves it by up to a day for any two zones within a day of each other, and that
# is all a real entry can be ahead by. Past it the date is a hand edit or a wrong
# clock, and lookup() would serve the failure for as long as it is ahead: its age
# is a negative number of days, which is never retry_days.
FUTURE_DAYS = 1


def _entry(raw) -> dict | None:
    """One cached probe as this program wrote it, or None where it is not one.

    All or nothing. An entry is what one probe found, and a piece of it that is
    the wrong type is not a smaller finding but one that did not come from a
    probe: a duration that is a word would have let a clip through the floor, an
    air date that is not a date would have matched the wrong episode, and a
    failure dated years ahead would have been refused for as long as it is.
    Not cached is a re-probe, capped by max_probes_per_run. The exception is a
    failed entry's reason, which record_failure already says can be missing or
    wrong without changing what the entry means: it is left out.
    """
    if not isinstance(raw, dict):
        return None
    failed, probed = raw.get("failed"), statefile.day(raw.get("probed"))
    if failed is True:
        # lookup() ages a failure by the day it was probed, so one with no day
        # can't be aged: it is a re-probe. So is one from too far ahead to be
        # a day this program wrote, which would not age at all (see FUTURE_DAYS)
        if probed is None or dt.date.fromisoformat(probed) > dt.date.today() + dt.timedelta(days=FUTURE_DAYS):
            return None
        entry = {"failed": True, "probed": probed}
        reason = clean_reason(raw.get("reason"))
        if reason is not None:
            entry["reason"] = reason
        return entry
    # `failed` is written as a true and never as anything else, and a "yes" or a
    # 1 that is not a true is not a probe result this program wrote
    if failed is not None and failed is not False:
        return None
    # A success is a probe that happened, and record_success dates every one: every
    # one it wrote has its day. One without a
    # day is no probe, and kept it proved nothing for good: with every field null
    # it marked its candidate resolved (hydrate) and lookup() served it forever,
    # so the probe that would learn the video's date and its DRM never ran.
    if probed is None:
        return None
    found = {
        "air_date": statefile.day(raw.get("air_date")),
        "duration": statefile.number(raw.get("duration"), 0, MEDIA_MAX),
        "height": statefile.number(raw.get("height"), 0, MEDIA_MAX),
        "vcodec": statefile.text(raw.get("vcodec"), CODEC_CHARS),
        "acodec": statefile.text(raw.get("acodec"), CODEC_CHARS),
    }
    # a field that is there and is not what it should be, and not one that is
    # simply null (a probe that learned no date says so with a null)
    if any(raw.get(name) is not None and value is None for name, value in found.items()):
        return None
    drm = raw.get("has_drm")
    if drm is not None and not isinstance(drm, bool):
        return None
    found["has_drm"] = drm
    found["probed"] = probed
    return found


class ProbeCache:
    def __init__(self, path: str | Path):
        self.path = Path(path)
        self._data: dict[str, dict] = self._load()

    def _load(self) -> dict[str, dict]:
        """The file as {key: probe}, each entry held to what _entry says.

        Missing on first run, or corrupt because something died mid-write —
        either way, starting from nothing is safe; starting from garbage isn't.
        Exception rather than OSError and ValueError, for "[[[[..." nested too
        deep to decode: json.loads raises RecursionError, which is neither, and
        this runs in Runner.__init__, so it stopped every cycle until somebody
        deleted the file. Empty costs a re-probe of whatever it held, capped by
        max_probes_per_run; the next save replaces it.

        An entry that is not one is left out and the rest are kept, which is the
        same re-probe for that one video and no more. lookup() and hydrate() take
        their fields off what is here, so a hand edit that left a word for a date
        is an exception in the middle of _plan, and a cycle that cannot get
        past that series.
        """
        raw = statefile.load(self.path)
        if not isinstance(raw, dict):
            return {}
        entries = ((key, _entry(entry)) for key, entry in raw.items()
                   if isinstance(key, str) and 0 < len(key) <= KEY_CHARS)
        return {key: entry for key, entry in entries if entry is not None}

    def lookup(self, key: str, retry_days: int) -> dict | None:
        """None means "go probe it". A dict means "already know this" — a failed
        entry still counts as a hit until it's old enough to be worth retrying.
        """
        entry = self._data.get(key)
        if entry is None:
            return None
        if entry.get("failed"):
            probed = dt.date.fromisoformat(entry["probed"])
            if (dt.date.today() - probed).days < retry_days:
                return entry
            return None  # stale enough to give it another shot
        return entry

    def record_success(self, key: str, cand) -> None:
        self._data[key] = {
            "air_date": cand.air_date.isoformat() if cand.air_date else None,
            "duration": cand.duration,
            "height": cand.height,
            "vcodec": cand.vcodec,
            "acodec": cand.acodec,
            "has_drm": cand.has_drm,
            "probed": dt.date.today().isoformat(),
        }

    def record_failure(self, key: str, reason: object = None) -> None:
        """A failed probe, with what yt-dlp said when it said something the row uses.

        Two things are read back from a reason (see Runner._probe_failed): whether
        it says DRM, and whether it is one of the "nothing usable came back"
        answers a different player client can change. Those are the only reasons
        kept. Any other failure's text is dropped here and never reaches the
        file: it is free-form yt-dlp output, and one that quotes a signed URL or
        a token ytdlopts.redact has not heard of would otherwise sit in
        config/.probe-cache.json for probe_retry_days. A DRM reason is kept as
        said; a "nothing usable" one is kept as its fixed phrase alone
        (sources.base.unusable_phrase), for the same reason: what the file holds
        can only be one of a handful of sentences however much yt-dlp added to
        them. An entry with no reason is valid: it is the shape a file written
        before the reason existed holds.

        The reason changes the words and nothing else. Whether an entry is a
        failure, and for how long, is `failed` and `probed` alone:
        a reason can be missing, wrong or hand-edited and the video is still
        refused and still not retried until probe_retry_days is up.

        Except a failure that says to come back later (sources.base.says_try_later):
        that isn't written at all. It is the server turning everything away for a
        while, not the video, and written down it kept a video out for
        probe_retry_days on an answer that says to ask again soon. The run that got it still
        steps over the video; the next one asks again.
        """
        if says_try_later(reason):
            log.info("not caching a probe that was told to come back later: %s", key)
            return
        entry = {"failed": True, "probed": dt.date.today().isoformat()}
        kept = clean_reason(reason)
        if kept and says_drm(kept):
            entry["reason"] = kept
        elif unusable_phrase(kept):
            entry["reason"] = unusable_phrase(kept)
        self._data[key] = entry

    @staticmethod
    def reason(entry: object) -> str | None:
        """What a failed entry says yt-dlp told us, or None.

        Read through here and never with entry.get: the file is hand-editable,
        so this is a string of bounded length or it is nothing. Not a string is
        None, and a long one is cut. The same clean-up record_failure applies,
        run again on the way out because what is on disk did not necessarily
        come from it. Nothing prints the result as it is: it is handed to
        says_drm, and Runner._probe_failed shows only its unusable_phrase.
        """
        return clean_reason(entry.get("reason")) if isinstance(entry, dict) else None

    def forget_failure(self, key: str) -> None:
        """Drop a failed entry, and only a failed one. A success is a fact about
        the video and nothing here is allowed to unlearn it.

        For the entries an older version wrote for a premiere that hadn't aired:
        "Premieres in 2 days" recorded as a verdict, good for probe_retry_days
        from the day it was written. Ignoring one while the listing says the
        video is upcoming is not enough, because the day after it airs the same
        entry is a dead video again. See Runner._plan.
        """
        entry = self._data.get(key)
        if entry is not None and entry.get("failed"):
            del self._data[key]

    def hydrate(self, cand, entry: dict) -> None:
        """The cache's half of sources.base.apply_probe — same fields, no request."""
        air_date = entry.get("air_date")
        cand.air_date = dt.date.fromisoformat(air_date) if air_date else None
        cand.duration = entry.get("duration")
        cand.height = entry.get("height")
        cand.vcodec = entry.get("vcodec")
        cand.acodec = entry.get("acodec")
        cand.has_drm = bool(entry.get("has_drm"))
        cand.resolved = True

    def save(self) -> None:
        # write beside the real file, then os.replace — a crash or kill mid-write
        # leaves the old cache intact instead of a half-written one that poisons
        # every run after it
        self.path.parent.mkdir(parents=True, exist_ok=True)
        statefile.replace(self.path, json.dumps(self._data).encode("utf-8"))
