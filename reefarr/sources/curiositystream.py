"""CuriosityStream.

The paid source, and the only one here that needs a login. Two halves, for the
same reason iview has two:

* the **listing** comes from CuriosityStream's own API, unauthenticated. A
  series payload hands over the title, the duration and — the part that makes
  this source worth having — `episode_number_display`, which is ABC's "Episode
  36" in a different hat. So a collection can be checked against Sonarr without
  a single authenticated request, and a wrong series id is a verdict on the add
  form rather than a mystery an hour later.
* **probing and downloading** go through yt-dlp's `curiositystream` extractor,
  which logs in with the username and password kept in credentials.py and reads
  the HLS/DASH manifests the subscription entitles you to. Nothing here works
  around DRM. CuriosityStream says it outright, so yt-dlp drops every format
  and raises rather than handing back anything to check: the probe fails, the
  episode reads `failed`, `DRM protected`, and the video is left alone until
  `probe_retry_days` lets the probe be tried again. Only a video yt-dlp merely
  flags as maybe DRM'd sets `Candidate.has_drm` and reaches matcher.confirm's
  "DRM". Either way nothing is downloaded, which is the intended outcome, not a
  gap to be filled in later.

The thing this source does *not* have is an air date. The API carries
`year_produced` and nothing finer, so every date guard in matcher.py sits out —
confirm() short-circuits on a candidate with no date, and the date pass never
sees one of these. That was accepted deliberately: a CuriosityStream collection
is one show's episodes in order, so numbering and titles are strong enough on
their own, and inventing a date from `year_produced` would be handing the
matcher a number that looks like evidence and isn't.

Which is why `season:` exists. A collection is one season's worth of episodes,
and the API has no field saying *which* season, so the config says. Some
collections put it in their title instead ("Deadly Science (Season 2)"), and
with `manage.read_seasons` on, the scan reads that when it writes the entry (see
manage.lookup_title). Without it "Episode 3" can't be placed, and
matcher.numbering_match refuses to guess.
"""

from __future__ import annotations

import logging
import math
import re

import requests

from .base import Candidate, Source, Verdict

log = logging.getLogger(__name__)

API = "https://api.curiositystream.com/v2/series/{series_id}"
VIDEO_URL = "https://curiositystream.com/video/{media_id}"

# "Episode 1", "Ep. 12", "12" — whatever a collection's display convention is. A
# number the display labels as the episode's wins over the first number in it:
# "Season 2 Episode 3" is episode 3, and the first number would have called it 2.
_LABELLED_NUMBER = re.compile(r"\bep(?:isode)?\.?\s*(\d{1,4})\b", re.I)
_EPISODE_NUMBER = re.compile(r"(\d{1,4})")

# a series/collection id, or any of the URLs one is reachable at
_SERIES_ID = re.compile(r"^\d+$")
_SERIES_URL = re.compile(r"/(?:series|collection|collections)/(\d+)")


def series_id(value) -> str:
    """The numeric id, whether the config gave an id or pasted a URL, or "" where
    there is none in it.

    Pasting the URL is what people actually do, and a source that only took a
    bare integer would fail with "no such series" on the most natural input.
    Text with no id in it is not asked for at all: handed on, it went into the
    request's address and from there into the warning a failed request writes,
    query string and all.
    """
    text = str(value or "").strip()
    if _SERIES_ID.match(text):
        return text
    found = _SERIES_URL.search(text)
    if found:
        return found.group(1)
    return ""


def _episode_number(row: dict) -> int | None:
    """The number within the collection. Stated first, positional second.

    `collection_order` is zero-based and always present, so it works as a
    fallback — but it is a position in a list, not a claim about numbering, and
    a collection carrying a trailer at index 0 would shift every episode by one.
    `episode_number_display` is the publisher saying what the episode is called,
    so it wins whenever it parses.
    """
    display = row.get("episode_number_display")
    if display:
        text = str(display)
        found = _LABELLED_NUMBER.search(text) or _EPISODE_NUMBER.search(text)
        if found:
            return int(found.group(1))
    order = row.get("collection_order")
    # not a bool, which is an int to isinstance: true is no position
    if isinstance(order, int) and not isinstance(order, bool) and order >= 0:
        return order + 1
    return None


def _seconds(value) -> int | float | None:
    """A duration the runner can compare: a number, not a bool, not NaN or an
    infinity, not below nothing."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    if isinstance(value, float) and not math.isfinite(value):
        return None
    return value if value >= 0 else None


class CuriositystreamSource(Source):
    name = "curiositystream"
    # yt-dlp's own name for this service (_NETRC_MACHINE on the extractor).
    # sources.build() uses it to find the stored login — see credentials.py.
    NETRC_SERVICE = "curiositystream"
    # yt-dlp's CuriosityStreamIE._VALID_URL (not www., which it doesn't take): any other address
    # on the site would go to the generic extractor, and must not take the login there
    LOGIN_URL = re.compile(r"https?://(?:app\.)?curiositystream\.com/video/\d+")
    # CuriosityStreamIE.IE_NAME. It reads its formats off its own API and hands no address on to
    # another extractor (yt-dlp 2026.08.19), so holding a login to it loses nothing
    EXTRACTOR = "curiositystream"
    # a series id is a collection, which is one show. Same as iview, opposite
    # of a YouTube channel — see Source.scoped_to_one_show.
    scoped_to_one_show = True
    address = "series"
    # the one source whose entry takes a `season:` — see Source.takes_season
    takes_season = True
    display_name = "CuriosityStream"
    address_hint = "The series id, or paste its CuriosityStream address."
    address_example = "https://curiositystream.com/series/1234"

    def __init__(self, series: str, season: int | None = None, timeout: int = 30, **_ignored):
        self.series = series_id(series)
        self.season = None if season in (None, "") else int(season)
        self.timeout = timeout

    def _get(self) -> dict | None:
        """The series' payload, or None. Only ever asked of an id (series_id), so
        what a failure logs is this API's address with a number in it."""
        if not self.series:
            log.warning("curiositystream: a series: that is neither an id nor an address "
                        "with one in it, so it isn't asked for")
            return None
        try:
            r = requests.get(API.format(series_id=self.series), timeout=self.timeout)
            r.raise_for_status()
            payload = r.json()
        except Exception as exc:  # a dead listing is a bad run, not a crash
            log.warning("curiositystream api series/%s: %s", self.series, exc)
            return None
        data = payload.get("data") if isinstance(payload, dict) else None
        return data if isinstance(data, dict) else None

    def enumerate(self, limit: int) -> list[Candidate]:
        data = self._get()
        if data is None:
            return []
        # a row that isn't a mapping is no row, not an AttributeError partway
        # through the listing; `media` that isn't a list is no rows
        media = data.get("media")
        rows = [row for row in media if isinstance(row, dict)] if isinstance(media, list) else []
        # collection order, ascending — a collection is a show in broadcast
        # order, so truncating at catalogue_limit keeps the start of it. (iview
        # sorts the other way because its listing is a catch-up window, where the
        # newest episodes are the ones still there at all.) Keyed on the row's own
        # number (_episode_number), which every row has with or without a season:
        # on the candidate's numbering, which only a source with a season: sets,
        # a collection with none sorted on its media ids as text, and a cut at 2
        # of ids 98, 99, 100, 101 kept episodes 3 and 4. Rows with no number go
        # last, in media id order, compared as numbers.
        def order(row):
            number = _episode_number(row)
            media_id = str(row.get("id")).strip()
            return (number is None, number or 0, int(media_id) if media_id.isdigit() else 0)

        out = [c for c in (self._candidate(row) for row in sorted(rows, key=order)) if c]
        return out[:limit]

    def _candidate(self, row: dict) -> Candidate | None:
        # the id goes into the video's address, so it is a number or no row: as
        # text, true, a list or a float is no number either
        media_id = str(row.get("id")).strip()
        if not (media_id.isascii() and _SERIES_ID.match(media_id)):
            return None
        number = _episode_number(row)
        title = row.get("title")
        return Candidate(
            source=self.name,
            id=media_id,
            url=VIDEO_URL.format(media_id=media_id),
            title=(title.strip() or None) if isinstance(title, str) else None,
            duration=_seconds(row.get("duration")),
            # a number with no season is a number that can't be placed. Only
            # claim numbering when the config said which season this collection
            # is; otherwise leave it to the titles, which are real here.
            numbering=(self.season, number) if self.season is not None and number else None,
            # no air_date on purpose — see this module's docstring
        )

    @property
    def _logged_in(self) -> bool:
        return bool(self.ytdl_opts.get("username"))

    def validate(self, limit: int) -> Verdict:
        """Four outcomes: no such series, nothing in it, no login, fine.

        "No login" warns rather than refuses, and that asymmetry is the point of
        checking. The listing is public, so a series id can be checked and saved
        before anyone has typed a password — but every download from it would
        fail, and finding that out an hour later from a pile of "download
        failed" rows is the failure this whole check exists to avoid.
        """
        if not self.series:
            return Verdict(
                ok=False,
                usable=False,
                summary=("curiositystream: that isn't a series id, or an address with one in "
                         f"it, like {self.address_example}"),
            )
        data = self._get()
        if data is None or not data.get("title"):
            return Verdict(
                ok=False,
                usable=False,
                summary=f"curiositystream: no series with the id {self.series!r}",
            )

        title = data.get("title")
        candidates = self.enumerate(limit)
        if not candidates:
            return Verdict(
                ok=True,
                usable=False,
                summary=f"curiositystream: {title!r} is a real series but lists no episodes",
                show_title=title,
            )

        titles = [c.title or "(untitled)" for c in candidates]
        counted, truncated = len(candidates), len(candidates) >= limit
        if not self._logged_in:
            return Verdict(
                ok=True,
                usable=False,
                summary=(
                    f"curiositystream: {title!r} — {counted} episode(s), but no CuriosityStream "
                    "login is set, so none of them can be downloaded"
                ),
                titles=titles, counted=counted, truncated=truncated, show_title=title,
            )

        if self.season is None:
            # not a fault — the titles here are real ones and match on their
            # own. But a collection pinned to a season also matches on
            # numbering, which is the key that still works when Sonarr has no
            # episode titles at all, so it's worth saying it isn't.
            note = " — no season set, so these match on title only"
        else:
            note = f" — numbered as season {self.season}"
        return Verdict(
            ok=True,
            usable=True,
            summary=f"curiositystream: {title!r} — {counted} episode(s){note}",
            titles=titles, counted=counted, truncated=truncated, show_title=title,
        )
