"""Deciding which video is which episode.

Three keys, in order of how much we trust them:

1. air date       — where a source says outright that it's the broadcast date,
                     it's trusted to the day. Where it's only an upload or
                     publication timestamp (all of YouTube, and iview for
                     anything but a date-titled show), it's trusted within a few
                     days of the broadcast instead.
2. episode hint   — the number iview bakes into its video IDs (NC2607H*023*S00),
                     or prints in the subtitle ("Episode 36 ..."). The scheme
                     says neither which season nor, in the house code's case,
                     whether it's even counting within one — so a hint match is
                     guarded against two seasons reusing the same number.
3. title          — all YouTube gives us, and the only reason fuzzy matching is here

Air date wins because a broadcaster knows when it broadcast something. Titles get
edited, renumbered and clickbaited after the fact.

The exception, and the reason Drift below has two numbers instead of one: a date
that is merely a *publication* date says nothing about a broadcast years earlier.
An exact, unique title beats it outright in that direction.
"""

from __future__ import annotations

import collections
import datetime as dt
import difflib
import functools
import logging
import re
import unicodedata
from dataclasses import dataclass
from typing import NamedTuple

from . import naming, numbering
from .sonarr import Episode
from .sources import Candidate

log = logging.getLogger(__name__)

_PUNCT = re.compile(r"[^\w\s]")
_SPACE = re.compile(r"\s+")

# how many days an upload can trail its broadcast and still count as the same
# thing. ABC has uploaded same-day every time we've checked, so this hasn't had
# to fire in production yet — it exists for when that slips. a day or two of
# lag, not a week: apply_probe() fills a non-authoritative candidate's air_date
# from upload_date, and that's a different date to the broadcast by definition.
_UPLOAD_LAG_TOLERANCE_DAYS = 3

# iview's episode code leaks a number, not a season (NC2607H023S00 doesn't say
# which), so two seasons wanting the same episode number can both look like a hit
# on the one candidate — and whichever is processed first burns it. When neither
# side has a date to compare, the closest thing to evidence is whether the
# *episode* is recent enough to plausibly be sitting in iview's short-lived
# catalogue at all. Generous past the roughly two weeks iview actually keeps, so
# a grabber that's fallen behind doesn't misfire, but nowhere near the year that
# separates one season from the next.
_STALE_HINT_DAYS = 90

# How alike two titles have to be before a matching date is allowed to stand,
# when both sides have a title at all. Nowhere near fuzzy_threshold on purpose —
# see _titles_contradict. Not configurable: it isn't a tuning knob, it's the
# line between "the title was edited" and "that is a different video".
_DATE_MATCH_TITLE_FLOOR = 0.5


# How much more like the episode some *other* video in the same listing has to
# look before a stated season/episode number stops being believed. See
# _outranked_by_title. Measured rather than picked: on the listing that
# produced this rule the wrong claimant trailed the right video by 0.418, and
# on a listing where the number is the only evidence there is the gap is 0.000.
# Anything between those works; this sits nearer the safe end.
_NUMBERING_TITLE_MARGIN = 0.25


# The same handful of titles get normalised over and over — every candidate's
# title is normalised once per wanted episode, and vice versa. Deep-backfilling
# Tom Scott means 621 episodes x 755 candidates, so this is ~940k calls over
# ~1400 distinct strings. maxsize only has to comfortably exceed one listing
# plus one show's wanted list, or the cycling access pattern below would evict
# entries just before they're needed again.
@functools.lru_cache(maxsize=8192)
def normalise(text: str) -> str:
    text = unicodedata.normalize("NFKD", text or "")
    text = "".join(c for c in text if not unicodedata.combining(c))
    text = _PUNCT.sub(" ", text.lower())
    return _SPACE.sub(" ", text).strip()


# A label in front of the name: "Chapter 1: A Matter Of Gravity", "Episode 3 -
# The Pilot", "Part IV: Return", "Ep. 12 | Hats", "#7: Moles". It is a platform
# numbering its own list, nearly always redundant, and it is what kept
# CuriosityStream's "Chapter 1: A Matter Of Gravity" at 0.79 against TVDB's "A
# Matter Of Gravity" (Destination Moon, 2026-10-10), under a fuzzy_threshold of
# 0.82, and out of the exact pass altogether.
#
# Only at the very start, only a label word (or "#") with a number after it as
# digits, roman numerals to xxxix, or a word to twenty, and only with
# punctuation after that, so "Part 2 of the Story" and "Number Nine Dream"
# keep their words. A title that would be left empty, or with nothing but a
# placeholder ("Episode 3: TBA"), keeps its label too: then the label is all the
# title there is.
_NUMBER_WORDS = ("one|two|three|four|five|six|seven|eight|nine|ten|eleven|twelve|thirteen|"
                 "fourteen|fifteen|sixteen|seventeen|eighteen|nineteen|twenty")
_LABEL = re.compile(
    r"\s*(?:(?:chapter|chap|episode|ep|eps|part|pt|lesson|segment|install?ment|no|number)(?![a-z])"
    rf"\.?\s*(?:\d{{1,4}}|(?=[ivx])x{{0,3}}(?:ix|iv|v?i{{0,3}})|(?:{_NUMBER_WORDS})(?![a-z]))"
    r"|#\s*\d{1,4})"
    r"\s*[:|.)\-–—]+\s*",
    re.I | re.A,
)


@functools.lru_cache(maxsize=8192)
def strip_label(title: str | None) -> str | None:
    """The title without a leading "Chapter 1:" or the like, or None when it has
    none. See _LABEL."""
    found = _LABEL.match(title or "")
    if found is None:
        return None
    rest = title[found.end():].strip()
    if not normalise(rest) or naming.is_placeholder_title(rest):
        return None
    return rest


def comparable(ep_title: str, cand_title: str) -> tuple[str, str]:
    """The two titles as they should be compared: a label is dropped from one
    side when the other side doesn't carry one, and from neither otherwise.

    One-sided because that is when it is redundant: the label is the platform
    numbering its list, and the name after it is the one the other side has.
    Both sides labelled ("Part 1: The Siege" against "Part 2: The Siege") is
    where the label is the only thing telling two episodes apart, so it stays.
    The episode's side can be the labelled one as much as the video's: TVDB
    writes some series' titles with "Chapter N:" in them and the platform not.
    """
    ep_bare, cand_bare = strip_label(ep_title), strip_label(cand_title)
    if (ep_bare is None) == (cand_bare is None):
        return ep_title, cand_title
    return ep_bare or ep_title, cand_bare or cand_title


def title_ratio(a: str, b: str) -> float:
    a, b = comparable(a, b)
    return difflib.SequenceMatcher(None, normalise(a), normalise(b)).ratio()


# Words too common to prove anything about which show a video is for. "The
# Inbestigators" sharing "the" with every other title on a channel is not
# evidence; sharing "inbestigators" is.
_STOPWORDS = frozenset({
    "the", "a", "an", "and", "or", "of", "in", "on", "at", "to", "for", "with",
    "is", "it", "s", "au", "uk", "us", "series", "season", "episode", "show",
})


def significant_words(text: str) -> list[str]:
    return [w for w in normalise(text).split() if w and w not in _STOPWORDS]


# Below this, a significant word has to match as a whole word rather than as a
# substring. Substring matching is what makes "Bluey" find "Blueys" and
# "Junior Vets" find "JuniorVets", and it is worth having — but "The O.C."
# normalises to the words "o" and "c", and those two letters are substrings of
# very nearly every string in English. A catalogue sweep matched "ABC News at
# Noon", "ABC Singsong" and "ABC of with David Wenham" to "The O.C." on exactly
# that, 723 times out of 755.
_SUBSTRING_MIN = 3


def names_series(title: str, series_title: str) -> bool:
    """Does this video title claim to be for this series?

    Every significant word of the series name has to be in there, not any of
    them — "Junior Vets" against a channel full of other kids' shows matches
    half of them on "junior" alone, and matched "Let's Play ... | Vet" on "vet".

    Substring rather than word equality for anything long enough to mean
    something, because the whole reason this is needed is channels that bury the
    name in decoration: "Junior Vets | S1E1", "... | FULL EPISODE | ZeeKay
    Education". One- and two-letter words are matched whole — see _SUBSTRING_MIN.
    """
    words = significant_words(series_title)
    if not words:
        return False
    haystack = normalise(title)
    present = set(haystack.split())
    return all(
        (w in haystack) if len(w) >= _SUBSTRING_MIN else (w in present)
        for w in words
    )


# "Walking With Dinosaurs (2025)" is how TVDB disambiguates a remake and
# "Utopia (AU)" how it disambiguates a country; ABC calls them "Walking With
# Dinosaurs" and "Utopia". Both suffixes are metadata that leaked into a title.
#
# Stripping the country does mean "The Office (US)" and "The Office (UK)" land
# on the same string. That is the right trade for both callers: the verdict form
# has already picked one series, and a catalogue sweep saying "you have
# something called The Office" is a better answer than calling it missing.
_TRAILING_QUALIFIER = re.compile(
    r"\s*\((?:(?:19|20)\d{2}|[A-Z]{2,3})\)\s*$"
)


def strip_qualifier(title: str | None) -> str:
    """Drop a trailing "(2025)" or "(AU)" — a disambiguator, not part of a name."""
    return _TRAILING_QUALIFIER.sub("", (title or "").strip())


# the old name, kept because it reads better at the two call sites that only
# ever cared about the year
strip_year = strip_qualifier


# CuriosityStream files some shows as one collection per season, and says which
# in the title: "Deadly Science (Season 2)". That is not a disambiguator the way
# "(2025)" is — it is the one fact a collection otherwise never states (see
# sources/curiositystream.py) — so it is read, not dropped, and strip_qualifier
# deliberately leaves it alone. titles_agree and manage.in_sonarr's exact pass
# both lean on strip_qualifier, and neither should start treating every season
# of a show as the show.
#
# One form only, and strictly: one space, then "(Season N)" at the very end,
# with N from 1 and at most four digits (TVDB numbers some shows by year).
# ASCII only, because re.I on its own folds "ſeason" into "season". So
# "(Series 2)", "(Seasons 1-3)", "(Season 2) (AU)", "(Season 0)", a loose
# "Season 2", "Show(Season 2)" and "Show  (Season 2)" are not read, and a title
# carrying one is looked up exactly as it was before this existed. A range is
# several seasons, which one `season:` can't say; season 0 is TVDB's specials,
# which no collection is. The rest are forms nobody has seen yet, and the probe
# in tools/ lists every title it didn't read so they can be looked at first.
_SEASON_QUALIFIER = re.compile(r"(?P<base>.*\S) \(season (?P<number>[0-9]{1,4})\)", re.I | re.A)


def season_qualifier(title: str | None) -> tuple[str, int] | None:
    """("Deadly Science", 2) for "Deadly Science (Season 2)"; None for anything else.

    None as well when what is left isn't a name — ". (Season 2)" would otherwise
    ask TVDB about "." — because a base that normalises to nothing can only ever
    be a wrong lookup.
    """
    found = _SEASON_QUALIFIER.fullmatch((title or "").strip())
    if found is None:
        return None
    base, number = found.group("base"), int(found.group("number"))
    if number < 1 or not normalise(base):
        return None
    return base, number


def titles_agree(one: str | None, other: str | None) -> bool:
    """Are these two the same *show*? Not the same question as names_series.

    names_series asks whether a video title claims to be for a series, on a
    channel that carries eight other shows — so it is deliberately one-way and
    strict. This asks whether two show titles are the same show, where both
    sides are a real title somebody curated and neither is decoration.

    Either direction counts, because the two catalogues disagree about how much
    title to write down and neither is wrong: iview's "Junior Vets" against
    TVDB's "Junior Vets on Call" is a match, and so is the reverse.
    """
    one, other = strip_year(one), strip_year(other)
    if not one or not other:
        return False
    return names_series(one, other) or names_series(other, one)


@dataclass(frozen=True)
class Drift:
    """How far a candidate's date may sit either side of Sonarr's, in days.

    Two numbers rather than one because the two directions mean different
    things. A source publishing something *after* it aired is the ordinary shape
    of catch-up content — iview carries a 2019 series with this year's pubDate on
    it, and no window wide enough for that is a window worth having, so `later`
    is allowed to be None for "any amount". A source publishing something long
    *before* it aired is not a lag, it's a wrong match, so `earlier` always has
    a number on it.
    """

    earlier: int
    later: int | None


def _default_drift(cand: Candidate) -> Drift:
    """What to allow when the match wasn't made on something stronger than dates.

    An authoritative date IS the broadcast date, so any drift at all means the
    ID scheme lied or the show got renumbered — believe the date. An inferred
    one is just an upload timestamp, which trails a broadcast by a day or two
    even when everything else is right.
    """
    if cand.date_authoritative:
        return Drift(0, 0)
    return Drift(_UPLOAD_LAG_TOLERANCE_DAYS, _UPLOAD_LAG_TOLERANCE_DAYS)


def _hint_season_ok(ep: Episode, cand: Candidate) -> bool:
    """Would a hint match on cand plausibly be for ep's season? Yes when unsure.

    Deliberately compares dates rather than season numbers. Planet America numbers
    its seasons by calendar year, so `cand.air_date.year == ep.season` would work
    here — and would silently reject every hint match on any normally-numbered
    S01/S02 show, which is most of them. Two seasons reusing episode 23 are a year
    apart; that shows up in the dates without assuming anything about numbering.
    """
    if ep.air_date is None:
        return True  # unsure: wanted() only lets one through for ignore_air_date
    if cand.air_date is not None:
        limit = 0 if cand.date_authoritative else _UPLOAD_LAG_TOLERANCE_DAYS
        return abs((cand.air_date - ep.air_date).days) <= limit
    # nothing resolved yet, so the only evidence is whether the episode is recent
    # enough to plausibly still be sitting in iview's short-lived catalogue
    return (dt.date.today() - ep.air_date).days <= _STALE_HINT_DAYS


def cheap_match(ep: Episode, candidates: list[Candidate]) -> tuple[Candidate, str] | None:
    """Match without spending a request. Hint first, then title."""
    # Only ever the number within the season. iview's house code sometimes
    # counts across the whole show instead (CK1904H036S00 is The Inbestigators'
    # S02E16, its 36th episode), and matching Sonarr's absoluteEpisodeNumber
    # against it was tried and reverted: the hint fires before the title does,
    # so on a catch-up show it claimed the right video by the weaker key and
    # then confirm() shot it down on the publication date — 25 matches became 0.
    # Reach for it again only with a show whose titles can't do the job.
    for c in candidates:
        if c.episode_hint is not None and c.episode_hint == ep.number and _hint_season_ok(ep, c):
            return c, "episode-hint"

    ep_norm = normalise(ep.title)
    if not ep_norm:
        return None

    if naming.is_placeholder_title(ep.title):
        # "Episode 1" is the absence of a title, and a candidate literally
        # called "Episode 1" on a channel carrying nine shows is not the same
        # episode — it's the same absence. Numbering is the key for these; see
        # numbering_match.
        return None

    # compared as comparable() has them, so a "Chapter 1:" on one side only
    # doesn't stand between two titles that are otherwise the same
    # and never a video whose source states it is another episode (_numbered_otherwise):
    # 10's "S18 Ep. 60 - Pressure Test" is E60, and a wanted E65 of the same title
    # took it whenever E65's own card wasn't up yet
    exact = [c for c in candidates
             if c.title and len({normalise(t) for t in comparable(ep.title, c.title)}) == 1
             and not _numbered_otherwise(ep, c)]
    if len(exact) == 1:
        return exact[0], "title-exact"
    if exact:
        # two candidates with the same title is not a match, it's a coin toss —
        # and a title-exact match is trusted enough to override a date (see
        # Drift), so it has to actually be unique to have earned that. Fall
        # through and let the date or fuzzy pass decide with its narrower window.
        log.debug("%s: %d candidates share the title %r — not treating it as exact",
                  ep.title, len(exact), ep.title)
    return None


def claimed_numbering(cand: Candidate, series_title: str | None) -> tuple[int, int] | None:
    """The (season, episode) this candidate claims to be, or None.

    Two ways a candidate can claim one, and they need different guards.

    A source that *states* it — CuriosityStream reads "Episode 3" off the API
    for a collection the config already pinned to a season — needs no guard
    here on whose number it is. That source was configured for this one series;
    there is nothing else it could be talking about.

    That premise is only as good as whoever wrote the entry, and it is not
    always a person any more: the scan can write a collection's `season:` off its
    "(Season N)" title (manage.read_seasons). So the guard for this case lives
    upstream, where the entry is written — manage.resolve_one and
    manage.sourceable, which is why their bar is the highest in the project. A
    collection attached to the wrong series with a season on it doesn't match
    nothing here; every "Episode k" in it claims SNNEkk.

    The one check after that is numbering_match's, and it is partial: it
    refuses a claimant whose own title names a different episode of the series
    (see _title_names), and a stated number is held to it like any other. So a
    right series under the wrong season is caught, because the collection's
    titles are TVDB's, and a collection of some other show is not, because
    none of its titles is an episode Sonarr has. It is a net under the
    upstream guard and not a reason to relax it.

    A number *printed in a title* is the opposite situation. It comes off a
    channel that carries nine other shows, most of which also have an "S1E1",
    and the only thing separating them is whether the title names the series.
    So that guard is not optional — without it, Junior Vets S1E1 matches the
    first S1E1 on the channel, whatever show it belongs to.
    """
    if cand.numbering is not None:
        return cand.numbering
    if not series_title or not cand.title:
        return None
    if not names_series(cand.title, series_title):
        return None
    return numbering.parse(cand.title)


def _outranked_by_title(ep: Episode, cand: Candidate,
                       candidates: list[Candidate]) -> bool:
    """Does something else in this listing look far more like this episode than
    the video claiming its number does?

    The question numbering needs answered, and not the one _titles_contradict
    answers. That one asks whether the claimant disagrees with the episode,
    which is true in two opposite situations: the claimant belongs to a
    different show, and the claimant is a label that names no episode at all.
    A re-upload channel produces the second on every row — "Puppy Rescue"
    against "Junior Vets | S1E1" scores 0.357, well under the veto's floor —
    so using it here would break the channels this key exists for.

    Asking the listing instead separates them, because the two situations
    differ in what *else* is on the channel. Where a number points at the wrong
    show, the right video is usually sitting there too, named: the official Mr
    Men channel carries the classic series as "Mr Men, Mr Happy" (0.696) beside
    the 2008 reboot's 'The Mr Men Show "Flying" (S1 E1)' (0.278), and the gap
    says plainly which one the episode is. Where the channel only ever labels,
    every row scores alike and the gap is zero — there is no better evidence,
    so the number stands.

    A placeholder Sonarr title opts out: "Episode 1" can't be more like one
    video than another, and that is the case numbering was written for. What a
    series can turn on for that case is numbering_match's placeholder_veto.
    """
    if not ep.title or naming.is_placeholder_title(ep.title) or not cand.title:
        return False
    mine = title_ratio(ep.title, cand.title)
    best = max((title_ratio(ep.title, c.title) for c in candidates
                if c.title and c.id != cand.id), default=0.0)
    return best - mine >= _NUMBERING_TITLE_MARGIN


# TVDB writes an episode that has a different name in each market as one
# string: "Boo Boos (US); Doctors and Nurses (UK)". A video can be called by
# either half, so both are names. Only split where every piece ends in one of
# TVDB's "(US)" / "(UK)" markers (strip_qualifier's own), because a semicolon
# in any other title is punctuation and "Rock; Paper; Scissors" has one name.
@functools.lru_cache(maxsize=8192)
def _episode_names(title: str) -> tuple[str, ...]:
    """Every name an episode answers to, normalised. Nearly always just the one."""
    whole = normalise(title)
    pieces = [p.strip() for p in title.split(";")]
    if len(pieces) > 1 and all(_TRAILING_QUALIFIER.search(p) for p in pieces):
        names = [whole] + [normalise(strip_qualifier(p)) for p in pieces]
        return tuple(dict.fromkeys(n for n in names if n))
    return (whole,) if whole else ()


def _readings(cand: Candidate, series_title: str | None) -> tuple[str, str]:
    """What the uploader called the video, read two ways, both normalised:
    (core, whole). The core is the title without its number and without the
    show's name, "" when nothing else is left. The whole is without the number
    only.

    The number and the show's name are decoration as far as the question is
    concerned. The number is what is being weighed against the name, and the
    show's name is on every row of a channel that carries one show, so leaving
    it in scores every row alike and hides the one word that differs: 'The Mr
    Men Show "Sleep" (S1 E47)' scores 0.30 against "Sleep" and 0.26 against
    "Sightseeing". That is the core, and it is what other episodes are looked
    for in.

    It is the wrong reading for the episode the number names, when that
    episode's own title begins with the show's name. "Junior Vets Rescue" and
    "Franklin's Big Day" lose the name from the claimant's title and not from
    Sonarr's, and 'rescue' or 's big day' no longer looks like either. A
    title that is exactly the slot's would be refused for the other episode
    called "Rescue". So the slot also gets the whole, with the name left in.

    The name comes out only as the whole phrase, with or without its "The",
    and only the once. A title that holds the name some other way ("JuniorVets",
    or the words apart) keeps it, which drags the scores taken against it down.
    A title that holds it twice keeps the second: "Junior Vets Rescue | Junior
    Vets" is the episode called "Junior Vets Rescue" with the channel after it,
    and taking both out would leave 'rescue', which is some other episode's
    title to the letter. The usual outcome of any of these is a miss, and a
    miss leaves the number standing.
    """
    whole = normalise(numbering.strip(cand.title))
    text = f" {whole} "
    # longest first: names_series wants a "2025" in the title when the series
    # has one, so a channel that writes it leaves it in the phrase to remove
    full, plain = normalise(series_title), normalise(strip_qualifier(series_title))
    for name in (full, full.removeprefix("the "), plain, plain.removeprefix("the ")):
        if name and f" {name} " in text:
            text = text.replace(f" {name} ", " ", 1)
            break
    return text.strip(), whole


class _TitleNames(NamedTuple):
    """What a claimant's own title says about which episode it is."""
    own: bool               # it is the title of the episode its number names
    other: Episode | None   # it is not, and it is this other episode's instead


# a label, or no way to tell: names no episode, so the number is all there is
_NAMES_NOTHING = _TitleNames(False, None)


def _title_names(
    ep: Episode, cand: Candidate, series_title: str | None,
    episodes: list[Episode] | None, threshold: float, *, on_placeholder: bool = False,
) -> _TitleNames:
    """The episode this claimant's own title names, and whether it is `ep`.

    The question _outranked_by_title cannot ask, because it only knows the
    listing. On 2026-09-28 the Mr. Men Show's two playlists held only videos
    that had been imported already, each one printing an "(S1 En)" that is not
    TVDB's number for the episode it is named after, and eight of them took a
    wanted slot: 'The Mr Men Show "Sleep" (S1 E47)' went onto S01E47
    "Sightseeing". The listing had no better video for "Sightseeing" in it, so
    nothing outranked the claimant. Sonarr had the answer the whole time:
    "Sleep" is S01E04, and has a file. The claimant names a different episode.

    Refused only when both halves hold: the title matches some other episode
    (exactly, or past `threshold`, which is the operator's fuzzy bar and the
    same one a title has to clear to be believed anywhere else), *and* it does
    not match the episode its number names. Not "matches the other one better".
    A title that matches both is where it says it is, and that is what keeps
    the ordinary cases out of this: "Part 1" against "Part 2" (0.83), "Rescue"
    against "Rescue 2" (0.86), and a title that TVDB simply uses twice in a
    series, all clear the bar in both directions and none is refused.

    The two halves are not read alike (see _readings). Other episodes are
    looked for in the title with the show's name out of it, which is the
    reading that finds "Sleep". The numbered episode is looked for in that
    and in the title with the name left in, and either is a match, so a slot
    called "Junior Vets Rescue" is never refused for another called "Rescue".
    The second reading can only ever spare a claimant, never refuse one, and
    that is why it is safe to be generous: the show's name is on both sides of
    that comparison and lifts the score of anything, and a lift that spares a
    number leaves it standing, which is all the number alone would have done.

    Every episode of the series counts as something a video can be named
    after, deliberately. A file on it is the incident. An unmonitored one is
    still that episode's name: unmonitoring is the operator changing what gets
    downloaded, not what the video is called, and the stopgap on the day of
    the Mr. Men case was to unmonitor these very eight. A special (season
    0) is an episode too, and a video whose title is the special's is not the
    numbered one; nothing here grabs a special, so refusing costs no download.

    Opts out where _outranked_by_title does and for the same reason: a
    placeholder Sonarr title ("Episode 3") names nothing, so the number is
    the only evidence there is, and that is the case numbering was written for.
    A placeholder among the others is not a name a title can match either. A
    claimant with nothing left after its show and number ("Junior Vets | S1E1")
    is a label rather than a name, and a channel of labels is left alone.

    `own` is what numbering_match needs when the claimant is the only one left
    standing: see there for why a title that names nothing is not enough then.

    `on_placeholder` lets a placeholder `ep` through, for _season_misnumbered,
    which reads only `other`: whether the claimant's title is some other episode's
    is the same question for "Episode 8" as for a titled `ep`, and has the same
    answer. `own` means nothing there, since "Episode 8" is nobody's name.
    """
    placeholder = not ep.title or naming.is_placeholder_title(ep.title)
    if not episodes or not cand.title or (placeholder and not on_placeholder):
        return _NAMES_NOTHING
    core, whole = _readings(cand, series_title)
    if naming.is_placeholder_title(core):
        return _NAMES_NOTHING

    def held_against(reading: str):
        # the episode is seq1 and the claimant seq2, as title_ratio has them and
        # as fuzzy_match insists: ratio() is not symmetric. The claimant is the
        # one held still, so difflib indexes it once for the whole list.
        seq = difflib.SequenceMatcher()
        seq.set_seq2(reading)

        def matches(title: str) -> bool:
            for name in _episode_names(title):
                if name == reading:
                    return True
                seq.set_seq1(name)
                # the upper bounds first, as in fuzzy_match: a series can be
                # hundreds of episodes and nearly none of them are close
                if (seq.real_quick_ratio() >= threshold and seq.quick_ratio() >= threshold
                        and seq.ratio() >= threshold):
                    return True
            return False
        return matches

    named_by_core = held_against(core)
    if named_by_core(ep.title) or (whole != core and held_against(whole)(ep.title)):
        return _TitleNames(True, None)
    return _TitleNames(False, next(
        (other for other in episodes
         if not naming.is_placeholder_title(other.title) and named_by_core(other.title)), None))


def _season_misnumbered(
    ep: Episode, series_title: str | None, listing: list[Candidate],
    episodes: list[Episode], threshold: float,
) -> tuple[Candidate, Episode, Episode] | None:
    """A video in `listing` showing that the listing doesn't number `ep`'s season
    as TVDB does: (the video, the episode its number names, the episode its own
    title names instead). None when no video shows it.

    The evidence numbering_match's placeholder_veto asks for. It is the question
    _title_names asks of a claimant, asked of every video the listing numbers for
    the season: a number is wrong when the title beside it is another episode's
    and not the numbered one's. A placeholder episode can't answer that about its
    own claimant, but the season's titled episodes can, and the claimant's title
    can still be another episode's (on_placeholder). Bondi Vet's re-upload channel
    calls Cook Islands "Season 7 Ep 8", and Cook Islands is TVDB's S07E10: that
    one video shows the season's numbers wrong, and so would a titled neighbour
    of it named for some other episode of the season than its number.

    Only the season, because a channel's numbering can go wrong from one season
    on and be TVDB's before it: Bondi Vet's agrees to season 6. Only a number
    Sonarr has, since there is no episode to hold the title against otherwise;
    and a video whose title names nothing (a label, or a name TVDB doesn't have)
    shows nothing either way. `listing` is every video the source returned,
    as numbering_match's `listing` is and for the same reason: the videos that
    show a channel's numbering are the ones its episodes have already taken.
    """
    slots = {(e.season, e.number): e for e in episodes if e.season == ep.season}
    for cand in listing:
        try:
            slot = slots.get(claimed_numbering(cand, series_title))
        except TypeError:
            # a number that can't be hashed is no pair Sonarr has (see the
            # runner's waited_on): Candidate.numbering is a field anything can set
            continue
        if slot is None:
            continue
        named = _title_names(slot, cand, series_title, episodes, threshold, on_placeholder=True).other
        if named is not None:
            return cand, slot, named
    return None


# How many of a season's titled episodes have to have a number taken by one show and a
# video named for them by another before _numbered_by_another_show believes it. One could
# be a clip named after its episode beside a channel that labels with names of its own.
_ANOTHER_SHOW_WITNESSES = 2


def _numbered_by_another_show(
    ep: Episode, cand: Candidate, series_title: str | None, listing: list[Candidate],
    episodes: list[Episode], threshold: float,
) -> list[tuple[Episode, Candidate, Candidate]] | None:
    """What shows that the season `cand` prints a number for is another show's, as
    (the titled episode, the video that took its number, the video named for it), or
    None when the listing doesn't show it.

    For a placeholder `ep` alone, whose own claimant nothing else can doubt. One
    show's name can hold another's: the official Mr Men channel carries the classic
    series unnumbered, as "Mr Men, Mr Happy", and the 2008 reboot as 'The Mr Men
    Show "Flying" (S1 E1)', whose title names "Mr Men" too. A titled episode is
    saved from the reboot by _outranked_by_title, and "Episode 1" can't be. But the
    season's titled episodes show whose numbers those are: E01's is on a video named
    for nothing the series has, while E01's own video sits there with no number.

    Everything about it leans towards leaving a number alone, because unlike
    placeholder_veto no series asks for it:

      * only a number printed in a title. One a source states was attached to the
        series by whoever configured it (claimed_numbering).
      * only a claimant with a name of its own that is no episode's here. A bare
        label ("Junior Vets | S1E1") may be the right one, and one named for another
        episode of this series is a channel misnumbering this show, which is
        placeholder_veto's question and off unless a series asks it.
      * nothing, when any video the listing numbers for the season is named for the
        episode its number names: then the numbers are this show's, at least there.
      * _ANOTHER_SHOW_WITNESSES titled episodes, not one.

    A season with no titled episodes, or a channel that carries only the other show,
    has nothing to show it, and the number stands as it did.
    """
    if cand.numbering is not None:
        return None

    def names_another_shows(slot: Episode, video: Candidate) -> bool | None:
        """None where the video is named for `slot` itself."""
        says = _title_names(slot, video, series_title, episodes, threshold, on_placeholder=True)
        if says.own:
            return None
        return says.other is None and not naming.is_placeholder_title(_readings(video, series_title)[0])

    if not names_another_shows(ep, cand):
        return None
    slots = {e.number: e for e in episodes
             if e.season == ep.season and e.title and not naming.is_placeholder_title(e.title)}
    taken: dict[int, Candidate] = {}
    unnumbered: list[Candidate] = []
    for video in listing:
        if video.numbering is not None or not video.title:
            continue
        if numbering.several(video.title):
            # a double says neither whose the numbers are nor that it has none
            continue
        if numbering.parse(video.title) is None:
            unnumbered.append(video)
            continue
        claim = claimed_numbering(video, series_title)
        slot = slots.get(claim[1]) if claim is not None and claim[0] == ep.season else None
        if slot is None:
            continue
        foreign = names_another_shows(slot, video)
        if foreign is None:
            return None
        if foreign:
            taken.setdefault(slot.number, video)
    shown = []
    for number, video in taken.items():
        named = next((v for v in unnumbered
                      if _title_names(slots[number], v, series_title, episodes, threshold).own), None)
        if named is not None:
            shown.append((slots[number], video, named))
            if len(shown) == _ANOTHER_SHOW_WITNESSES:
                return shown
    return None


# A show whose episodes are at least this many days apart can be told by its number when
# its card is dated a day out (_a_day_out): the next episode is nowhere near.
_WEEKLY_DAYS = 7


def _a_day_out(ep: Episode, cand: Candidate, listing: list[Candidate],
               episodes: list[Episode]) -> bool:
    """Whether a card that states `ep`'s number and is dated the day before or after it
    is still `ep`'s: 10 has Have You Been Paying Attention?'s S14E12 on the Tuesday and
    TVDB on the Monday, and every other card of the two seasons on the day.

    Only for a show whose episodes are at least a week apart. In one that airs on two
    days running, a source that counts one more or one fewer than Sonarr has every card
    a day from the episode its number names, and each would land on its neighbour: that
    is the shape _dated_otherwise is there to refuse. With a week between episodes the
    neighbour's card is six days off at the nearest, whichever way both are out.

    "Weekly" is asked of the whole season, so that a daily show isn't taken for one
    around a break or a gap in Sonarr's list, and of every other episode near this one,
    a special included. An episode of the season with no date could be anywhere, so
    then nothing is said to be weekly. And a card for another episode on `ep`'s own day
    means the source had one on that day, so this one isn't out by a day.
    """
    if abs((cand.air_date - ep.air_date).days) != 1:
        return False
    season = [e.air_date for e in episodes if e.season == ep.season]
    if None in season or len(season) < 2:
        return False
    season.sort()
    if any((after - before).days < _WEEKLY_DAYS for before, after in zip(season, season[1:])):
        return False
    if any(abs((e.air_date - ep.air_date).days) < _WEEKLY_DAYS for e in episodes
           if e.season != ep.season and e.air_date is not None):
        return False
    return not any(c.date_authoritative and c.air_date == ep.air_date for c in listing)


def _dated_otherwise(ep: Episode, cand: Candidate, episodes: list[Episode] | None,
                     listing: list[Candidate]) -> bool:
    """Can't a candidate that states both a number and its broadcast day be
    this episode by either?

    10's date-titled cards are the only ones that do ("Mon 08 Sep", with
    "episode-18" in its address), and either key alone has put one on the
    wrong episode. By number: where 10 counts one more or one fewer than
    Sonarr, each card lands on its neighbour, a week from its own date. By
    date: on a day Sonarr has two episodes, the first of them takes it. And
    where both are offset on a day with two episodes, number and date can
    agree and still be the wrong one, which nothing in a listing can show.

    So such a candidate is this episode only where its number is (it is
    matched by numbering_match and nothing else: see date_match), its date is
    the episode's, or a day out in a weekly show (_a_day_out), and Sonarr has
    no other episode that day. `episodes` is the
    series' whole list, specials included, as numbering_match takes it;
    without it there is no telling whether the day is shared, and the
    candidate is left alone. confirm() wouldn't catch any of this, because its
    date comparison is off unless the series asks for it.
    """
    # asked only of a candidate claiming this episode's number (numbering_match)
    if not cand.date_authoritative:
        return False
    if cand.air_date is None or ep.air_date is None or episodes is None:
        return True
    if cand.air_date != ep.air_date:
        return not _a_day_out(ep, cand, listing, episodes)
    return sum(1 for e in episodes if e.air_date == ep.air_date) > 1


def numbering_match(
    ep: Episode, candidates: list[Candidate], series_title: str | None,
    listing: list[Candidate] | None = None,
    episodes: list[Episode] | None = None,
    fuzzy_threshold: float = 0.82,  # config.py's default; the runner passes the operator's
    placeholder_veto: bool = False,  # the series' placeholder_numbering_veto; off as it ships
) -> tuple[Candidate, str] | None:
    """A season/episode number the source states, or prints in a title.

    Free — it reads the listing and nothing else. Exactly one candidate may
    claim the number, for the same reason title-exact insists on being unique:
    two is a coin toss, not a match.

    Season *and* episode, never a bare episode number. "Episode 11" on its own
    can't be placed without assuming which season it belongs to, and that guess
    is what episode_hint already makes carefully, with a date to check it
    against (see _hint_season_ok). This key has no such excuse available —
    which is why a source stating a number has to state a season with it.

    A claimant the listing itself argues against is dropped before the count —
    see _outranked_by_title. `listing` is what that question is asked of, and
    it is every candidate the source returned rather than the ones still
    unclaimed: "does this channel name its episodes" is a fact about the
    channel, and the videos that answer it are exactly the ones earlier
    episodes have already taken. Asked of the unclaimed remainder instead, the
    last episode of a series gets a different answer from the first — which is
    how the one episode genuinely absent from a channel still ended up matching
    another show's video, every similar title having been consumed before its
    turn came. It defaults to `candidates` for callers with nothing else to
    hand. names_series is the only other guard here and it
    cannot catch that case, because it asks whether the title contains the
    series name and a title can contain it while belonging to another show
    entirely: one show's name is sometimes a subset of another's. "The Mr Men
    Show" — the 2008 reboot, its own TVDB series — contains both words of
    "Mr Men", so all 103 numbered reboot videos on the official channel passed
    the guard and claimed a classic episode's slot. Every one of the 28 wanted
    episodes matched the wrong show, and nothing downstream would have caught
    it: confirm() skips the date comparison unless the series asked for it, and
    a duration floor passes videos that are too *long* (664s against 450s).

    A claimant is dropped as well when its own title names a different episode
    of the series — see _title_names. That is the question the listing
    can't answer, because the video an episode is named after is often not in
    the listing at all: on 2026-09-28 eight already-imported Mr. Men videos
    took eight wanted episodes by their printed numbers, and the only thing
    that knew better was Sonarr's own list. So `episodes` is the series' whole
    list, files and specials and unmonitored included, not the wanted ones the
    runner plans with. Left out, this behaves as it does without a listing.
    `fuzzy_threshold` is the bar "names" is measured against, the same
    number that decides a fuzzy match everywhere else.

    Dropping a claimant can leave exactly one, and the one left wins, where two
    would be a coin toss. That is already so for a claimant that is outranked,
    and it is what should happen when the survivor is right: 'The Mr Men Show
    "Farm" (S1 E9)' beside 'The Mr Men Show "Sleep" (S1 E9)' is S01E09. It is
    not enough when the survivor merely names nothing. A claimant was just
    shown to be numbered by some other scheme than TVDB's, and a bare label
    ("Mr Men | S1E9") or a title Sonarr has no episode for gets nothing from
    that but the same number, which is the one thing that has been shown to be
    wrong. So after a claimant is dropped for naming another episode, the one
    left stands only if its own title matches the episode it claims; otherwise
    the ambiguity is left as it was. A channel where nothing was dropped for
    that reason is untouched, and so is one of labels.

    A placeholder title ("Episode 8") has neither check: nothing in the listing
    can look more like it than anything else, and it is nobody's own title. So
    a lone claimant takes it on the number, which is right on a channel that
    numbers as TVDB does and wrong on one that doesn't. Bondi Vet's re-upload
    channel calls Cook Islands, TVDB's S07E10, "Season 7 Ep 8", and S07E08 is
    "Episode 8" on TVDB, so Cook Islands went onto S07E08. `placeholder_veto`
    (a series' placeholder_numbering_veto, off unless it sets it) refuses such a
    claim when some video in the listing numbered for the same season, the
    claimant among them, is named for a different episode than its number
    names: see _season_misnumbered. That is what the drift looks like from
    inside one listing. A season where no video shows it keeps its claims, so a
    channel of labels and one whose numbers are TVDB's are untouched, and a
    titled episode is left to the checks above. It needs `episodes`, and does
    nothing without it.

    One refusal on a placeholder isn't a setting: a number printed by another show
    whose name holds this one's, where the season's titled episodes show it. See
    _numbered_by_another_show.
    """
    want = (ep.season, ep.number)
    whole = listing if listing is not None else candidates
    claiming = [c for c in candidates
                if claimed_numbering(c, series_title) == want and not _dated_otherwise(ep, c, episodes, whole)]
    # only paid when something actually claims the number, which on a channel
    # that names rather than labels is nothing at all
    hits: list[tuple[Candidate, bool]] = []  # and whether its own title matches this episode
    outranked = renamed = 0
    for c in claiming:
        if _outranked_by_title(ep, c, whole):
            outranked += 1
            continue
        says = _title_names(ep, c, series_title, episodes, fuzzy_threshold)
        if says.other is not None:
            renamed += 1
            log.debug(
                "%s S%02dE%02d (%r): %r is named for S%02dE%02d (%r), not this episode — "
                "ignoring its number",
                series_title, ep.season, ep.number, ep.title, c.title,
                says.other.season, says.other.number, says.other.title,
            )
            continue
        hits.append((c, says.own))
    if outranked:
        log.debug(
            "%s S%02dE%02d (%r): %d of %d candidates claiming that number are "
            "outranked by another video's title — ignoring them",
            series_title, ep.season, ep.number, ep.title, outranked, len(claiming),
        )
    if len(hits) == 1:
        cand, vouched = hits[0]
        if renamed and not vouched:
            log.debug(
                "%s S%02dE%02d (%r): %d of %d candidates claiming that number are named for "
                "other episodes, and the one left, %r, names nothing this episode answers "
                "to — not trusting its number",
                series_title, ep.season, ep.number, ep.title, renamed, len(claiming), cand.title,
            )
            return None
        # last, and only for the one claimant about to stand: each costs a pass over the
        # season's numbered videos, held against the series' whole list
        placeholder = episodes and (not ep.title or naming.is_placeholder_title(ep.title))
        if placeholder:
            anothers = _numbered_by_another_show(ep, cand, series_title, whole, episodes, fuzzy_threshold)
            if anothers is not None:
                slot, took, named = anothers[0]
                log.debug(
                    "%s S%02dE%02d (%r): %r has S%02dE%02d's number and %r is named for it (%r), so the "
                    "numbers printed for season %d are another show's, and %r has only its number: "
                    "not trusting it",
                    series_title, ep.season, ep.number, ep.title, took.title, slot.season, slot.number,
                    named.title, slot.title, ep.season, cand.title,
                )
                return None
        if placeholder and placeholder_veto:
            shown = _season_misnumbered(ep, series_title, whole, episodes, fuzzy_threshold)
            if shown is not None:
                video, numbered_as, named = shown
                log.debug(
                    "%s S%02dE%02d (%r): %r is numbered S%02dE%02d and named for S%02dE%02d (%r), so "
                    "this listing doesn't number season %d as TVDB does, and %r has only its "
                    "number — not trusting it (placeholder_numbering_veto)",
                    series_title, ep.season, ep.number, ep.title, video.title, numbered_as.season,
                    numbered_as.number, named.season, named.number, named.title, ep.season, cand.title,
                )
                return None
        if cand.date_authoritative and cand.air_date != ep.air_date:
            log.info("%s S%02dE%02d: its source dates it %s and Sonarr %s, taken on its number",
                     series_title, ep.season, ep.number, cand.air_date, ep.air_date)
        return cand, "numbering"
    if hits:
        log.debug(
            "%s S%02dE%02d: %d candidates claim that number — not trusting any of them",
            series_title, ep.season, ep.number, len(hits),
        )
    return None


# How alike the words two titles don't share have to be to read as one word spelt two
# ways ("Colour" / "Color", 0.91) rather than two different words ("Bears" / "Beavers",
# 0.83): see words_differ. A difflib ratio, as everything here is.
_SPELT_TWO_WAYS = 0.85


def _uncut(title: str) -> str:
    """A title that ends in an ellipsis, less the word the ellipsis cut: Sonarr has some of
    Planet America's long titles cut at a length ("...a Biden-Trump debate specia…"), and
    what is left of the last word is no word to compare."""
    stripped = title.rstrip()
    for mark in ("…", "..."):
        if stripped.endswith(mark):
            return stripped[: -len(mark)].rsplit(None, 1)[0] if " " in stripped else stripped[: -len(mark)]
    return title


def _run_together(title: str) -> str:
    """The title's words with nothing between them, stopwords out: "Zip Line" and
    "Zipline" read the same."""
    return "".join(significant_words(title))


def words_differ(ep_title: str | None, cand_title: str | None) -> bool:
    """Does the episode's title have a word the video's lacks, other than one the video
    spells another way?

    For the fuzzy pass's words veto (config.yml's fuzzy_words_veto). A show whose titles
    follow a formula scores over the threshold on the formula alone, and the word that
    names the episode is the one that differs: against Paw Patrol's 577 TVDB titles, 10's
    listing gave 65 fuzzy picks on 2026-11-03, very nearly all of them another episode
    ("Pups Save the Bears" <- "Pups Save The Beavers", "Pups Save a Lonely Ghost" <- "Pups
    Save A Ghost"). A video's title is the episode's plus whatever its uploader adds, so
    words only the video has are never a reason here; a word only the episode has is,
    unless what the video has instead is the same word spelt another way.
    """
    if not (ep_title and cand_title):
        return False
    ep_title, cand_title = _uncut(ep_title), _uncut(cand_title)
    # one word written two ways: "Zip Line" / "Zipline", "Rain Dance" / "Raindance",
    # "Cat-astrophe" / "Catastrophe", "6E" / "6 E" (normalise has made the hyphen a space)
    if _run_together(ep_title) == _run_together(cand_title):
        return False
    mine, theirs = set(significant_words(ep_title)), set(significant_words(cand_title))
    only_mine, only_theirs = mine - theirs, theirs - mine
    if not only_mine:
        return False
    if not only_theirs:
        return True
    return title_ratio(" ".join(sorted(only_mine)), " ".join(sorted(only_theirs))) < _SPELT_TWO_WAYS


def fuzzy_match(ep: Episode, candidates: list[Candidate], threshold: float,
                words_veto: bool = False) -> tuple[Candidate, str] | None:
    """The last resort, and the expensive one: every candidate against one episode.

    Written the way difflib intends that to be done, because a deep backfill makes
    it the hot loop of the whole program — 621 wanted Tom Scott episodes against
    755 candidates is nearly half a million comparisons, and done naively that's
    ~40 seconds per series per run.

    The work is done by real_quick_ratio/quick_ratio, which are *upper bounds* on
    the real ratio and cheap enough to be free — the first is a length check. A
    pair that can't even in principle beat what we already have is dropped before
    the real comparison runs, and since only a score above `threshold` can win at
    all, that's nearly everything. Measured at Tom Scott's scale: 35s -> 4.2s,
    every episode picking the identical candidate at an identical score.

    The episode stays seq1 and the candidate seq2, matching title_ratio's
    argument order exactly. ratio() is NOT symmetric — difflib indexes the second
    sequence, so swapping them changes scores. Putting the episode in seq2 would
    let difflib index it once and reuse it across candidates, which is faster
    still (1.8s), and it silently rescored things: a 0.65 match appeared where
    the old code found none. Not worth it. Don't swap them.
    """
    if not ep.title or naming.is_placeholder_title(ep.title):
        # fuzzy-matching "Episode 1" against a listing is asking which of these
        # nine shows you meant, and getting a confident answer
        return None
    ep_norm = normalise(ep.title)
    if not ep_norm:
        return None

    seq = difflib.SequenceMatcher()
    seq.set_seq1(ep_norm)

    best, best_score = None, 0.0
    for c in candidates:
        if not c.title:
            continue
        if words_veto and words_differ(ep.title, c.title):
            continue
        # a video its source says is another episode is that episode (cheap_match)
        if _numbered_otherwise(ep, c):
            continue
        # a label on one side only comes off (comparable), which can be the
        # episode's side; seq1 is cheap to change, it is seq2 difflib indexes
        mine, theirs = (normalise(t) for t in comparable(ep.title, c.title))
        if seq.a != mine:
            seq.set_seq1(mine)
        seq.set_seq2(theirs)
        # nothing below the threshold can win, and nothing below the current best
        # can improve on it — so that's the bar an upper bound has to clear
        floor = max(threshold, best_score)
        if seq.real_quick_ratio() < floor or seq.quick_ratio() < floor:
            continue
        score = seq.ratio()
        if score > best_score:
            best, best_score = c, score
    if best is not None and best_score >= threshold:
        return best, f"title-fuzzy:{best_score:.2f}"
    return None


def _titles_contradict(ep: Episode, cand: Candidate) -> bool:
    """True when both sides name the episode and the names share almost nothing.

    date_match exists for sources whose titles are no use — iview's date-titled
    shows hand over no title at all, and this never fires for them. But when
    both sides *do* have a real name for the episode and those names have
    nothing in common, a matching date is a coincidence rather than evidence.

    It happens systematically, not rarely. TVDB dates a web series by whatever
    convention a volunteer picked, and Tom Scott's run exactly 7 days early — so
    an episode with no exact-title match lands on its neighbour's upload and
    takes it. Eleven of thirteen air-date matches in production were the wrong
    video that way, including one that handed the Mars rover episode's video to
    the episode after it.

    The bar is deliberately far below fuzzy_threshold. This is not a title
    match, it's a veto on nonsense, and it has to leave room for a title that
    was edited after upload — "This Video Has 72,234,419+ Views" became
    "77,044,676" and is still the same video. The wrong ones scored 0.28-0.37.
    """
    if not (ep.title and cand.title):
        return False
    if naming.is_placeholder_title(ep.title):
        # "Episode 30" says nothing about which episode it is, so it can't
        # contradict anything either
        return False
    return title_ratio(ep.title, cand.title) < _DATE_MATCH_TITLE_FLOOR


def _a_year(season) -> bool:
    return isinstance(season, int) and not isinstance(season, bool) and 1900 <= season <= 2199


def seasons_by_year(candidates: list[Candidate], episodes: list[Episode]) -> int:
    """Restate, in Sonarr's numbers, each number a source states with its season
    as a year: (2026, 23) is Sonarr's (14, 23) where S14E23 is the one episode
    numbered 23 that aired in 2026. For a source whose seasons are years and
    Sonarr's are counted (year_seasons on the source). How many it restated.

    Only a number Sonarr's own list can place is restated: an episode of that
    number that aired in that year, and only one, in a season that isn't the
    year itself (one that is needs nothing). Anything else keeps the number the
    source stated, which _numbered_otherwise still holds against every episode
    that isn't that year's, so a card this can't place matches nothing rather
    than the wrong episode. The date passes still want the card's day to be the
    episode's: this changes which number a card states, not what else it has
    to agree with. `episodes` is Sonarr's whole list where there is one, so an
    episode with a file still counts against a second of the same number and
    year.
    """
    placed: dict[tuple[int, int], set[int]] = {}
    for ep in episodes:
        if ep.air_date is not None and ep.season > 0:
            placed.setdefault((ep.air_date.year, ep.number), set()).add(ep.season)
    restated = 0
    for cand in candidates:
        numbering = cand.numbering
        # a number that isn't two ints states nothing this can place (the hostile
        # matrix hands one in), and one that can't be hashed can't be looked up
        if not (isinstance(numbering, (tuple, list)) and len(numbering) == 2
                and _a_year(numbering[0]) and isinstance(numbering[1], int)
                and not isinstance(numbering[1], bool)):
            continue
        seasons = placed.get((numbering[0], numbering[1]), set())
        if len(seasons) == 1 and (season := next(iter(seasons))) != numbering[0]:
            cand.numbering = (season, numbering[1])
            restated += 1
    return restated


# a title that is a number and nothing more ("Episode 9361"), as TVDB has a daily show's
_NUMBER_TITLE = re.compile(r"(?:episode|ep)\.?\s*#?(\d{1,6})", re.I)


def numbers_by_day(candidates: list[Candidate], episodes: list[Episode], cut: bool = False) -> int:
    """Restate, in Sonarr's numbers, the number of each card whose title is its broadcast day,
    where Sonarr has one episode that day and the source one card: 10's Neighbours "episode-9361",
    on the 9th, is Sonarr's S41E229. For a date-titled show the source numbers its own way
    (match_by_day on the source). How many it restated.

    Only a day that names one of each. Sonarr's is every episode it has, a special and one with a
    file included, and the source's is every card it lists, so a day of two episodes, or of a
    card listed twice with nothing to say it is one episode, keeps the numbers the source stated,
    which match nothing where they aren't Sonarr's. Nor is a special given a number. With `cut`,
    a listing that stopped at its limit, the oldest day it reaches may have another card past
    the end, and is left alone.

    Nor is any card touched where one of them states a number Sonarr has. There the source and Sonarr
    may well count alike and be a day apart, and going by the day would give every card to its
    neighbour, where its number and its day disagreeing refuses it. One is enough: the cards Sonarr
    has no episode for yet would go to a neighbour as the rest would.

    TVDB titles some shows' episodes with the source's own count ("Episode 9361" for S41E229).
    Where the title is such a number, and not just the episode's place in its season, it has to be
    the card's: a show whose days are one out from Sonarr's says so there and nowhere else.

    `episodes` is Sonarr's whole list where there is one. The card's day still has to be the
    episode's for the match itself (_dated_otherwise): this changes which number it states."""
    on: dict[dt.date, list[Episode]] = {}
    for ep in episodes:
        if ep.air_date is not None:
            on.setdefault(ep.air_date, []).append(ep)
    dated = [c for c in candidates if c.date_authoritative and c.air_date is not None]
    cards = collections.Counter(c.air_date for c in dated)
    known = {(e.season, e.number) for e in episodes}
    alike = [c for c in dated if any(c.numbering == pair for pair in known)]
    if alike:
        log.info("%d of %d dated card(s) state a number Sonarr has, so none is numbered by its day "
                 "(match_by_day)", len(alike), len(dated))
        return 0
    oldest = min(cards) if cut and cards else None
    restated = 0
    for cand in dated:
        there = on.get(cand.air_date, [])
        numbering = cand.numbering
        if (len(there) != 1 or cards[cand.air_date] != 1 or there[0].season <= 0
                or cand.air_date == oldest
                # a number that isn't two states nothing there is to restate
                or not (isinstance(numbering, (tuple, list)) and len(numbering) == 2)):
            continue
        ep = there[0]
        counted = _NUMBER_TITLE.fullmatch((ep.title or "").strip())
        if counted and int(counted.group(1)) not in (ep.number, numbering[1]):
            continue
        cand.numbering = (ep.season, ep.number)
        restated += 1
    return restated


def _numbered_otherwise(ep: Episode, cand: Candidate) -> bool:
    """Does the source state outright that this video is some other episode?

    Candidate.numbering is a number the source states, not one read out of a
    title (see claimed_numbering), and a date is weaker evidence than that.
    It matters where a source states a number and also lists a date, which is
    10: MasterChef's "S18 Ep. 60" is published the night it airs, so once S18E60
    has its file that card is free, and the next night's S18E61, not on 10 yet,
    is within the ±3 days of the approximate pass. It would take the card every
    cycle until 10 put up the real one, and Sonarr would keep the wrong file. A
    title can't veto it (_titles_contradict), because a placeholder has none.
    """
    numbering = cand.numbering
    # a number that isn't two ints states nothing (the hostile matrix hands one in):
    # the passes that ask this are free passes, and a raise out of one fails the series
    if not (isinstance(numbering, (tuple, list)) and len(numbering) == 2):
        return False
    return tuple(numbering) != (ep.season, ep.number)


# How alike two videos dated one day have to be to read as one video listed twice
# (one_video_twice): a length the same to a minute, and a title nearly the same where
# they have one. A day of a show's two episodes differs in one or the other.
_SAME_LENGTH_SECONDS = 60
_SAME_TITLE = 0.9


# a number as a title writes it once normalise() is done: digits (in "s3e4" too), a word, a numeral
_TITLE_NUMBER = re.compile(rf"\d+|\b(?:{_NUMBER_WORDS}|(?=[ivx])x{{0,3}}(?:ix|iv|v?i{{0,3}}))\b", re.A)


def _title_numbers(title: str) -> list[str]:
    return [n.lstrip("0") for n in _TITLE_NUMBER.findall(normalise(title))]


def one_video_twice(tied: list[Candidate]) -> bool:
    """Whether videos one listing dates the same day look like one video listed twice:
    every length the same to a minute, and every title nearly the same with the same
    numbers in it, as far as they have them. Then taking the first of them is right
    whichever it is. The numbers, because "The Siege, Part 1" and "The Siege, Part 2" are
    as alike as titles get and are two videos."""
    lengths = [c.duration for c in tied if isinstance(c.duration, (int, float))]
    if lengths and max(lengths) - min(lengths) > _SAME_LENGTH_SECONDS:
        return False
    titles = [c.title for c in tied if c.title]
    return all(title_ratio(titles[0], t) >= _SAME_TITLE
               and _title_numbers(titles[0]) == _title_numbers(t) for t in titles[1:])


def date_match(ep: Episode, candidates: list[Candidate],
               refuse_ties: bool = False) -> tuple[Candidate, str] | None:
    """Needs resolved candidates — upload_date only comes from a full probe.

    Never a candidate that states its number and its broadcast day (10's
    date-titled cards): numbering_match has had it already, held to its day
    (_dated_otherwise), and all this pass could add is choosing between two
    such cards of one number, which numbering_match refuses as a coin toss.

    Two or more videos dated the episode's day are a coin toss of the same kind,
    and the first is taken. With `refuse_ties` (config.yml's refuse_date_ties, off
    unless set) none is taken, unless they look like one video listed twice
    (one_video_twice), where the first is right whichever it is. Measured on the
    box on 2026-10-21 (tools/measure_matching.py), of 41 episodes whose day had a
    tie in one source's listing, 20 were one video twice (all Planet America) and
    21 different videos: Superwog's season 3 and its specials, every one dated one
    day with up to nine videos on it, and three Planet America days of two episodes.
    A refused tie is not tried against the days around it either: the episode's own
    day had videos, and they were the question."""
    if ep.air_date is None:
        return None
    usable = [c for c in candidates
              if not _titles_contradict(ep, c) and not _numbered_otherwise(ep, c)
              and not (c.numbering is not None and c.date_authoritative)]
    same_day = [c for c in usable if c.air_date == ep.air_date]
    if same_day:
        if refuse_ties and len(same_day) > 1 and not one_video_twice(same_day):
            log.info("S%02dE%02d: %d different videos are dated its day, so none is taken "
                     "by date (refuse_date_ties)", ep.season, ep.number, len(same_day))
            return None
        return same_day[0], "air-date"
    # exact wins outright above. a tolerance window only makes sense for a
    # source whose date was never a promise about the broadcast in the first
    # place — an authoritative source that's off by even a day is just wrong.
    for c in usable:
        if (
            c.air_date is not None
            and not c.date_authoritative
            and abs((c.air_date - ep.air_date).days) <= _UPLOAD_LAG_TOLERANCE_DAYS
        ):
            return c, "air-date-approx"
    return None


def confirm(ep: Episode, cand: Candidate, drift: Drift | None = None,
            check_air_date: bool = True) -> str | None:
    """Sanity check a resolved candidate. Returns a reason to reject, or None.

    `drift` widens what the dates are allowed to disagree by, for when the match
    was made on something stronger than a date — see runner's _drift. None means
    work it out from the candidate alone.

    `check_air_date` False drops the date comparison entirely, whatever `drift`
    says. It exists because on iview the date is frequently not a claim about
    the broadcast at all: a season arrives in one drop, so every episode of
    Dr Karl's How Things Work S01 carries 2025-01-07 against TVDB's weekly
    dates, and the gap grows by seven days an episode until no window can hold
    it. A date that means "when we uploaded the box set" cannot confirm or deny
    anything, and the honest thing is to stop consulting it rather than widen
    the tolerance until it always passes.

    This defaults to True while SeriesSpec.check_air_date defaults to False, and
    the two are answering different questions. This one is "check everything you
    know how to check", which is what a checking function should do when nobody
    said otherwise. The series default is a policy about iview, decided in
    config.py where the rest of the policy lives.

    The DRM check is not optional and runs first. Nothing about an unreliable
    date makes an encrypted stream downloadable.
    """
    if cand.has_drm:
        return "DRM"
    if not check_air_date:
        return None
    if not (cand.air_date and ep.air_date):
        return None

    # a source that says outright this is the broadcast date doesn't get talked
    # out of it by a title match. That pairing can't actually arise today —
    # iview only claims authority for date-titled rows, and those have no title
    # to match on — but the invariant is cheap to keep honest.
    if drift is None or cand.date_authoritative:
        drift = _default_drift(cand)
    # signed, and the sign carries the argument: positive means the source has
    # it dated later than Sonarr does
    delta = (cand.air_date - ep.air_date).days
    if delta < -drift.earlier or (drift.later is not None and delta > drift.later):
        return f"air date mismatch (source {cand.air_date}, sonarr {ep.air_date})"
    return None
