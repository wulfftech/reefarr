"""The download queue's file, its inbox from the web, and a read-only view of it.

Why a queue at all
------------------
Until now the Run was the thing that limited downloads: max_per_run downloads
a cycle, each one inline, each one finishing before the next series is even
looked at. That works until one video will not come down. Mr Men S02E05 is the
worked example: one upload of "Mr Uppity" starts at
40 MB/s, collapses at about 180 KB every attempt, and never resumes, while
every other video on the channel downloads in seconds. yt-dlp sets no deadline
on a download, so inline that one video holds the whole fetch loop for as long
as it trickles, and the fix that worked in the end was not technical: another
upload of the same episode, found by hand.

So the thing that limits becomes a queue: a number of places, each download in
a child process of its own that can be killed at a cap, and a memory of the
videos killed twice so the next scan picks a different upload. This module is
the vocabulary for that queue: the file, what counts as a valid line of it,
the questions everybody asks of it, and the inbox the web writes to. pump.py
runs it, fetchone.py is the child, runner.py hands it offers, and the web
reads it. None of those keep a copy of any rule here.

The file is hostile
-------------------
.downloads.json is hand-editable and sits on the volume both containers mount,
so every field is re-validated every time it is read, by whoever reads it, and
the rules are the ones in validate_entry and friends, never a second copy. The
loop never reads a pid out of it (there is no pid field; one put there by hand
is ignored and never written back), because a pid read from a file is how a
restarted loop signals some unrelated process that inherited the number. And
credentials can't be written into it: dump() writes an allowlist of fields,
the precedent being cataloguecache's _LISTING_FIELDS, so whatever else is
held in memory beside an entry never reaches the file.

The limit
---------
It counts unfinished entries: every waiting one, plus every running one whose
child hasn't yet said it is importing (or finished). An import is Sonarr
moving a file on its own disk. It asks the provider for nothing, and Sonarr
runs its disk-heavy commands one at a time, so five slow imports holding five
places would stop every download behind a queue that isn't ours. So a child
gives its place up the moment it reports "importing".

Cancel, and why it remembers the video
--------------------------------------
Cancel is keyed by a random per-admission id, not by the episode. The web and
the loop read-modify-write the inbox with no lock between them, so a cancel
the loop has already claimed can be written back by a web save that read the
file a moment earlier. Keyed by the episode, that resurrected cancel would
find the *next* entry for the same episode and cancel that, which nobody
asked for. Keyed by an id that exists once, it finds nothing.

Cancelling a scheduled entry also puts its video in the dead memory, for
probe_retry_days. Without that the next hourly scan matches the same video to
the same episode again and re-queues it, and the button did nothing. "Try it
again" (a forgive) is the way back.

The web writes asks with ask() and reads them back with pending_asks(), which
claims nothing, for the banner that says a cancel is on its way; the loop
claims them with take_asks(). All three read the inbox through the one
filter, so the web keeps no reader of its own for a file an unauthenticated
page writes.

The dead key is provider:video_id, not source:video_id
------------------------------------------------------
A manual iview grab's source is "abciview", which is what the grab page's
hidden form field says, while a scheduled iview candidate's source is "iview",
and both use ABC's house number as the video id. Keyed by source, a video
killed as a manual grab would still be matched by the next scan. Keyed by
provider_for(), which reads the URL's host whenever the source type isn't a
registered one, both are "iview:<house number>".

Time
----
Every function that needs the time takes `now`, a timezone-aware datetime,
from its caller: the pump passes its own clock, the web passes the request's,
and the tests pass a fixed one. utcnow() is the only place in here that reads
the system clock, and only the two web- and loop-facing entry points that
have no clock of their own to be given (ask, has_active) call it by default.
A naive `now` is refused at once with ValueError rather than let through to
compare with an aware time twenty lines later as a TypeError: a naive stamp
is exactly what makes progress.is_stale raise, and the timestamps read from
the file are held to the same rule (see _when).
"""

from __future__ import annotations

import datetime as dt
import hashlib
import json
import logging
import os
import re
import threading
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any, Protocol, runtime_checkable
from urllib.parse import urlsplit

from . import naming, providers, statefile, staging, ytdlopts
from .config import Config
from .downloader import temp_stem
from .manualgrab import HANDLE, check_url, key_for
from .sources import REGISTRY

if TYPE_CHECKING:
    from collections.abc import Sequence

log = logging.getLogger(__name__)
# held over each read-change-write of the asks: two presses at once are two of the web UI's threads
_asks_lock = threading.RLock()

VERSION = 1

# where an entry is. Finished ones aren't here at all: they leave `entries`
# and become an event in `recent`.
STATES = ("waiting", "running", "importing")
# who asked. Also the start order, most urgent first — see RANK.
ORIGINS = ("cycle", "run-now", "manual")
# manual first because a person is waiting on the page for it, then Run now,
# which somebody also pressed, then whatever a scan found.
RANK = {"manual": 0, "run-now": 1, "cycle": 2}
# what a child's report can say it is doing, and how it ended
PHASES = ("starting", "downloading", "importing", "finished")
OUTCOMES = ("imported", "pending", "stuck", "failed", "refused")
# how an entry ended, as `recent` records it
EVENTS = ("grabbed", "unimported", "failed", "refused", "killed", "cancelled")
DEAD_REASONS = ("killed", "cancelled")
ASK_KINDS = ("cancel", "forgive")

# The places pacing is kept for. Every registered source type, plus "other",
# the bucket a pasted address from anywhere else goes in. last_start only
# keeps these, so a hand-typed provider name can't grow the file.
PROVIDERS = (*REGISTRY, "other")

# Minutes between one start and the next from the same provider, and how many
# downloads from one may run at once (None: no cap of its own, the queue's limit
# still is one). The provider reference's (providers.toml), where the reasons for
# each are written down. providers.<name>.gap_minutes and max_concurrent in
# config.yml beat these, and config.py leaves an absent key as None so they live
# there alone.
GAP_MINUTES = {kind: p.gap_minutes for kind, p in providers.PROVIDERS.items()}
# a pasted address from anywhere else: somebody's server we know nothing about
OTHER_GAP_MINUTES = providers.OTHER_GAP_MINUTES
MAX_CONCURRENT = {kind: p.max_concurrent for kind, p in providers.PROVIDERS.items()
                  if p.max_concurrent is not None}

# What `recent` keeps, newest last. Enough to cover a day of a busy queue on
# the page; the ledger and Sonarr are the records, this is a glance.
MAX_RECENT = 30
# Per kind, in the inbox. A person pressing buttons can't get near this; a
# script hammering the unauthenticated page can't grow the file past it.
MAX_ASKS = 64

# Read caps. The queue file holds at most a few dozen entries, a few hundred
# bytes each; anything near 2 MB is not something this program wrote. A
# report is a dozen fields. The payload is one entry and a list of stems, and
# the child reads at most this much of its stdin.
MAX_FILE_BYTES = 2 * 1024 * 1024
MAX_REPORT_BYTES = 64 * 1024
MAX_PAYLOAD_BYTES = 64 * 1024
MAX_ASKS_BYTES = 64 * 1024
# The payload's list of sibling temp stems has no count of its own: its bound
# is the payload's 64 KiB, which the pump checks as it builds one and the
# child as it reads one, so the two ends can't disagree about it. A count
# would be a second bound for them to disagree on, and the pump can't promise
# one anyway: a manual grab is admitted past the queue's limit, because a
# person is waiting on it, so the number of active entries has no ceiling of
# its own.

# A report's numbers are each refused past this. 2**40 is a terabyte, a
# terabyte a second, and 35,000 years to go: nothing real comes near. And it
# keeps whatever the page does with one safe, which json.loads doesn't: that
# reads an int of 4,300 digits, and x / 1e6 on one past float's range raises
# OverflowError, as does timedelta(seconds=x) long before that.
REPORT_NUMBER_MAX = 2 ** 40

TITLE_CHARS = 300
DETAIL_CHARS = 500
HOLDING_CHARS = 200
# A release name is a filename, and 255 bytes is where most filesystems stop.
# The rename after a download puts a media suffix after it (5 bytes at most,
# ".webm"), and the rest is headroom for whoever copies the file next under a
# temporary name of its own. naming.release_name has no length limit of its
# own, so a long enough episode title makes a name over this: see
# entry_from_offer.
STEM_BYTES = 240
INTERRUPTED_MAX = 99

# How far ahead a stored start may be before it's treated as unreadable. A few
# minutes of slack, because the web container and a hand edit read the same
# stamp on clocks that needn't agree to the second; past that it's a stamp
# that would make an entry unkillable (its cap would count from the future).
START_SLACK = dt.timedelta(minutes=5)
# not_before is only ever "Sonarr was down, try again in five minutes". One
# further ahead than this wasn't written by the pump, and honouring it would
# hold the entry for as long as whoever typed it liked.
NOT_BEFORE_REACH = dt.timedelta(hours=1)
# years a stamp in this file can plausibly carry. The floor catches a zeroed
# field, the ceiling a typo that would otherwise hold something for centuries.
YEARS = (2000, 2200)

# `prior` when nobody knows what was in staging at spawn: a hand edit, or a
# field missing. The staged-file evidence is then not used for that entry,
# because "a finished file is there" proves nothing without knowing whether
# it was there before the download started.
PRIOR_UNKNOWN = "unknown"

# the dead window when a caller has no config to hand: Config's own default,
# read off the dataclass rather than written down a second time
DEFAULT_RETRY_DAYS: int = Config.probe_retry_days

# The longest dead window this module will do date arithmetic with: a century,
# which for a skipped video is the same as never. The window is
# probe_retry_days, and the loader takes any int for it — for the probe cache a
# huge one is a fair way to say "never look at a failure again", because
# probecache only compares plain numbers. Here it is added to a datetime, and
# now plus a hundred million days is past year 9999: the pump's kill path would
# raise on every tick, and the page's read would call the whole list unreadable
# while a download ran on unseen. The file's own stamps stop at year 2200
# (YEARS), so 2200 plus a century is still nowhere near the end of a datetime.
RETRY_DAYS_CEILING = 36500

# What a child's exit code means: fetchone sets them and the pump reads them.
# The code is the authority and the report only carries the detail, because
# /config can be full and a report is then never written. 21 and 22 both mean
# "nothing was asked of the provider", which is why neither is charged to the
# gap. They live here, beside the payload and the report that make up the rest
# of the same contract, so the two ends of it can't drift apart.
EXIT_OK = 0            # downloaded, and the import was attempted
EXIT_FAILED = 20       # the download failed
EXIT_REFUSED = 21      # nothing asked: an unusable payload, a foreign address, or Sonarr said no
EXIT_NOT_STARTED = 22  # nothing asked: config.yml wouldn't load, or Sonarr couldn't be reached

# All of these are used with fullmatch, never match. "$" matches before a
# trailing newline, so match() lets "abc\n" through a pattern that ends in "$";
# fullmatch() has to consume the newline and can't. HANDLE is written with
# "^...$" for the web's match() and fullmatch() reads it the same way.
#
# [0-9] rather than \d, which in a str pattern also takes Arabic-Indic and
# every other script's digits, and int() reads those as numbers. The
# key_for() comparison would refuse them anyway; this says so first.
_KEY = re.compile(r"[0-9]{1,9}:[0-9]{1,5}:[0-9]{1,5}")
_HEX16 = re.compile(r"[0-9a-f]{16}")
_PROVIDER = re.compile(r"[a-z0-9_-]{1,32}")
_DEAD_KEY = re.compile(r"[a-z0-9_-]{1,32}:[A-Za-z0-9_-]{1,128}")
# downloader.temp_stem's shape: ".tvg-", a source, "-", an id, each half
# already reduced to this alphabet there
_TEMP_STEM = re.compile(r"\.tvg-[A-Za-z0-9_-]+-[A-Za-z0-9_-]+")
# One half of a UTF-16 surrogate pair on its own. The raw string hands re the
# escapes, and re reads \uXXXX itself in a str pattern: one layer, not two.
_SURROGATE = re.compile(r"[\ud800-\udfff]")
# A report file, or one mid-write. The pump deletes the ones no entry owns;
# anything else in the directory is somebody else's and stays.
REPORT_NAME = re.compile(r"[0-9a-f]{16}\.json(?:\.tmp)?")


# ── time ─────────────────────────────────────────────────────────────────


def utcnow() -> dt.datetime:
    """The only read of the system clock in this module. For callers to pass
    in as `now`, at the edge of whatever they're doing."""
    return dt.datetime.now(dt.timezone.utc)


def _aware(now) -> dt.datetime:
    """`now` in UTC, or ValueError for a naive one. See the module docstring."""
    if not isinstance(now, dt.datetime) or now.utcoffset() is None:
        raise ValueError("now has to be a timezone-aware datetime")
    return now.astimezone(dt.timezone.utc)


def _when(text) -> dt.datetime | None:
    """A stamp from the file, in UTC, or None for anything that isn't one.

    Timezone-aware only. A naive stamp is ambiguous by an unknown number of
    hours, and it's the one shape that makes a later subtraction from an aware
    `now` raise TypeError instead of answering, which is what brings
    progress.is_stale down. The year bounds are YEARS'.
    """
    if not isinstance(text, str):
        return None
    try:
        when = dt.datetime.fromisoformat(text)
    except ValueError:
        return None
    if when.utcoffset() is None:
        return None
    # before converting: 9999-12-31T23:00-10:00 overflows on the way to UTC
    if not YEARS[0] <= when.year <= YEARS[1]:
        return None
    return when.astimezone(dt.timezone.utc)


def iso(when: dt.datetime) -> str:
    """A stamp as this file writes it: UTC, to the second."""
    return when.astimezone(dt.timezone.utc).isoformat(timespec="seconds")


def _iso_or_none(when: dt.datetime | None) -> str | None:
    return None if when is None else iso(when)


def skip_day(when: dt.datetime) -> str:
    """'Sun 04 Oct': the day a skipped video comes back, in this container's
    timezone, which is the operator's. The date is the answer to "when does
    it try again"; the hour would be noise. The pump's words for a kill or a
    cancel and the Runner's for the row it leaves both come from here: the
    record is kept in UTC, and formatted as UTC it's a day early for anything
    that ends between local midnight and the offset, which is what the pump's
    once said while the Runner's and the page's said the next day."""
    return when.astimezone().strftime("%a %d %b")


# ── small checks ─────────────────────────────────────────────────────────


def retry_window(days) -> int:
    """probe_retry_days as a dead window: Config's default for anything that
    isn't a positive whole number, and never more than RETRY_DAYS_CEILING.

    validate_dead and remember_dead put every window through this, so no
    config value can make their date sums overflow, and the page reads its
    window through it too. 0 or a stand-in's None, left alone, would clamp
    every record's `until` to now and expire the lot the moment they were
    written."""
    if type(days) is not int or days <= 0:
        return DEFAULT_RETRY_DAYS
    return min(days, RETRY_DAYS_CEILING)


def _whole(value) -> bool:
    """An int that JSON wrote as an int. Not a bool, which is an int to
    Python: `"kills": true` would otherwise be a kill, and `"tvdb_id": true`
    tvdb 1, which key_for() formats as "1" and so agrees with a key of 1."""
    return type(value) is int


def _text(value, limit: int) -> str:
    """A text field for a page or a log: cut to `limit`, with any lone
    surrogate replaced by U+FFFD; "" for anything that isn't a string.

    JSON's "\\ud800" escape carries a lone surrogate through json.loads, and
    the first UTF-8 encode of it raises. That's Flask's, as it sends the page:
    one escaped character in a hand edit or a child's outcome detail would be
    a 500 on a page that promises not to. json has already joined a valid
    pair into one character, so only a half on its own is ever replaced, and
    U+FFFD is the mark that says something unreadable was there.
    """
    if not isinstance(value, str):
        return ""
    return _SURROGATE.sub("\N{REPLACEMENT CHARACTER}", value[:limit])


def _hex16(value) -> bool:
    return isinstance(value, str) and bool(_HEX16.fullmatch(value))


def _handle(value) -> bool:
    return isinstance(value, str) and bool(HANDLE.fullmatch(value))


def _url_ok(value) -> bool:
    """check_url's rules, and exactly what was stored. check_url strips before
    it checks, so "http://h/\\n" comes back as a clean "http://h/"; kept as it
    was read, the newline would go to yt-dlp and onto the page."""
    return isinstance(value, str) and check_url(value) == (value, "")


def _stem_ok(stem) -> bool:
    """A release name download() can rename a file to, inside staging.

    naming.sanitise() leaving it unchanged rules out "/", "\\", NUL and every
    other character a release name never has, so it can't leave the directory
    or name a different file. A leading "." is refused on its own, because
    sanitise() leaves it alone: ".tvg-..." is the downloader's temp namespace,
    which the cleanup deletes by age, and "." or ".." aren't names at all.
    _OURS is the release tail; a stem without one is a name the sweep would
    never hand to Sonarr, so it isn't one this program wrote.
    """
    if not isinstance(stem, str):
        return False
    try:
        size = len(stem.encode("utf-8"))
    except UnicodeEncodeError:
        # a lone surrogate, which JSON's \ud800 can carry and no filesystem can
        return False
    return (naming.sanitise(stem) == stem
            and not stem.startswith(".")
            and size <= STEM_BYTES
            and bool(staging._OURS.search(stem)))


def _stored_ytdl(raw) -> dict | None:
    """The yt-dlp block as ytdlopts stores it, or None if it isn't one.

    clean() is a closed vocabulary (player_client, format) and it raises on
    anything outside it, so exec_cmd, postprocessor_args, a password — none
    of them survive being read. What's kept is the cleaned form, not the
    input."""
    try:
        return ytdlopts.clean(raw)
    except Exception:
        return None


def _temp_stem_ok(value) -> bool:
    return isinstance(value, str) and bool(_TEMP_STEM.fullmatch(value))


def ident(season: int, episode: int) -> str:
    """S02E05. How the page, the log and the dead memory name an episode."""
    return f"S{season:02d}E{episode:02d}"


# ── providers, pacing and names derived from an entry ────────────────────


def provider_for(source_type: str | None, url: str) -> str:
    """Whose servers a download talks to: the bucket its pacing is kept in.

    A scheduled entry's source type is a registered one and is the answer.
    Anything else goes by the host yt-dlp will actually connect to, never by a
    `source` field: a manual iview grab's source is "abciview", off a hidden
    form field, and a field in a file is whatever anyone typed. The host is
    the honest bucket for a politeness rule, since it's who is being asked.
    Never stored anywhere: recomputed each time, by the loop and the web alike.
    """
    if isinstance(source_type, str) and source_type in REGISTRY:
        return source_type
    try:
        # .hostname already comes back lower-cased; casefold() says the rule
        # is case-blind here rather than leaving that to a urllib detail. The
        # trailing dot is the DNS root, so "youtube.com." is youtube.com
        host = (urlsplit(str(url or "")).hostname or "").casefold().rstrip(".")
    except ValueError:
        # "http://[::1" and friends: urlsplit refuses an unclosed bracket
        return "other"
    # each provider's hosts and domains are the reference's (providers.toml). For
    # 10 they are exactly the hosts yt-dlp's 10play extractor takes, since this is
    # also the gate fetchone gives the 10 login by, and any other host under them
    # would go to yt-dlp's generic extractor with that login in hand
    return providers.on_site(host) or "other"


def login_refusal(source_type, url) -> str | None:
    """Why an address can't be given its source type's login, or None where it
    can (or the type has none to give).

    On its type's site, by provider_for's host test, and, where the type says
    which addresses its extractor takes (Source.LOGIN_URL), one of those: an
    address its extractor doesn't take goes to yt-dlp's generic extractor, and
    the login would go with it. Asked by the download child of a queued entry
    (fetchone._foreign_address) and by the fetch loop of every candidate before
    it hands one its source's options (Runner._plan), since an address in the
    queue file or the catalogue cache is one anyone can edit.
    """
    cls = REGISTRY.get(source_type) if isinstance(source_type, str) else None
    if cls is None or not cls.NETRC_SERVICE:
        return None
    if provider_for(None, url) != source_type:
        return f"its address isn't on {source_type}'s site, so it can't have that login"
    if cls.LOGIN_URL is not None and not (isinstance(url, str) and cls.LOGIN_URL.match(url)):
        return f"its address isn't one {source_type}'s extractor takes, so it can't have that login"
    return None


def gap_minutes(cfg, provider: str) -> float:
    """Minutes from one start to the next for this provider: config.yml's, or
    the built-in guess. config.py leaves an absent key as None on purpose, so
    the built-ins live here alone."""
    own = cfg.provider(provider).gap_minutes
    return own if own is not None else GAP_MINUTES.get(provider, OTHER_GAP_MINUTES)


def max_concurrent(cfg, provider: str) -> int | None:
    """How many from this provider may download at once. None: no cap of its
    own, only the queue's limit."""
    own = cfg.provider(provider).max_concurrent
    return own if own is not None else MAX_CONCURRENT.get(provider)


def url_id(url: str) -> str:
    """A video id for a pasted address whose own id can't be used.

    A generic-site grab whose yt-dlp id isn't in HANDLE's alphabet reaches the
    loop as "" (the web refuses it rather than carry it), and inline that's
    fine: the grab falls back to the URL. The queue needs an id that is safe as
    half of a temp file's name and stable as a key, and a hash of the address
    is both. Sixteen hex digits: a collision between two pastes is not a
    realistic worry, and the name stays short.
    """
    digest = hashlib.sha256(str(url).encode("utf-8", "surrogatepass")).hexdigest()
    return "url-" + digest[:16]


def dead_key(provider: str, video_id: str) -> str:
    """The dead memory's key. provider, not source: see the module docstring."""
    return f"{provider}:{video_id}"


def child_dir_for(downloads_file: str | Path) -> Path:
    """Where the children write their reports, one file each, beside the
    queue file. Derived rather than configured: a second path to keep in
    step with the first is one more thing a config.yml can get wrong."""
    return Path(downloads_file).with_name(".downloads.d")


def asks_file_for(downloads_file: str | Path) -> Path:
    """The web's inbox, beside the queue file for the same reason."""
    return Path(downloads_file).with_name(".downloads-asks.json")


def enabled(cfg) -> bool:
    """Whether config.yml turns the queue on. Only a real True counts, and a
    config without a queue at all (a test's SimpleNamespace, say) reads as off:
    with the queue off the loop is exactly what it was before any of this."""
    return getattr(getattr(cfg, "queue", None), "enabled", False) is True


# ── what the file holds ──────────────────────────────────────────────────


@dataclass
class Entry:
    """One episode's place in the queue, as held in memory.

    Mutable: the pump moves it from state to state in place and stores the
    whole file after each change. The key is manualgrab.key_for() of the three
    numbers, so there is one place per episode. Times are aware and UTC.
    """

    key: str
    id: str                      # random per admission: the handle Cancel posts
    state: str                   # STATES
    origin: str                  # ORIGINS
    tvdb_id: int
    season: int                  # Sonarr's numbering
    episode: int
    series_title: str
    episode_title: str
    source_type: str | None      # a REGISTRY name; None for a manual grab
    source: str                  # cand.source: temp stem, ledger key, release group
    video_id: str
    url: str
    stem: str                    # the release name, less its suffix
    ytdl: dict                   # ytdlopts' stored shape, never resolved options
    enqueued_at: dt.datetime
    not_before: dt.datetime | None = None
    started_at: dt.datetime | None = None   # first start of this attempt: the cap's clock
    kills: int = 0               # 0 or 1: a second kill ends the entry
    interrupted: int = 0         # restarts or drains that stopped this attempt (display)
    token: str | None = None     # names the child's report while running or importing
    # (st_ino, st_mtime_ns) of a same-named staged file present at spawn,
    # None for no such file, or PRIOR_UNKNOWN
    prior: tuple[int, int] | str | None = None
    # which story of a two-story half-hour the download keeps (Candidate.half):
    # 1 or 2, or None for the whole video
    half: int | None = None

    @property
    def provider(self) -> str:
        return provider_for(self.source_type, self.url)

    @property
    def temp_stem(self) -> str:
        return temp_stem(self.source, self.video_id)

    @property
    def dead_key(self) -> str:
        return dead_key(self.provider, self.video_id)

    @property
    def ident(self) -> str:
        return ident(self.season, self.episode)


# What dump() writes for an entry, and nothing else. An allowlist, not
# "the dataclass's fields": anything set on an Entry that isn't declared here
# — a password, a pid, yt-dlp's info dict, resolved options — stays in memory.
ENTRY_FIELDS = (
    "id", "state", "origin", "tvdb_id", "season", "episode", "series_title", "episode_title",
    "source_type", "source", "video_id", "url", "stem", "ytdl", "enqueued_at", "not_before",
    "started_at", "kills", "interrupted", "token", "prior", "half",
)


@dataclass
class DeadRecord:
    """A video the queue won't take again until `until`: killed at the cap
    twice, or cancelled by hand. `video` is its dead_key()."""

    video: str
    until: dt.datetime
    reason: str                  # DEAD_REASONS
    key: str                     # the episode it was matched to, or "" if unreadable
    series_title: str
    ident: str
    at: dt.datetime | None


DEAD_FIELDS = ("until", "reason", "key", "series_title", "ident", "at")


@dataclass
class Event:
    """One finished entry, as `recent` keeps it: what the page's Finished table
    shows, what last_failure() reads, and what the web's cancel banner checks
    for. The id is the entry's, so a cancel can be told apart from an earlier
    one for the same episode."""

    id: str
    key: str
    series_title: str
    ident: str
    episode_title: str
    origin: str
    provider: str
    video_id: str
    url: str
    state: str                   # EVENTS
    detail: str
    at: dt.datetime | None


EVENT_FIELDS = ("id", "key", "series_title", "ident", "episode_title", "origin", "provider",
                "video_id", "url", "state", "detail", "at")


@dataclass
class Snapshot:
    """The whole file, validated. The pump holds one and writes it through;
    everybody else reads one and throws it away.

    `unreadable` is why the file couldn't be read at all (None when it was, or
    when there was none), for the page to say. It is never written.
    """

    entries: dict[str, Entry] = field(default_factory=dict)
    dead: dict[str, DeadRecord] = field(default_factory=dict)
    recent: list[Event] = field(default_factory=list)     # newest last
    last_start: dict[str, dt.datetime] = field(default_factory=dict)
    admitting: bool = False      # cfg.queue.enabled at the last store; False is draining
    holding: str = ""            # why nothing starts, for the page
    updated: dt.datetime | None = None   # the caller stamps this before each store
    unreadable: str | None = None


# ── validating what was read ─────────────────────────────────────────────


def _identity(key, raw) -> dict | str:
    """The fields an entry and a child's payload share, checked; or why not.

    One function so the loop's file, the child's stdin and the web all refuse
    the same things. Every reason names the field and never quotes its value:
    these go to a log, and the value is whatever somebody put there.
    """
    if not isinstance(raw, dict):
        return "it isn't a block of fields"
    if not (isinstance(key, str) and _KEY.fullmatch(key)):
        return "its key isn't tvdb:season:episode"
    numbers = (raw.get("tvdb_id"), raw.get("season"), raw.get("episode"))
    if not all(_whole(n) for n in numbers):
        return "its tvdb_id, season and episode have to be whole numbers"
    # the key is derived, so it has to agree with what it's derived from. A
    # key that doesn't is one place held under two episodes' names
    if key_for(*numbers) != key:
        return "its key doesn't match its tvdb_id, season and episode"
    if not _hex16(raw.get("id")):
        return "its id isn't 16 hex digits"
    origin = raw.get("origin")
    if origin not in ORIGINS:
        return "its origin isn't cycle, run-now or manual"
    # both end up in filenames: the temp stem, the ledger key, the release group
    if not _handle(raw.get("source")):
        return "its source has characters a source name never has"
    if not _handle(raw.get("video_id")):
        return "its video_id has characters a video id never has"
    source_type = raw.get("source_type")
    if origin == "manual":
        # a manual grab was never a configured source; a type here would give
        # it that provider's login and pacing on the say-so of a file
        if source_type is not None:
            return "a manual entry has a source_type"
    elif not (isinstance(source_type, str) and source_type in REGISTRY
              and source_type == raw.get("source")):
        return "its source_type isn't a known type matching its source"
    if not _url_ok(raw.get("url")):
        return "its url isn't an address that would be accepted from the grab page"
    if not _stem_ok(raw.get("stem")):
        return "its stem isn't a release name"
    ytdl = _stored_ytdl(raw.get("ytdl"))
    if ytdl is None:
        return "its ytdl block has something in it that isn't a per-source option"
    token = raw.get("token")
    if token is not None and not _hex16(token):
        return "its token isn't 16 hex digits"
    return {
        "half": _half(raw.get("half")),
        "key": key, "id": raw["id"], "origin": origin,
        "tvdb_id": numbers[0], "season": numbers[1], "episode": numbers[2],
        "series_title": _text(raw.get("series_title"), TITLE_CHARS),
        "episode_title": _text(raw.get("episode_title"), TITLE_CHARS),
        "source_type": source_type, "source": raw["source"], "video_id": raw["video_id"],
        "url": raw["url"], "stem": raw["stem"], "ytdl": ytdl, "token": token,
    }


def _half(value) -> int | None:
    """Which story of two an entry keeps, 1 or 2, or None for the whole video.

    Anything else is no value, not a reason to drop the entry: read as None it
    downloads the whole half-hour, which is what every entry did before there
    was a half to keep. Not a bool, which Python takes for 1.
    """
    return value if type(value) is int and value in (1, 2) else None


def _prior(raw: dict):
    """(st_ino, st_mtime_ns), None, or PRIOR_UNKNOWN.

    Absent is unknown, not None. None means "nothing was in staging under this
    name at spawn", which makes any finished file there proof of a download;
    a hand edit that deleted the field must not be read as that.
    """
    if "prior" not in raw:
        return PRIOR_UNKNOWN
    prior = raw["prior"]
    if prior is None:
        return None
    if (isinstance(prior, list) and len(prior) == 2
            and all(_whole(n) and n >= 0 for n in prior)):
        return (prior[0], prior[1])
    return PRIOR_UNKNOWN


def _entry(key, raw, now: dt.datetime, level: int) -> Entry | str:
    fields = _identity(key, raw)
    if isinstance(fields, str):
        return fields
    state = raw.get("state")
    if state not in STATES:
        return "its state isn't waiting, running or importing"

    # The cap counts from started_at, so an unreadable one can't be left as it
    # is and can't be dropped: read as long ago it kills at once, read as in
    # the future it never kills. From now is the one reading that does
    # neither. A waiting entry that never started has none, and that's fine;
    # one that is running must have one, or nothing can ever stop it.
    started = raw.get("started_at")
    if started is None and state == "waiting":
        started_at = None
    else:
        started_at = _when(started)
        if started_at is None or started_at > now + START_SLACK:
            log.log(level, "unreadable start time for %s; its cap counts from now", key)
            started_at = now
    not_before = _when(raw.get("not_before"))
    if not_before is not None and not_before > now + NOT_BEFORE_REACH:
        not_before = None
    kills = raw.get("kills")
    interrupted = raw.get("interrupted")
    return Entry(
        **fields,
        state=state,
        # read by the start order and shown on the page, and nothing is
        # gated on it: now puts a broken one at the back of its tier, which
        # costs it its turn and nothing else
        enqueued_at=_when(raw.get("enqueued_at")) or now,
        not_before=not_before,
        started_at=started_at,
        # 0 or 1 and nothing else: 2 would already have ended the entry, and
        # anything unreadable costs at most the one retry it may not have had
        kills=kills if _whole(kills) and kills in (0, 1) else 0,
        interrupted=min(max(interrupted, 0), INTERRUPTED_MAX) if _whole(interrupted) else 0,
        prior=_prior(raw),
    )


def validate_entry(key, raw, now: dt.datetime) -> Entry | None:
    """One entry of the file, checked field by field, or None to drop it.

    The rules are _identity's, which parse_payload applies to a child's stdin
    too, and then _entry's, which load() applies to every entry in the file,
    so the loop, the child, the web and entry_from_offer all refuse the same
    things. What's clamped rather than refused is in _entry. A naive `now` is
    a ValueError; otherwise only a bug here can raise, never the input.
    """
    result = _entry(key, raw, _aware(now), logging.WARNING)
    return result if isinstance(result, Entry) else None


def validate_dead(video, raw, now: dt.datetime, retry_days: int = DEFAULT_RETRY_DAYS
                  ) -> DeadRecord | None:
    """One dead-memory record, or None to drop it.

    An unreadable `until` drops it, since there's no telling how long it was
    meant to last. One further off than the dead window allows is clamped to
    the window: the file can shorten a skip, but not make one permanent. An
    expired record is kept here and skipped by every reader (is_live); the
    pump's prune() is what removes them.
    """
    now = _aware(now)
    if not (isinstance(video, str) and _DEAD_KEY.fullmatch(video)) or not isinstance(raw, dict):
        return None
    reason = raw.get("reason")
    if reason not in DEAD_REASONS:
        return None
    until = _when(raw.get("until"))
    if until is None:
        return None
    until = min(until, now + dt.timedelta(days=retry_window(retry_days)))
    key = raw.get("key")
    return DeadRecord(
        video=video, until=until, reason=reason,
        # an unreadable episode key still leaves the video excluded, which is
        # the record's real job; only dead_for() can't find it by episode
        key=key if isinstance(key, str) and _KEY.fullmatch(key) else "",
        series_title=_text(raw.get("series_title"), TITLE_CHARS),
        ident=_text(raw.get("ident"), TITLE_CHARS),
        at=_when(raw.get("at")),
    )


def validate_event(raw) -> Event | None:
    """One `recent` event, or None. Only the state decides: the rest is shown
    on a page or compared with a key, so an unreadable field becomes blank
    and the event still says what happened."""
    if not isinstance(raw, dict) or raw.get("state") not in EVENTS:
        return None
    key, eid, origin = raw.get("key"), raw.get("id"), raw.get("origin")
    provider = raw.get("provider")
    return Event(
        id=eid if _hex16(eid) else "",
        key=key if isinstance(key, str) and _KEY.fullmatch(key) else "",
        series_title=_text(raw.get("series_title"), TITLE_CHARS),
        ident=_text(raw.get("ident"), TITLE_CHARS),
        episode_title=_text(raw.get("episode_title"), TITLE_CHARS),
        origin=origin if origin in ORIGINS else "",
        provider=provider if isinstance(provider, str) and _PROVIDER.fullmatch(provider) else "",
        video_id=raw["video_id"] if _handle(raw.get("video_id")) else "",
        url=raw["url"] if _url_ok(raw.get("url")) else "",
        state=raw["state"],
        detail=_text(raw.get("detail"), DETAIL_CHARS),
        at=_when(raw.get("at")),
    )


def _from_raw(raw: dict, now: dt.datetime, retry_days: int, level: int) -> Snapshot:
    snap = Snapshot(
        admitting=raw.get("admitting") is True,
        holding=_text(raw.get("holding"), HOLDING_CHARS),
        updated=_when(raw.get("updated")),
    )
    # Containers are filtered, not just type-checked: "it is a dict" was never
    # the same claim as "its values are entries" (manualgrab._load learned
    # that from a page that 500'd one layer further in).
    entries = raw.get("entries")
    seen_ids: set[str] = set()
    seen_tokens: set[str] = set()
    for key, value in (entries.items() if isinstance(entries, dict) else ()):
        try:
            entry = _entry(key, value, now, level)
        except Exception:
            # a bug in a check, reached by something no test thought of: one
            # entry dropped beats a pump that can't open its own file
            log.exception("download queue: couldn't check the entry under %r", key[:40])
            continue
        if isinstance(entry, str):
            log.log(level, "download queue: dropped the entry under %r: %s", key[:40], entry)
            continue
        # A copied line would carry its id and token with it. Two entries on
        # one id means a cancel for one cancels both; two on one token means
        # both read the same child's report and both believe it.
        if entry.id in seen_ids or (entry.token is not None and entry.token in seen_tokens):
            log.log(level, "download queue: dropped the entry under %r: its id or token "
                           "is another entry's", key[:40])
            continue
        seen_ids.add(entry.id)
        if entry.token is not None:
            seen_tokens.add(entry.token)
        snap.entries[key] = entry

    dead = raw.get("dead")
    for video, value in (dead.items() if isinstance(dead, dict) else ()):
        record = validate_dead(video, value, now, retry_days)
        if record is None:
            log.log(level, "download queue: dropped the skipped video under %r", video[:40])
            continue
        snap.dead[video] = record

    # Said like an entry or a skipped video is, since docs/download-queue.md promises
    # every line that fails a check is: a result has no key of its own in
    # the file, so its place in the list names it
    recent = raw.get("recent")
    for place, value in enumerate(recent if isinstance(recent, list) else ()):
        event = validate_event(value)
        if event is None:
            log.log(level, "download queue: dropped result %d of recent", place + 1)
            continue
        snap.recent.append(event)
    snap.recent = snap.recent[-MAX_RECENT:]

    last_start = raw.get("last_start")
    for provider, value in (last_start.items() if isinstance(last_start, dict) else ()):
        if provider not in PROVIDERS:
            log.log(level, "download queue: dropped the last start under %r: not a provider",
                    str(provider)[:40])
            continue
        # Unreadable, or in the future, is now: that holds off one gap and
        # then lets go. Dropping it would let a start through at once; a
        # future one would hold the provider for as long as it's in the future.
        when = _when(value)
        snap.last_start[provider] = when if when is not None and when <= now else now
    return snap


# ── files in a directory somebody else can write ─────────────────────────
#
# Every file this module reads or writes sits where the web container can
# write too: the queue file and the inbox in /config, the reports in
# .downloads.d beside them. And the pump can write every file the loop's
# container's user owns: config.yml and .credentials.json on the same volume,
# its own yt-dlp in /opt/venv. So nothing here opens a name just because
# something answers to it: these two are the only ways in or out.


def load(path: str | Path, now: dt.datetime, *, retry_days: int = DEFAULT_RETRY_DAYS,
         owner: bool = True) -> Snapshot:
    """The file, validated, or an empty Snapshot. Never raises on its contents.

    `owner` is the pump: the one process that writes this file. It warns about
    what it drops and, for a file it read but can't use, keeps a copy beside
    it as .downloads.json.unreadable (one slot, overwritten) before its next store
    replaces the original. A broken hand edit can be put right from the copy;
    what's lost meanwhile is the dead memory and the last-start times. Every
    other reader (the web, and a View: a one-shot run's, or the loop's while
    a pump it wanted couldn't be opened) passes owner=False: it writes
    nothing and logs at debug, since the web reads the same file on every
    request.

    Missing is simply empty. Unreadable is: not a regular file (a symlink, a
    FIFO, a directory: see statefile.read_regular) or one that won't open, permission
    denied included (for both, nothing is read, so nothing is copied, and
    the next store replaces the name with a file), larger than
    MAX_FILE_BYTES, not JSON (including "[" nested thousands deep, which is
    RecursionError and neither of json's own errors), not an object, or not
    version 1.
    """
    now = _aware(now)
    level = logging.WARNING if owner else logging.DEBUG
    path = Path(path)
    try:
        data = statefile.read_regular(path, MAX_FILE_BYTES)
    except FileNotFoundError:
        return Snapshot()
    except OSError as exc:
        log.log(level, "download queue: can't open %s (%s); starting empty", path, exc)
        return Snapshot(unreadable=f"it couldn't be opened ({exc.strerror or type(exc).__name__})")
    reason = ""
    raw = None
    if len(data) > MAX_FILE_BYTES:
        reason = "it's larger than 2 MB"
    else:
        try:
            raw = statefile.parse(data.decode("utf-8"), exact=True)
        except Exception:
            reason = "it isn't JSON"
        else:
            if not isinstance(raw, dict):
                reason = "it isn't a JSON object"
            elif not (_whole(raw.get("version")) and raw.get("version") == VERSION):
                # _whole first: true == 1 and 1.0 == 1 in Python
                reason = "it isn't version 1 of this file"
    if reason:
        log.log(level, "download queue: %s can't be read (%s); starting empty", path, reason)
        if owner:
            _keep_copy(path, data)
        return Snapshot(unreadable=reason)
    return _from_raw(raw, now, retry_days, level)


def _keep_copy(path: Path, data: bytes) -> None:
    """The bytes that were read, beside the original. For a file over the cap
    that's its first 2 MB, which is all of anything a person typed. Through
    statefile.write_new: these bytes are whatever the broken file held, and written
    through a link planted under the copy's name they'd land anywhere."""
    copy = path.with_name(path.name + ".unreadable")
    try:
        statefile.write_new(copy, data)
    except OSError as exc:
        log.warning("download queue: couldn't keep a copy of the unreadable %s: %s", path, exc)


# ── writing it ───────────────────────────────────────────────────────────


def _dump_entry(entry: Entry) -> dict:
    out: dict[str, Any] = {}
    for name in ENTRY_FIELDS:
        value = getattr(entry, name)
        # prior's tuple needs nothing: json writes a tuple as a list
        if isinstance(value, dt.datetime):
            value = iso(value)
        elif name == "ytdl":
            value = _ytdl_out(value)
        out[name] = value
    return out


def _ytdl_out(value) -> dict:
    """The yt-dlp block on its way out of this process, to the file or a child.

    The allowlist goes one level down. Only ytdlopts.KEYS are kept, so a
    password put into the stored block by mistake is left behind while the
    player_client beside it still travels; then clean() again, so a value that
    has gone bad in memory is dropped rather than written.
    """
    if not isinstance(value, dict):
        return {}
    return _stored_ytdl({k: v for k, v in value.items() if k in ytdlopts.KEYS}) or {}


def _dump_dead(record: DeadRecord) -> dict:
    return {name: _iso_or_none(getattr(record, name)) if name in ("until", "at")
            else getattr(record, name) for name in DEAD_FIELDS}


def _dump_event(event: Event) -> dict:
    return {name: _iso_or_none(event.at) if name == "at" else getattr(event, name)
            for name in EVENT_FIELDS}


def dump(snapshot: Snapshot) -> dict:
    """What store() writes: an allowlist at every level. See ENTRY_FIELDS."""
    return {
        "version": VERSION,
        "updated": _iso_or_none(snapshot.updated),
        "admitting": snapshot.admitting is True,
        "holding": _text(snapshot.holding, HOLDING_CHARS),
        "last_start": {p: iso(when) for p, when in snapshot.last_start.items() if p in PROVIDERS},
        "entries": {entry.key: _dump_entry(entry) for entry in snapshot.entries.values()},
        "dead": {video: _dump_dead(record) for video, record in snapshot.dead.items()},
        "recent": [_dump_event(event) for event in snapshot.recent[-MAX_RECENT:]],
    }


def store(path: str | Path, snapshot: Snapshot) -> bool:
    """Write the whole file, and say whether it was written.

    Beside it then os.replace, so a reader sees the old file or the new one
    and never half of either. A fixed .tmp name is safe because there is one
    writer, the pump, and statefile.write_new makes it a new file each time, so a link
    left under that name is removed rather than written through (os.replace
    then renames our file, never a link, over the queue file). The caller
    stamps snapshot.updated first. False is the
    pump's signal to start nothing (a start that isn't stored first can't be
    recovered after a crash), so it logs at debug and leaves the once-per-streak
    warning to the pump.
    """
    path = Path(path)
    tmp = path.with_name(path.name + ".tmp")
    try:
        text = json.dumps(dump(snapshot), indent=1)
        path.parent.mkdir(parents=True, exist_ok=True)
        statefile.write_new(tmp, text.encode("utf-8"))
        os.replace(tmp, path)
    except (OSError, ValueError, TypeError) as exc:
        log.debug("download queue: couldn't write %s: %s", path, exc)
        return False
    return True


# ── changing it (the pump's side, shared so nobody writes these twice) ──


def is_live(record: DeadRecord, now: dt.datetime) -> bool:
    """Still skipped. Every reader asks this rather than trusting the file to
    have been pruned: the web reads it between the pump's stores."""
    return record.until > now


def prune(snapshot: Snapshot, now: dt.datetime) -> bool:
    """Drop expired dead records and trim `recent`. Whether anything changed,
    so the pump knows whether there's anything to store."""
    now = _aware(now)
    expired = [video for video, record in snapshot.dead.items() if not is_live(record, now)]
    for video in expired:
        del snapshot.dead[video]
    trimmed = len(snapshot.recent) > MAX_RECENT
    if trimmed:
        snapshot.recent = snapshot.recent[-MAX_RECENT:]
    return bool(expired) or trimmed


def event_for(entry: Entry, state: str, detail: str, now: dt.datetime) -> Event:
    """The `recent` line for an entry that just ended."""
    return Event(
        id=entry.id, key=entry.key, series_title=entry.series_title, ident=entry.ident,
        episode_title=entry.episode_title, origin=entry.origin, provider=entry.provider,
        video_id=entry.video_id, url=entry.url, state=state,
        detail=_text(detail, DETAIL_CHARS), at=_aware(now),
    )


def add_event(snapshot: Snapshot, event: Event) -> None:
    """Append, newest last, keeping MAX_RECENT."""
    snapshot.recent = (snapshot.recent + [event])[-MAX_RECENT:]


def remember_dead(snapshot: Snapshot, entry: Entry, reason: str, now: dt.datetime,
                  retry_days: int) -> DeadRecord:
    """Skip this entry's video for retry_days (through retry_window), under its
    provider's key."""
    now = _aware(now)
    record = DeadRecord(
        video=entry.dead_key, until=now + dt.timedelta(days=retry_window(retry_days)),
        reason=reason,
        key=entry.key, series_title=entry.series_title, ident=entry.ident, at=now,
    )
    snapshot.dead[record.video] = record
    return record


# ── the questions everybody asks of it ───────────────────────────────────
#
# Functions over a Snapshot, so the pump (which holds one) and the View
# (which read one) answer each question with the same code.


def priority(entry: Entry) -> tuple:
    """Start order: manual, then Run now, then a scan's; then whichever may
    start soonest, then the oldest. A killed-once retry and an interrupted
    resume keep their enqueued_at, so they lead their tier without a rule of
    their own. The key last, so equal times still sort the same way twice."""
    return (RANK[entry.origin], entry.not_before or entry.enqueued_at, entry.enqueued_at, entry.key)


def partition(snapshot: Snapshot, tvdb_id: int, wanted: Sequence) -> tuple[list, list]:
    """Split one series' wanted episodes into those the queue already holds and
    the rest. (held, rest): held is [(episode, entry)], rest is [episode], each
    in the order given. `wanted` is sonarr.Episode, or anything with .season
    and .number."""
    held, rest = [], []
    for episode in wanted:
        entry = snapshot.entries.get(key_for(tvdb_id, episode.season, episode.number))
        if entry is None:
            rest.append(episode)
        else:
            held.append((episode, entry))
    return held, rest


def excluded_videos(snapshot: Snapshot, now: dt.datetime) -> frozenset[str]:
    """"source:id" strings _plan must not match: every active entry's video,
    and every video still in the dead memory.

    An active video is excluded so one video can't be matched to a second
    episode while it downloads for the first, which would be two children on
    one temp stem. Each active entry is listed under its source and under its
    provider, because _plan compares a candidate's source, and a manual
    "abciview" grab's video is a scheduled candidate's "iview" one. The dead
    memory is keyed by provider already, which for a scheduled candidate is
    its source.
    """
    now = _aware(now)
    out = set()
    for entry in snapshot.entries.values():
        out.add(f"{entry.source}:{entry.video_id}")
        out.add(entry.dead_key)
    out.update(video for video, record in snapshot.dead.items() if is_live(record, now))
    return frozenset(out)


def temp_stems(snapshot: Snapshot) -> frozenset[str]:
    """Every active entry's temp stem, waiting ones included: an interrupted
    entry's .part is what it resumes from, and a sibling's idle .fNNN is half
    a download. For download(keep_stems=) and a child's `protect`."""
    return frozenset(entry.temp_stem for entry in snapshot.entries.values())


def owned_stems(snapshot: Snapshot) -> frozenset[str]:
    """Release stems a child may be renaming into staging or importing right
    now, which the staging sweep must leave to it. Running as well as
    importing: a child renames before the pump has seen it say so."""
    return frozenset(entry.stem for entry in snapshot.entries.values()
                     if entry.state in ("running", "importing"))


def dead_for(snapshot: Snapshot, key: str, now: dt.datetime) -> DeadRecord | None:
    """The live dead record matched to this episode, the longest-lasting if
    there are several. For the Run's "killed" problem row."""
    now = _aware(now)
    live = [r for r in snapshot.dead.values() if r.key == key and is_live(r, now)]
    return max(live, key=lambda r: r.until, default=None)


def entry_for(snapshot: Snapshot, key: str) -> Entry | None:
    return snapshot.entries.get(key)


def last_failure(snapshot: Snapshot, key: str) -> Event | None:
    """This episode's newest event, if it's a failure. The Run reports a
    re-queued failure as `failed` "...; queued again" so ordinary failures stay
    in the problem pile instead of hiding as `queued`. Only the newest counts:
    a failure followed by a grab is not a failure any more."""
    for event in reversed(snapshot.recent):
        if event.key == key:
            return event if event.state == "failed" else None
    return None


def unfinished(snapshot: Snapshot, child_dir: str | Path) -> int:
    """What holds a place against the limit: every waiting entry, and every
    running one whose child hasn't reported importing or finished.

    The reports are read here, read-only, so a download that finished while a
    Run was busy frees its place for that Run's next offer instead of at the
    pump's next tick. An importing entry holds no place (module docstring).
    """
    count = 0
    for entry in snapshot.entries.values():
        if entry.state == "waiting":
            count += 1
        elif entry.state == "running":
            report = read_report(child_dir, entry.token, entry)
            if report is None or report.phase not in ("importing", "finished"):
                count += 1
    return count


def tally(snapshot: Snapshot) -> dict[str, int]:
    """How many entries are in each state, every state present."""
    out = dict.fromkeys(STATES, 0)
    for entry in snapshot.entries.values():
        out[entry.state] += 1
    return out


# ── offers and verdicts: what a Run hands the queue ──────────────────────


@dataclass
class Offer:
    """One match a Run wants downloaded.

    Only what's safe to write down. There is deliberately no field for the
    resolved yt-dlp options: cand.ytdl_opts holds a paid source's password,
    and a type with nowhere to put it can't be handed it. The child resolves
    its own from source_type and ytdl.
    """

    key: str
    tvdb_id: int
    season: int
    episode: int
    series_title: str
    episode_title: str
    stem: str
    source: str
    source_type: str | None
    video_id: str
    url: str
    ytdl: dict
    origin: str
    half: int | None = None


# What offer() can answer.
QUEUED = "queued"        # admitted
FULL = "full"            # no place: the limit is reached
HELD = "held"            # the episode already has an entry that stays as it is
UNUSABLE = "unusable"    # the offer fails validate_entry
UNSAVED = "unsaved"      # admitted, but the store failed, so taken back
VERDICTS = (QUEUED, FULL, HELD, UNUSABLE, UNSAVED)


@dataclass(frozen=True)
class Verdict:
    """offer()'s answer, with what the Run needs to word it: the entry that was
    admitted or is holding the place, and the counts for "(3 waiting, 2
    downloading)" and "full (5 of 5)"."""

    kind: str
    entry: Entry | None = None
    waiting: int = 0
    downloading: int = 0
    limit: int = 0


def entry_from_offer(offer: Offer, now: dt.datetime, entry_id: str) -> Entry | None:
    """A new waiting entry for an offer, through the same validate_entry as the
    file, or None: that's the `unusable` verdict.

    The same rules hold however an entry comes to exist, and a Runner-built
    offer can fail one. naming.release_name has no length limit, so an
    episode with a long enough title gets a release name over STEM_BYTES:
    one of 241 to 251 bytes would still have downloaded inline as an .mkv,
    since that fits in 255, and the queue refuses it. So `unusable` is a
    verdict a Runner meets for real, on every scan until it's handled (for
    one, by offering the name without its title, as the parse check already
    does), and not a branch it can treat as dead.
    """
    now = _aware(now)
    raw = {
        "tvdb_id": offer.tvdb_id, "season": offer.season, "episode": offer.episode,
        "id": entry_id, "state": "waiting", "origin": offer.origin,
        "series_title": offer.series_title, "episode_title": offer.episode_title,
        "source_type": offer.source_type, "source": offer.source, "video_id": offer.video_id,
        "url": offer.url, "stem": offer.stem, "ytdl": offer.ytdl,
        "enqueued_at": iso(now), "not_before": None, "started_at": None,
        "kills": 0, "interrupted": 0, "token": None, "prior": None, "half": offer.half,
    }
    return validate_entry(offer.key, raw, now)


# ── the child's payload and report ───────────────────────────────────────

# What a child is told on stdin. The entry's identity and nothing that could
# resolve to a login: see Offer. `protect` rides beside these.
PAYLOAD_FIELDS = (
    "key", "id", "origin", "tvdb_id", "season", "episode", "series_title", "episode_title",
    "source_type", "source", "video_id", "url", "stem", "ytdl", "started_at", "token", "half",
)


@dataclass
class Payload:
    """A child's instructions, as parse_payload() accepted them."""

    key: str
    id: str
    origin: str
    tvdb_id: int
    season: int
    episode: int
    series_title: str
    episode_title: str
    source_type: str | None
    source: str
    video_id: str
    url: str
    stem: str
    ytdl: dict
    token: str
    started_at: dt.datetime
    # other active entries' temp stems, for download(keep_stems=)
    protect: tuple[str, ...] = ()
    half: int | None = None

    @property
    def ident(self) -> str:
        return ident(self.season, self.episode)


def child_payload(entry: Entry, protect) -> bytes:
    """The bytes the pump writes to a child's stdin, then closes it.

    Under MAX_PAYLOAD_BYTES or ValueError, because the child reads at most that
    much and one short write is what keeps the send simple. It needs the token
    and started_at that T3 set before the spawn; an entry without them isn't
    one to start. `protect` is filtered to valid temp stems here, so a pump bug
    shows up as a sibling unprotected rather than as every child refusing. Its
    length is bounded only by the 64 KiB, the same bound parse_payload holds
    it to, so whatever this builds, the child accepts.
    """
    if entry.token is None or entry.started_at is None:
        raise ValueError("an entry is only sent to a child once it has a token and a start time")
    body = {name: getattr(entry, name) for name in PAYLOAD_FIELDS}
    body["started_at"] = iso(entry.started_at)
    body["ytdl"] = _ytdl_out(entry.ytdl)
    body["protect"] = sorted({s for s in protect if _temp_stem_ok(s)})
    data = json.dumps(body).encode("utf-8")
    if len(data) >= MAX_PAYLOAD_BYTES:
        raise ValueError("the payload would be 64 KiB or more")
    return data


def parse_payload(data) -> Payload | str:
    """What a child was sent, checked by the file's own rules; or why not.

    The pump built it from a validated entry, but stdin is still input: the
    same _identity as validate_entry, then a token (required here: it names the
    report), a readable started_at (the backstop's clock) and a protect list
    of temp stems. Never raises. A reason is for the child's log and names no
    value.
    """
    if not isinstance(data, (bytes, bytearray)):
        return "the payload isn't bytes"
    if len(data) >= MAX_PAYLOAD_BYTES:
        return "the payload is 64 KiB or more"
    try:
        raw = json.loads(bytes(data).decode("utf-8"))
    except Exception:
        return "the payload isn't JSON"
    if not isinstance(raw, dict):
        return "the payload isn't a JSON object"
    fields = _identity(raw.get("key"), raw)
    if isinstance(fields, str):
        return f"the payload's entry: {fields}"
    if fields["token"] is None:
        return "the payload has no token"
    started_at = _when(raw.get("started_at"))
    if started_at is None:
        return "the payload has no readable start time"
    protect = raw.get("protect")
    # no count: the 64 KiB above is the bound, and child_payload holds to it
    if not (isinstance(protect, list) and all(_temp_stem_ok(s) for s in protect)):
        return "the payload's protect list isn't a list of temp file stems"
    return Payload(**fields, started_at=started_at, protect=tuple(protect))


@dataclass
class Outcome:
    state: str                   # OUTCOMES
    detail: str


@dataclass
class Report:
    """What a child says about itself, in .downloads.d/<token>.json.

    One schema for the child that writes it (write_report) and the pump and
    web that read it (read_report). Everything but token and phase is optional:
    a child that has only just started knows none of it.
    """

    token: str
    phase: str                   # PHASES
    updated: dt.datetime | None = None
    last_bytes_at: dt.datetime | None = None   # moves only when downloaded_bytes grows
    downloaded_bytes: int | None = None
    total_bytes: int | None = None
    speed: float | None = None
    eta: float | None = None
    percent: float | None = None
    final_name: str | None = None              # stem + suffix, once phase is importing
    outcome: Outcome | None = None             # once phase is finished


def report_path(child_dir: str | Path, token: str) -> Path:
    """A report's path, built from a validated token only: the name can't
    carry a "/" or a ".." because a token that could isn't one. ValueError for
    anything else."""
    if not _hex16(token):
        raise ValueError("a report is named by a 16-hex-digit token")
    return Path(child_dir) / f"{token}.json"


def _amount(value) -> float | int | None:
    """A rate or a time left: a number from 0 to REPORT_NUMBER_MAX, or None.

    The one chained comparison refuses everything that isn't: a negative, an
    int too big for a float (compared exactly, int to int, where
    math.isfinite would raise OverflowError on it), infinity, which is past
    the ceiling, and NaN, which compares false with everything.
    """
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return value if 0 <= value <= REPORT_NUMBER_MAX else None


def _dump_report(report: Report) -> dict:
    return {
        "token": report.token,
        "phase": report.phase,
        "updated": _iso_or_none(report.updated),
        "last_bytes_at": _iso_or_none(report.last_bytes_at),
        # sanitised on the way out as well as in: a NaN from yt-dlp's
        # arithmetic would otherwise make json.dumps write a token no strict
        # parser takes, or with allow_nan=False lose the whole report. A byte
        # count is a whole number from 0 to REPORT_NUMBER_MAX
        "downloaded_bytes": statefile.whole(report.downloaded_bytes, 0, REPORT_NUMBER_MAX),
        "total_bytes": statefile.whole(report.total_bytes, 0, REPORT_NUMBER_MAX),
        "speed": _amount(report.speed),
        "eta": _amount(report.eta),
        # statefile.percent: the rule every percent a page draws is held to
        "percent": statefile.percent(report.percent),
        "final_name": report.final_name,
        "outcome": (None if report.outcome is None
                    else {"state": report.outcome.state, "detail": report.outcome.detail}),
    }


def write_report(child_dir: str | Path, token: str, report: Report) -> bool:
    """The child's half: write its report, beside then os.replace, and say
    whether it was written. Never raises: /config can be full, and the exit
    code is the authority anyway; the report only carries the detail."""
    try:
        path = report_path(child_dir, token)
    except ValueError:
        return False
    if report.token != token:
        # the reader refuses a report whose token isn't its file's; writing
        # one would be a report nobody ever reads
        return False
    # the web can write in .downloads.d too: statefile.write_new, so a link left under
    # the .tmp name is removed rather than written through
    tmp = path.with_name(path.name + ".tmp")
    try:
        text = json.dumps(_dump_report(report))
        path.parent.mkdir(parents=True, exist_ok=True)
        statefile.write_new(tmp, text.encode("utf-8"))
        os.replace(tmp, path)
    except (OSError, ValueError, TypeError) as exc:
        log.debug("couldn't write the download report %s: %s", path.name, exc)
        return False
    return True


def _final_name(value, stem: str) -> str | None:
    """The entry's own release name plus a media suffix, or None. The pump
    records this name in the ledger and the child claims it was renamed to;
    anything else would be the pump vouching for a file it didn't fetch."""
    if not isinstance(value, str) or not value.startswith(stem):
        return None
    return value if value[len(stem):].lower() in staging._MEDIA_SUFFIXES else None


def read_report(child_dir: str | Path, token: str | None, entry: Entry) -> Report | None:
    """An entry's child's report, or None if there isn't a believable one.

    A report is written by a child that runs yt-dlp against somebody else's
    server, in a directory the web container can also write to, so it is read
    as carefully as the queue file. The path comes from the token only, and
    the token has to be this entry's. It has to be a regular file, read the
    way statefile.read_regular reads one (no symlink followed, no FIFO waited
    on), and no bigger than MAX_REPORT_BYTES. The token inside has to match the name,
    so a report copied to another name says nothing. Each field is then held
    to its shape, and a field that fails is None rather than the whole report
    lost; only an unknown phase loses it, since a report without a phase says
    nothing at all.
    """
    if not _hex16(token) or token != entry.token:
        return None
    path = Path(child_dir) / f"{token}.json"
    try:
        data = statefile.read_regular(path, MAX_REPORT_BYTES)
    except OSError:
        return None
    if len(data) > MAX_REPORT_BYTES:
        return None
    try:
        raw = statefile.parse(data.decode("utf-8"), exact=True)
    except Exception:
        return None
    if not isinstance(raw, dict) or raw.get("token") != token:
        return None
    phase = raw.get("phase")
    if phase not in PHASES:
        return None
    outcome = raw.get("outcome")
    return Report(
        token=token,
        phase=phase,
        updated=_when(raw.get("updated")),
        last_bytes_at=_when(raw.get("last_bytes_at")),
        downloaded_bytes=statefile.whole(raw.get("downloaded_bytes"), 0, REPORT_NUMBER_MAX),
        total_bytes=statefile.whole(raw.get("total_bytes"), 0, REPORT_NUMBER_MAX),
        speed=_amount(raw.get("speed")),
        eta=_amount(raw.get("eta")),
        percent=statefile.percent(raw.get("percent")),
        final_name=_final_name(raw.get("final_name"), entry.stem),
        outcome=(Outcome(outcome["state"], _text(outcome.get("detail"), DETAIL_CHARS))
                 if isinstance(outcome, dict) and outcome.get("state") in OUTCOMES else None),
    )


# ── the web-to-loop inbox: cancel and forgive ────────────────────────────


@dataclass(frozen=True)
class Asks:
    """Entry ids to cancel and dead keys to forgive: what take_asks() claimed,
    or what pending_asks() found still waiting."""

    cancel: frozenset[str] = frozenset()
    forgive: frozenset[str] = frozenset()

    def __bool__(self) -> bool:
        return bool(self.cancel or self.forgive)


def ask_ok(kind: str, ident_) -> bool:
    """Whether `ident_` is the shape an ask of `kind` takes: 16 hex for a
    cancel, a dead key for a forgive. Public so the web's routes and banners
    refuse exactly what ask() would, rather than keeping a copy of the two
    patterns that could drift from these."""
    if not isinstance(ident_, str):
        return False
    return bool((_HEX16 if kind == "cancel" else _DEAD_KEY).fullmatch(ident_))


def _load_asks(path: str | Path) -> dict[str, dict[str, str]]:
    """Both halves, each filtered to idents of its own shape. Anything else,
    missing, broken, too big or not a regular file included, reads as no asks:
    this file is written by an unauthenticated page and may be anything at
    all, a FIFO that would hang the loop's take included (statefile.read_regular)."""
    blank: dict[str, dict[str, str]] = {kind: {} for kind in ASK_KINDS}
    try:
        data = statefile.read_regular(path, MAX_ASKS_BYTES)
        if len(data) > MAX_ASKS_BYTES:
            return blank
        raw = statefile.parse(data.decode("utf-8"), exact=True)
    except Exception:
        return blank
    if not isinstance(raw, dict):
        return blank
    for kind in ASK_KINDS:
        part = raw.get(kind)
        if isinstance(part, dict):
            blank[kind] = {k: _text(v, 40) for k, v in part.items() if ask_ok(kind, k)}
    return blank


def _store_asks(path: str | Path, data: dict) -> bool:
    """Whether it was written. take_asks() needs to know: see there.

    Through statefile.replace, because unlike store() this file has more than
    one writer (the loop, and each of the web's request threads) and no lock
    between the two containers.
    Each store has a temp file of its own, made new, so nothing under a name is
    written through by the loop, which can write config.yml and the rest of
    /config, and two stores in the same instant are two whole files, the later
    rename winning. What that can still
    cost is the read-modify-write between them: a press somebody makes again.
    """
    path = Path(path)
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        statefile.replace(path, json.dumps(data).encode("utf-8"))
    except OSError as exc:
        log.warning("could not write download queue asks: %s", exc)
        return False
    return True


def ask(path: str | Path, kind: str, ident_: str, *, now: dt.datetime | None = None) -> bool:
    """The web's half: ask the loop to cancel an entry or forgive a video.

    The ident is checked before anything is read or written, so a refused one
    leaves the file exactly as it was: 16 hex digits for a cancel, a dead key
    for a forgive. Then load, set, store, keeping the newest MAX_ASKS per kind.
    Whether the store worked, for the page to say so.
    """
    if kind not in ASK_KINDS or not ask_ok(kind, ident_):
        return False
    stamp = iso(_aware(now) if now is not None else utcnow())
    with _asks_lock:
        data = _load_asks(path)
        part = data[kind]
        # to the back, so a second press counts as the newest
        part.pop(ident_, None)
        part[ident_] = stamp
        while len(part) > MAX_ASKS:
            del part[next(iter(part))]
        return _store_asks(path, data)


def take_asks(path: str | Path) -> Asks:
    """The loop's half: claim every ask and clear exactly those.

    runrequest.take step for step. Re-read before writing, and remove only
    what was claimed, so an ask the web wrote in between survives. Nothing is
    claimed that couldn't be cleared: with /config full the same cancel would
    come back every tick, harmless for a cancel but not a habit to start.
    Asks are claim-and-clear, so a crash between this and the pump's store
    loses one press, and the page still shows the entry to press again.
    """
    with _asks_lock:
        claimed = _load_asks(path)
        if not any(claimed.values()):
            return Asks()
        fresh = _load_asks(path)
        remaining = {kind: {k: v for k, v in fresh[kind].items() if k not in claimed[kind]}
                     for kind in ASK_KINDS}
        if not _store_asks(path, remaining):
            return Asks()
        return Asks(cancel=frozenset(claimed["cancel"]), forgive=frozenset(claimed["forgive"]))


def pending_asks(path: str | Path) -> Asks:
    """The web's read of the inbox: what's still waiting for the loop to take,
    claiming nothing and writing nothing. For the banner that says a cancel
    is on its way while its id is still here. The same _load_asks as
    take_asks, so the web never keeps its own reader of a file an
    unauthenticated page writes."""
    data = _load_asks(path)
    return Asks(cancel=frozenset(data["cancel"]), forgive=frozenset(data["forgive"]))


# ── the Queue a Runner is handed, and the read-only one ──────────────────


@runtime_checkable
class Queue(Protocol):
    """What a Runner asks of the download queue. The Pump implements it in
    interval mode, and View, read-only, beside a queue file nothing here can
    run: for a one-shot run, and for the loop while a pump it wanted couldn't
    be opened.

    - admitting(cfg): whether a match should be offered at all, rather than
      downloaded inline. Only a Pump with cfg.queue.enabled says yes.
    - partition(tvdb_id, wanted): (held, rest); see partition().
    - excluded_videos(): "source:id" strings _plan must not match.
    - dead_for(key): the live dead record for an episode, or None.
    - temp_stems(): every active entry's temp stem, for keep_stems.
    - owned_stems(): release stems the staging sweep must skip.
    - entry_for(key): the episode's active entry, or None.
    - last_failure(key): its newest event if that's a failure, or None.
    - offer(cfg, offer): admit a match; a Verdict. A View raises RuntimeError.
    - promote(key, origin): move a waiting entry up to Run now's tier. A View
      does nothing.
    """

    def admitting(self, cfg) -> bool: ...
    def partition(self, tvdb_id: int, wanted: Sequence) -> tuple[list, list]: ...
    def excluded_videos(self) -> frozenset[str]: ...
    def dead_for(self, key: str) -> DeadRecord | None: ...
    def temp_stems(self) -> frozenset[str]: ...
    def owned_stems(self) -> frozenset[str]: ...
    def entry_for(self, key: str) -> Entry | None: ...
    def last_failure(self, key: str) -> Event | None: ...
    def offer(self, cfg, offer: Offer) -> Verdict: ...
    def promote(self, key: str, origin: str) -> None: ...


class View:
    """The queue as it was when read, for a Runner that mustn't change it.

    Two Runners get one. A one-shot `reefarr run` beside a daemon that
    owns the file, which downloads inline because its exit code depends on
    how its own downloads went; and the loop's Runners, for as long as a
    pump it wanted couldn't be opened (__main__._read_only_queue), which
    download inline because there's nothing to hand the download to. Either way it
    skips what the queue holds, doesn't match the queue's videos or the dead
    ones, and protects the queue's temp files from its own cleanup, but it
    never writes the file.

    `now` is fixed when it's read. The loop keeps one for a cycle and the
    wait after it, an hour and more, so a dead record can lift that much
    late. That errs the safe way, a video left alone a little longer, and
    the one other thing that changes the file is a pump, which there isn't
    while the loop holds a View.
    """

    def __init__(self, snapshot: Snapshot, now: dt.datetime):
        self.snapshot = snapshot
        self.now = _aware(now)

    @classmethod
    def load_if_present(cls, path: str | Path | None, now: dt.datetime, *,
                        retry_days: int = DEFAULT_RETRY_DAYS) -> View | None:
        """A View of the file, or None when there's no file (or no path) at
        all, which is the one case where the Runner is exactly as before.
        An unreadable file still gives a View, of nothing."""
        if path is None or not Path(path).exists():
            return None
        return cls(load(path, now, retry_days=retry_days, owner=False), now)

    def admitting(self, cfg) -> bool:
        return False

    def partition(self, tvdb_id: int, wanted: Sequence) -> tuple[list, list]:
        return partition(self.snapshot, tvdb_id, wanted)

    def excluded_videos(self) -> frozenset[str]:
        return excluded_videos(self.snapshot, self.now)

    def dead_for(self, key: str) -> DeadRecord | None:
        return dead_for(self.snapshot, key, self.now)

    def temp_stems(self) -> frozenset[str]:
        return temp_stems(self.snapshot)

    def owned_stems(self) -> frozenset[str]:
        return owned_stems(self.snapshot)

    def entry_for(self, key: str) -> Entry | None:
        return entry_for(self.snapshot, key)

    def last_failure(self, key: str) -> Event | None:
        return last_failure(self.snapshot, key)

    def offer(self, cfg, offer: Offer) -> Verdict:
        # admitting() is always False, so a Runner never gets here; one that
        # did would be admitting into a file nothing is going to write
        raise RuntimeError("a read-only view of the download queue can't admit anything")

    def promote(self, key: str, origin: str) -> None:
        return None


def has_active(path: str | Path | None, now: dt.datetime | None = None) -> bool:
    """Whether a queue file has entries in it, so a loop with the queue
    switched off still needs a pump to drain them. None is False and never
    falls back to the /config default: from a test that would read D:\\config.
    Costs one stat when there's no file, which is the queue never used."""
    if path is None or not Path(path).exists():
        return False
    return bool(load(path, now if now is not None else utcnow(), owner=False).entries)


# ── the web's read ───────────────────────────────────────────────────────


@dataclass
class EntryView:
    entry: Entry
    provider: str
    report: Report | None        # running and importing entries only


@dataclass
class ViewModel:
    """Everything the web shows about the queue, from one read."""

    entries: list[EntryView] = field(default_factory=list)   # start order (priority)
    recent: list[Event] = field(default_factory=list)        # newest first, ready to render
    dead: list[DeadRecord] = field(default_factory=list)     # live only, soonest to lift first
    last_start: dict[str, dt.datetime] = field(default_factory=dict)
    admitting: bool = False
    holding: str = ""
    updated: dt.datetime | None = None
    unreadable: str | None = None

    @property
    def active(self) -> bool:
        return bool(self.entries)


def read_view(path: str | Path | None, now: dt.datetime, *,
              retry_days: int = DEFAULT_RETRY_DAYS) -> ViewModel:
    """The queue for a page. Never raises, whatever the file or the reports
    say: a page that 500s over a state file it only wanted to show is worse
    than one that says it can't read it. Writes nothing. None for the path is
    no queue at all, and an empty model."""
    if path is None:
        return ViewModel()
    try:
        snap = load(path, now, retry_days=retry_days, owner=False)
        now = _aware(now)
        reports_in = child_dir_for(path)
        return ViewModel(
            entries=[EntryView(e, e.provider,
                               read_report(reports_in, e.token, e) if e.state != "waiting" else None)
                     for e in sorted(snap.entries.values(), key=priority)],
            recent=list(reversed(snap.recent)),
            dead=sorted((r for r in snap.dead.values() if is_live(r, now)), key=lambda r: r.until),
            last_start=dict(snap.last_start),
            admitting=snap.admitting,
            holding=snap.holding,
            updated=snap.updated,
            unreadable=snap.unreadable,
        )
    except Exception:
        log.exception("download queue: couldn't read %s for the page", path)
        return ViewModel(unreadable="it couldn't be read")
