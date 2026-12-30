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

# What follows a number where the label is for several episodes: "S1 E1-E5", "Season 6 Episode 13-15",
# "Season 1 Ep 1 & 5", "S1E1 + S1E5", "1x04-05". First what joins the two, then the second one.
_JOIN = re.compile(r"\s*(?P<dash>[-\u2010-\u2015~]|\b(?:to|thru|through)\b)\s*"
                   r"|\s*(?:&|\+|,|/|\band\b)\s*", re.I)
# a second number with its own season: another "S1E5", "Season 1 Episode 5" or "1x05"
_WHOLE_AGAIN = re.compile(
    r"(?:s\s*(\d{1,4})\s*[.\-_]?\s*e(?:ps?|pisodes?)?\.?\s*(\d{1,4})"
    r"|(?:series|season)\s*(\d{1,4})\s*[,:;.\-|]?\s*(?:eps?|episodes?)\.?\s*(\d{1,4})"
    r"|(\d{1,4})\s*x\s*(\d{1,3}))\b", re.I)
# one with the label alone: "E5", "Ep 5", "Episode 5"
_LABELLED_AGAIN = re.compile(r"e(?:ps?|pisodes?)?\.?\s*(\d{1,4})\b", re.I)
_BARE_AGAIN = re.compile(r"(\d{1,4})\b")
# a bare number is a second episode only where it ends what it is in: "S1E3 & 5 Little Ducks" and
# "S2E3 - 101 Dalmatians" go on into a title. A date and a "5.1" go on into another number
_ENDS = re.compile(r"\s*(?:$|(?![.\-/]\s*\d)[|()\[\],:;.\-\u2010-\u2015]|(?:&|\+|and\b)\s*\d"
                   r"|(?:full|complete|final|episodes?|eps?)\b)", re.I)
_ENDS_NOT = re.compile(r"[.\-/]\s*\d")
_ONE_MORE = re.compile(r"-(\d{1,4})\b")
_PLURAL = re.compile(r"eps", re.I)
# what a video of several episodes calls itself
_TOGETHER = re.compile(r"\b(?:compilation|marathon|double|triple)\b", re.I)
# the most episodes a range is believed for where nothing else says it is one: past it, the second
# number is something else ("S2026E23 - Episode 512", "S1E3, 2024")
_LONGEST_RANGE = 30


def _several(title: str, m: re.Match, season: int, episode: int) -> bool:
    """Whether the number `m` found is the first of several: a range or a list of episodes. The
    video is all of them, so its label is no claim on the first alone.

    Refusing a video that is one episode is the safer mistake, and still one: where a second number
    could as well be a title, a date, a count ("Episode 3/10") or a year, the label is for one."""
    join = _JOIN.match(title, m.end())
    if join is None:
        return False
    dash, at = join.group("dash"), join.end()
    tight = join.group(0) == dash
    again = _WHOLE_AGAIN.match(title, at)
    if again:
        said = [int(g) for g in again.groups() if g is not None]
        # "1x05" is only read as one beside its own season: "640x480" is a picture's size
        return said != [season, episode] and (again.group(5) is None or said[0] == season)

    # a show put up whole starts at 1 and can be longer. A later season's first episode can have its
    # number over the whole show beside it ("S3E1 - Episode 53")
    from_the_first = episode == 1 and season == 1

    def ranged(n: int) -> bool:
        return 0 < n - episode <= _LONGEST_RANGE

    again = _LABELLED_AGAIN.match(title, at)
    if again:
        # after a dash it can be a title of its own ("S2026E23 - Episode 512"), so only a range
        n = int(again.group(1))
        return ranged(n) or n > episode and (tight or from_the_first) if dash else n != episode
    again = _BARE_AGAIN.match(title, at)
    if not again:
        return False
    n = int(again.group(1))
    ends = _ENDS.match(title, again.end()) is not None
    if not dash:
        # "2/3" is as likely the second of three
        return ends and ranged(n) and "/" not in join.group(0)
    if not (ranged(n) or n > episode and from_the_first and n < 1900):
        return False
    together = _TOGETHER.search(title, again.end()) is not None
    if tight:
        # "3-4" whatever follows, and "3-4-5"; "5-12" where it ends there, and not "S1E5-12 Angry Men"
        last, end = n, again.end()
        while (more := _ONE_MORE.match(title, end)) and int(more.group(1)) == last + 1:
            last, end = last + 1, more.end()
        return n == episode + 1 and _ENDS_NOT.match(title, end) is None or ends or together
    # "13 - 15" may be episode 13, called "15"
    return together or ends and (dash.isalpha() or _PLURAL.search(m.group(0)) is not None)


def _read(title: str | None) -> tuple[tuple[tuple[int, int], tuple[int, int]] | None, bool]:
    """(_find()'s answer, whether the number is a label for several episodes)."""
    for pattern in _PATTERNS if title else ():
        m = pattern.search(title)
        if not m:
            continue
        season, episode = int(m.group(1)), int(m.group(2))
        # E0 doesn't exist, and season 0 is specials — which this is never
        # asked about, because wanted() filters them out before matching
        if season <= 0 or episode <= 0:
            continue
        # a label for several episodes states no one episode, however else it could be read
        if _several(title, m, season, episode):
            return None, True
        return ((season, episode), m.span()), False
    return None, False


def _find(title: str | None) -> tuple[tuple[int, int], tuple[int, int]] | None:
    """((season, episode), (start, end) of the text that said so), or None."""
    return _read(title)[0]


def several(title: str | None) -> bool:
    """Whether a title's number is a label for several episodes, which parse() reads as none."""
    return _read(title)[1]


def parse(title: str | None) -> tuple[int, int] | None:
    """(season, episode) a title states, or None.

    First pattern to hit wins, and they're ordered by how unambiguous they are.
    A title carrying two different claims ("S1E1 ... 2x03") is not something any
    of these can adjudicate, so the most explicit spelling decides. A label for
    several episodes ("S1 E1-E5", "Season 1 Ep 1 & 5") states none of them: taken
    as its first, a two-hour video went onto one episode.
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
