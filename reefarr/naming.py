"""Building a filename Sonarr's parser will accept.

This is the whole trick. Get the release name right and Sonarr's normal import
path does the rest — matching, renaming, quality, Plex notify. Get it wrong and
you have a folder of orphaned mkvs and a media server that says 0 episodes.
"""

from __future__ import annotations

import re

# CIFS shares will happily accept these and then behave oddly.
# also strips the '?' off titles like "Socialist States of America?"
_SEPARATOR = re.compile(r"[/\\]")
_ILLEGAL = re.compile(r'[<>:"|?*\x00-\x1f]')
_SPACE = re.compile(r"\s+")

# TVDB fills unnamed episodes with "Episode 11", which is not a title — it's the
# absence of one, and it is actively harmful in a release name: Sonarr's parser
# reads a trailing "Episode 11" as an *absolute* episode number, discards the
# S2019E11 it already parsed, and comes back with season 0 and no episode match.
# Verified against Sonarr's own /parse: identical name, "Episode Eleven" instead,
# parses fine. Dropping it costs nothing — Sonarr matches on SxxExx and renames
# to its own scheme on import, so the title in our filename is decorative.
_PLACEHOLDER_TITLE = re.compile(r"^(?:episodes?|eps?)\.?\s*\d+$|^(?:tba|tbd|untitled)$", re.I)


# More titles that name nothing, from config.yml's placeholder_titles, casefolded. TVDB
# leaves some episodes "Unknown" (Planet America's), which the pattern above doesn't know
# and which a date match then reads as a title that contradicts the video's. Set once a
# process takes its config (use_placeholders); empty is the pattern alone.
_EXTRA_PLACEHOLDERS: frozenset[str] = frozenset()


def use_placeholders(titles) -> None:
    """Take config.yml's placeholder_titles as titles that name nothing, in this process."""
    global _EXTRA_PLACEHOLDERS
    _EXTRA_PLACEHOLDERS = frozenset(t.strip().casefold() for t in titles or () if t.strip())


def is_placeholder_title(title: str) -> bool:
    title = title.strip()
    return (not title or bool(_PLACEHOLDER_TITLE.match(title))
            or title.casefold() in _EXTRA_PLACEHOLDERS)


def sanitise(text: str) -> str:
    """Slashes become dashes, everything else illegal just goes.

    Deleting slashes turned a title like "Monday 2/2/2026" into "222026" — legal,
    parseable, and completely unreadable.
    """
    text = _SEPARATOR.sub("-", text or "")
    return _SPACE.sub(" ", _ILLEGAL.sub("", text)).strip().rstrip(".")


# Below this, calling something "480p" is a lie Sonarr then writes down.
#
# Sonarr takes the quality out of the release name and keeps it, even when
# mediainfo disagrees: nine Junior Vets files are 640x360 on disk and recorded
# as WEBDL-480p, because that is what this function used to return for anything
# under 700. Nothing self-corrects that later. SDTV is the rung Sonarr has for
# sub-480 content, it is allowed in the Streaming Rip profile, and it is true.
_SD_CEILING = 440


def quality_tag(height: int | None) -> str:
    """Map a pixel height onto the rung Sonarr recognises.

    Deliberately coarse — these are the rungs Sonarr's own parser reads out of a
    release name, not a faithful description of the file. But coarse is not the
    same as wrong: see _SD_CEILING.
    """
    h = height or 0
    if h >= 2000:
        return "WEBDL-2160p"
    if h >= 1000:
        return "WEBDL-1080p"
    if h >= 700:
        return "WEBDL-720p"
    if h >= _SD_CEILING:
        return "WEBDL-480p"
    return "SDTV"


def video_tag(vcodec: str | None) -> str:
    v = (vcodec or "").lower()
    if v.startswith(("avc", "h264")):
        return "h264"
    if v.startswith(("hev", "hvc", "h265")):
        return "h265"
    if v.startswith("av01"):
        return "AV1"
    if v.startswith("vp9"):
        return "VP9"
    return "h264"


def audio_tag(acodec: str | None) -> str:
    a = (acodec or "").lower()
    if a.startswith(("mp4a", "aac")):
        return "AAC 2.0"
    if a.startswith("opus"):
        return "Opus"
    if a.startswith("vorbis"):
        return "Vorbis"
    if a.startswith(("ac-3", "ac3")):
        return "AC3"
    return "AAC 2.0"


def release_name(
    series_title: str,
    season: int,
    episode: int,
    episode_title: str,
    height: int | None,
    vcodec: str | None,
    acodec: str | None,
    source: str,
    include_title: bool = True,
) -> str:
    """`Planet America - S2026E23 - Socialist States of America [WEBDL-720p][AAC 2.0][h264]-iview`

    The trailing `-source` lands in Sonarr as the release group, which is how you
    tell at a glance in the UI which episodes came from here and not a tracker.
    S{season:02d} keeps 4-digit "seasons" like 2026 intact — Sonarr parses those.

    The episode title is dropped when it's a placeholder, and include_title=False
    drops it outright — for when Sonarr's parser has told us the title is the
    thing confusing it (see runner._fulfil). Sonarr matches on SxxExx and renames
    on import, so a name without the title imports exactly the same.
    """
    title = sanitise(episode_title)
    stem = f"{sanitise(series_title)} - S{season:02d}E{episode:02d}"
    if include_title and not is_placeholder_title(title):
        stem += f" - {title}"
    # `source` goes through sanitise() like the two titles above it, and for the
    # same reason. It used to be interpolated raw on the grounds that it was
    # always one of three hard-coded names — which stopped being true when the
    # manual-grab page started taking it off a form. A "/" in it puts a path
    # separator in the release stem, and that stem is a filename: it reaches
    # staging.staged(), the ledger key, and downloader's final rename, so the
    # rename lands outside the staging directory or fails for a parent that
    # doesn't exist. Sanitising here is what makes that unreachable from
    # anywhere, rather than from one caller that remembered.
    return (f"{stem} [{quality_tag(height)}][{audio_tag(acodec)}][{video_tag(vcodec)}]"
            f"-{sanitise(source)}")
