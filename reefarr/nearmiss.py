"""What an episode no source has came nearest to, said on its row and decided on nowhere.

fuzzy_threshold is a ratio over the whole length of both titles, so words a channel
puts on every title sink the short ones under it. The official Mr Men channel calls
its classic episodes "Mr Men, Mr Happy", which scores 0.696 against TVDB's "Mr Happy".
Read to its end, it holds 26 of that series' episodes that way, each video the
nearest title to its episode and every one short of the bar, and all their rows said
was "no source has it". Two things are worked out here for such a row:

* nearest: the nearest title left in the listings that holds the episode's whole
  title, and its score; and
* title_strip_for: one literal that, taken out of a YouTube source's titles the way
  title_strip takes it out, would make several of those episodes exact titles, and
  the video it would make each one's.

Nothing reads either but the words on the row and one line in the log. No match,
probe, cache entry or download depends on them, and both are worked out once the
passes are over, for the episodes they left unmatched, from what they left over:
see Runner._near_misses.

"Holds" is the one test of near: the episode's title, normalised the way the
matcher normalises it, is a whole phrase of the video's. So a row is never handed
a title that only looks like its episode's: against "Mr Dizzy", which the channel
does not have, the best score is 0.455, and it is "Mr Men, Mr Lazy"'s. A title
that holds the episode's title can still be another show's or another episode's,
though: read 40 deep, the same channel's nearest title to "Mr Happy" is a Mini
Adventures short, "Mr. Happy 😃 - Mr. Men Little Miss Mini Adventures - Season 2".
The price is a title spelled another way, "Mr Men, Mr Topsy Turvey" against TVDB's
"Mr Topsy Turvy" (0.778), which is not named. And it is cheap: against a synthetic
channel of 640 videos with all 650 episodes unmatched, the words took 0.16 to 0.18s
of a 6s plan, where the best score at or past 0.7 over every pair took 3.6 to 5.2s.

The nearest title is the one that scores highest, and a title_strip can make
another the episode's exact title. Where a channel lists "Mr Happy (Full Episode)"
and "Mr. Happy - Mr. Men Little Miss Mini Adventures", the full episode scores
higher and is the nearest, and " - Mr. Men Little Miss Mini Adventures", which the
channel's other shorts carry too, makes the short Mr Happy's exact title. So a row
that suggests a title_strip also names the title it would make that episode's exact
title, whenever that is not the title the row already names as nearest. That title
is the one to look at before setting the title_strip, because a channel's other
shows can share its episode names.
"""

from __future__ import annotations

import difflib
import re
import unicodedata
from collections.abc import Sequence
from decimal import ROUND_DOWN, Decimal

from . import naming
from .addresses import ADDRESS
from .matcher import comparable, normalise, significant_words, title_ratio
from .sonarr import Episode
from .sources import Candidate

# How many of a series' unmatched episodes one literal has to make exact titles
# before it is suggested. A title_strip says how a channel decorates its titles,
# and one or two titles are not a channel: the official Mr Men channel carries
# Mini Adventures as "Mr. Happy 😃 - Mr. Men Little Miss Mini Adventures - Season
# 2", and what follows "Mr. Happy" there makes that short an exact title for the
# classic episode. Each of those carries an emoji of its own, so none shares a
# literal with another. Three is no proof of the right show, though: the first
# season's shorts have no emoji, and five of them share " - Mr. Men Little Miss
# Mini Adventures". Read to its end, the channel's "Mr Men, " makes 26 and is
# the one suggested; read 40 deep, the default, the shorts' literal is the best
# there, which is why a listing that stopped at its catalogue_limit gets no
# suggestion (Runner._near_misses). A row that carries one names the title it
# would make that episode's exact title, and that is what to look at before
# using it.
MIN_GAIN = 3

# How much of a title goes on a row. The tracked-series page shows a row for every
# such episode of a series, and the one-shot report prints each as a line.
ROW_CHARS = 80

# Below this a word is too short to say that a title holding it is about this
# episode: names_series draws the same line for a series' name. "Up" is in "Grown
# Up Stuff".
_WORD_MIN = 3


def _phrase(title: str) -> str | None:
    """The episode's title as holding looks for it, normalised, or None when it is
    no title to look for: a placeholder ("Episode 3"), or one with no word of three
    letters or more that isn't one of the matcher's stopwords, which too many titles
    hold to mean anything ("Up", "On the Show")."""
    if naming.is_placeholder_title(title):
        return None
    if not any(len(word) >= _WORD_MIN for word in significant_words(title)):
        return None
    return normalise(title)


def nearest(episodes: Sequence[Episode], candidates: Sequence[Candidate]) -> dict[int, tuple[Candidate, float]]:
    """{episode id: (candidate, score)}: of the candidates whose title holds the
    episode's whole title, the one that scores highest, the first listed of those
    that score alike. An episode nothing holds is left out.

    The score is title_ratio's, the episode the first sequence and the candidate
    the second, as fuzzy_match has them, and with a label on one side only taken
    off as fuzzy_match takes it (matcher.comparable), so the score shown is the
    one the matcher held to the bar. The candidate is the one held still, so
    difflib indexes each title once and not once per episode, unless a label
    makes the pair read differently.
    """
    wanted = {}
    for ep in episodes:
        phrase = _phrase(ep.title)
        if phrase is not None:
            wanted[ep.id] = (phrase, f" {phrase} ", ep.title)
    found: dict[int, tuple[Candidate, float]] = {}
    seq = difflib.SequenceMatcher()
    for cand in candidates:
        if not cand.title:
            continue
        theirs = normalise(cand.title)
        padded = f" {theirs} "
        holds = [ep_id for ep_id, (_, whole, _) in wanted.items() if whole in padded]
        if not holds:
            continue
        seq.set_seq2(theirs)
        for ep_id in holds:
            phrase, _, title = wanted[ep_id]
            mine, as_listed = comparable(title, cand.title)
            if as_listed != cand.title:
                score = title_ratio(title, cand.title)
            else:
                seq.set_seq1(normalise(mine) if mine != title else phrase)
                score = seq.ratio()
            if ep_id not in found or score > found[ep_id][1]:
                found[ep_id] = (cand, score)
    return found


def title_strip_for(episodes: Sequence[Episode], pool: Sequence[Candidate],
                    left: Sequence[Candidate],
                    runtime: int | None = None) -> tuple[str, dict[int, Candidate]] | None:
    """(literal, {episode id: the video it makes that episode's exact title}), or
    None.

    `pool` is what one YouTube source's exact-title pass looks at (see
    _made_exact), its titles as the source cleaned them, and `left` the part of
    it the passes left over. A literal is what stands on one side of an
    episode's whole title in a title of `left`, with nothing the matcher reads on
    the other side: "Mr Men, " in "Mr Men, Mr Happy", and in "Mr Men, Mr Happy!"
    too, because a "!" or an emoji normalises to nothing. The ones found around
    at least MIN_GAIN episodes are tried, most found first, by doing what
    title_strip does to every title in the pool: an episode counts when exactly
    one video there then has its title, and that video is one that was left
    over. The literal that makes the most exact titles wins, the first tried of
    those that make as many, and one that makes fewer than MIN_GAIN is not
    suggested.

    The literal is worked out from the titles as listed, so it is what to take
    out on top of whatever title_strip the source already has: after it, as the
    last item of a list (after_the_one_it_has). The video is the
    one a row names after the literal when it isn't the nearest title the row
    names already (Runner._no_source_has_it): the nearest is the title that
    scores highest, and the literal can make another the exact one.
    """
    wanted = [(ep.id, phrase) for ep in episodes if (phrase := _phrase(ep.title)) is not None]
    titles = [(cand, f" {normalise(cand.title)} ") for cand in left if cand.title]
    # a title of `titles` with its accents off, by its place there: worked out
    # the first time it holds an episode's title, and kept for the others it holds
    unaccented: dict[int, tuple[str, list[int], list[int]]] = {}
    around: dict[str, int] = {}  # literal: how many episodes it was found beside, in the order first found
    for _ep_id, phrase in wanted:
        whole = f" {phrase} "
        # the phrase in the title with only its accents off (see _accents_off),
        # its case and punctuation as listed: normalise() made a space of
        # anything that isn't a letter, a digit or an underscore, so that is
        # what may stand between two of its words
        found = re.compile(r"(?<!\w)" + r"\W+".join(map(re.escape, phrase.split())) + r"(?!\w)", re.I)
        beside: dict[str, None] = {}
        for at, (cand, padded) in enumerate(titles):
            if whole not in padded:
                continue
            if at not in unaccented:
                unaccented[at] = _accents_off(cand.title)
            sides = _around(cand.title, unaccented[at], found)
            if sides is None:
                continue
            # one side is the literal, and the other has to be nothing to the
            # exact-title pass, which reads it through normalise() as well
            before, after = sides
            if normalise(before) and not normalise(after):
                beside[before] = None
            elif normalise(after) and not normalise(before):
                beside[after] = None
        for literal in beside:
            around[literal] = around.get(literal, 0) + 1
    best: tuple[str, dict[int, Candidate]] | None = None
    for literal, count in sorted(around.items(), key=lambda item: item[1], reverse=True):
        if count < MIN_GAIN:
            break
        if not _typeable(literal):
            continue
        fixes = _made_exact(literal, wanted, pool, left)
        if _too_short(fixes.values(), runtime):
            continue
        if len(fixes) >= MIN_GAIN and (best is None or len(fixes) > len(best[1])):
            best = (literal, fixes)
    return best


# How much of the series' runtime the videos a literal would make exact have to run,
# at the median, for it to be suggested: a show's episode against its own runtime is
# near 1, and a spin-off's shorts against the classic show's are well under (two and
# a half minutes against Mr Men's five).
RUNTIME_SHARE = 0.6


def _too_short(videos, runtime: int | None) -> bool:
    """Are the videos a literal would make exact, at the median, shorter than
    RUNTIME_SHARE of the series' runtime (Sonarr's, in minutes)? None or 0 for a
    runtime Sonarr doesn't know, or videos with no length, says nothing. The
    duration floor wouldn't stop such a grab: a channel holding only the spin-off
    derives its floor from the shorts themselves."""
    if not isinstance(runtime, (int, float)) or isinstance(runtime, bool) or runtime <= 0:
        return False
    lengths = sorted(v.duration for v in videos if isinstance(v.duration, (int, float)) and v.duration > 0)
    if not lengths:
        return False
    return lengths[len(lengths) // 2] < RUNTIME_SHARE * runtime * 60


def _accents_off(title: str) -> tuple[str, list[int], list[int]]:
    """(bare, starts, ends): `title` with its accents off, taken off as
    normalise() takes them ("Café" is "cafe", and a title in styled letters,
    "𝐂𝐚𝐟𝐞", is "Cafe"), and where each character of that starts and ends in
    `title`, for _around to cut by. An accent written as a letter and a mark
    after it ("e" and U+0301) goes with its letter, never at the start of a
    literal. A mark at the very start of a title has no letter to go with, and
    stays before the first one.
    """
    bare: list[str] = []
    starts: list[int] = []  # where each character of bare starts in title
    ends: list[int] = []  # and where it ends, the marks on it included
    for i, char in enumerate(title):
        kept = [d for d in unicodedata.normalize("NFKD", char) if not unicodedata.combining(d)]
        if not kept and ends:
            ends[-1] = i + 1
        for d in kept:
            bare.append(d)
            starts.append(i)
            ends.append(i + 1)
    return "".join(bare), starts, ends


def _around(title: str, accents_off: tuple[str, list[int], list[int]],
            found: re.Pattern[str]) -> tuple[str, str] | None:
    """(before, after): `title` as listed, either side of the episode's title,
    or None when `found` doesn't find it there.

    It is looked for in the title with its accents off (`accents_off`, from
    _accents_off), and what is cut either side of it is the title as listed,
    because that is what a title_strip is taken out of.
    """
    bare, starts, ends = accents_off
    hit = found.search(bare)
    if hit is None:
        return None
    return title[:starts[hit.start()]], title[ends[hit.end() - 1]:]


def _made_exact(literal: str, wanted: list[tuple[int, str]], pool: Sequence[Candidate],
                left: Sequence[Candidate]) -> dict[int, Candidate]:
    """{episode id: the video} for each episode `literal` makes an exact title,
    the video being the one that then has the episode's title: see
    title_strip_for. In episode order, and one video for one episode, the
    first, as the matcher's exact-title pass would give it.

    Titles are compared normalised, as cheap_match compares them, and that also
    does what YoutubeSource._clean does to the ends of a title once its
    title_strip is out: a dash or a bar left at an end normalises to nothing.

    Unique in `pool`, which is what the exact-title pass is handed: the
    source's listing less its known-dead videos, the download queue's and its
    premieres, as free() in Runner._plan leaves them out. So a premiere or a
    known-dead upload with the same title as the video that was left over does
    not stop that video being an exact title, as it does not stop cheap_match.
    A video another episode took is kept in, and a title shared with one is not
    counted. Whether the pass would still see it depends on when the other
    episode took it (an earlier source, an earlier turn of the same pass, or a
    later pass), and leaving it in only ever makes the count smaller."""
    free = {cand.id for cand in left}
    by_title: dict[str, list[Candidate]] = {}
    for cand in pool:
        if cand.title:
            by_title.setdefault(normalise(cand.title.replace(literal, "")), []).append(cand)
    fixes: dict[int, Candidate] = {}
    taken = set()
    for ep_id, phrase in wanted:
        hits = by_title.get(phrase, [])
        if len(hits) == 1 and hits[0].id in free and hits[0].id not in taken:
            fixes[ep_id] = hits[0]
            taken.add(hits[0].id)
    return fixes


def _typeable(literal: str) -> bool:
    """Can a row show this literal exactly as config.yml needs it?

    title_strip is taken out of a title verbatim, so a literal is only worth
    suggesting if what the row shows is what has to be typed. That is so when
    quoting it adds nothing but the quotes: no tab or non-breaking space shown as
    an escape, no backslash doubled, not both kinds of quote. And it is not an
    address, which never goes on a row, and not longer than a row shows.
    """
    return (len(literal) <= ROW_CHARS and repr(literal)[1:-1] == literal
            and ADDRESS.search(literal) is None)


def on_a_row(title: str) -> str:
    """A title as a row shows it, and a source's label as a row and the log lines
    beside it name the source (runner._source_named). A title came off somebody
    else's page, and a label off a form any page on the LAN can post to, and a
    row is drawn on a page with no login and printed as a line of the one-shot
    report: so one line (any break or other white space is a space), no control
    or format character (a bell, an escape, a zero-width joiner, a right-to-left
    override), any address replaced by "<url>", and cut at ROW_CHARS. Cut last,
    so a cut never leaves part of an address showing."""
    text = " ".join("".join(c for c in title if c.isprintable() or c.isspace()).split())
    text = ADDRESS.sub("<url>", text)
    return text if len(text) <= ROW_CHARS else text[:ROW_CHARS].rstrip() + "…"


def after_the_one_it_has(title_strip) -> str:
    """Where a suggested literal goes, said between the source's name and "would
    make" on a row and in the log line beside it, given the source's title_strip
    as config.yml has it: nothing where it has none.

    A suggestion is worked out from the titles as the source listed them, and
    YoutubeSource._clean has already taken the source's own title_strip out of
    every one, so the literal works after that, as the last item of a list, and
    not in its place. In its place it can make fewer exact titles than the row
    says, or none, and lose the ones the source's own made: the example's
    Planet America channel search has " | Planet America", some of its uploads
    end " | Planet America | ABC News", and " | ABC News" alone leaves
    " | Planet America" on every one of them. The series form's Title strip
    field is one line and a literal typed into it replaces the one there, and
    it can't show a list, so this says the list is written in config.yml.

    The literal the source has is quoted when the row can show it exactly as it
    is written (_typeable), as a suggested one is, and called "the title_strip
    it has" when it can't: a tab would show as an escape, and an address never
    goes on a row. Nothing after the key, or an empty one, takes nothing out,
    and is no title_strip. A list is never empty (Config.load refuses one).
    """
    if isinstance(title_strip, list):
        return ", as the last item of its title_strip list,"
    if not isinstance(title_strip, str) or not title_strip:
        return ""
    has = repr(title_strip) if _typeable(title_strip) else "title_strip"
    return f", after the {has} it has (a list in config.yml, this one last),"


def score_on_a_row(score: float) -> str:
    """A score to two places, cut and not rounded, so a score under the bar never
    reads as the bar it missed: 0.818 against 0.82 is 0.81, not 0.82."""
    return str(Decimal(repr(score)).quantize(Decimal("0.01"), rounding=ROUND_DOWN))
