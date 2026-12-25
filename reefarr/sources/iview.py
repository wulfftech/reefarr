"""ABC iview.

The good source. No DRM on news and factual, no login, no cookies, no bot check.

What an iview episode calls itself depends entirely on what kind of show it is,
and getting that wrong is how 25 perfectly matchable episodes got reported as
"no source has it". Three shapes, all real, all live on the API today:

    planet-america       "Monday 31/8/2026"
    inbestigators        "The Case of the Burgled Bags"
    gardening-australia  "Episode 36 Tomato Time, Native Christmas Trees"

Only the first has no title worth having — and that one is the *broadcast date*,
restated, which is why joining Planet America on the date works so exactly. This
file used to assume every show looked like Planet America and threw the subtitle
away unread. See _read_subtitle: the shape of the subtitle is what tells us which
key this show can be joined on, and it's the only evidence available.

That distinction matters twice over, because `pubDate` is when iview *published*
the video, not when it aired. For Planet America those are the same event. For a
catch-up run of a 2019 kids' show they are seven years apart, and treating the
publication date as the broadcast date rejects every correct match on sight.

The listing comes from ABC's own API, not yt-dlp. yt-dlp's `showseries`
extractor stopped being able to find the initial-state blob in the show page and
took the whole iview source down with it — 0 candidates, every episode reported
as "no source has it" — while its *video* extractor carried on working perfectly.
So only the listing half needed replacing, and the API is the better source for
it anyway: it hands over the broadcast date and the duration up front, which the
scraped page never did. An iview episode now matches without costing a probe.

Everything after the listing — probing and downloading a chosen episode — still
goes through yt-dlp, which is what it's good at.
"""

from __future__ import annotations

import datetime as dt
import logging
import math
import re

import requests

from .base import Candidate, Source, Verdict

log = logging.getLogger(__name__)

API = "https://api.iview.abc.net.au/v3"
VIDEO_URL = "https://iview.abc.net.au/video/{vid}"

# NC2607H023S00 -> series code NC2607H, episode 023, part S00. A hint, and a
# slippery one: on utopia and gardening-australia those digits are the number
# within the season (CO1211V001S00 is "Episode 1"), but on The Inbestigators
# they're the number within the whole show — CK1904H036S00 is S02E16, the 36th
# overall. The code doesn't say which it means, so the matcher accepts either.
_EPISODE_CODE = re.compile(r"^[A-Z]{2}\d{4}[A-Z](\d{3})S\d{2}$")

# "Monday 31/8/2026" — a subtitle that is only a date. Current-affairs shows
# (planet-america, media-watch) title every episode this way, and it's the one
# case where there's no title to match on and the date is the broadcast date.
_DATE_SUBTITLE = re.compile(r"^(?:[a-z]+day\s+)?\d{1,2}[/-]\d{1,2}[/-]\d{2,4}$", re.I)

# "Episode 36 Tomato Time, Native Christmas Trees" — ABC stating the number
# within the season outright, which beats inferring one from the house code.
_EPISODE_PREFIX = re.compile(r"^ep(?:isode)?\.?\s*(\d{1,4})\b[\s:.,\-]*", re.I)

# the `title` field is the subtitle with the series number stuck on the front
# ("S1 The Case of the Burgled Bags"); displaySubtitle already has it off
_SERIES_PREFIX = re.compile(r"^S\d+\s+")

# Every address this source asks for is one it checked first: a show's slug, as 10's
# is, and a season's path as ABC's own payload gives it ("/series/gruen/16", which is
# every one on planet-america, gardening-australia and gruen, 2026-10-21). Unchecked, a
# slug could carry a query string or a whole pasted address into a request, and a
# payload could point one anywhere at all, and either goes on into the warning a failed
# request writes, which says the path and requests' own text (an address quoted whole).
# Checked, what a log can say is this API's host and a path of plain segments.
_SLUG = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,98}[a-z0-9])?")
_SERIES_HREF = re.compile(r"(?:/[A-Za-z0-9_-]{1,100}){2,6}")


# An episode's id, which goes into its address and into the probe cache's key: plain
# letters and digits on every row of gruen's season 16, 2026-10-21 ("LE2427H001S00").
_VIDEO_ID = re.compile(r"[A-Za-z0-9_-]{1,64}")
_SHARE_URL = "https://iview.abc.net.au/"


def _mapping(value) -> dict:
    """`value` where it is a mapping, and an empty one where it isn't.

    ABC's payloads are read a level at a time, and a level that has drifted to
    another shape is no level, not an AttributeError partway through a listing.
    A season that can't be read that way is a season that didn't list (see
    enumerate); a row is no row."""
    return value if isinstance(value, dict) else {}


def _rows(value) -> list[dict]:
    """The mappings in `value` where it is a list, and nothing where it isn't."""
    return [row for row in value if isinstance(row, dict)] if isinstance(value, list) else []


def _text(value) -> str:
    return value.strip() if isinstance(value, str) else ""


def _seconds(value) -> int | float | None:
    """A duration the runner can compare: a number, not a bool, not NaN or an
    infinity, not below nothing."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    if isinstance(value, float) and not math.isfinite(value):
        return None
    return value if value >= 0 else None


def _series_list(show: dict) -> list:
    """A show's seasons, each as the payload has it (see enumerate for one that
    isn't a mapping), or none where the list isn't one."""
    seasons = _mapping(show.get("_embedded")).get("seriesList")
    return seasons if isinstance(seasons, list) else []


def _episode_rows(payload: dict) -> list[dict]:
    """The episodes out of one series payload.

    `videoEpisodes` comes back as a bare list on some shows and as
    `{"items": [...]}` on others, so both shapes are real. `videoExtras` sits
    alongside it and is deliberately never read — that's where the trailers and
    behind-the-scenes clips live, and a trailer carries an episode-shaped house
    number that would happily match a real episode.
    """
    rows = _mapping(payload.get("_embedded")).get("videoEpisodes")
    if isinstance(rows, list):
        return _rows(rows)
    return _rows(_mapping(rows).get("items"))


def _pub_date(raw) -> dt.date | None:
    """"2026-08-31 21:00:00" -> date. When iview published it, which is the
    broadcast date only for a show going out day-and-date — see _read_subtitle."""
    if not raw:
        return None
    try:
        return dt.date.fromisoformat(str(raw)[:10])
    except ValueError:
        return None


def _read_subtitle(row: dict) -> tuple[str | None, int | None, bool]:
    """(title, the episode number the subtitle states, is the subtitle a date).

    The one piece of judgement in this file. All three return values come from
    the same string, because on iview the shape of that string is what says
    which key the show can be joined on:

      "Monday 31/8/2026"        -> (None, None, True)  join on the date
      "The Case of the Copy Cat"-> ("The Case of the Copy Cat", None, False)
      "Episode 36 Tomato Time"  -> ("Tomato Time", 36, False)
      "Episode 11"              -> (None, 11, False)   nothing but a number

    A bare "Episode 11" gets no title on purpose: it's a placeholder, and handing
    it to the fuzzy matcher is handing it something that looks confusingly like
    every other episode of every other show (naming.is_placeholder_title makes
    the same call on the way back out).
    """
    subtitle = _text(row.get("displaySubtitle"))
    if not subtitle:
        subtitle = _SERIES_PREFIX.sub("", _text(row.get("title")))
    if not subtitle:
        return None, None, False
    if _DATE_SUBTITLE.match(subtitle):
        return None, None, True

    number = None
    prefix = _EPISODE_PREFIX.match(subtitle)
    if prefix:
        number = int(prefix.group(1))
        subtitle = subtitle[prefix.end():].strip()
    return (subtitle or None), number, False


class IviewSource(Source):
    name = "iview"
    # a slug is a show. The listing is that show's episodes, and their titles
    # are episode titles — "The Orphan", "Island of Giants". See
    # Source.scoped_to_one_show.
    scoped_to_one_show = True
    address = "show"
    display_name = "ABC iview"
    address_hint = "The show slug: the part of its iview address after /show/."
    address_example = "planet-america"

    def __init__(self, show: str, timeout: int = 30, **_ignored):
        # stripped, so a slug pasted with a space either side is still the slug; not
        # text at all is no slug, which _show refuses
        self.show = show.strip() if isinstance(show, str) else ""
        self.timeout = timeout
        # whether the last enumerate came back empty because a season didn't list,
        # rather than because the show has nothing: validate says which
        self.short = False

    def _get(self, path: str):
        """Only ever a checked path (_SLUG, _SERIES_HREF), so what a failure logs is
        this API's address and nothing a config entry or a payload put in it. The
        exception's own text is kept: a name that won't resolve and a connection
        refused are different repairs."""
        try:
            r = requests.get(f"{API}{path}", timeout=self.timeout)
            r.raise_for_status()
            return r.json()
        except Exception as exc:  # a dead listing is a bad run, not a crash
            log.warning("iview api %s: %s", path, exc)
            return None

    def _show(self):
        """The show's payload, or None. A `show:` that isn't a slug is never asked
        for, and is said without saying it: it may be a whole pasted address."""
        if not _SLUG.fullmatch(self.show):
            log.warning("iview: a show: that isn't a slug (the part of its address after "
                        "/show/), so it isn't asked for")
            return None
        return self._get(f"/show/{self.show}")

    def enumerate(self, limit: int) -> list[Candidate]:
        self.short = False
        show = self._show()
        if not isinstance(show, dict):
            return []

        out: list[Candidate] = []
        # a show's episodes live under its series, one request each: "Season 15",
        # "Season 16"... or a single unnamed "Episodes" for something like Planet
        # America. Walking the list is what makes a multi-season show work at all.
        for series in _series_list(show):
            # a season that isn't a mapping has no address, so it didn't list
            href = _mapping(_mapping(_mapping(series).get("_links")).get("self")).get("href")
            payload = None
            if isinstance(href, str) and _SERIES_HREF.fullmatch(href):
                payload = self._get(href)
            elif href:
                log.warning("iview %s: a season's address isn't one this source asks for",
                            self.show)
            if not isinstance(payload, dict):
                # A listing short of a season is no listing. Matched against, that
                # season's episodes read as "no source has it", and the fuzzy pass can
                # give one of them a sibling from a season that did answer; cached, it
                # lasts catalogue_ttl_hours. CuriosityStream's catalogue walk throws a
                # walk away for a page missing, for the same reason. Nothing from here
                # this run, and the next one lists it again.
                log.warning("iview %s: a season didn't list, so none of the show is used "
                            "this run", self.show)
                self.short = True
                return []
            out.extend(c for c in map(self._candidate, _episode_rows(payload)) if c)

        # newest first, so a catalogue_limit that can't cover the whole show keeps
        # the episodes iview is actually still carrying rather than a random slice
        out.sort(key=lambda c: c.air_date or dt.date.min, reverse=True)
        return out[:limit]

    def validate(self, limit: int) -> Verdict:
        """Three outcomes, not two, because iview has three states.

        A wrong slug 404s. A right slug for a show that is out of its catch-up
        window answers 200 with an `unavailableMessage` and no seriesList — which
        is junior-vets today, and is exactly the case the generic
        enumerate-and-count test reports as indistinguishable from a typo. The
        slug is right, so this saves; it just warns that nothing is behind it.
        """
        if not _SLUG.fullmatch(self.show):
            return Verdict(
                ok=False,
                usable=False,
                summary=("iview: that isn't a show slug. It's the part of the show's iview "
                         f"address after /show/, like {self.address_example}"),
            )
        show = self._show()
        title = _text(show.get("title")) if isinstance(show, dict) else ""
        if not title:
            return Verdict(
                ok=False,
                usable=False,
                summary=f"iview: no show with the slug {self.show!r}",
            )

        unavailable = _text(show.get("unavailableMessage"))
        series_list = _series_list(show)
        if unavailable or not series_list:
            return Verdict(
                ok=True,
                usable=False,
                summary=(
                    f"iview: {title!r} is a real show, but has no episodes available right now"
                    + (f" — ABC says: {unavailable}" if unavailable else "")
                ),
                show_title=title,
            )

        candidates = self.enumerate(limit)
        if not candidates and self.short:
            return Verdict(
                ok=True,
                usable=False,
                summary=(f"iview: {title!r} is a real show, but one of its seasons didn't list "
                         "just now, so none of it could be checked. Try again"),
                show_title=title,
            )
        if not candidates:
            return Verdict(
                ok=True,
                usable=False,
                summary=f"iview: {title!r} lists {len(series_list)} series but no playable episodes",
                show_title=title,
            )
        return Verdict(
            ok=True,
            usable=True,
            summary=f"iview: {title!r} — {len(candidates)} episode(s) available",
            # a date-titled show hands over no title at all (see _read_subtitle),
            # and an empty list on screen reads as a broken check rather than as
            # the show being one of those — so say which it is
            titles=[c.title or f"(date-titled, {c.air_date})" for c in candidates],
            counted=len(candidates),
            truncated=len(candidates) >= limit,
            show_title=title,
        )

    def _candidate(self, row: dict) -> Candidate | None:
        # each of these goes into an address or a key, so a row whose id isn't
        # plain is no row, and a share link off iview is no link: the one built
        # from the id is the same video
        vid = row.get("houseNumber") or row.get("id")
        if not (isinstance(vid, str) and _VIDEO_ID.fullmatch(vid)):
            return None
        share = row.get("shareUrl")
        if not (isinstance(share, str) and share.startswith(_SHARE_URL) and not any(
                c.isspace() for c in share)):
            share = VIDEO_URL.format(vid=vid)
        title, stated_number, dated = _read_subtitle(row)
        code = _EPISODE_CODE.match(vid)
        return Candidate(
            source=self.name,
            id=vid,
            url=share,
            title=title,
            air_date=_pub_date(row.get("pubDate")),
            # a number ABC printed beats one inferred from the house code, which
            # can turn out to be counting from the start of the show, not the season
            episode_hint=stated_number if stated_number is not None else (
                int(code.group(1)) if code else None
            ),
            duration=_seconds(row.get("duration")),
            # only claim this is the broadcast date where the show says so by
            # printing the broadcast date as its title. Everywhere else pubDate
            # is a publication timestamp, and a catch-up run of an old series
            # carries this year's date on a video that aired years ago.
            date_authoritative=dated,
        )
