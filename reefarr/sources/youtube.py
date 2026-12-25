"""YouTube.

The bad source that you still need. Titles here are the *real* episode titles, and
the archive goes back years where iview keeps about a fortnight — so this is what
does your backfill. It's also the one that'll start demanding cookies and PO tokens
the moment you stop paying attention.
"""

from __future__ import annotations

import logging
import re
from urllib.parse import urlsplit, urlunsplit

from .base import Candidate, Source, flat_entries

log = logging.getLogger(__name__)

# a channel address with no tab on the end: /@handle, /channel/UC…, /c/name, /user/name
_CHANNEL_ROOT = re.compile(r"^/(?:@[^/]+|(?:channel|c|user)/[^/]+)$")


def channel_url(url: str) -> str:
    """Point a bare channel URL at its /videos tab.

    Listing `https://www.youtube.com/@someone` gets you the channel's *tabs* —
    "Videos", "Shorts" — as playlist entries, not a single video. enumerate()
    then drops every one of them (they're indistinguishable from the playlists a
    channel *search* mixes in, which can't be probed), so the source lists zero
    candidates and every episode comes back "no source has it". Asking for
    /videos is asking the same channel the config already named for the thing it
    was always meant to return, so it's a correction, not a guess — a bare
    channel URL has no other sane reading here.

    Anything already specific is left exactly as it is: playlists, watch URLs,
    /search?query=…, and channel URLs that already name a tab.
    """
    parts = urlsplit(url)
    if not parts.netloc.endswith("youtube.com") or parts.query:
        return url
    path = parts.path.rstrip("/")
    if not _CHANNEL_ROOT.match(path):
        return url
    return urlunsplit(parts._replace(path=f"{path}/videos"))


class YoutubeSource(Source):
    name = "youtube"
    # a channel mixes shows, so its titles are the ones to tidy
    tidies_titles = True
    display_name = "YouTube"
    address_hint = ("A channel, playlist or channel-search address. A bare channel "
                    "lists its Videos tab.")
    address_example = "https://www.youtube.com/@mrmenofficial"

    def __init__(self, url: str, title_strip: str | list[str] = "", title_regex: str = "",
                 **_ignored):
        self.url = channel_url(url)
        if self.url != url:
            log.debug("listing %s instead of the bare channel %s", self.url, url)
        # what to take out of every title: one piece of text, or a list of them
        # for a channel that decorates its titles more than one way (see _clean).
        # Nothing after the key in config.yml is None, and takes nothing out.
        self.title_strip = [title_strip] if isinstance(title_strip, str) else title_strip or []
        # optional capture group 1 pulls the real title out of a channel's naming scheme
        self.title_regex = re.compile(title_regex) if title_regex else None

    def _clean(self, title: str) -> str:
        if self.title_regex:
            m = self.title_regex.search(title)
            # group 1 is None when it sits in a branch of an alternation the
            # title didn't take ('^(.+) \| Show$|^Trailer'); that title is
            # cleaned by title_strip, as one the pattern doesn't match is
            if m and m.groups() and m.group(1) is not None:
                return m.group(1).strip()
        # Each literal is taken out verbatim, wherever it is, in the order
        # config.yml lists them, and the ends are tidied once after the last.
        # The order is the operator's to get right, and it matters: a longer
        # literal that holds a shorter one has to come first. The other way
        # round, the shorter comes out of the middle of the longer (" | Planet
        # America" out of " | Planet America | ABC News") and leaves the rest
        # behind (" | ABC News"), where the longer can no longer be found. One
        # piece of text is a list of one, and is taken out the same way.
        for literal in self.title_strip:
            title = title.replace(literal, "")
        return title.strip(" -|\u2013\u2014")

    def enumerate(self, limit: int) -> list[Candidate]:
        out = []
        entries = flat_entries(self.url, limit=limit, extra=self.ytdl_opts)
        # the count playlistend cut, before the rows below are dropped (Source.listed_raw)
        self.listed_raw = len(entries)
        for entry in entries:
            vid = entry.get("id")
            if not vid:
                continue
            raw_title = entry.get("title") or ""
            # channel listings sometimes carry a placeholder row with no real video
            if raw_title.upper() == "NA":
                continue
            # ...and channel *searches* return playlists mixed in with videos. probing one
            # blows up on the first private video inside it, so drop them here.
            if entry.get("_type") == "playlist" or entry.get("ie_key") in ("YoutubeTab", "YoutubePlaylist"):
                continue
            if "list=" in (entry.get("url") or "") and "watch?v=" not in (entry.get("url") or ""):
                continue
            out.append(
                Candidate(
                    source=self.name,
                    id=vid,
                    url=entry.get("url") or f"https://www.youtube.com/watch?v={vid}",
                    title=self._clean(raw_title),
                    duration=entry.get("duration"),
                    # yt-dlp's flat entry for a premiere that hasn't aired
                    upcoming=entry.get("live_status") == "is_upcoming",
                )
            )
        return out
