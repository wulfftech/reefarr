"""What a platform carries, as a flat list of shows.

The other direction to sources/. A Source points at one show and lists its
episodes; this points at a whole service and lists its shows, which is the only
way to answer "what's on iview that Sonarr has never heard of".

Kept apart from sources/ deliberately. A catalogue is not a Source with a
different argument — it has no episodes, no probe, no download, and no series
attached. Bolting it onto the Source interface would mean every source growing a
method most of them can't implement.

Cost is the design constraint. iview carries about 1600 shows; asking the API
for each one's real title is 1600 requests, weekly, to build a list nobody reads
in full. So the catalogue is cheap and slightly lossy — a title derived from the
slug — and `resolve_title()` exists to get the real one for the handful of shows
somebody actually acts on. See manage.py, which is the only caller.
"""

from __future__ import annotations

import logging
import re

import requests

from . import providers

log = logging.getLogger(__name__)

USER_AGENT = "reefarr (+https://github.com/wulfftech/reefarr)"

IVIEW_SITEMAP = "https://iview.abc.net.au/sitemap.xml"
IVIEW_SHOW_URL = "https://iview.abc.net.au/show/{key}"
IVIEW_API = "https://api.iview.abc.net.au/v3"

CS_API = "https://api.curiositystream.com/v2"
CS_LOGIN = "https://api.curiositystream.com/v1/login"
CS_SERIES_URL = "https://curiositystream.com/series/{key}"

# <loc>https://iview.abc.net.au/show/planet-america</loc> and nothing deeper —
# the sitemap also carries /video/... and /channel/... which are not shows
_IVIEW_SHOW_LOC = re.compile(
    r"<loc>\s*https://iview\.abc\.net\.au/show/([^/?#<\s]+)\s*</loc>", re.I
)

# how many pages of a paginated catalogue to walk before giving up and saying
# so. CuriosityStream's own paginator states total_pages, so this is a ceiling
# rather than the stop condition — 118 pages of series today, and a scan that
# silently stopped at 200 without mentioning it would look exactly like a
# catalogue that had shrunk.
_MAX_PAGES = 400


class Show:
    """One show a platform carries. Deliberately not a dataclass of episodes.

    `key` is what a `sources:` entry would use — an iview slug, a
    CuriosityStream series id. `title_exact` says whether `title` came from the
    platform or was derived from the key, which decides whether it is good
    enough to hand to Sonarr's TVDB lookup. A derived title is fine for "does
    Sonarr already have something like this"; it is not fine for adding a series.

    `kind` is what the platform says this *is* — "series", "feature" (a film),
    or None for "nobody has asked yet". It matters more than it looks: 45% of
    the slugs in iview's sitemap are films, and a film cannot go into Sonarr at
    any price. Listing 700 of them as "missing from your TV library" is not a
    near-miss, it's the wrong question. The catalogue itself leaves this None
    because learning it costs a request per show; manage.resolve fills it in.

    `key_is_slug` says whether `key` is a name or an opaque id, which decides
    whether it may be compared against Sonarr's `titleSlug` (see
    manage.in_sonarr). Off by default, because getting it wrong in that
    direction is silent: CuriosityStream's keys are numbers, and its series 24
    matched Sonarr's *24* on a bare slug comparison — hiding a real show from
    the worklist on a coincidence of digits.
    """

    __slots__ = ("platform", "key", "title", "title_exact", "url", "kind", "key_is_slug")

    def __init__(self, platform, key, title, url, title_exact=False, kind=None,
                 key_is_slug=False):
        self.platform = platform
        self.key = str(key)
        self.title = title
        self.url = url
        self.title_exact = title_exact
        self.kind = kind
        self.key_is_slug = key_is_slug

    def __repr__(self) -> str:
        return f"Show({self.platform}, {self.key!r}, {self.title!r})"

    def __eq__(self, other) -> bool:
        return (isinstance(other, Show)
                and (self.platform, self.key) == (other.platform, other.key))

    def __hash__(self) -> int:
        return hash((self.platform, self.key))


def title_from_slug(slug: str) -> str:
    """'planet-america' -> 'Planet America'. Good enough to compare, not to add.

    Comparing is all it has to be good enough for: matcher.normalise strips
    punctuation and case off both sides, so "the-inbestigators" lands on "The
    InBESTigators" and "7-30" on "7.30". Where it can't — "dr-who" against
    "Doctor Who" — the result is a show listed as possibly-missing that isn't,
    which is a line on a review list rather than a wrong action.
    """
    return " ".join(word for word in re.split(r"[-_]+", slug or "") if word).title()


def _get(url, timeout=30, headers=None, **params):
    """`headers` are only ever a login's token, and a redirect would take that along."""
    try:
        r = requests.get(url, params=params or None, timeout=timeout,
                         headers={"User-Agent": USER_AGENT, **(headers or {})},
                         **({"allow_redirects": False} if headers else {}))
        r.raise_for_status()
        if headers and r.is_redirect:
            raise ValueError("it answers with a redirect")
        return r
    except Exception as exc:  # a dead catalogue is an empty scan, not a crash
        log.warning("catalogue %s: %s", url, exc)
        return None


# ── iview ──────────────────────────────────────────────────────────────────


def iview_catalogue(timeout: int = 30) -> list[Show]:
    """Every show iview has a page for. One request.

    The sitemap, not the API, and that is the interesting choice. iview's
    category endpoints return curated rails — 105 distinct shows across all 18
    of them, which is a highlights reel, not a catalogue. There is no A-Z
    endpoint. The sitemap is published for crawlers, is a single request, and
    lists all ~1600 shows.

    What it doesn't carry is titles, only slugs. See title_from_slug for why
    that's an acceptable trade and resolve_title for when it isn't.
    """
    r = _get(IVIEW_SITEMAP, timeout=timeout)
    if r is None:
        return []
    keys = sorted(set(_IVIEW_SHOW_LOC.findall(r.text)))
    return [
        Show("iview", key, title_from_slug(key), IVIEW_SHOW_URL.format(key=key),
             # an iview key really is a name, spelled the same way Sonarr spells
             # a titleSlug — which is the strongest match the scan has. See
             # Show.key_is_slug for why that has to be said rather than assumed.
             key_is_slug=True)
        for key in keys
    ]


def iview_detail(key: str, timeout: int = 30) -> dict | None:
    """What ABC says one show actually is. One request, for one show.

    Returns {"title", "kind", "episode_count"}, or None if the request failed,
    or {"kind": "gone"} for a slug the sitemap still lists but the API 404s.

    `kind` is the valuable field and the reason this replaced a title-only
    fetch. iview's sitemap makes no distinction between a series and a film,
    and 45% of it is films — "The Firm" is a slug under /show/ exactly like
    "Poldark" is. Sonarr holds television; offering to add a film to it is an
    error dressed up as a suggestion, so the scan has to be able to tell.
    """
    try:
        r = requests.get(f"{IVIEW_API}/show/{key}", timeout=timeout,
                         headers={"User-Agent": USER_AGENT})
    except Exception as exc:
        log.warning("catalogue iview/%s: %s", key, exc)
        return None
    if r.status_code == 404:
        # in the sitemap, gone from the API. Usually a sub-collection that was
        # folded back into its parent — real, once, and not addable now.
        return {"title": None, "kind": "gone", "episode_count": None}
    try:
        r.raise_for_status()
        d = r.json() or {}
    except Exception as exc:
        log.warning("catalogue iview/%s: %s", key, exc)
        return None
    return {"title": (d.get("title") or "").strip() or None,
            "kind": (d.get("type") or "").strip().lower() or None,
            "episode_count": d.get("episodeCount")}


def iview_title(key: str, timeout: int = 30) -> str | None:
    """The title ABC actually gives a show. One request, for one show."""
    return (iview_detail(key, timeout=timeout) or {}).get("title")


# ── curiositystream ────────────────────────────────────────────────────────


def curiositystream_token(login: dict | None, timeout: int = 30) -> str | None:
    """Trade a username and password for an auth token, or None.

    Same endpoint yt-dlp's extractor uses, and sent on the catalogue requests
    as `X-Auth-Token` the same way. It makes no measured difference to what
    those endpoints list: a full walk of both, signed in and anonymous, returned
    the same 359 series and the same 26 collections, the same ids, on this
    subscription. It is sent anyway — one request a week, and a catalogue that
    is short because nobody was logged in is a failure nothing would report —
    but nothing here depends on it, and a scan with no login is not a degraded
    scan.

    This used to claim the opposite, that a token was the difference between 30
    series and the whole library. That was a misreading of a pagination bug (see
    _cs_pages), and it would have sent the next person looking for an auth
    problem that was never there.

    The token is returned, never stored. The password reaches this function and
    goes no further: it is not logged here, not written to the state file, and
    not part of any cache key (see ytdlopts.fingerprint).
    """
    if not login or not login.get("username") or not login.get("password"):
        return None
    try:
        r = requests.post(
            CS_LOGIN,
            data={"email": login["username"], "password": login["password"]},
            timeout=timeout,
            headers={"User-Agent": USER_AGENT},
            allow_redirects=False,
        )
        r.raise_for_status()
        payload = r.json()
    except Exception as exc:
        # deliberately reports the failure without the credentials that caused
        # it — a wrong password must not end up in a log file
        log.warning("curiositystream login failed: %s", exc)
        return None
    return ((payload or {}).get("message") or {}).get("auth_token")


# What to ask for per page. The server clamps it to its own maximum — 12 for
# /series, 20 for /collections — and the clamped value comes back in the
# paginator, so asking for more than it will give costs nothing and asking for
# less costs pages. Without the parameter at all, /series serves *three* at a
# time and the walk is 471 requests instead of 118.
_CS_PAGE_SIZE = 50


def _cs_pages(path: str, token: str | None, timeout: int) -> tuple[list[dict], bool]:
    """Every row a paginated CuriosityStream endpoint has, and whether that's all.

    The response envelope carries a `paginator` — `{total_count, total_pages,
    current_page, limit}` — and walking to `total_pages` is the whole of the
    stop condition. That is worth spelling out because the previous version of
    this stopped when a page contributed no new ids, on the theory that the
    endpoint cycled rather than paginated: it stopped at page 13 of 118 and
    reported 30 series out of 385. Pages come back partly empty (the API states
    1412 rows and serves 359 of them, dropping the rest per page), so "this
    page added nothing" is a normal event in the middle of a healthy walk, not
    the end of one.

    `total_count` is deliberately not used as a target. It counts rows before
    whatever filter empties most of them, so treating it as the number to
    collect would mean walking forever looking for shows that are not there.

    The second half of the return is whether the walk actually finished, and it
    is not decoration: a hundred and twenty requests have a hundred and twenty
    chances to fail, and page 60 timing out leaves a perfectly plausible-looking
    half a catalogue. Nothing downstream can tell that from a service that
    dropped half its shows — see curiositystream_catalogue, which throws a short
    walk away rather than let the scan take a baseline from it.
    """
    headers = {"X-Auth-Token": token} if token else {}
    seen: dict = {}
    pages = None
    page = 1
    while page <= _MAX_PAGES:
        r = _get(f"{CS_API}/{path}", timeout=timeout, headers=headers,
                 page=page, limit=_CS_PAGE_SIZE)
        if r is None:
            return list(seen.values()), False  # _get already logged what went wrong
        try:
            payload = r.json() or {}
        except Exception:
            # Exception rather than ValueError, for a body of "[[[[..." nested
            # too deep to decode: r.json() raises RecursionError, which is
            # neither, and a broken or hostile page 60 of 118 would otherwise
            # leave the source and the scan. It ends the walk incomplete, like
            # any other page that isn't json.
            log.warning("curiositystream %s: page %d was not json", path, page)
            return list(seen.values()), False
        # json that decodes to the wrong shape ([1], "x", {"data": 5}) is a broken
        # page the same as one that didn't decode, and it ends the walk the same
        # way. Reading it as an empty page instead would carry on past a hole and
        # report a short catalogue as complete.
        rows = paginator = None
        if isinstance(payload, dict):
            rows = payload.get("data") or []
            paginator = payload.get("paginator") or {}
        if not isinstance(rows, list) or not isinstance(paginator, dict):
            log.warning("curiositystream %s: page %d was not a page of rows", path, page)
            return list(seen.values()), False
        for row in rows:
            if isinstance(row, dict) and row.get("id") is not None:
                seen.setdefault(row["id"], row)
        stated = paginator.get("total_pages")
        if isinstance(stated, int) and stated > 0:
            pages = stated
        if pages is None:
            # no paginator to go by: fall back to walking until a page is
            # empty, which is all there was before and is right for an endpoint
            # that answers in one page
            if not rows:
                break
        elif page >= pages:
            break
        page += 1
    else:
        log.warning("curiositystream %s: stopped at %d pages of %s — the catalogue "
                    "will be short", path, _MAX_PAGES, pages)
        return list(seen.values()), False
    return list(seen.values()), True


def curiositystream_catalogue(login: dict | None = None, timeout: int = 30) -> list[Show]:
    """Every series and collection CuriosityStream will show us.

    Both endpoints, because they are different things that both behave like a
    show here: `series` is a numbered run of episodes, `collections` is a
    curated group, and a source entry can point at either by id.

    Titles here are real ones, not derived — the API gives them up front. So
    unlike iview, nothing further has to be fetched before a show can be looked
    up in TVDB.

    Expect ~385 shows and about 120 requests, against iview's one. There is no
    sitemap here and no way to ask for more than a dozen at a time, so the cost
    of knowing what CuriosityStream carries is two minutes of paging — which is
    why this is a weekly scan and not something a page load does.

    A walk that didn't finish returns nothing at all, which is the one place
    this differs from iview. iview is a single request, so it either has 1600
    shows or it has none and the scan knows to keep the last known catalogue. Here
    a failure on page 60 of 118 comes back as half a catalogue that reads
    exactly like a whole one — and the scan would write those keys down as this
    week's baseline, then report the other half as newly arrived next week.
    Losing one week of CuriosityStream rows is the cheaper mistake.
    """
    token = curiositystream_token(login, timeout=timeout)
    if login and not token:
        # worth saying, because a login that stopped working is worth knowing
        # about before a download needs it — but not a warning about the
        # catalogue, which lists the same shows either way
        log.info("curiositystream: the stored login did not return a token; "
                 "the catalogue is unaffected, downloads will not be")

    out: dict = {}
    for path in ("series", "collections"):
        rows, complete = _cs_pages(path, token, timeout)
        if not complete:
            log.warning("curiositystream: the %s walk stopped after %d row(s) of an "
                        "unknown total — discarding the catalogue rather than reporting "
                        "a short one as the whole of it", path, len(rows))
            return []
        for row in rows:
            title = (row.get("title") or "").strip()
            if not title:
                continue
            key = str(row["id"])
            # CuriosityStream's catalogue endpoints are series and collections
            # by construction — it has no films mixed in the way iview does —
            # so the kind is known without a second request.
            out[key] = Show("curiositystream", key, title,
                            CS_SERIES_URL.format(key=key), title_exact=True,
                            kind="series")
    return list(out.values())


# ── 10 ────────────────────────────────────────────────────────────────────

TENPLAY_SHOWS = "https://10.com.au/api/shows"
# a show's address on 10 is its slug at the root: https://10.com.au/the-loud-house
_TENPLAY_SHOW_URL = re.compile(r"^https://10\.com\.au/([a-z0-9][a-z0-9-]{0,99})/?$")
# 12 shows a page; far past what 10 carries (a few hundred), so a loop that never
# ends is cut, not followed
_TENPLAY_MAX_PAGES = 80


def tenplay_catalogue(timeout: int = 30) -> list[Show]:
    """Every show 10's own shows index lists, a page of twelve at a time.

    /api/shows is what https://10.com.au/shows fetches. It pages by being told
    which ids it has handed over already (skipIdList, comma-separated) and says
    hasMore until the end, so every page's address is longer than the last, and
    10's server refuses one past about 820 shows (414 URI Too Long, measured
    2026-11-03). So the index is walked from both ends: A to Z (sort
    alphabetical) as far as an address goes, then Z to A (sortDirection
    descending) with its own list of ids, until it reaches a show the first walk
    has, and the two meet. No login: the index is public, as 10's listings are
    (sources.tenplay). The key is the show's slug, which a `sources:` entry's
    `show:` takes and which is a name, as iview's is; the title is 10's own. A
    page that fails ends that walk with what it read.
    """
    shows: dict[str, Show] = {}
    _tenplay_walk(shows, "ascending", timeout)
    if _tenplay_walk(shows, "descending", timeout, meet=True) == "too long":
        # both walks stopped at the address's length without meeting: the shows
        # between them, in the middle of the alphabet, are not in this catalogue
        log.warning("catalogue 10: the shows index is longer than two walks of it reach, so "
                    "some shows in the middle of the alphabet aren't listed (%d were)", len(shows))
    return sorted(shows.values(), key=lambda s: s.key)


def _tenplay_walk(shows: dict, direction: str, timeout: int, meet: bool = False) -> str:
    """One walk of 10's shows index in `direction`, into `shows`, and how it ended:
    "met" (with `meet`, a page handed over a show already there), "end" (no more,
    or a page that failed) or "too long" (the address grew past what 10 takes)."""
    seen: list[str] = []
    for _ in range(_TENPLAY_MAX_PAGES):
        asked = {"sort": "alphabetical", "sortDirection": direction}
        if seen:
            asked["skipIdList"] = ",".join(seen)
        try:
            r = requests.get(TENPLAY_SHOWS, params=asked, timeout=timeout,
                             headers={"User-Agent": USER_AGENT})
            if r.status_code == 414:
                # the address has grown past what 10 takes: where an A-to-Z walk
                # ends, and the Z-to-A one picks up (see tenplay_catalogue)
                log.debug("catalogue 10: the %s walk ended at %d shows (414)", direction, len(seen))
                return "too long"
            r.raise_for_status()
            page = r.json()
        except Exception as exc:  # a dead catalogue is an empty scan, not a crash
            log.warning("catalogue %s: %s", TENPLAY_SHOWS, exc)
            page = None
        items = page.get("items") if isinstance(page, dict) else None
        if not isinstance(items, list):
            return "end"
        new = met = 0
        for item in items:
            if not isinstance(item, dict):
                continue
            ident, name, url = item.get("id"), item.get("name"), item.get("url")
            if ident is None or str(ident) in seen:
                continue
            seen.append(str(ident))
            new += 1
            found = _TENPLAY_SHOW_URL.match(url) if isinstance(url, str) else None
            if not (found and isinstance(name, str) and name.strip()):
                continue
            key = found.group(1)
            if key in shows:
                met += 1
                continue
            shows[key] = Show("tenplay", key, name.strip(), f"https://10.com.au/{key}",
                              title_exact=True, key_is_slug=True)
        if meet and met:
            return "met"
        if not new or page.get("hasMore") is not True:
            return "end"
    return "end"


CATALOGUES = {
    "iview": lambda login, timeout: iview_catalogue(timeout=timeout),
    "curiositystream": curiositystream_catalogue,
    "tenplay": lambda login, timeout: tenplay_catalogue(timeout=timeout),
}

# What a platform's own shows tend to be badged as in TVDB, used only to break
# a tie between entries that share a title exactly. Deliberately weak evidence:
# iview carries a great deal of imported UK television, so "on iview" does not
# mean "made by the ABC", and this can only ever pick between candidates that
# already matched on name. See manage.find_in_tvdb.
PLATFORM_NETWORKS = {kind: p.networks for kind, p in providers.PROVIDERS.items()}

# What to call a platform where somebody reads it. The keys are the machine
# names used everywhere else — in manage.platforms, in a source `type:`,
# on every report row — and the names are the provider reference's.
PLATFORM_NAMES = {kind: p.name for kind, p in providers.PROVIDERS.items()}


def platform_name(platform: str) -> str:
    """Never raises and never blanks: an unknown platform is shown as itself,
    which is worse-looking than a label and better than an empty heading."""
    return PLATFORM_NAMES.get(platform) or str(platform or "")


def detail(platform: str, key: str, timeout: int = 30) -> dict | None:
    """One show's real title and kind, however this platform answers that."""
    if platform == "iview":
        return iview_detail(key, timeout=timeout)
    return None
