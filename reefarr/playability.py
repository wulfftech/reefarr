"""Does a video from this source actually play? Asked, when config.yml says to,
before a save.

validate.check_source proves a listing returns something. That isn't the same as
yt-dlp being able to get a video out of it, and ZeeKay is the proof: it validated
as "ok, usable, 18 mentions" while every probe of every video on it failed.
YouTube delivers its "Made for Kids" videos over SABR and only the `android`
player client is still handed a real URL, so under the default client the listing
was perfect and nothing in it would play. The form couldn't know, because it
never asked.

So after a usable listing this probes one video and a second only if the first
won't play. A probe asks for metadata, not the video: nothing is kept, although
yt-dlp may fetch a few seconds of a stream to test a format first, exactly as it
does for the runner's own probe. What it decides, and why:

  * which sources: only one whose row doesn't already warn about something a
    probe can't fix. See validate._worth_probing.
  * which videos: the ones the runner would go for, and that anybody could
    play today. See choose().
  * how: sources.base.probe_or_reason under source.ytdl_opts, which is the dict
    the runner stamps onto every candidate it probes. sources.build has already
    layered the provider's block, the source's own and the login into it, so
    there is no second place a probe's options get assembled.
  * how many: two a save, across every source on the form (PER_SAVE),
    counted as they're made, so nothing that goes wrong mid-check hands the
    next source a fresh two. A source the probes run out on after one video
    that failed for its own reasons is "inconclusive", not a warning: with both
    probes the next video might have played, and where a source sits on the
    form mustn't decide whether it warns.
  * the probe cache: neither read nor written. The fetch loop owns that file and
    saves it whole at the end of every run (ProbeCache.save), so a writer in the
    web container would lose one side's updates. And a failure the runner cached
    days ago isn't news about today, so it isn't read either.
  * a source needing a login is never probed without one. The probe would fail
    for a reason that has nothing to do with the videos. yt-dlp's CuriosityStream
    extractor also keeps its token on the class, so in a long-lived web process a
    login-less probe could succeed on somebody's earlier one.
  * DRM is noticed and never worked around. Nothing here sets
    allow_unplayable_formats. A DRM'd video reads as "will be refused", and the
    runner never downloads one. One yt-dlp calls DRM protected outright is a
    failed probe to it, remembered by the probe cache, but the run says so
    ("DRM protected", see sources.base.says_drm and Runner._probe_failed); only
    one flagged maybe-DRM reaches matcher.confirm's "DRM". On YouTube it mostly
    isn't noticed here either: see _DRM.
  * the answer is a warning at most. One private video is not a broken source.
  * the yt-dlp is the web image's, which never updates itself; the fetch loop's
    does, daily. So a failure here can be this copy being old, and the form
    says which version ran (Playability.ytdlp_version) before it suggests
    changing anything about the source.

Never raises. It runs in the series form's check child
(validate.check_child_main), where a raise would end the check with no verdict,
and that stops the save. A probe that falls over is an "unchecked" playback
line instead, which doesn't.
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass, field
from importlib import metadata
from typing import NamedTuple

from . import ytdlopts
from .matcher import names_series
# the runner's own floor, so "a clip" means the same thing here as it does when
# the runner rejects one. Imported despite the underscore rather than copied,
# so the two can't drift apart.
from .runner import DEFAULT_MIN_DURATION, _derive_floor
from .sources.base import (Candidate, Source, apply_probe, failure_reason, mask_address,
                           probe_or_reason, says_try_later)

log = logging.getLogger(__name__)


def _masked(text: str, source: Source, cand: Candidate | None = None) -> str:
    """What yt-dlp said, fit for the series form, a page with no login: the
    login withheld (ytdlopts.redact), then the video's address and the source's
    own masked where they appear (mask_address), since a listed entry's URL can
    carry a token and yt-dlp's "Unsupported URL: <url>" repeats the address."""
    text = ytdlopts.redact(text, source.ytdl_opts)
    for url in (getattr(cand, "url", None), getattr(source, "url", None)):
        if isinstance(url, str) and url:
            text = mask_address(text, url)
    return text

# The most probes one save makes, across every source on the form. Handed out
# in the order the runner checks the sources (web._validate_sources passes on
# what's left), and a source stops at its first video that plays, so a save
# where everything is fine costs one probe a source until these run out. Each
# is a full yt-dlp extraction, which is several requests to somebody else's
# servers, and on CuriosityStream a login as well.
PER_SAVE = 2

# Seconds any one connect or read may sit silent before yt-dlp gives up on it.
# The runner keeps yt-dlp's 20; somebody is waiting on this one. It comes with
# yt-dlp's retries turned off (sources.base.probe_or_reason), so a probe whose
# every read stalls is two of these on YouTube, about 20 seconds, whatever the
# player client: the watch page, and then the API request yt-dlp makes for the
# page's data when the page didn't come (yt-dlp's _download_initial_data, with
# extractor_retries 0), whose failure ends the probe before any player client
# is asked. Measured with yt-dlp 2026.08.19 through a proxy that never
# answers. It bounds silence, not the whole probe:
# DNS isn't covered, a server that trickles bytes never goes silent, and a
# format yt-dlp wants to test first (flagged "maybe DRM", or HLS on a YouTube
# video under two days old) is one more read. The probe has no clock of its
# own. The series form runs it inside a check-one child that is killed at the
# save's deadline (validate.CHECK_BUDGET), and that is its hard cap. See docs/save-checks.md.
SOCKET_TIMEOUT = 10

# How DRM shows up in a reason. iview and CuriosityStream say it outright: a
# fully DRM'd video has every format dropped and yt-dlp raises "This video is
# DRM protected". YouTube mostly doesn't. Its storyboard images carry no DRM
# flag, so they survive the drop, the format list isn't empty, and selection
# fails with "Requested format is not available" instead. That reads as won't
# play, not DRM, and the runner's probe can't tell the difference either.
_DRM = re.compile(r"\bDRM\b")

# yt-dlp's words for "this video", as opposed to "your settings": private,
# removed, age-gated, members-only, not out yet. A reason like these says
# nothing about a player client or a login, so the form doesn't offer one as
# the fix. Only the recovery wording depends on it, never whether it warns.
_ABOUT_THE_VIDEO = re.compile(
    r"private video|video unavailable|video is unavailable|been removed|"
    r"confirm your age|age-restricted|inappropriate for some users|"
    r"members-only|channel's members|premieres in|live event will begin",
    re.I,
)

# ...except a server that has been told to come back later. YouTube's wording
# starts "Video unavailable", which on its own is about a video, but what it
# goes on to say is that this server's session is rate-limited, and the fetch
# loop's requests come from the same one. Neither the video nor a setting is
# the problem, and waiting is the fix, so it's checked first. An HTTP 429 is
# the same answer from everywhere else (sources.base.says_try_later).

# the states that stop a save until somebody presses Save anyway. `partly` is
# not one of them: a dead video with a live one beside it is a dead video.
# Nor is `inconclusive`, which is one dead video and no probe left to try another.
_WARNS = frozenset({"unplayable", "drm", "no-login"})


class Failure(NamedTuple):
    """One probed video that didn't play."""

    title: str         # the listing's title, or the video id where it has none
    reason: str        # what yt-dlp said, one line, never a secret (ytdlopts.redact)
    drm: bool = False
    about_video: bool = False  # the reason is about this video, not the settings
    rate_limited: bool = False  # the reason is about this server: come back later


def _ytdlp_version() -> str | None:
    """The installed yt-dlp's version, read the way __main__._refresh_ytdlp
    reads it. In the web container that's the copy the image was built with."""
    try:
        return metadata.version("yt-dlp")
    except metadata.PackageNotFoundError:
        return None


@dataclass
class Playability:
    """What probing one or two of a source's videos found.

    state:
        plays       the first video probed played
        partly      one didn't, the next did: a dead video, not a dead source
        unplayable  none of those probed played, and yt-dlp said why
        drm         none played and at least one is DRM-protected, so the
                    runner will refuse episodes like it
        no-login    the source needs a login to play anything and has none
        inconclusive  the one video there was a probe left for failed for its
                    own reasons (private, age-gated...), where with both
                    probes the next would have been tried. Says nothing
                    about the source
        unchecked   the check itself fell over; `probed` says whether any
                    probe was made first
        skipped     this save's probes were used by the sources before it
    """

    state: str
    # the source type. The form words its fix by it: a player client for
    # YouTube, the Settings page for CuriosityStream
    source: str
    probed: int = 0                  # probes actually made
    # the YouTube client(s) the probes asked as, spelt the way the form's field
    # takes them, or None when yt-dlp chose. So the form doesn't tell somebody
    # to switch to android when they already have.
    player_client: str | None = None
    played: str | None = None        # plays/partly: the title that played
    failures: list[Failure] = field(default_factory=list)
    error: str | None = None         # unchecked only
    # the yt-dlp these probes ran, which in the web container is the image's
    # and never updates. None where the package can't say.
    ytdlp_version: str | None = field(default_factory=_ytdlp_version)

    @property
    def warns(self) -> bool:
        return self.state in _WARNS

    @property
    def about_videos(self) -> bool:
        """Every failure was about its own video (private, age-gated...)."""
        return bool(self.failures) and all(f.about_video for f in self.failures)

    @property
    def rate_limited(self) -> bool:
        """A probe was told this server is making too many requests, and no
        other failure is evidence against the settings: any others were about
        their own videos. A rate limit mustn't hide a settings failure any more
        than one private video may (about_videos), because the form then says
        to wait instead of naming the fix. Not all(), though: a private video
        beside a rate limit says nothing about the settings either, and
        waiting is still the advice."""
        return (any(f.rate_limited for f in self.failures)
                and all(f.rate_limited or f.about_video for f in self.failures))


def choose(listed: list[Candidate], scoped: bool, expect: str | None = None,
           min_duration: int | None = None, most: int = PER_SAVE) -> list[Candidate]:
    """The videos the runner would actually go for, best first.

    On a channel (not scoped to one show) where Sonarr's title is known, only
    videos whose titles name it: the same names_series predicate
    validate._mentions counts with. A second video from another show playing
    says nothing about this one, so they aren't used to make up the numbers
    either. Otherwise it's the listing's own order: newest first for iview and a
    channel's /videos; for CuriosityStream, episode number when a season is
    set, otherwise media id.

    Never a premiere that hasn't aired while anything else is listed: nobody
    can play one yet, and a channel's /videos lists its scheduled ones first.

    Never a clip while anything longer is listed: a free trailer playing fine
    says nothing about the episodes behind it. The floor is picked in
    runner._duration_floor's order: the series' min_duration, then what this
    listing implies, then the runner's default. The runner takes the highest
    implied floor across all of a series' sources; this sees one source at a
    time, so it uses that source's. It's implied by the whole listing, as the
    runner's is, not by the videos left after the name filter.

    One candidate per video. 10 lists a half-hour of segments as a candidate
    for each, all at the half-hour's address, and two probes of one video say
    only what one does: its own failure would read as the source's.
    """
    pool = list(listed)
    if expect and not scoped:
        pool = [c for c in pool if c.title and names_series(c.title, expect)] or pool
    pool = [c for c in pool if not c.upcoming] or pool
    floor = min_duration if min_duration is not None else (_derive_floor(listed) or DEFAULT_MIN_DURATION)
    pool = [c for c in pool if c.duration is None or c.duration >= floor] or pool
    seen: set[str] = set()
    pool = [c for c in pool if not (c.url in seen or seen.add(c.url))]
    return pool[:most]


def spot_check(source: Source, listed: list[Candidate], expect: str | None = None,
               probes: int = PER_SAVE, min_duration: int | None = None) -> Playability | None:
    """Probe up to `probes` of the listed videos, stopping at the first that plays.

    `listed` is what the source's own validate() listed, so nothing is listed
    twice. None means there was nothing to probe.
    """
    # every probe made, counted before it's made. A check that falls over part
    # way still reports them, because the save's budget (PER_SAVE) is only as
    # good as this count: reporting 0 would hand the next source a fresh two.
    made: list[str] = []
    try:
        return _check(source, listed, expect, probes, min_duration, made)
    except Exception as exc:  # noqa: BLE001 — a check that falls over is a verdict, not a 500
        error = _masked(str(exc) or type(exc).__name__, source)
        log.warning("checking whether %s plays: %s", source.name, error)
        return Playability(state="unchecked", source=source.name, probed=len(made), error=error)


def _check(source: Source, listed: list[Candidate], expect: str | None,
           probes: int, min_duration: int | None, made: list[str]) -> Playability | None:
    if source.NETRC_SERVICE and not source.ytdl_opts.get("username"):
        return Playability(state="no-login", source=source.name)
    chosen = choose(listed, source.scoped_to_one_show, expect, min_duration)
    if not chosen:
        return None
    if probes <= 0:
        return Playability(state="skipped", source=source.name)

    client = _player_client(source.ytdl_opts)
    failures: list[Failure] = []
    for cand in chosen[:probes]:
        title = cand.title or cand.id
        made.append(cand.url)
        try:
            info, reason = probe_or_reason(cand.url, source.ytdl_opts, timeout=SOCKET_TIMEOUT)
            # the listing's candidates are throwaway here, so folding the probe
            # into one costs nothing, and has_drm is then exactly what
            # matcher.confirm refuses. A fully DRM'd video never gets this far:
            # yt-dlp drops its formats and raises "This video is DRM protected".
            # Folded inside the try: an answer that can't be read (a release
            # date that isn't one) is this video's failure, as it would be the
            # runner's, not the whole check's.
            drm = info is not None and apply_probe(cand, info).has_drm
        except Exception as exc:  # noqa: BLE001
            # yt-dlp turns its own ExtractorError into a DownloadError and
            # re-raises anything else, so an extractor bug arrives raw. A format
            # selector it can't parse raises SyntaxError from YoutubeDL() before
            # any video is looked at. Either way this video didn't play under
            # these settings, and the next one still gets its turn.
            info, drm = None, False
            reason = failure_reason(exc, cand.url, source.ytdl_opts)
            log.warning("could not probe %s: %s", mask_address(cand.url, cand.url),
                        _masked(reason, source, cand))
        if info is None:
            reason = _masked(reason or "yt-dlp returned nothing for it", source, cand)
            try_later = says_try_later(reason)
            failures.append(Failure(title, reason, drm=bool(_DRM.search(reason)), rate_limited=try_later,
                                    about_video=not try_later and bool(_ABOUT_THE_VIDEO.search(reason))))
            continue
        if drm:
            failures.append(Failure(title, "yt-dlp marked it DRM-protected", drm=True))
            continue
        return Playability(state="partly" if failures else "plays", source=source.name,
                           probed=len(made), player_client=client,
                           played=title, failures=failures)

    if probes < len(chosen) and all(f.about_video for f in failures):
        # the save's probes ran out one video in, and that video failed for
        # reasons of its own. With both, the next would have been tried, and
        # it playing would make this "partly", which doesn't warn.
        return Playability(state="inconclusive", source=source.name, probed=len(made),
                           player_client=client, failures=failures)
    return Playability(state="drm" if any(f.drm for f in failures) else "unplayable",
                       source=source.name, probed=len(made), player_client=client,
                       failures=failures)


def _player_client(opts: dict) -> str | None:
    """ytdlopts.resolve() in reverse, for the one key the form's advice needs."""
    return ytdlopts.player_client(opts)
