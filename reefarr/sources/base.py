"""Shared source machinery. Everything here is a thin coat of paint over yt-dlp."""

from __future__ import annotations

import datetime as dt
import logging
import os
import re
import traceback
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, NamedTuple
from urllib.parse import unquote, urlsplit

from yt_dlp import YoutubeDL
from yt_dlp.utils import DownloadError

from .. import statefile, ytdlopts
from ..addresses import ADDRESS

if TYPE_CHECKING:
    from ..playability import Playability

log = logging.getLogger(__name__)


class _Hush:
    """yt-dlp writes errors straight to stderr unless you hand it a logger.

    We already report failures ourselves, so a private video inside a playlist
    shouldn't dump a wall of cookie advice into the run output.
    """

    def debug(self, msg):
        log.debug(msg)

    info = debug

    def warning(self, msg):
        log.debug("yt-dlp: %s", msg)

    def error(self, msg):
        log.debug("yt-dlp: %s", msg)


_QUIET = {
    "quiet": True,
    "no_warnings": True,
    "noprogress": True,
    "skip_download": True,
    "logger": _Hush(),
}


@dataclass
class Candidate:
    """One thing a source thinks might be an episode. Cheap until resolved."""

    source: str
    id: str
    url: str
    title: str | None = None
    air_date: dt.date | None = None
    episode_hint: int | None = None  # episode number the source ID leaks, if any
    # (season, episode) this source states outright, where it can. Different in
    # kind to episode_hint, which is a number inferred from an ID scheme that
    # never says which season it means — this one does, so it needs none of the
    # guesswork in matcher._hint_season_ok. See matcher.numbering_match.
    numbering: tuple[int, int] | None = None
    # True when air_date IS the broadcast date (iview's upload_date has always
    # matched Sonarr exactly); False when it's merely inferred from an upload
    # timestamp (YouTube), which can trail the broadcast by a day or two.
    date_authoritative: bool = False
    duration: int | None = None
    height: int | None = None
    vcodec: str | None = None
    acodec: str | None = None
    has_drm: bool = False
    # a scheduled premiere or stream that hasn't started, which a listing
    # carries like any other video and nobody can play yet. Read by the add
    # form's playback check (playability.choose) and by the runner, which never
    # probes one: a probe can only fail, and a failure is remembered for
    # probe_retry_days (see Runner._waiting). While it is set the video waits,
    # so a listing that keeps saying it keeps the video waiting; cataloguecache
    # only takes back a real True.
    upcoming: bool = False
    # which story of a two-story half-hour this candidate is, 1 or 2, where its
    # download is to keep only that story (halves.keep_half). Set by a 10 source
    # with `split_at_break: true`, on a half-hour whose title names exactly two
    # stories, and nowhere else: None, the default, downloads the video whole.
    # Carried through the listing cache and the download queue as it is.
    half: int | None = None
    resolved: bool = False
    info: dict = field(default_factory=dict, repr=False)
    # the resolved yt-dlp options of the source this came from, carried on the
    # candidate rather than looked up from the source later. A match made in
    # pass 1 can come from any source in the series' list, and by the time the
    # runner probes or downloads it, all it has is a URL — see runner._fulfil.
    ytdl_opts: dict = field(default_factory=dict, repr=False)
    # the same source's own `yt_dlp:` block, in config.yml's stored shape
    # (ytdlopts.clean), stamped beside ytdl_opts by runner._plan. ytdl_opts is
    # resolved and carries a paid source's login, so it can never be written
    # anywhere; this can, and ytdlopts.resolve turns it back into options. Left
    # out of cataloguecache's allowlist on purpose, like ytdl_opts: it is
    # stamped after a listing, not part of one. The Runner reads it to build
    # a download queue Offer, which by construction has no field for ytdl_opts.
    ytdl_stored: dict = field(default_factory=dict, repr=False)
    # what yt-dlp said the last time a probe of this video failed (Source.resolve
    # sets it), one tidied line from failure_reason. Never listed, never cached
    # with the candidate: Runner._plan carries it to the probe cache, which is
    # the memory that outlives the run. See says_drm for what reads it.
    probe_failure: str | None = None

    def __str__(self) -> str:
        bits = [self.source, self.id]
        if self.air_date:
            bits.append(self.air_date.isoformat())
        if self.title:
            bits.append(self.title[:50])
        return " | ".join(bits)


@dataclass
class Verdict:
    """Whether a source points at something real, in terms a form can show.

    `ok` is the only thing that gates a save. `usable` is narrower and is a
    warning, not a veto: junior-vets is a real iview show whose catch-up window
    has closed, so the slug is correct and there is simply nothing behind it
    today — refusing to save that would be wrong, and saying nothing about it is
    how a series sits at 0/20 for a week without anyone knowing why.

    `titles` is the part that earns its keep. A channel can list six hundred
    videos and carry none of the show you meant — the only way a human spots
    that in one glance is by being shown what the listing actually contains.
    It holds every title the check fetched, not a sample, so a caller can ask
    questions of the whole listing (see validate.check_source's `expect`).
    """

    ok: bool
    usable: bool
    summary: str
    titles: list[str] = field(default_factory=list)
    counted: int = 0
    truncated: bool = False
    # how many of `titles` mention the series this source was added for, when
    # the caller said which series that is. None means nobody asked — and also
    # None for a source whose address already names one show, where the question
    # is meaningless. See Source.scoped_to_one_show.
    mentions: int | None = None
    # what the *source* calls the show behind this address, where the address
    # names one. iview's slug and CuriosityStream's series id both resolve to a
    # title, and comparing that to Sonarr's is a far better check than anything
    # the episode titles could support.
    show_title: str | None = None
    # does show_title agree with the series this was added for? None means
    # nobody asked, or there was nothing to ask about.
    show_matches: bool | None = None
    # what probing one or two of the listed videos found, when the caller asked
    # (see playability.py). None means nobody asked, or there was no usable
    # listing to probe.
    playability: Playability | None = None
    # True on a row the series form made itself because the source's check gave
    # no verdict (validate._unstarted and _unanswered), which says nothing about
    # the address, and the form words what it says under the rows by it. No
    # validate() sets it, and a check child's answer can't carry it:
    # validate._carried leaves it out and _verdict_from never reads it.
    unanswered: bool = False
    # the catalogue_limit the fetch loop reads this source at, set by the series
    # form only where its check read less of the listing than that
    # (validate.CHECK_DEPTH), so a row cut short there says how far it read of
    # how far the loop reads. Like `unanswered`, no validate() sets it and a
    # check child's answer can't carry it.
    runs_with: int | None = None

    @property
    def samples(self) -> list[str]:
        return self.titles[:8]


def _upload_date(info: dict) -> dt.date | None:
    raw = info.get("upload_date") or info.get("release_date")
    if not raw or len(str(raw)) != 8:
        return None
    return dt.datetime.strptime(str(raw), "%Y%m%d").date()


def flat_entries(url: str, limit: int | None = None, extra: dict | None = None) -> list[dict]:
    """List a playlist/channel/show without touching each video. Fast and rude."""
    opts = ytdlopts.merge(dict(_QUIET, extract_flat=True), extra)
    if limit:
        opts["playlistend"] = limit
    with YoutubeDL(opts) as ydl:
        try:
            info = ydl.extract_info(url, download=False)
        except DownloadError as exc:
            # the fetch loop's line, and the series form's check child's, whose
            # stderr is the web container's log. A source's address can carry a
            # login in front of its host or a token in its query, and yt-dlp's
            # text repeats it, so both are masked as probe_or_reason's are
            log.warning("could not list %s: %s", mask_address(url, url),
                        ytdlopts.redact(mask_address(str(exc), url), opts))
            return []
    return [e for e in (info or {}).get("entries") or [] if e]


MASK = "<hidden>"


def _generic_id(url: str) -> str:
    """The "video id" yt-dlp's generic extractor puts in front of an error.

    It is not the address: it is what is left after the last "/" of the whole
    string, query and fragment included, with the text after the last "." cut
    off and the percent-escapes decoded. That is why a token is not always a
    substring of the query it came from: a JWT loses its signature to the dot,
    "%2F" and "%3D" come back as "/" and "=", and a "/" inside the query moves
    the start of the id into the query. Same derivation as the extractor's
    (`_generic_id` in yt_dlp/extractor/common.py), which this has to track.
    """
    return unquote(os.path.splitext(url.rstrip("/").split("/")[-1])[0])


def mask_address(text: str, url: str) -> str:
    """`text` with the parts of `url` that can carry a secret replaced by a
    marker: its `user:pass@`, its query and its fragment. Scheme, host and path
    stay, which is what tells the operator which address it was.

    For a log line about a pasted address, and for the text yt-dlp said about
    it: yt-dlp's error reads "[generic] <id>: ...", where the id is derived
    from the address (see _generic_id) and holds a token whole, decoded or cut
    short, once per player client. So the address's own parts are looked for
    where a delimiter puts them ("?" + the query, "#" + the fragment, the
    userinfo before its "@"), and the id is looked for where yt-dlp puts it,
    after the extractor's tag. Nothing is replaced anywhere else, which is what
    keeps a one-character query from eating the host. One pass, so a marker is
    never itself replaced. Call it on the address itself for the address's own
    line. Text that isn't an address at all has nothing to mask and comes back
    as it was.
    """
    try:
        parts = urlsplit(url)
    except ValueError:
        return text
    # matched text -> what replaces it, and the pattern that finds it
    swaps: dict[str, str] = {}
    userinfo = parts.netloc.rpartition("@")[0]
    if userinfo:
        swaps[userinfo + "@"] = MASK + "@"
    for delim, value in (("?", parts.query), ("#", parts.fragment)):
        if value:
            swaps[delim + value] = delim + MASK
    patterns = {k: re.escape(k) for k in swaps}
    ident = _generic_id(url)
    if ident and ident not in swaps and (parts.query or parts.fragment):
        # an id that starts inside the query (a "/" in it) is all query, and
        # one that starts before it keeps what precedes the "?" or the "#"
        delim = min((i for i in (url.find("?"), url.find("#")) if i >= 0), default=len(url))
        cut = min((i for i in (ident.find("?"), ident.find("#")) if i >= 0), default=None)
        if url.rstrip("/").rfind("/") > delim:
            swaps[ident] = MASK
        elif cut is not None:
            swaps[ident] = ident[: cut + 1] + MASK
        if ident in swaps:
            # only where yt-dlp puts one, "[generic] <id>:". An id can be a single
            # character, and it is not for replacing in the rest of the line
            patterns[ident] = r"(?<=\] )" + re.escape(ident) + "(?=:)"
    if not swaps:
        return text
    found = "|".join(patterns[k] for k in sorted(swaps, key=len, reverse=True))
    return re.sub(found, lambda m: swaps[m.group(0)], text)


def masked_traceback(exc: BaseException, url: str) -> str:
    """The traceback of `exc` as text, with mask_address applied. The last line
    of one is the exception's own text, and yt-dlp's repeats the address."""
    return mask_address("".join(traceback.format_exception(exc)), url).rstrip()


# An HLS key line that is DRM: any method but HLS's own AES-128 (or NONE), so
# SAMPLE-AES and SAMPLE-AES-CTR; any KEYFORMAT but "identity", which is how a
# playlist names Widevine, FairPlay or PlayReady; or a FairPlay key's skd:
# address with no key format at all. And Adobe Access's own tag. AES-128 with no
# key format is encryption whose key the playlist hands to any player, which is
# not DRM and which yt-dlp downloads itself.
#
# An attribute is read where an attribute starts, at the start of the list or
# after a comma, so a "method=" in a key's address isn't one; a value may be
# quoted and have spaces before the comma; and a line may end in "\r", as a
# playlist served with CRLF endings does, which re.M's "$" alone doesn't allow.
_DRM_KEY = re.compile(
    r"^[ \t]*#EXT-X-(?:SESSION-)?KEY:(?=(?:[^\r\n]*?,)?[ \t]*(?:"
    r"METHOD=(?!\"?(?:NONE|AES-128)\"?[ \t]*(?:,|\r?$))"
    r"|KEYFORMAT=(?!\"?identity\"?[ \t]*(?:,|\r?$))"
    r"|URI=\"?skd:))"
    r"|^[ \t]*#EXT-X-FAXS-CM:",
    re.I | re.M,
)


def declares_drm(info: dict) -> bool:
    """Does a format's own playlist, as the probe fetched it, carry a DRM key?

    yt-dlp marks a video DRM'd from what its master playlist says, and a stream
    whose keys are only in its media playlists reads as not. 10's are: its
    extractor fetches each media playlist and hands it on as the format's
    `hls_media_playlist_data`, and a DRM'd one would go to ffmpeg rather than
    be refused. So where a format carries its playlist, its key lines are read
    here, and any DRM key in any format marks the whole video, which
    matcher.confirm then refuses ("DRM") like any other. Formats without one
    are yt-dlp's to judge, as they always were.
    """
    formats = info.get("formats")
    for fmt in formats if isinstance(formats, list) else [info]:
        doc = fmt.get("hls_media_playlist_data") if isinstance(fmt, dict) else None
        if isinstance(doc, str) and _DRM_KEY.search(doc):
            return True
    return False


class AdBreaks(NamedTuple):
    """Where a stream's ad breaks were, as seconds into the programme, and how
    long the programme is. Both are sums of the playlist's own segment lengths,
    so they are positions in the file a download of it makes."""

    at: tuple[float, ...]
    length: float


# A segment's length, "#EXTINF:6.006," or "#EXTINF:6,title". Digits only, so
# nothing a playlist says reads as NaN, an infinity or a sign
_EXTINF = re.compile(r"#EXTINF:[ \t]*([0-9]{1,6}(?:\.[0-9]{1,9})?)[ \t]*(?:,|$)", re.I)
# The tag alone, and not #EXT-X-DISCONTINUITY-SEQUENCE, which numbers them
_DISCONTINUITY = re.compile(r"#EXT-X-DISCONTINUITY[ \t]*", re.I)


def playlist_breaks(doc: str) -> AdBreaks | None:
    """The ad breaks inside one media playlist, or None where it lists no
    segment it can read.

    10's streams are stitched by Google DAI, and yt-dlp's 10play extractor takes
    the ad segments out of each media playlist before it hands it on
    (TenPlayIE._filter_ads_from_m3u8 drops each one's address and the #EXTINF
    before it). What it leaves are the #EXT-X-DISCONTINUITY tags either side of
    each ad pod, with no segment between them. So a run of those tags, with no
    segment in it, is where an ad break was, and the programme's own segments
    before it say how far in that is. Measured on 2026-11-04 over all 60 of The
    Loud House's half-hours: every break sits on a 6-second segment boundary,
    which is a keyframe, so a stream copy can cut there without re-encoding.

    A run before the first segment is a pre-roll and one after the last a
    post-roll; neither is inside the programme, and neither is listed. A
    segment with no #EXTINF in front of it is a playlist this can't measure,
    and that is None, not a guess.
    """
    breaks: list[float] = []
    position = 0.0
    length: float | None = None
    pending = False
    segments = 0
    for raw in doc.splitlines():
        line = raw.strip()
        if not line:
            continue
        if line.startswith("#"):
            extinf = _EXTINF.match(line)
            if extinf:
                length = float(extinf.group(1))
            elif _DISCONTINUITY.fullmatch(line):
                pending = True
            continue
        # a segment's address
        if length is None:
            return None
        if pending and segments:
            breaks.append(round(position, 3))
        pending = False
        position += length
        length = None
        segments += 1
    if not segments:
        return None
    return AdBreaks(at=tuple(breaks), length=round(position, 3))


def ad_breaks(info: dict) -> AdBreaks | None:
    """The ad breaks of the stream a probe or a download chose, from its media
    playlist, or None where it carries none (anything but 10, today).

    Read where declares_drm reads the key lines, and from the same field. The
    format yt-dlp chose comes first: extract_info copies its fields onto the
    video's own (YoutubeDL.process_video_result), the playlist included. Where
    that isn't there, the first format that has one: a master playlist's
    renditions are cut at the same boundaries, which is what lets a player
    switch between them, so any of them says where the breaks are.
    """
    if not isinstance(info, dict):
        return None
    formats = info.get("formats")
    for fmt in [info, *(formats if isinstance(formats, list) else [])]:
        doc = fmt.get("hls_media_playlist_data") if isinstance(fmt, dict) else None
        if isinstance(doc, str):
            found = playlist_breaks(doc)
            if found is not None:
                return found
    return None


def probe_or_reason(url: str, extra: dict | None = None,
                    timeout: float | None = None) -> tuple[dict | None, str | None]:
    """Full metadata for one video, or what yt-dlp said when it refused.
    This is the request that costs something.

    `extra` is the source's own yt-dlp options. It matters here as much as it
    does at download time: a client that is served no formats doesn't return a
    thin probe result, it raises, so without this a source needing
    `player_client: android` would have every candidate recorded as a permanent
    probe failure and never reach the download that would have worked.

    The one place a probe's options are put together, so a caller that wants
    the reason (the add form, see playability.py) is still probing exactly the
    way the runner does. `timeout` is for a caller somebody is waiting on:
    yt-dlp's socket_timeout, and none of its retries. The runner passes none
    and keeps yt-dlp's defaults for both.

    Only DownloadError is caught: anything else yt-dlp raises comes out of here.
    """
    opts = ytdlopts.merge(dict(_QUIET), extra)
    if timeout is not None:
        # last, so nothing a source's options carry can lift them. yt-dlp
        # tries a YouTube watch page and each player client's API call four
        # times, so with its retries one stalled connection is a dozen
        # timeouts a probe. A read that times out is this probe's answer.
        # `retries` and `fragment_retries` cover the few seconds of a format
        # yt-dlp may test-download before choosing it.
        opts.update(socket_timeout=timeout, extractor_retries=0, retries=0, fragment_retries=0)
    with YoutubeDL(opts) as ydl:
        try:
            info = ydl.extract_info(url, download=False)
            if isinstance(info, dict) and declares_drm(info):
                info["has_drm"] = True
            return info, None
        except DownloadError as exc:
            # redacted, though yt-dlp has no reason to repeat a login: this
            # dict can carry one (CuriosityStream's), and nothing logs a secret.
            # This is the runner's log line too. A pasted address can carry a
            # token in its query or a login in front of its host, so the
            # address and yt-dlp's text about it are masked together.
            log.warning("could not probe %s: %s", mask_address(url, url),
                        ytdlopts.redact(mask_address(str(exc), url), opts))
            return None, failure_reason(exc, url, opts)


# yt-dlp dresses an error for a terminal: a colour code, "ERROR: ", the
# extractor in brackets and the video id, then the message, then — for anything
# it didn't expect — the cause and a plea to file a bug. A form wants the message.
_TERMINAL = re.compile(r"\x1b\[[0-9;]*m")
_ERROR_PREFIX = re.compile(r"^ERROR:\s*")
_EXTRACTOR_TAG = re.compile(r"^\[[^\]]+\]\s*")
_VIDEO_ID = re.compile(r"^([\w-]+):\s+")
_TAIL = re.compile(r"\s*\(caused by .*$|[;.]?\s*please report this issue on .*$", re.I | re.S)
# and it ends a message with advice for its own command line: "Use --cookies...",
# "Use --list-formats...", "It is recommended to use `-t sleep`...", "See
# https://github.com/yt-dlp/..." or "For more information, refer to
# https://github.com/yt-dlp/...". Nobody can act on that from a form whose
# options are a closed vocabulary (ytdlopts.KEYS), and it would crowd out the
# form's own recovery line, so it goes. It always comes last, so everything
# from the first such sentence on is cut.
_ADVICE = re.compile(
    r"(?<=[.!?])\s+(?:Use --?\w|It is recommended to use\s+`-"
    r"|(?:Also see|See|For more information, refer to)\s+https?://github\.com/yt-dlp/).*$",
    re.S,
)

# How yt-dlp says a whole video is DRM protected: an extractor that finds every
# format encrypted calls report_drm, which raises "This video is DRM protected".
# iview and CuriosityStream are the two this program meets. Narrower than
# playability._DRM (any \bDRM\b), on purpose: that one only colours a warning on
# the add form, and this one decides what the run tells the operator a video
# was. An ordinary failure that mentions the word in passing ("Requested format
# is not available; ... DRM ..." or a site's own error page) is still a failed
# probe, and it must not read as a video that was refused for being encrypted.
#
# Anchored on the whole sentence yt-dlp raises, not on "DRM protected" alone,
# because that tail turns up in errors that say something else. polsatgo raises
# "This video is either unavailable in your region or is DRM protected", which is
# a geo-block that might be DRM and reads as a certain one if only the tail is
# looked for. KnownDRMIE ends "...unless you have evidence that the video is not
# DRM protected", a negation. "This video is probably DRM protected" (radiocanada's
# warning) is a guess, and the guess is not a refusal. None of those has "This
# video is DRM protected" in it; report_drm's, and YoutubeDL's own when every
# format is dropped for it, do.
_DRM_PROTECTED = re.compile(r"\bThis video is DRM[- ]protected\b", re.I)


# A server telling this one to come back later, which is about neither the video
# nor a setting. YouTube says "try again later" and "rate-limited"; most other
# sites answer HTTP 429 and yt-dlp passes it on as "HTTP Error 429: Too Many
# Requests". CuriosityStream did on 2026-10-10, to every request for a while,
# and the probe that got it marked Destination Moon S01E05 dead for a week.
_TRY_LATER = re.compile(r"try again later|rate-limited|\bHTTP Error 429\b|\bToo Many Requests\b",
                        re.I)


def says_try_later(reason: object) -> bool:
    """Was yt-dlp told to come back later, rather than anything about the video?
    Anything that is not text is not a yes, as for says_drm."""
    return isinstance(reason, str) and bool(_TRY_LATER.search(reason))


def says_drm(reason: object) -> bool:
    """Did yt-dlp refuse this probe because the video is DRM protected?

    Only about what to *say*. Whether a failed probe is kept, retried or
    matched again never reads this: a DRM'd video fails its probe like any other
    and is negative-cached like any other, and nothing anywhere sets
    allow_unplayable_formats. Anything that is not text (the reason came off a
    hand-editable file) is not a yes.
    """
    return isinstance(reason, str) and bool(_DRM_PROTECTED.search(reason))


# How YouTube says "I answered, and there is nothing in it you can use", which is
# the family that a different player client can change. Measured on a channel of
# older uploads: the default client got "This video is not available", web,
# web_safari, web_embedded, ios and mweb got "Requested format is not available"
# (reachable, but carrying no format the selector takes), tv got "The page needs
# to be reloaded", and android got the real title, duration and formats. Nothing
# in any of those is about the video, so nothing in them says where to look, and
# this is what lets a row say it.
#
# Fixed phrases, not a pattern over free text, for two reasons. The cache keeps
# the phrase and only the phrase (probecache.record_failure), so it has to be
# something a hand-edited file can't stretch. And "not available" is also how a
# geo-block starts ("This video is not available in your country", "...from your
# location"), which a client can do nothing about, so that one is left out.
_UNUSABLE = re.compile(
    r"Requested format is not available|The page needs to be reloaded|No video formats found"
    r"|This video is not available(?!\s+(?:in|from)\b)",
    re.I,
)


def unusable_phrase(reason: object) -> str | None:
    """The "nothing usable came back" phrase in a probe's reason, or None.

    Only about what to *say*, like says_drm: whether a failure is kept, retried
    or matched again never reads this. Returns the matched phrase and not the
    reason, so what a caller stores or shows is bounded by the pattern above
    however much else the reason held. Not text is None.
    """
    match = _UNUSABLE.search(reason) if isinstance(reason, str) else None
    return match.group(0) if match else None


# A row is short. yt-dlp's own reasons are already cut to statefile.REASON_CHARS,
# which is for a form with room to wrap; the run's rows and the notification built
# from them are not.
_MAX_SAID = 120


def said_on_a_row(reason: object, opts: dict | None = None) -> str | None:
    """What yt-dlp said, made fit to sit on a run's row, or None if it said nothing.

    failure_reason has already put it on one line, tidied it and withheld a
    stored login. A row is shown further than a form is (the run log, /progress,
    the tracked-series page and a notification), and a yt-dlp error can quote the
    address it asked and, in odd cases, the source's cookie file or its proxy. So
    an address is masked wherever it appears, the two option values that can name
    one are masked where they appear as bare text, and the whole is cut short.
    Masked before it is cut, so a cut never leaves half of an address showing.
    """
    if not isinstance(reason, str):
        return None
    text = " ".join(reason.split())
    for key in ("cookiefile", "proxy"):
        value = (opts or {}).get(key)
        if isinstance(value, str) and value:
            text = text.replace(value, "<hidden>")
    text = ADDRESS.sub("<url>", text)
    if not text:
        return None
    return text if len(text) <= _MAX_SAID else text[:_MAX_SAID].rstrip() + "…"


def failure_reason(exc: BaseException, url: str | None = None, opts: dict | None = None) -> str:
    """What went wrong with one probe, as one line a form can show.

    yt-dlp's own ExtractorError carries the bare message as `orig_msg`, and it
    is found in two places. The DownloadError is raised while yt-dlp is handling
    the ExtractorError, so that is its __context__. Its `exc_info` is not
    always the same thing: an ExtractorError raised because of a timeout keeps
    the timeout's exc_info, and the DownloadError copies that. A network
    failure is the commonest case, so __context__ goes first.

    Anything else gets its text undressed. The video id comes off only when it
    is in the URL that was probed: "[generic] Error: ..." has no id, and there
    "Error:" is part of the message.

    `opts` is what the probe ran under, whose login must never be shown: see
    ytdlopts.redact. It's checked against everything yt-dlp said, before the
    text is tidied, because a secret that goes through the tidying comes out
    altered but readable.

    Never raises. It runs on every failed probe, the runner's included, so it
    must never be the reason a probe falls over: anything odd about the
    exception gets its plain text instead.
    """
    try:
        text = _undressed(exc, url)
    except Exception:  # noqa: BLE001
        text = str(exc)
    # one line: some messages carry a caret diagram under the thing they refuse
    text = " ".join(text.split()) or type(exc).__name__
    # cut as everything it passes through on its way to a page cuts it, so none
    # of them cuts it again
    text = statefile.cut(text, statefile.REASON_CHARS)
    return ytdlopts.redact(text, opts, *_said(exc))


def _said(exc: BaseException) -> list[str]:
    """Every text yt-dlp put on this exception, untidied, for redact() to check."""
    said = [str(exc)]
    try:
        for inner in (exc.__context__, (getattr(exc, "exc_info", None) or (None, None))[1]):
            if inner is not None:
                said += [str(inner), str(getattr(inner, "orig_msg", None) or "")]
    except Exception:  # noqa: BLE001 — the same odd shapes _undressed has to survive
        pass
    return said


def _undressed(exc: BaseException, url: str | None) -> str:
    text = None
    if isinstance(exc, DownloadError):
        for inner in (exc.__context__, (getattr(exc, "exc_info", None) or (None, None))[1]):
            text = getattr(inner, "orig_msg", None)
            if text:
                break
    if not text:
        text = _ERROR_PREFIX.sub("", _TERMINAL.sub("", str(exc)).strip())
        tag = _EXTRACTOR_TAG.match(text)
        if tag:
            text = text[tag.end():]
            vid = _VIDEO_ID.match(text)
            if vid and url and vid.group(1) in url:
                text = text[vid.end():]
    return _ADVICE.sub("", _TAIL.sub("", str(text)))


def apply_probe(cand: Candidate, info: dict) -> Candidate:
    """Fold a probe result back into the candidate."""
    cand.info = info
    cand.resolved = True
    cand.air_date = cand.air_date or _upload_date(info)
    cand.duration = info.get("duration")
    cand.height = info.get("height")
    cand.vcodec = info.get("vcodec")
    cand.acodec = info.get("acodec")
    cand.has_drm = bool(info.get("has_drm"))
    return cand


class Source:
    """A place episodes come from. Two methods, one job."""

    name = "source"
    # set by sources.build() from the source's `yt_dlp:` block. A class-level
    # default so a Source constructed directly (tests, validate.check_source)
    # still has one.
    ytdl_opts: dict = {}
    # the service name in credentials.py, for a source that needs a login.
    # None means this source is free to read, which is most of them.
    NETRC_SERVICE: str | None = None
    # the addresses yt-dlp's extractor for this source takes, where the source
    # says (a compiled pattern, matched from the start as yt-dlp matches its
    # _VALID_URL). The download child gives the login only to an address it
    # matches (fetchone._foreign_address). None is the host test alone.
    LOGIN_URL: re.Pattern | None = None
    # yt-dlp's name for that extractor (its IE_NAME), for a type with a login: with the login goes
    # yt-dlp's allowed_extractors holding this alone (sources.locked)
    EXTRACTOR: str | None = None
    # Does this source's address name one show, or a place shows live?
    #
    # This is the difference between iview and YouTube, and getting it wrong
    # made the add form tell a lie. An iview slug *is* a show, so the listing is
    # that show's episodes and their titles are episode titles — "The Orphan",
    # "Island of Giants". Counting how many of those mention "Walking With
    # Dinosaurs" answers a question nobody asked and gets zero, which read on
    # screen as a warning about a source that was completely correct.
    #
    # A YouTube channel is the opposite: it carries nine shows, the listing
    # mixes them, and whether a title names the series is the only thing that
    # can tell them apart. So that check belongs there and only there.
    #
    # For a scoped source the useful check is the show title the address
    # resolves to, which is what Verdict.show_title carries.
    scoped_to_one_show: bool = False

    # The option that says *where* this source points: "show" for an iview
    # slug, "series" for a CuriosityStream collection, "url" for anything
    # addressed by one.
    #
    # Three things have to agree about this — the add form parsing a row,
    # the edit form prefilling one, and the scan writing a `sources:` entry for a
    # show it just added — so it is stated on the class rather than as a
    # mapping each of them keeps its own copy of.
    address: str = "url"

    # Whether an entry for this source takes a `season:` — a number the config
    # states because the listing can't. The scan reads one off a CuriosityStream
    # collection's "(Season N)" title and writes it; this is what stops it
    # writing one anywhere else. iview and YouTube swallow unknown options
    # (**_ignored), so without it a stray season would be a line of config.yml
    # that silently does nothing. The series form reads it too
    # (web._parse_source), so a Season typed against any other type is dropped
    # rather than written.
    takes_season: bool = False

    # Whether this source's titles carry decoration to take off: the one type
    # whose listing mixes shows, so the one with a Title strip (and a
    # title_regex in config.yml) to tidy them. The series form shows those
    # fields on a source of this kind and drops them from any other
    # (web._parse_source).
    tidies_titles: bool = False

    # What the series form calls this type and says about its address, which is
    # all the reader sees of it there: `name` stays the config.yml spelling.
    display_name: str = ""
    address_hint: str = ""
    address_example: str = ""

    # How many entries the last enumerate() was handed before it left any out, where
    # that differs from what it returned: YouTube drops a channel search's playlists
    # and placeholder rows after yt-dlp's playlistend has cut the listing, so a cut
    # listing can come back shorter than its catalogue_limit. None: what it returned.
    listed_raw: int | None = None

    # Why the last enumerate() came back empty, in a few words for a row, where what it
    # got couldn't be read rather than held nothing. "" where it was read. The runner
    # reports the series' episodes as failed then, and not as "no source has it": nobody
    # looked.
    unread: str = ""

    def enumerate(self, limit: int) -> list[Candidate]:
        raise NotImplementedError

    def validate(self, limit: int) -> Verdict:
        """Does this source list anything? Overridable when a source can say more.

        The default is the only test that is true for every source: ask it for a
        listing and see what turns up. It costs one listing call, which is the
        same thing the next run would do anyway.
        """
        candidates = self.enumerate(limit)
        if not candidates:
            return Verdict(
                ok=False,
                usable=False,
                summary=f"{self.name}: listed nothing — check the URL points at a video listing",
            )
        return Verdict(
            ok=True,
            usable=True,
            summary=f"{self.name}: listed {len(candidates)} video(s)",
            titles=[c.title for c in candidates if c.title],
            counted=len(candidates),
            truncated=len(candidates) >= limit,
        )

    def resolve(self, cand: Candidate) -> Candidate | None:
        info, reason = probe_or_reason(cand.url, self.ytdl_opts)
        if info is None:
            # what yt-dlp said, left on the candidate for the caller that
            # records the failure (Runner._plan's pass 2). The return value is
            # the whole contract of resolve() and every fake source in the
            # tests implements just that, so the reason rides beside it.
            cand.probe_failure = reason
            return None
        return apply_probe(cand, info)
