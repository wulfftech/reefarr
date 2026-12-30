"""Which library files hold more than one episode, and which of those could.

Pure functions over what Sonarr answers for one series: its episodes, its episode files and its
runtime. Nothing here asks Sonarr anything or touches a file, so the splitter's process and the
page work from the same answer, and a test can hand it any shape Sonarr might send.

A **candidate** is a file Sonarr has mapped to two or more episodes: the episodes are grouped by
`episodeFileId`, and any group of two or more is one. Its episodes are put in season and number
order, and piece k of the file goes to episode k.

The **fit check** sets aside a candidate that can't be what Sonarr says it is. A file fails when
its length per episode is under `SHORT` of every reference the series has:

- TVDB's runtime for the series (Sonarr's `runtime`, in minutes);
- the median length of the series' single-episode files;
- with three or more candidates in the series, their median length per episode.

No one of these is enough alone. Arthur's and Top Wing's TVDB runtime is a half-hour while their
stories run 11 to 13 minutes, and Arthur's only single-episode files are its one-story specials,
at 26 minutes: against either, every Arthur file would look short. Against all three, about 2% of
a real library's candidates fail, and each one's pictures
showed a mapping problem: 22:30 half-hours mapped to four or more episodes, a
file holding one episode and its credits mapped to two, and the like. Those are listed
with no cut offered. Fixing the mapping is Sonarr's job.

Sonarr's answers are read the way a state file is: a value of the wrong shape is no value, and
nothing here raises on one. An episode whose id or file id isn't a whole number is no episode, a
file with no usable length has none ("no length", which the measurement can still fill in), and a
series runtime that isn't a positive number is no reference.
"""

from __future__ import annotations

import math
import re
import statistics
from dataclasses import dataclass, field

# A file is short when its length per episode is under this share of every reference. On the
# box's library (2026-11-05) the 16 short files come to 0.51 of their nearest reference at most
# (a Loud House half-hour mapped to four episodes), and the lowest that fits is 0.73 (a Rugrats
# file of three episodes), so this sits in the gap with room either way.
SHORT = 0.6
# How many candidates a series needs before their own median length per episode is a reference:
# with one or two, a single mapping problem would be most of its own yardstick.
OWN_MEDIAN_FROM = 3


@dataclass(frozen=True)
class Episode:
    id: int
    season: int
    number: int
    title: str = ""
    monitored: bool = False

    @property
    def ident(self) -> str:
        """5x18, the way the page and the log write an episode."""
        return f"{self.season}x{self.number:02d}"


@dataclass
class Candidate:
    file_id: int
    series_id: int
    path: str
    size: int | None
    # in piece order: season, then number
    episodes: list = field(default_factory=list)
    # seconds, from Sonarr's mediaInfo.runTime; None where it has none
    length: float | None = None
    # the rest is only for a file verification found to hold more than Sonarr has it on (held.py):
    # the one episode it is on, where each episode's still is in the file, the files its pieces
    # would replace ({id, ident, file_id, file}), and why it can't be split
    linked: int | None = None
    at: list = field(default_factory=list)
    replaces: list = field(default_factory=list)
    blocked: str | None = None

    @property
    def mapped(self) -> list:
        """The ids of the episodes Sonarr has the file on."""
        return [e.id for e in self.episodes] if self.linked is None else [self.linked]

    @property
    def ident(self) -> str:
        """5x18-19, or 1x26-2x01 when the episodes cross a season; 1x36+1x35 for a held file,
        whose stories run in any order."""
        if self.linked is not None:
            return "+".join(e.ident for e in self.episodes)
        first, last = self.episodes[0], self.episodes[-1]
        if first.season == last.season:
            return f"{first.ident}-{last.number:02d}"
        return f"{first.ident}-{last.ident}"


def _id(value) -> int | None:
    """A Sonarr id: a whole number of 1 or more. A bool is not one, and neither is a "5"."""
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        return None
    return value


def _count(value) -> int | None:
    """A season or episode number: a whole number of 0 or more (season 0 is the specials)."""
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        return None
    return value


_RUN_TIME = re.compile(r"\A(?:(\d{1,2}):)?([0-5]?\d):([0-5]\d)(?:\.\d+)?\Z")


def run_time(value) -> float | None:
    """Sonarr's mediaInfo.runTime ("23:38", "1:02:03", "0:45:12.345") as seconds, or None.

    Sonarr writes it as h:mm:ss with the hours left off under an hour. Anything else, a zero
    included, is no length: a file Sonarr couldn't read (one whose
    header is damaged) has an empty one."""
    if not isinstance(value, str):
        return None
    m = _RUN_TIME.match(value.strip())
    if not m:
        return None
    hours, minutes, seconds = int(m.group(1) or 0), int(m.group(2)), int(m.group(3))
    total = hours * 3600 + minutes * 60 + seconds
    return float(total) if total > 0 else None


def _file_length(f: dict) -> float | None:
    info = f.get("mediaInfo")
    return run_time(info.get("runTime")) if isinstance(info, dict) else None


def candidates(series_id: int, episodes, files) -> list[Candidate]:
    """Every file of this series that Sonarr has mapped to two or more episodes, in the order of
    their first episode. `episodes` and `files` are Sonarr's answers for the series as they came;
    a file the episodes point at that isn't among `files` (deleted between the two asks) is not
    a candidate, since there would be nothing to cut."""
    by_id = {}
    for f in files if isinstance(files, list) else []:
        if isinstance(f, dict) and _id(f.get("id")) is not None:
            by_id[f["id"]] = f
    groups: dict[int, list[Episode]] = {}
    for e in episodes if isinstance(episodes, list) else []:
        if not isinstance(e, dict):
            continue
        eid, fid = _id(e.get("id")), _id(e.get("episodeFileId"))
        season, number = _count(e.get("seasonNumber")), _count(e.get("episodeNumber"))
        if None in (eid, fid, season, number):
            continue
        title = e.get("title") if isinstance(e.get("title"), str) else ""
        groups.setdefault(fid, []).append(
            Episode(eid, season, number, title, e.get("monitored") is True))
    out = []
    for fid, eps in groups.items():
        f = by_id.get(fid)
        # one episode twice is still one episode: a duplicated row in Sonarr's answer must not
        # turn an ordinary file into a split
        eps = sorted({e.id: e for e in eps}.values(), key=lambda e: (e.season, e.number))
        if len(eps) < 2 or f is None:
            continue
        path = f.get("path") if isinstance(f.get("path"), str) else ""
        size = f.get("size") if _id(f.get("size")) is not None else None
        out.append(Candidate(fid, series_id, path, size, eps, _file_length(f)))
    out.sort(key=lambda c: (c.episodes[0].season, c.episodes[0].number, c.file_id))
    return out


def references(runtime_minutes, files, found: list[Candidate]) -> list[float]:
    """The lengths per episode this series' candidates are held against, in seconds. See the
    module docstring for why there are three."""
    out = []
    if (isinstance(runtime_minutes, (int, float)) and not isinstance(runtime_minutes, bool)
            and runtime_minutes > 0 and math.isfinite(runtime_minutes)):
        out.append(float(runtime_minutes) * 60)
    multi = {c.file_id for c in found}
    singles = [length for f in (files if isinstance(files, list) else [])
               if isinstance(f, dict) and _id(f.get("id")) not in multi
               and (length := _file_length(f)) is not None]
    if singles:
        out.append(statistics.median(singles))
    per = _per(found)
    if len(per) >= OWN_MEDIAN_FROM:
        out.append(statistics.median(per))
    return out


def _per(found: list[Candidate]) -> list[float]:
    return [c.length / len(c.episodes) for c in found if c.length]


def fit(length: float | None, episodes: int, refs: list[float]) -> str:
    """"fits", "short" or "no length". A series with no reference at all fits: there is nothing
    to call it short against, and the measurement and the pictures are the check."""
    if not length or length <= 0:
        return "no length"
    per = length / episodes
    if refs and all(per < SHORT * r for r in refs):
        return "short"
    return "fits"


def overlinked(runtime_minutes, files, found: list[Candidate], own: dict) -> dict:
    """{file id: how many episodes it has the length of, at least one} for the candidates on too many:
    the ones short by every reference, and by the run times of the file's own episodes, `own` ({file
    id: the mean in seconds of those TVDB has}). A half-hour of two stories on 19 has the
    length of two.

    The count is by the shortest reference, less what the short files themselves make of the
    candidates' median: a series with several of them would have each hold more than it does."""
    refs = references(runtime_minutes, files, found)

    def held_to(c: Candidate) -> list[float]:
        return [*refs, own[c.file_id]] if own.get(c.file_id) else refs
    short = [c for c in found if fit(c.length, len(c.episodes), held_to(c)) == "short"]
    if len(_per(found)) >= OWN_MEDIAN_FROM:
        median = refs.pop()  # the candidates' own, which references() puts last
        whole = _per([c for c in found if c not in short])
        if len(whole) >= OWN_MEDIAN_FROM:
            refs.append(statistics.median(whole))
        elif not refs:
            refs.append(median)
    return {c.file_id: max(round(c.length / min(held_to(c))), 1) for c in short}
