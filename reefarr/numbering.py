"""Reading a season/episode number a source states outright.

Sonarr owns the numbering and YouTube has never heard of it, so the key ladder in
docs/matching.md matches on names and dates, and a number is the exception. That holds for
a show's own channel, where a video is called what the episode is called.

It stops holding on a re-upload channel, which labels instead of naming:

    Junior Vets | S1E1
    Get Squiggling | Series 2, Episode 10 | FULL EPISODE | ZeeKay Education
    Adiboo Mission Earth S1 EP46 FULL EPISODE | ZK Education
    Milly, Molly Season 1 Episode 26 | FULL EPISODE | ZeeKay Education

There is no title in any of those to match on, and for a show whose TVDB
entries are "Episode 1".."Episode 10" there's nothing on Sonarr's side either.
Both halves are numbers, the uploader put them there deliberately, and refusing
to read them is how Junior Vets sat at 0 of 20 for a week.

So this is a deliberate, narrow exception rather than a change of mind: the
number is only believed when the same title also names the series (see
matcher.names_series), only one candidate in the listing claims that number, and
the rest of that title doesn't name some other episode of the show (see
matcher.numbering_match). A channel carrying eight other shows has an "S1E1"
for most of them.
"""

from __future__ import annotations

import re

# "S1E1", "S01E01", "S2026E23", "S1 EP46", "s01 e01". The season is allowed four
# digits because Planet America and Tom Scott are numbered by calendar year.
_SXXEYY = re.compile(r"\bs\s*(\d{1,4})\s*[\s.\-_]?\s*e(?:p|pisode)?\s*(\d{1,4})\b", re.I)

# "Series 2, Episode 10", "Season 1 Episode 26", "Series 4 Episode 9".
# Deliberately tolerant of the punctuation between the two halves, because every
# channel picks its own and they are all the same claim.
_WORDY = re.compile(
    r"\b(?:series|season)\s*(\d{1,4})\s*(?:[,:;.\-|]|\s)\s*(?:ep|eps|episode)\.?\s*(\d{1,4})\b",
    re.I,
)

# "1x04". Old habit, still in the wild.
_CROSS = re.compile(r"\b(\d{1,4})\s*x\s*(\d{1,3})\b", re.I)

_PATTERNS = (_SXXEYY, _WORDY, _CROSS)


def _find(title: str | None) -> tuple[tuple[int, int], tuple[int, int]] | None:
    """((season, episode), (start, end) of the text that said so), or None."""
    if not title:
        return None
    for pattern in _PATTERNS:
        m = pattern.search(title)
        if not m:
            continue
        season, episode = int(m.group(1)), int(m.group(2))
        # E0 doesn't exist, and season 0 is specials — which this is never
        # asked about, because wanted() filters them out before matching
        if season <= 0 or episode <= 0:
            continue
        return (season, episode), m.span()
    return None


def parse(title: str | None) -> tuple[int, int] | None:
    """(season, episode) a title states, or None.

    First pattern to hit wins, and they're ordered by how unambiguous they are.
    A title carrying two different claims ("S1E1 ... 2x03") is not something any
    of these can adjudicate, so the most explicit spelling decides.
    """
    found = _find(title)
    return None if found is None else found[0]


def strip(title: str | None) -> str:
    """The title with the number parse() read out of it taken out.

    What is left is what the uploader called the video, which is the half of
    it a number is being weighed against: 'The Mr Men Show "Booboos" (S1 E7)'
    is the one number and the one name, and matcher._title_names needs the name
    on its own. Only the text parse() acted on goes, so a title that states no
    number comes back as it was.
    """
    found = _find(title)
    if found is None:
        return (title or "").strip()
    start, end = found[1]
    return f"{title[:start]} {title[end:]}".strip()
