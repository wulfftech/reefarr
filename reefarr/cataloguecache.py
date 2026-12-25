"""Persistent cache of source listings (source.enumerate() output).

Listing is cheap per-item (extract_flat=True, no per-video request), but a
backfill-depth listing still costs one full walk of the channel/playlist every
run at catalogue_limit=40's usual hourly cadence. This caches enumerate()'s
result for catalogue_ttl_hours so a source configured for deep backfill can be
re-listed once a day (or whatever's configured) instead of every run.

Separate from ProbeCache: that one caches per-video probe results (near-
permanent, day-granularity retry on failure). This one caches a listing
(hour-granularity TTL — a miss just means enumerate() runs again, so losing
this cache is always safe, never "wrong").

Every entry under a series' `sources:` has a slot of its own, keyed
"{tvdb_id}:{label}" (catalogue_key): tvdb_id because two different series can
each configure an unlabelled "youtube" source, and the label (SourceSpec.label,
the source's type when it has none) to tell one series' entries apart, as
Planet America's official playlist and its channel-search backfill are. Entries
that share a label are told apart by their order: two unlabelled youtube
entries are both "youtube", and the second is "{tvdb_id}:youtube#2". The first
keeps the plain key, so adding a second entry with a label leaves the first one's
kept listing in the slot it was kept in.

A listing is served only to the settings it was listed with. For as long as the
TTL says, a cached listing stands in for the source: a video that is not in it is
a video the source does not have. One listed to another catalogue_limit, from
another address, with its titles cleaned another way, numbered as another season
or under other yt-dlp options is not what this source lists now, and serving it
leaves an episode the source has with nothing to match, or matches it to a video
the source would not list. So store() keeps a digest of those settings beside the
listing (listing_digest, as `listed_with`) and lookup() is a miss for a source
that asks with any other. A change to them costs that source one listing, which
replaces the old one in its slot. A listing with no digest beside it says nothing
about how it was made, and is a miss for every source the Runner lists.
"""

from __future__ import annotations

import hashlib
import datetime as dt
import json
import logging
import re
import time
from pathlib import Path

from . import statefile
from .sources import YTDL_KEY, Candidate

log = logging.getLogger(__name__)

# fields enumerate() itself ever sets (see the Candidate dataclass in
# sources/base.py). Resolved-only fields (height, vcodec, acodec, has_drm,
# resolved, info) are never present in a listing and must not be assumed on
# reconstruction. air_date is a listing's where the source lists one (iview's
# pubDate, 10's title or publish day) and is kept with it: without it a cached
# listing is matched on the probe's upload date instead, which on 10 is the UTC
# day, and a date_authoritative kept beside it made that day the broadcast
# date. It is kept as the text "YYYY-MM-DD", which is what json can hold.
#
# An allowlist rather than "everything except the resolved ones", and it has to
# stay one: `ytdl_opts` is also set on every candidate, and for a paid source it
# holds the subscription password. Widening this to a blanket dump would write
# that password into a cache file in cleartext.
_LISTING_FIELDS = (
    "source", "id", "url", "title", "duration", "episode_hint", "numbering", "date_authoritative",
    "upcoming", "air_date", "half",
)
_DATE = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")


# "tvdb id:label", and "#2" on after it for the second source of one label: a series
# and one of its sources. A label is a word or two, and this is for a key that isn't one.
KEY_CHARS = 300
# a listed video's address: what the runner probes and downloads, so the longest
# a pasted one is allowed to be (manualgrab._GRAB_URL_MAX) and no more
URL_CHARS = 2048
# a season or an episode, in the five digits the queue's own key allows
NUMBER_MAX = 99999
# an episode number a source's ids leak: past this it is a date or an id
HINT_MAX = 10 ** 6
# a duration in seconds: a hundred and fifteen days, and nothing listed comes near it
DURATION_MAX = 10 ** 7
# how far ahead of this clock a listing may say it was made. The two containers
# share a clock but not a process; a day is more skew than there is, and a
# listing from further ahead than that would not expire for as long as it says
FUTURE_SECONDS = 24 * 3600

# The options of a source's own entry that decide what its listing holds, which
# listing_digest takes in: where it points (url for youtube, show for iview, series
# for curiositystream), how its titles are cleaned before they are stored
# (title_strip, title_regex), the season a CuriosityStream collection's numbers are
# stated in (season), whether a 10 show is listed in segments (segments) and which
# story of two each segment's download keeps (split_at_break, which sets each
# candidate's `half`), and the yt_dlp block, which is what yt-dlp lists a YouTube
# source under. Not here: label, which names the slot and is in its key;
# catalogue_ttl_hours, which says how long a listing is good for and not what is in
# it; catalogue_limit, which goes in as the number the source is listed to, its own
# or the top level's; and timeout, which decides whether a listing comes back and not
# what is in one (an empty one is never stored).
LISTED_WITH = ("url", "show", "series", "season", "title_strip", "title_regex", "segments",
               "split_at_break", YTDL_KEY)
# how much of a sha256 listing_digest keeps: 64 bits, which no two settings of one
# source are going to share by chance
DIGEST_CHARS = 16


def catalogue_key(tvdb_id: int, label: str, nth: int = 1) -> str:
    """The slot of the `nth` of a series' sources to have this label, counting from
    1. See the top of this module."""
    return f"{tvdb_id}:{label}#{nth}" if nth > 1 else f"{tvdb_id}:{label}"


def slots_of(series) -> set[str]:
    """Every slot the configured series' sources have: catalogue_key for each, the
    nth of a label numbered as the Runner numbers it."""
    keys = set()
    for spec in series:
        seen: dict = {}
        for source in spec.sources:
            seen[source.label] = seen.get(source.label, 0) + 1
            keys.add(catalogue_key(spec.tvdb_id, source.label, seen[source.label]))
    return keys


def listing_digest(source_type: str, options: dict, limit: int, ytdl_defaults: dict | None = None) -> str:
    """What a listing of this source is made with, as a short digest: its type, the
    LISTED_WITH options its entry sets, the number it is listed to (`limit`, its own
    catalogue_limit or the top level's), and its provider's yt_dlp block
    (`ytdl_defaults`), which a YouTube listing is made under beneath its own.

    Taken over repr(), because these are config.yml's values as YAML read them, and
    repr takes whatever YAML can make without raising (json.dumps refuses a mapping
    keyed by a date) and, unlike str(), tells 1 from "1" and None from "None". No login
    is in any of it: those are credentials.py's, and never in an entry or a provider
    block.
    """
    terms = (source_type, limit, [(name, options[name]) for name in LISTED_WITH if name in options],
             ytdl_defaults or {})
    return hashlib.sha256(repr(terms).encode("utf-8")).hexdigest()[:DIGEST_CHARS]


def _candidate(raw) -> dict | None:
    """One cached candidate as enumerate() listed it, or None where it is not one.

    A source, an id and an address are what a candidate is, all three text and the
    address no longer than a pasted one may be. Every other field is optional (a
    file from before it was stored has none),
    and where it is there it has to be the type its Candidate field is: a title
    is text and a duration is a number, because _derive_floor sorts the
    durations and the matcher lowercases the titles. `upcoming` is the odd one
    out, and is read the way lookup() reads it: only a real true is one,
    and anything else is a video that can be probed.
    """
    if not isinstance(raw, dict):
        return None
    source, ident, url = statefile.text(raw.get("source"), 40), statefile.text(raw.get("id"), 200), raw.get("url")
    if not source or not ident or not isinstance(url, str) or not 0 < len(url) <= URL_CHARS:
        return None
    out = {"source": source, "id": ident, "url": url}
    for name, value in (
        ("title", statefile.text(raw.get("title"))),
        ("duration", statefile.number(raw.get("duration"), 0, DURATION_MAX)),
        ("episode_hint", statefile.whole(raw.get("episode_hint"), 0, HINT_MAX)),
    ):
        if raw.get(name) is None:
            continue
        if value is None:
            return None
        out[name] = value
    authoritative = raw.get("date_authoritative")
    if authoritative is not None and not isinstance(authoritative, bool):
        return None
    out["date_authoritative"] = authoritative is True
    air_date = raw.get("air_date")
    if air_date is not None:
        # a date as store() writes one, and nothing else: lookup() turns it back
        # into a date, and a date that isn't one is a listing that isn't either
        if not (isinstance(air_date, str) and _DATE.fullmatch(air_date)):
            return None
        try:
            dt.date.fromisoformat(air_date)
        except ValueError:
            return None
        out["air_date"] = air_date
    numbering = raw.get("numbering")
    if numbering is not None:
        # The (season, episode) a source stated, which json has no tuple for and
        # writes as a list. It is read back as the pair: the matcher compares a
        # claim with an episode's (season, number), which a list never equals, and
        # Runner._plan looks a claim up in a set, which a list can't be in, so a
        # listing served with lists would claim no episode by its number. Two whole
        # numbers and nothing else, as statefile.whole reads them: a bool is an int
        # to Python, and a true let through here would be season 1.
        if (not isinstance(numbering, list) or len(numbering) != 2
                or any(statefile.whole(n, 0, NUMBER_MAX) is None for n in numbering)):
            return None
        out["numbering"] = tuple(numbering)
    out["upcoming"] = raw.get("upcoming") is True
    half = raw.get("half")
    if half is not None:
        # which story of two a 10 candidate keeps (Candidate.half): 1 or 2 and
        # nothing else, and not a bool, which Python takes for 1
        if type(half) is not int or half not in (1, 2):
            return None
        out["half"] = half
    return out


def _listing(raw) -> dict | None:
    """One cached listing, or None where it is not one this program stored.

    All or nothing, because a listing with a video left out of it is a source
    that does not have that video for as long as the TTL says, and a miss is one
    extra listing. An empty one is not stored either (store()'s caller skips it,
    since a failed listing looks the same), so one that is there is a listing
    that could zero a source out for a whole window.
    """
    if not isinstance(raw, dict) or not isinstance(raw.get("candidates"), list):
        return None
    listed_at = statefile.number(raw.get("listed_at"), 0, time.time() + FUTURE_SECONDS)
    candidates = [_candidate(c) for c in raw["candidates"]]
    if listed_at is None or not candidates or None in candidates:
        return None
    # what it was listed with (listing_digest), and anything but text is none at all:
    # lookup() only compares it, and a listing with none is a miss for every source
    # the Runner asks for
    # how many entries the listing was cut from (store), or none: a count that isn't a
    # whole number of at least the candidates there are is no count
    listed_raw = statefile.whole(raw.get("listed_raw"), len(candidates))
    return {"listed_at": listed_at, "listed_with": statefile.text(raw.get("listed_with")),
            "candidates": candidates, "listed_raw": listed_raw}


class CatalogueCache:
    def __init__(self, path: str | Path):
        self.path = Path(path)
        self._data: dict[str, dict] = self._load()

    def _load(self) -> dict[str, dict]:
        """The file as {key: listing}, each held to what _listing says.

        Missing on first run, or corrupt because something died mid-write —
        either way, starting from nothing is safe; starting from garbage isn't.
        Exception rather than OSError and ValueError, for "[[[[..." nested too
        deep to decode: json.loads raises RecursionError, which is neither, and
        this runs in Runner.__init__, so it stopped every cycle until somebody
        deleted the file. Empty costs a re-listing of each source, once; the next
        save replaces it.

        A listing that is not one is left out and the rest are kept, at the cost
        of one re-listing. lookup() builds Candidates from what is here inside
        _plan, so a hand edit that left a word for a time or a title is an
        exception there, in every cycle inside the TTL. A raise in _plan fails
        that series' row and, once the rest have run, the run: no edit of this
        file is worth either.
        """
        raw = statefile.load(self.path)
        if not isinstance(raw, dict):
            return {}
        entries = ((key, _listing(entry)) for key, entry in raw.items()
                   if isinstance(key, str) and 0 < len(key) <= KEY_CHARS)
        return {key: entry for key, entry in entries if entry is not None}

    def lookup(self, key: str, ttl_hours: float, listed_with: str | None = None) -> list[Candidate] | None:
        """None means "go list it for real". ttl_hours <= 0 is always a miss —
        that's the default, so a config that never sets catalogue_ttl_hours
        behaves exactly as it does today.

        So is a listing stored with anything but `listed_with`, the listing_digest
        of the source asking (see the top of this module). None asks for a listing
        stored with none, and the Runner never stores one.
        """
        if ttl_hours <= 0:
            return None
        entry = self._data.get(key)
        if entry is None or entry.get("listed_with") != listed_with:
            return None
        age_hours = (time.time() - entry.get("listed_at", 0)) / 3600
        if age_hours >= ttl_hours:
            return None
        listing = []
        for c in entry.get("candidates", []):
            fields = {f: c.get(f) for f in _LISTING_FIELDS}
            # `upcoming` is a listing's word for a premiere that hasn't aired,
            # and the runner does not probe one. It has to come back, or a
            # listing served from here would probe every premiere the fresh one
            # would have left alone. It is only ever a real True: this is a file
            # under config/ that anyone can edit, and "yes" or 1 or a list is a
            # video that can be probed, which is what a file with no such field
            # (one written before this existed) gets too. A premiere that aired
            # since the listing was stored waits out the TTL, hours, and no more.
            fields["upcoming"] = c.get("upcoming") is True
            # held as text (see _LISTING_FIELDS), handed back as the date it was
            fields["air_date"] = dt.date.fromisoformat(c["air_date"]) if c.get("air_date") else None
            listing.append(Candidate(**fields))
        return listing

    def listed_raw(self, key: str) -> int | None:
        """How many entries the listing in this slot was cut from, where store() was
        told (Source.listed_raw). None: as many as it holds."""
        return (self._data.get(key) or {}).get("listed_raw")

    def store(self, key: str, candidates: list[Candidate], listed_with: str | None = None,
              listed_raw: int | None = None) -> None:
        """Caller's job to skip this on an empty/failed listing — see runner.py.

        flat_entries() swallows a listing failure and returns [], identical to
        "this source genuinely has nothing right now" — caching that blindly
        would zero out a source for a full TTL window over a transient blip.

        `listed_with` is the listing_digest the listing was made with, and the
        only one lookup() serves it to.
        """
        self._data[key] = {
            "listed_at": time.time(),
            "listed_with": listed_with,
            "listed_raw": listed_raw,
            "candidates": [{f: getattr(c, f) for f in _LISTING_FIELDS}
                           | {"air_date": c.air_date.isoformat() if c.air_date else None}
                           for c in candidates],
        }

    def keep_slots(self, keys: set[str]) -> None:
        """Only these slots: the ones configured sources have (slots_of). A series
        taken out of config.yml, an entry relabelled, and the numbered slot a second
        same-label entry had once the first is gone are never looked up again, and
        each was saved back and read at every Runner start for good (about 100 KB
        a listing at catalogue_limit 500). Put back, a slot is listed again once,
        which is all it would have saved."""
        self._data = {key: entry for key, entry in self._data.items() if key in keys}

    def save(self) -> None:
        # write beside the real file, then os.replace — a crash or kill mid-write
        # leaves the old cache intact instead of a half-written one that poisons
        # every run after it
        self.path.parent.mkdir(parents=True, exist_ok=True)
        statefile.replace(self.path, json.dumps(self._data).encode("utf-8"))
