"""10 (10.com.au, once 10play).

Network 10's catch-up service. Free with an account, and the account is the
point: playback answers 403 to anybody not logged in. Two halves, the same as
CuriosityStream:

* the **listing** is public and needs no login. The show's page carries its
  seasons (_tab_seasons), and each season's episodes come off 10's own JSON. So checking a
  show on the series form and matching its episodes spend no login (the form
  offers the type once one is set, as for CuriosityStream).
* **probing and downloading** go through yt-dlp's `10play` extractor, which
  logs in with the username and password kept in credentials.py. It asks
  playback as 10's Samsung TV app does and gets an HLS stream from Google DAI.
  Measured on 2026-10-08 with a free account: the website's own player
  is handed the same stream (`drm.enabled: false` for both), whose programme
  segments are AES-128, HLS's own encryption with the key handed to the
  player. That is not DRM and yt-dlp doesn't call it DRM. yt-dlp judges DRM
  from the master playlist, and 10's keys are in the media playlists, so the
  probe reads those itself (sources.base.declares_drm): a stream with
  SAMPLE-AES or a Widevine/FairPlay/PlayReady key format marks the video DRM'd,
  and it is refused like any other. Nothing here works around DRM. The stream's
  segments come through pubads.g.doubleclick.net, an ad server, so a network
  whose DNS blocks ads has no 10 downloads at all: see docs/sources/tenplay.md.

What a 10 episode calls itself depends on the show, and there are three
shapes, all real, all live on 2026-10-08:

    the-loud-house       "S1 Ep. 2 - Heavy Meddle / Making The Case"
    neighbours           "Thu 11 Dec"
    masterchef           "S18 Ep. 60"

The first is the one that needed care. 10 numbers a cartoon by the half-hour
and puts both eleven-minute segments in its title. TVDB, and so Sonarr, numbers
the segments: 10's S1 Ep. 2 is Sonarr's S01E03 "Heavy Meddle" and S01E04
"Making the Case", and Sonarr's S01E02 is "Get the Message", which is in 10's
S1 Ep. 1. The Loud House, Paw Patrol and SpongeBob are all numbered that way
in Sonarr. So in a show in segments (see _candidates for what makes one) a
half-hour of segments is listed as one candidate per segment, each under its
own name, every one at the same address, and no card states a number. 10's
number for such a show is the half-hour's, and the matcher can't always tell:
"Relative Chaos" is a card with one name, 10's S2 Ep. 14, and Sonarr calls it
S02E25 "The Loudest Mission: Relative Chaos" (0.58, under the fuzzy bar), so with
its number stated it lands on S02E14 whenever S02E14's own segment isn't listed,
and its title names no episode Sonarr has for the guard against a misnumbered
claimant to go on. On the recorded listing of The Loud House, 117 of the 120
segments 10 carries have an exact title match in Sonarr, and two more pass the
fuzzy bar. Each segment's episode downloads the whole half-hour, so a
two-segment half-hour is downloaded twice, once for each of its episodes, and
with `split_at_break: true` on the source each keeps only its own story, cut
at the half-hour's middle ad break where that can be told (halves.py).

The second is iview's date-titled shape: the title is the broadcast day and
nothing else, so it is the one place the date is the broadcast date (and the
title's own day and month beat the publish time, which is UTC). Such a card
still states 10's number, and a card is given to an episode only where its
number and its date both agree and Sonarr has no other episode that day, so a
date-titled show matches only where 10's numbers are Sonarr's, and not on its
days of two episodes (see _candidates). The third is a
placeholder, and numbering is all there is to match it by.
"""

from __future__ import annotations

import datetime as dt
import json
import logging
import re
import zoneinfo
from urllib.parse import urlsplit

import requests

from ..addresses import without_secrets
from .base import Candidate, Source, Verdict

log = logging.getLogger(__name__)

SITE = "https://10.com.au"
# a browser's, as 10's own pages are fetched with; the API has answered every
# request made with it
_HEADERS = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                          "(KHTML, like Gecko) Chrome/140.0 Safari/537.36"}
# Where a show's page has its seasons. Since December 2026 the site is a Next.js
# app: its state is one long text, handed over in pieces by inline scripts, and in it
# `tabSeasons` holds the page's tabs ("episodes", "extras") with each one's
# `seasonOptions`: a slug, which 10's JSON is asked with, and how many episodes it has.
_FLIGHT = "self.__next_f.push("
_TABS = '"tabSeasons":'
# what the page calls its show, in its description for search engines
_LINKED_DATA = re.compile(r'<script[^>]*type="application/ld\+json"[^>]*>(.*?)</script>', re.S)
# and before that: the show page's own state, an object literal in an inline script
_PAGE_DATA = "const showPageData = "

# A show's slug, as it is in its address. Held to this before it is put in a
# path at all, so nothing pasted can walk the path somewhere else.
_SLUG = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,98}[a-z0-9])?")
# 10's own addresses have /show/ (or /news/, /movie/) in front of the slug since
# December 2026, and none before it. It still redirects the bare slug to whichever it is
_SHOW_URL = re.compile(r"^https?://(?:www\.)?10(?:play)?\.com\.au/(?:(?:show|news|movie)/(?=[a-z0-9]))?"
                       r"([a-z0-9-]+)(?:[/?#]|$)", re.I)
# a season's slug: "season-13", "season-2026", or a bare "2026"
_SEASON_SLUG = re.compile(r"[a-z0-9-]{1,40}")
_VIDEO_ID = re.compile(r"tpv\d{6}[a-z]{5}")
# an episode's own page: under a show (_Card holds it to this one), under
# /episodes/, ending in its id. A clip is under /web-extras/ and an article is
# a tpa id, and neither is kept: a trailer with an episode-shaped title would
# claim a real episode
_EPISODE_LINK = re.compile(r"/([a-z0-9-]+)/episodes/([a-z0-9-]+)/([a-z0-9-]+)/(tpv\d{6}[a-z]{5})")
_LOAD_MORE = re.compile(r"/api/carousel/\d{1,12}\?seasonId=\d{1,12}")
# a carousel says whether it has more; this is how far it is believed
_MAX_PAGES = 40

# "S13 Ep. 5 - Pups Save The Dino Chicken", "S18 Ep. 60"
_NUMBERED = re.compile(r"^S(\d{1,4})\s*Ep\.?\s*(\d{1,5})\b\s*(?:[-–:]\s*(.*))?$", re.I | re.S)
# "Thu 11 Dec": the broadcast day, as the date-titled shows give it
_DATED = re.compile(r"^(?:mon|tue|wed|thu|fri|sat|sun)[a-z]*\.?\s+(\d{1,2})\s+([a-z]{3})[a-z]*\.?$", re.I)
_MONTHS = {m: i for i, m in enumerate(
    ("jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"), 1)}
# the season and episode an episode's address names. The season is "season-13"
# or a bare "2026"; the episode is "episode-5", or ends "-ep-7" after the show's
# own name ("the-loud-house-s1-ep-1", "have-you-been-paying-attention-2026-ep-7")
_SEASON_NUMBER = re.compile(r"^(?:season-)?(\d{1,4})$")
_EPISODE_NUMBER = re.compile(r"(?:^|-)(?:episode|ep)-(\d{1,5})$")
# "27 mins", "1 hr 5 mins"
_HOURS = re.compile(r"(\d{1,2})\s*h", re.I)
_MINUTES = re.compile(r"(\d{1,4})\s*min", re.I)
# 10 publishes in UTC; the broadcast day is the eastern states', ten hours
# ahead and eleven in summer. An image with no time zone database gets ten,
# which puts a day out only what is published in the last hour before midnight
# in summer
try:
    _AUSTRALIA = zoneinfo.ZoneInfo("Australia/Sydney")
except zoneinfo.ZoneInfoNotFoundError:
    _AUSTRALIA = dt.timezone(dt.timedelta(hours=10))
# what a publish time's year may be: one past what a datetime can carry raises
# OverflowError on the way to Australian time
_YEARS = (1990, 2100)
# a segment has a name of at least this many letters: "AC/DC" and "24/7" are
# one title with a slash in it, not two segments
_SEGMENT_LETTERS = 3
# how many of a show's cards must be in segments for the show to be one (see
# _candidates): at least this many, and at least this share of the cards with a
# name. The Loud House has 58 of 62 and Paw Patrol 75 of 95; one "Friend/Foe"
# is a title
_SEGMENTED_CARDS = 2
_SEGMENTED_SHARE = 0.25


def show_slug(value) -> str:
    """The show's slug, whether the config gave the slug or pasted any address
    on the show: its page, a season's, an episode's. Anything else comes back
    as it was, and is refused by validate as no such show."""
    text = str(value or "").strip()
    found = _SHOW_URL.match(text)
    return (found.group(1) if found else text).lower()


# The hosts yt-dlp's 10play extractor takes (10.com.au and the 10play.com.au it
# moved from, each with or without www), as a netloc is written: no port, no
# login in front, no trailing dot, no capitals. downloads.provider_for has the
# same four for pacing, where it folds case and the trailing dot away first;
# here nothing is folded, because yt-dlp's _VALID_URL doesn't fold either, and
# an address it doesn't take goes to another extractor.
EPISODE_HOSTS = frozenset({"10.com.au", "www.10.com.au", "10play.com.au", "www.10play.com.au"})
# An episode's own page, the whole path: _EPISODE_LINK's shape, which is what
# this source's listing builds every candidate's address from. [0-9], not \d,
# because \d takes every script's digits. Nothing after the id: no slash, no
# second id, no dot segment (the alphabet has no dot).
# Two shapes: the one 10's JSON still gives, which 10 redirects, and the one its
# pages have since December 2026, /show/<show>/<season>/episodes/video/<id>.
_EPISODE_PATH = re.compile(r"/(?:[a-z0-9-]+/episodes/[a-z0-9-]+/[a-z0-9-]+"
                           r"|show/[a-z0-9-]+/[a-z0-9-]+/episodes/video)/tpv[0-9]{6}[a-z]{5}")


def episode_address(url) -> bool:
    """Whether `url` is, as a whole, the address of one 10 episode: the only
    address a manual grab may give the 10 login (sources.episode_login).

    The whole address, parsed, and three things about it:

      * the host is one of EPISODE_HOSTS, compared as the netloc, so a login
        in front (`10.com.au@evil.example`), a port (`:443`) and a trailing
        dot each make it another netloc, and so does a lookalike
        (`10.com.au.evil.example`, `api.10.com.au`, `１０.com.au`);
      * the path is an episode's (_EPISODE_PATH), all of it;
      * the address is exactly `https://` + that netloc + that path. That one
        rules out http and a capital scheme, a query and a fragment (even an
        empty `?` or `#`), percent-encoding anywhere (no part above can hold a
        `%`), and whatever urlsplit drops before it parses (a tab, a line
        break, leading spaces), since the parsed parts would then rebuild a
        different string from the one given.

    Not a prefix match, as yt-dlp's _VALID_URL and LOGIN_URL are: those say
    which extractor yt-dlp picks, and this says which addresses get the
    operator's account. Every address this passes, LOGIN_URL matches too.
    """
    if not isinstance(url, str):
        return False
    try:
        parts = urlsplit(url)
    except ValueError:
        # an unclosed "[", or a netloc that NFKC turns into one with a "@" or ":" in it
        return False
    return (parts.netloc in EPISODE_HOSTS
            and _EPISODE_PATH.fullmatch(parts.path) is not None
            and url == f"https://{parts.netloc}{parts.path}")


def on_10(url) -> bool:
    """Whether `url` points at 10's own site at all, however it is written: for
    saying why a look-up got no login, and never for deciding that one may have it
    (episode_address). So the host is folded here, as a browser would."""
    try:
        host = urlsplit(url).hostname or ""
    except (ValueError, TypeError, AttributeError):
        return False
    return host.removesuffix(".") in EPISODE_HOSTS


def _segments(rest: str) -> list[str]:
    """The names in a title after its number: one, or one per segment where 10
    joined two or more with a slash. Every piece must be a name of its own
    (_SEGMENT_LETTERS), or the title is one name with a slash in it."""
    pieces = [p.strip() for p in re.split(r"\s*/\s*", rest)]
    if len(pieces) > 1 and all(sum(ch.isalpha() for ch in p) >= _SEGMENT_LETTERS for p in pieces):
        # 10 lowercases the first letter after a bare slash ("Rumor Has
        # It/training Day"). Matching reads titles lowercased anyway; a row
        # that shows one shouldn't read as a typo
        return [p[:1].upper() + p[1:] for p in pieces]
    return [rest.strip()] if rest.strip() else []


def _minutes(raw) -> int | None:
    """"27 mins" -> 1620. 10 states a duration in whole minutes."""
    if not isinstance(raw, str):
        return None
    hours, minutes = _HOURS.search(raw), _MINUTES.search(raw)
    if not hours and not minutes:
        return None
    return 60 * ((int(hours.group(1)) * 60 if hours else 0) + (int(minutes.group(1)) if minutes else 0))


def _published(raw) -> dt.datetime | None:
    """`datePublished`, "2026-10-07T22:00:00", which is UTC (10's own
    `datePublishedString` says +00:00)."""
    if not isinstance(raw, str):
        return None
    try:
        when = dt.datetime.fromisoformat(raw[:19])
    except ValueError:
        return None
    return when.replace(tzinfo=dt.timezone.utc) if _YEARS[0] <= when.year <= _YEARS[1] else None


def _dated(day: int, month: int, published: dt.datetime | None) -> dt.date | None:
    """The date a "Thu 08 Oct" title names, or None for a day and month no
    year has. The title has no year, so it takes the latest that is not after
    the day it was published (a day's grace, for a fast-tracked episode put up
    the evening before): a "Wed 31 Dec" published on 1 January is last year's,
    and so is a card put up again months after it aired. One the publish day
    can't place takes the nearest."""
    if published is None:
        return None
    near = published.astimezone(_AUSTRALIA).date()
    options = []
    for year in (near.year - 1, near.year, near.year + 1):
        try:
            options.append(dt.date(year, month, day))
        except ValueError:
            continue
    before = [d for d in options if d <= near + dt.timedelta(days=1)]
    if before:
        return max(before)
    return min(options, key=lambda d: abs((d - near).days)) if options else None


def _untitled(cand: Candidate) -> str:
    """What the series form shows for a candidate with no title."""
    if cand.date_authoritative:
        return f"(date-titled, {cand.air_date})"
    if cand.numbering:
        return f"(S{cand.numbering[0]:02d}E{cand.numbering[1]:02d}, no title)"
    return "(untitled)"


def _same_episode(one: _Card, other: _Card) -> bool:
    """Two cards that are one episode put up twice: one stated number, one day,
    and one length where both say what it is."""
    return (one.stated is not None and one.stated == other.stated
            and one.air_date is not None and one.air_date == other.air_date
            and (one.duration is None or other.duration is None or one.duration == other.duration))


def _json_at(text: str, at: int):
    """The JSON value that starts at `at`, or None where there isn't one. What follows
    it is not looked at. RecursionError is "[[[[..." nested too deep to decode, which
    isn't a ValueError."""
    try:
        return json.JSONDecoder().raw_decode(text, at)[0]
    except (ValueError, RecursionError):
        return None


def _after(text: str, mark: str):
    """The JSON value after each `mark` in `text`."""
    at = text.find(mark)
    while at >= 0:
        yield _json_at(text, at + len(mark))
        at = text.find(mark, at + len(mark))


def _tab_seasons(html: str) -> list[dict] | None:
    """A Next.js show page's seasons, each {"slug", "episodeCount"}, [] for a page
    that says it has none (a film's), or None where the page doesn't say."""
    pieces = [p[1] for p in _after(html, _FLIGHT)
              if isinstance(p, list) and len(p) > 1 and isinstance(p[1], str)]
    # the page's state names the same tabs more than once, and one of those can be a
    # reference to another ("$8b:props...") in place of the thing itself
    for tabs in _after("".join(pieces), _TABS):
        if not isinstance(tabs, dict):
            continue
        if "episodes" not in tabs:
            return []
        episodes = tabs["episodes"]
        options = episodes.get("seasonOptions") if isinstance(episodes, dict) else None
        if isinstance(options, list):
            return _rows(options)
    return None


def _linked_title(html: str) -> str | None:
    """The show's name, from the page's description of itself for search engines."""
    for found in _LINKED_DATA.finditer(html):
        about = _json_at(found.group(1).strip(), 0)
        if isinstance(about, dict) and about.get("@type") in ("TVSeries", "Movie"):
            name = about.get("name")
            if isinstance(name, str) and name.strip():
                return name.strip()
    return None


def _rows(value) -> list[dict]:
    """The objects in what should be a list of them: nothing, where it isn't one."""
    return [v for v in value if isinstance(v, dict)] if isinstance(value, list) else []


class _Card:
    """One episode card, read: what it names and what it states."""

    __slots__ = ("id", "url", "names", "whole", "stated", "air_date", "dated", "duration", "published")

    def __init__(self, row: dict, show: str):
        link = row.get("cardLink")
        found = _EPISODE_LINK.fullmatch(link) if isinstance(link, str) else None
        # another show's episode in this show's carousel would state its numbers
        # against this series
        if not found or found.group(1) != show or row.get("contentType") not in (None, "video"):
            raise ValueError("not an episode of this show")
        _show, season_slug, episode_slug, vid = found.groups()
        self.id = vid
        self.url = SITE + link
        self.published = _published(row.get("datePublished"))
        self.duration = _minutes(row.get("videoDuration"))
        title = row.get("cardTitle") if isinstance(row.get("cardTitle"), str) else ""
        title = " ".join(title.split())

        # the title as one name, and the names it holds where it is segments
        self.whole: str | None = None
        self.names: list[str] = []
        self.dated = False
        self.stated: tuple[int, int] | None = None
        self.air_date = self.published.astimezone(_AUSTRALIA).date() if self.published else None

        numbered, dated = _NUMBERED.match(title), _DATED.match(title)
        if numbered:
            self.stated = (int(numbered.group(1)), int(numbered.group(2)))
            self.whole = (numbered.group(3) or "").strip() or None
            self.names = _segments(self.whole or "")
        elif dated and dated.group(2).lower() in _MONTHS:
            # a day and month no year has ("Mon 31 Feb") is no broadcast date,
            # and the card keeps its publish date, which isn't one either
            when = _dated(int(dated.group(1)), _MONTHS[dated.group(2).lower()], self.published)
            if when is not None:
                self.dated, self.air_date = True, when
        elif title:
            self.whole, self.names = title, [title]
        if self.stated is None:
            season, episode = _SEASON_NUMBER.match(season_slug), _EPISODE_NUMBER.search(episode_slug)
            if season and episode:
                self.stated = (int(season.group(1)), int(episode.group(1)))
        if self.dated and self.stated is None:
            # a date title with no number in its address either: its date would
            # be its only key, and a date alone hands a day of two episodes out
            # in order. Not listed at all: listed with no date, the probe would
            # give it yt-dlp's upload date, and the date pass would take it
            # anyway, with a wider window. Every date-titled card recorded has a
            # number
            raise ValueError("a date-titled card with no number")


class TenplaySource(Source):
    name = "tenplay"
    # yt-dlp's own name for this service (_NETRC_MACHINE on its extractor), which
    # is the name credentials.py keeps the login under
    NETRC_SERVICE = "10play"
    # yt-dlp's TenPlayIE._VALID_URL (case and all): an address it doesn't take
    # would go to the generic extractor, and must not take the login there
    LOGIN_URL = re.compile(r"https?://(?:www\.)?10(?:play)?\.com\.au/(?:[^/?#]+/)+tpv\d{6}[a-z]{5}")
    # yt-dlp's name for that extractor (TenPlayIE.IE_NAME). A manual grab that is
    # given the 10 login is given yt-dlp's allowed_extractors with this alone in
    # it (sources.episode_login): yt-dlp hands any login in its options to every
    # extractor that can log in, so without it a hand-off from 10's extractor to
    # another site's would take the 10 login there
    EXTRACTOR = "10play"
    # a slug is a show, the same as iview's: see Source.scoped_to_one_show
    scoped_to_one_show = True
    address = "show"
    display_name = "Network 10"
    address_hint = "The show slug, or paste any address on the show at 10.com.au."
    address_example = "the-loud-house"

    def __init__(self, show: str, timeout: int = 30, segments: bool | None = None,
                 split_at_break: bool | None = None, **_ignored):
        self.show = show_slug(show)
        self.timeout = timeout
        # config.yml's `split_at_break:` on the source: whether a half-hour that
        # names two stories is cut at its middle ad break, so each story's episode
        # gets only its own (halves.py). Off unless it is a real true. It changes
        # nothing but the `half` each such candidate carries; the cut is made, or
        # not, where the half-hour is downloaded.
        self.split_at_break = split_at_break is True
        # config.yml's `segments:` on the source: whether the show is in segments,
        # pinned, rather than worked out from what 10 lists today (_candidates).
        # None, left out, is worked out. A show worked out flips when 10 expires
        # its slashed seasons: its ids change from "tpvX-1" to "tpvX", which loses
        # what the probe and dead-video caches knew, and 10's half-hour numbers
        # are stated again, which brings the misnumbering of a single-name card back.
        self.segments = segments if isinstance(segments, bool) else None
        # whether the last enumerate came back empty because a season didn't list,
        # rather than because the show has nothing: validate says which
        self.short = False

    def _get(self, path: str, params: dict | None = None, text: bool = False):
        """One request to 10, as JSON or as text, or None for anything that
        isn't an answer: a dead listing is a bad run, not a crash."""
        try:
            r = requests.get(f"{SITE}{path}", params=params, headers=_HEADERS, timeout=self.timeout)
            r.raise_for_status()
            return r.text if text else r.json()
        except Exception as exc:  # noqa: BLE001
            # requests quotes the whole address it asked; the log keeps its host
            # and path
            log.warning("10 %s: %s", path, without_secrets(str(exc)))
            return None

    def _page(self) -> tuple[bool, dict | None]:
        """(whether the show's page loaded, what it says of the show). The second is
        {"show": {"title"}, "seasonList": [{"slug", "episodeCount"}]}, the shape the
        page's own state had when this was written, whichever way the page says it
        now, or None. A slug that is no show is a 404 from 10, so a page that loads is
        a show, and one whose seasons this can't read is a page 10 has changed."""
        if not _SLUG.fullmatch(self.show):
            return False, None
        html = self._get(f"/{self.show}", text=True)
        if not isinstance(html, str):
            return False, None
        seasons = _tab_seasons(html)
        if seasons is not None:
            return True, {"show": {"title": _linked_title(html)}, "seasonList": seasons}
        data = next(_after(html, _PAGE_DATA), None)
        if isinstance(data, dict) and isinstance(data.get("seasonList"), list):
            return True, data
        # the one part of this source read off a web page rather than 10's
        # JSON, so the part a redesign breaks: said, so it isn't a mystery
        log.warning("10 %s: the show page has no season list this source can read; "
                    "10 may have changed the page", self.show)
        return True, None

    @staticmethod
    def _title(page: dict) -> str | None:
        show = page.get("show")
        title = show.get("title") if isinstance(show, dict) else None
        return title.strip() if isinstance(title, str) and title.strip() else None

    @staticmethod
    def _seasons(page: dict) -> list[str]:
        rows = page.get("seasonList")
        slugs = [row.get("slug") for row in _rows(rows)]
        return list(dict.fromkeys(s for s in slugs if isinstance(s, str) and _SEASON_SLUG.fullmatch(s)))

    @staticmethod
    def _stated_count(page: dict) -> int:
        """How many episodes the page says its seasons have, 0 where it doesn't say."""
        counts = [row.get("episodeCount") for row in _rows(page.get("seasonList"))]
        return sum(n for n in counts if isinstance(n, int) and not isinstance(n, bool) and n > 0)

    def _season_rows(self, season: str) -> list[dict] | None:
        """Every card a season's carousels hold, the rest of each carousel's
        pages included. Which of them is an episode is _Card's to say: a
        season's carousels are "Episodes", "Classic Bold Episodes", "Video
        Extras", "Articles", and their names are 10's to change.

        None where a request for them failed or came back in a shape this can't
        read: a season short of its cards is no season (see _cards)."""
        data = self._get(f"/api/shows/{self.show}/episodes/{season}")
        content = data.get("content") if isinstance(data, dict) else None
        if not (isinstance(content, list) and content and isinstance(content[0], dict)):
            log.warning("10 %s: season %s didn't list", self.show, season)
            return None
        if len(content) > 1:
            # every season of every recorded show (2026-10-08) is one block, and only
            # the first is read: a second is 10 changing the page, and its cards
            # would be missing from the listing without a word
            log.warning("10 %s: season %s has %d blocks and only the first is read; 10 may "
                        "have changed the page", self.show, season, len(content))
        rows: list[dict] = []
        for comp in _rows(content[0].get("components")):
            slides = _rows(comp.get("slides"))
            rows += slides
            more = comp.get("loadMoreUrl")
            if comp.get("hasMore") and isinstance(more, str) and _LOAD_MORE.fullmatch(more):
                rest = self._more(more, [s.get("id") for s in slides])
                if rest is None:
                    return None
                rows += rest
        return rows

    def _more(self, path: str, seen: list) -> list[dict] | None:
        """The rest of a carousel, a page at a time, each asked to skip what came
        before (as 10's own page does), until it says it has no more. None where a
        page didn't come back: the carousel is short of it."""
        rows: list[dict] = []
        skip = [i for i in seen if isinstance(i, int)]
        for _ in range(_MAX_PAGES):
            page = self._get(path, params={"skipIds[]": list(skip)})
            if not isinstance(page, dict):
                return None
            items = _rows(page.get("items"))
            fresh = [i for i in items if i.get("id") not in skip]
            rows += fresh
            skip += [i.get("id") for i in fresh if isinstance(i.get("id"), int)]
            if not fresh or not page.get("hasMore"):
                break
        return rows

    def _cards(self, page: dict) -> list[_Card] | None:
        """Every episode of the show, each once, newest first: a catch-up
        service, like iview, so a catalogue_limit keeps what is still there.

        None where a season didn't list whole. A listing short of a season is
        no listing: matched against, that season's episodes read as "no source
        has it" and a sibling from a season that did answer can be matched in
        their place, and cached, that lasts catalogue_ttl_hours."""
        cards: dict[str, _Card] = {}
        for season in self._seasons(page):
            rows = self._season_rows(season)
            if rows is None:
                return None
            for row in rows:
                try:
                    card = _Card(row, self.show)
                except ValueError:
                    continue
                cards.setdefault(card.id, card)
        return sorted(cards.values(), reverse=True,
                      key=lambda c: (c.published or dt.datetime.min.replace(tzinfo=dt.timezone.utc),
                                     c.stated or (0, 0)))

    def _candidates(self, cards: list[_Card]) -> list[Candidate]:
        """A candidate per episode Sonarr will call it: one per segment of a
        half-hour of segments, at the half-hour's address. A segment's id is
        the video's with its place after it, so the probe cache, the download
        queue and the dead-video memory each keep one entry per episode.

        A show is in segments when enough of its cards are (_SEGMENTED_CARDS,
        _SEGMENTED_SHARE), decided over the whole of it and not only the part the
        limit keeps: the newest cards having one name each doesn't make their
        numbers Sonarr's. A show in segments states no numbers, since 10 numbers
        it by the half-hour (see the top of this module). In a show that isn't,
        a title with a slash in it is one title, and its number stands: one
        "Friend/Foe" doesn't cost a numbered show the only key its placeholder
        cards have.

        A date-titled card states 10's number too, and the date pass gives a
        card to no episode its number isn't (matcher._numbered_otherwise). So a
        date-titled show matches only where 10's numbers are Sonarr's, and
        where they aren't (Neighbours' "episode-9363" may be Sonarr's S41E230)
        nothing of it matches rather than the wrong thing. A card can't stand
        on its date alone: whether it is the only episode that day is Sonarr's
        to know, not 10's listing's, and a lone card for a day Sonarr has two
        episodes on would go to whichever came first, a file Sonarr then keeps.

        A card with a number and an authoritative date is given to an
        episode only where both agree and Sonarr has no other episode that day
        (matcher._dated_otherwise), so a date-titled show whose numbering is
        one off Sonarr's doesn't land each card on its neighbour, and a day of
        two episodes, where an offset can't be seen, isn't guessed at.

        Every date-titled card's date is authoritative, Neighbours' two "Thu 11
        Dec" included: each did air that day. Whether it is the only episode
        that day is Sonarr's to know, and the matcher asks it: a card that
        states a number and a broadcast day is given to an episode only where
        both agree and Sonarr has no other episode that day
        (matcher._dated_otherwise). Two cards of a show not in segments
        that state one number, on one day, of one length where both say, are
        one episode put up twice (Have You Been Paying Attention?'s
        "episode-18", twice on "Mon 08 Sep", 47 minutes each), listed once,
        the first: two claimants of one number are a coin toss the matcher
        refuses, and the episode would never match. Two that differ in either
        are left as two, and the matcher refuses the toss.
        """
        split = sum(1 for c in cards if len(c.names) > 1)
        named = sum(1 for c in cards if c.names)
        segmented = (self.segments if self.segments is not None
                     else split >= _SEGMENTED_CARDS and split >= _SEGMENTED_SHARE * named)
        if not segmented:
            cards = [c for n, c in enumerate(cards) if not any(_same_episode(c, d) for d in cards[:n])]
        out: list[Candidate] = []
        for card in cards:
            if segmented and card.dated:
                # A show in segments states no numbers, so a date-titled card of one
                # has nothing but its day to be matched on, and Sonarr numbers such a
                # show by the segment: a day of it is two episodes or more. The date
                # pass would give the half-hour to whichever of them asked first, a
                # file Sonarr then keeps. Not listed, like a date-titled card with no
                # number in its address. None of the recorded listings has one.
                continue
            titles = card.names if segmented and len(card.names) > 1 else [card.whole]
            # only two: a break near the middle of a half-hour of three stories
            # is inside the second of them. And only from the title: the
            # one-story specials have their breaks in the same places
            halves = self.split_at_break and len(titles) == 2
            for place, title in enumerate(titles, 1):
                out.append(Candidate(
                    source=self.name,
                    id=card.id if len(titles) == 1 else f"{card.id}-{place}",
                    url=card.url,
                    title=title,
                    air_date=card.air_date,
                    numbering=None if segmented else card.stated,
                    duration=card.duration,
                    # only where the title is the broadcast day: a season put
                    # up in one go carries the day it went up on every card
                    date_authoritative=card.dated,
                    half=place if halves else None,
                ))
        return out

    def enumerate(self, limit: int) -> list[Candidate]:
        self.short, self.unread = False, ""
        loaded, page = self._page()
        if page is None:
            self.unread = ("10 may have changed its site: the show page has no season list" if loaded
                           else "the show page didn't load")
            return []
        if not self._seasons(page):
            log.warning("10 %s: the show page lists no seasons", self.show)
            if self._stated_count(page):
                self.unread = "10 may have changed its site: no season has an address"
            return []
        cards = self._cards(page)
        if cards is None:
            log.warning("10 %s: a season didn't list whole, so none of the show is used this run",
                        self.show)
            self.short, self.unread = True, "a season didn't list"
            return []
        stated = self._stated_count(page)
        if not cards and stated:
            log.warning("10 %s: the show page says %d episode(s) and its seasons gave none this source "
                        "can read; 10 may have changed its listing", self.show, stated)
            self.unread = f"10 may have changed its site: none of {stated} episodes could be read"
            return []
        return self._candidates(cards)[:limit]

    @property
    def _logged_in(self) -> bool:
        return bool(self.ytdl_opts.get("username"))

    def validate(self, limit: int) -> Verdict:
        """Four outcomes, as CuriosityStream's: no such show, a show with
        nothing in it, no login, fine. No login warns rather than refuses: the
        listing is public, so a show that is there saves, and every download
        from it would fail until a login is set. The form offers 10 only once a
        login is set, so that is a login taken away after, or an entry written
        by hand."""
        loaded, page = self._page()
        if not loaded:
            return Verdict(ok=False, usable=False,
                           summary=f"10: no show with the slug {self.show!r}")
        if page is None:
            # a show, and a page this source can no longer read: saved, so a
            # redesign of 10's site isn't every 10 series refusing to save
            return Verdict(ok=True, usable=False,
                           summary=(f"10: the page for {self.show!r} loads, but this source can't read "
                                    "its list of seasons; 10 may have changed the page"))
        # and a page that doesn't say what it's called is still one: it is named
        # by its slug on screen, and has no title to hold Sonarr's against
        title = self._title(page)
        called = title or self.show

        candidates = self.enumerate(limit)
        if not candidates and self.short:
            return Verdict(ok=True, usable=False, show_title=title,
                           summary=(f"10: {called!r} is a real show, but one of its seasons didn't "
                                    "list just now, so none of it could be checked. Try again"))
        if not candidates and self.unread:
            return Verdict(ok=True, usable=False, show_title=title,
                           summary=f"10: {called!r} is a real show, but couldn't be listed: {self.unread}")
        if not candidates:
            return Verdict(ok=True, usable=False, show_title=title,
                           summary=f"10: {called!r} is a real show, but lists no episodes right now")

        # a date-titled or placeholder card hands over no title (see _Card), and
        # an empty list on screen reads as a broken check, so say which it is, as
        # iview does
        titles = [c.title or _untitled(c) for c in candidates]
        counted, truncated = len(candidates), len(candidates) >= limit
        if not self._logged_in:
            return Verdict(
                ok=True, usable=False, titles=titles, counted=counted, truncated=truncated,
                show_title=title,
                summary=(f"10: {called!r} — {counted} episode(s), but no 10 login is set, "
                         "so none of them can be downloaded"),
            )
        return Verdict(ok=True, usable=True, titles=titles, counted=counted, truncated=truncated,
                       show_title=title, summary=f"10: {called!r} — {counted} episode(s) available")
