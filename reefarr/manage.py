"""What a platform carries that Sonarr has never heard of.

discover.py answers "which Sonarr series has no source configured". This is the
other direction: which shows exist on iview or CuriosityStream that aren't in
Sonarr at all. Weekly, because that's the cadence at which the answer changes.

**Arrivals, not the whole diff.** iview carries ~1600 shows against a library of
430, so "everything not in Sonarr" is 1500 rows and nobody will ever read it. A
scan therefore reports what is in the catalogue *now* and wasn't at the last
scan — which on a weekly cadence is a readable handful, and is the thing
actually worth knowing. The full diff is still computed and kept, because
sometimes you do want to go looking; it's just not what the report leads with.

The first scan has no previous state to compare against, so it reports no
arrivals at all and says so. Calling 1500 shows "new" on day one would be a lie
told at exactly the moment somebody is deciding whether to trust this. That
applies per platform, not per scan: adding one to manage.platforms is a first
scan for that platform however many have gone before, and its whole catalogue
is not this week's news.

**Matching is deliberately strict, and the output is a review list rather than
an action.** An iview catalogue entry carries a slug, not a title (see
catalogues.py), so "dr-who" will not match "Doctor Who" and will be listed as
missing when it isn't. That's a line to skim past. Erring the other way means
silently omitting the show somebody wanted, which is the one thing this exists
to surface — and a loose pass over a whole library is spectacularly wrong
anyway: see in_sonarr.

**Adding a series is always a button.** A show is only offered if its real
title — fetched from the platform, not derived — resolves to exactly one TVDB
match through Sonarr's own lookup, and only then does a press put it in Sonarr
and write its `sources:` entry. Anything ambiguous stays on the list. Sonarr's
lookup is used rather than TVDB directly so no separate API key is needed.

Nothing here decides what belongs in a library. That used to be `auto_add`,
which created Sonarr series for whatever newly appeared on a platform and
resolved cleanly — and what it actually did was put a Channel 4 documentary
about Tony Blair in somebody's library off a weekly timer, because "new on
iview, one exact TVDB match" is a fact about iview rather than an answer to
whether anybody wanted it.

**The automatic half is the other direction.** A scan walks a whole catalogue,
so it also goes past everything already in the library. Where Sonarr has a
series and nothing in config.yml fetches it from this platform, that is
somewhere to get something somebody has already said they want — a second
source for a series that has one, or a first for one that doesn't. See
sourceable() for how sure it has to be, and auto_source() for the scope: it
only ever writes `sources:` entries, never touches Sonarr, and is off by
default.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import json
import logging
import os
import re
import time
from itertools import islice
from pathlib import Path

from . import catalogues, configwriter, credentials, statefile
from .config import NotYaml
from .matcher import normalise, season_qualifier, strip_qualifier
from .sources import REGISTRY

log = logging.getLogger(__name__)

# How many `sources:` entries one scan will write by itself. Each one makes a
# series the runner starts fetching, so a first pass over a library with a lot
# of overlap is a lot of downloading starting at once; this spreads it over a
# few weeks instead. See auto_source, which does what it can and says what is
# left rather than refusing past the limit.
MAX_AUTO_SOURCES = 10


def _now() -> str:
    return dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")


# ── state ──────────────────────────────────────────────────────────────────


def read_state(path: str | Path) -> dict:
    """The stored scan, or {} — never scanned — for anything that can't be read.

    Missing, truncated, or not a JSON object. {} is what the next scan starts
    from, and so what loses `known`, `added` and `resolved`: it is for a file
    with nothing in it to keep, and one bad value in one field is not that.
    Two values stop json.loads outright and would take the rest of the file
    with them, so they are read as far as they can be (see _parsed): one nested
    past what json.loads can decode (a RecursionError, which is neither OSError
    nor ValueError) is cut where it goes too deep, and an integer of more
    digits than int() will read is none. A raw tab, newline or NUL inside a
    string is a character in it and not a file that isn't JSON.

    `last_scan` that is not text is not kept as it is: see _stamp_put_right.
    Text of any length is kept: what a page draws of it is scanned_at's.

    A lone surrogate in it, which JSON's "\\ud800" escape carries through, is read
    as U+FFFD wherever it is: see _no_lone_surrogates.
    """
    try:
        text = statefile.read_text(path)  # a FIFO under the name is no scan, not a loop that waits
        raw = _parsed(text)
        if _has_lone_surrogate_escape(text):
            raw = _no_lone_surrogates(raw)
    except Exception:
        return {}
    if not isinstance(raw, dict):
        return {}
    _say_what_was_refused(str(path), text, raw, _stamp_put_right(raw))
    return raw


# What a last_scan that is not text and is not nothing reads as. It is text so that whatever
# takes the timestamp of a stored scan takes this: due() finds it unparseable and so due,
# scanned_at draws it as it is (the page's own filters draw nothing for it), it equals itself
# (a NaN does not, which is how cmd_scan tells a scan that ran from one that could not ask
# Sonarr), and first_ever is False, which is what a stored scan that has been scanned is.
UNREADABLE_STAMP = "?"


def _stamp_put_right(raw: dict) -> list[str]:
    """A `last_scan` in `raw` that is not text, put right; what to say of it, if it was.

    Every reader takes a missing last_scan for a scan that never happened: the page
    hides the whole report behind "No scan yet", and the next scan is a first scan, which
    reports nothing as new. That is the reading for a last_scan that holds nothing
    (`null`, 0, false, an empty list or mapping), which is how a file without one
    reads. It is not for one that holds something: a number or a list is a scan
    whose time can't be read, and losing the week's arrivals and every list on the page
    to it is losing more than the field. It is UNREADABLE_STAMP, and the scan is due.
    """
    if "last_scan" not in raw or isinstance(raw["last_scan"], str):
        return []
    if raw["last_scan"]:
        raw["last_scan"] = UNREADABLE_STAMP
        return ["last_scan in the stored scan is not text, so it is read as a timestamp nobody "
                "can read: the scan is due, and what it finds new is still reported."]
    del raw["last_scan"]
    return ["last_scan in the stored scan is not text and holds nothing, so it is read as a "
            "scan that never happened: the next one is a first scan, and reports nothing as new."]


# The deepest a value in the stored scan can nest before it is not one a scan wrote: a
# report is four levels at most (resolved > answer > as_read > field). Only a file json.loads
# has already refused for its depth is cut to it (_shallow), so it is generous, and a value
# nested between this and json.loads's own limit is read as it stands. Where json.dumps
# refuses one on the way back out, it is cut to the same depth there (_dumped).
_MAX_NEST = 32

# a string, or a run of opening brackets, or a run of closing ones: the only things
# _shallow has to tell apart. A string is a token of its own so that a bracket inside one is
# not counted, and a run is one so that "[[[[[..." costs a step and not one per bracket.
#
# A string that never closes is a token too, and runs to the end of the text. Were it no
# match, every quote in it would be somewhere a string might begin, and each of those would
# read on to the end before it failed: the square of the length, so that 20 KB of `\"` would
# cost a third of a second and 170 KB nearly two minutes, on the fetch loop and on every
# page. The
# quantifiers are possessive (Python 3.11 and after) so that a match is never given back
# and tried a shorter way.
_JSON_TOKENS = re.compile(r'"(?:[^"\\]++|\\.)*+(?:"|\\?\Z)|[\[{]+|[\]}]+', re.DOTALL)


def _loads(text: str, **hooks):
    """json.loads, with a string allowed to hold the control characters JSON says to escape.

    It is strict about them by default, and a tab, a newline or a NUL typed or pasted into
    a title by hand is a JSONDecodeError for the whole file: the commonest slip there is in
    editing one. It is a character in the string, and the next scan writes it out escaped.
    Nothing else about the text is loosened.
    """
    return json.loads(text, strict=False, **hooks)


def _parsed(text: str):
    """The stored scan's text as json.loads reads it, without the two values that make it
    raise for the whole file: a value nested too deep is cut to null where it goes too deep
    (_shallow), and an integer int() refuses is read as no number (_whole_number).

    The plain call first, and the second one only for a file that has one of them:
    parse_int is a Python function called for every integer in the file, and a real
    scan is thousands of them. A file can have both, and json.loads stops at the
    first it meets, so a long integer ahead of a deep value is read again for the
    second.
    """
    try:
        return _loads(text)
    except RecursionError:
        text = _shallow(text)
    except json.JSONDecodeError:
        raise
    except ValueError:
        pass
    try:
        return _loads(text, parse_int=_whole_number)
    except RecursionError:
        return _loads(_shallow(text), parse_int=_whole_number)


def _whole_number(digits: str):
    """An integer literal as the number it spells, or None where int() won't read it.

    json.loads gives every integer literal to int(), which refuses one of more than
    sys.get_int_max_str_digits() digits (4300) with a ValueError, and for json.loads
    that is not a number but a document that is not JSON. No count, id or year is
    anywhere near it: it is one hand-typed number, and it is not a number.
    """
    try:
        return int(digits)
    except ValueError:
        return None


def _shallow(text: str) -> str:
    """`text` with every array or object nested more than _MAX_NEST deep replaced by
    null: the value is not there, and what is beside it is.

    Found by the brackets and not by parsing, since parsing is what raised, and in one
    pass however deep it goes. A value that never closes is cut to null and nothing
    after it is kept, which leaves text json.loads refuses like any other truncated file.
    """
    kept: list[str] = []
    copied = 0    # where the text not yet in `kept` begins
    depth = 0
    for found in _JSON_TOKENS.finditer(text):
        token = found.group()
        if token[0] in "[{":
            if depth <= _MAX_NEST < depth + len(token):
                # the bracket of this run that opens the first level too deep
                kept.append(text[copied:found.start() + _MAX_NEST - depth])
                kept.append("null")
            depth += len(token)
        elif token[0] in "]}":
            if depth > _MAX_NEST >= depth - len(token):
                # just past the bracket of this run that closes it again
                copied = found.start() + depth - _MAX_NEST
            depth = max(0, depth - len(token))
    if depth > _MAX_NEST:
        return "".join(kept)
    kept.append(text[copied:])
    return "".join(kept)


# path -> a digest of the text read_state last looked at there. Every page render
# reads the file again, so a line logged per read would be a line per refresh of a
# page that is already showing the same file. Kept for a clean file too: that is what
# says the next read of it needs no walk of its rows.
_examined: dict[str, bytes] = {}

_ROW_GROUPS = ("arrivals", "candidates", "absent")


def _refused_in(report: dict) -> list[str]:
    """What rows_in refuses in `report`, as "group: N reason" per group and
    reason, for the log. It walks the group through the same _mappings and
    _is_readable as rows_in, so the two cannot disagree about what a refused row
    is (tests/test_manage_refused_rows_log.py holds the counts to rows_in's).
    Counts and the names of the three groups only: the file is hand-editable
    and nothing in it may be written to the log."""
    said = []
    for group in _ROW_GROUPS:
        found = report.get(group)
        if found is None:
            continue
        if not isinstance(found, list):
            said.append(f"{group}: the group is not a list")
            continue
        rows = _mappings(found)
        if len(rows) < len(found):
            said.append(f"{group}: {len(found) - len(rows)} not a mapping")
        unusable = sum(1 for row in rows if not _is_readable(row))
        if unusable:
            said.append(f"{group}: {unusable} not addressable")
    return said


def _say_what_was_refused(path: str, text: str, report: dict, said: tuple | list = ()) -> None:
    """One warning when the file at `path` holds rows the pages will leave out,
    once per state of the file, and a line for each of `said`: what read_state
    has already put right, in words that never name the value it found.

    rows_in drops them without a word, and a hand edit that leaves a stray space
    on a key (which no button could ever match) is a row that vanishes from
    /manage and /discover, and the log would not say why. What a row held
    is never named: see _refused_in.
    """
    digest = hashlib.blake2b(text.encode("utf-8"), digest_size=16).digest()
    if _examined.get(path) == digest:
        return
    _examined[path] = digest
    for line in said:
        log.warning("scan: %s", line)
    refused = _refused_in(report)
    if refused:
        log.warning("scan: the stored scan has rows the pages leave out (%s). A row needs a "
                    "key and a platform, each text with something in it, no whitespace either "
                    "side and not over %d characters, and a tvdb_id that is a number, text "
                    "or absent.",
                    "; ".join(refused), MAX_KEY)


# JSON's escape for a UTF-16 surrogate half: \ud800 to \udfff. A high half (d8-db)
# followed at once by a low one (dc-df) is one character and json.loads joins it; a
# half on its own is a str that holds a lone surrogate and can never be encoded
# again. Searched for in the text, so a file with no lone half in it is not walked.
# A valid pair is one character, and json.dumps writes every astral character (an
# emoji in a title) as one, so a file a scan wrote is full of escapes that are
# nothing to fix: only a lone half is worth the walk.
#
# The prefix takes the pairs of backslashes in front, so that what it finds is a
# real escape: in the text `\\ud800` the backslash is itself escaped and there is no
# surrogate, and in `\\ud800\udc00` the low half is lone though something that looks
# like a high half sits in front of it.
_SURROGATE_ESCAPE = re.compile(r"(?<!\\)(?:\\\\)*(\\u[dD][89a-fA-F][0-9a-fA-F]{2})")

# The same escapes with no prefix to try at every position, which is what the regex above
# does: 30 to 90 ms on a 1.3 MB file, on every render. A file with one emoji title in it,
# or one Hangul syllable (U+D000 to U+D7FF is no surrogate at all, and this leaves d0 to
# d7 out), has a `\ud` in it, so a check for that saves nothing. These find the halves and
# the pairs at the speed of a literal search; _SURROGATE_ESCAPE is for what is left.
_SURROGATE_HALF = re.compile(r"\\u[dD][89a-fA-F][0-9a-fA-F]{2}")
_SURROGATE_PAIR = re.compile(r"\\u[dD][89abAB][0-9a-fA-F]{2}\\u[dD][c-fC-F][0-9a-fA-F]{2}")


def _pair_that_is_an_escape(found: re.Match) -> str:
    # nothing for a pair whose backslash starts an escape; the text as it was for one behind
    # an odd number of backslashes, which makes its own the second of an escaped one: in
    # `\\ud83d\ude00` what follows the escaped backslash is the letters ud83d and a lone low
    text, start = found.string, found.start()
    behind = start
    while behind and text[behind - 1] == "\\":
        behind -= 1
    return found.group(0) if (start - behind) % 2 else ""


def _has_lone_surrogate_escape(text: str) -> bool:
    # a file a scan wrote holds a pair for every emoji in it and nothing else: with those
    # gone there is nothing left to walk. A half that survives may still be text (the
    # letters after an escaped backslash), so it goes on to the walk, which is exact
    if not _SURROGATE_HALF.search(_SURROGATE_PAIR.sub(_pair_that_is_an_escape, text)):
        return False
    high_ends = -1  # where the high half still waiting for its low one ends
    for found in _SURROGATE_ESCAPE.finditer(text):
        start, end = found.span(1)
        if found.group(1)[3] in "89abAB":
            if high_ends != -1:
                return True  # the one before it never got its low half
            high_ends = end
        elif start != high_ends:
            return True  # a low half with no high half touching it
        else:
            high_ends = -1
    return high_ends != -1


_SURROGATE = re.compile(r"[\ud800-\udfff]")


def _no_lone_surrogates(value):
    """`value` with every lone surrogate in it, in a key or a string at any depth,
    replaced by U+FFFD, the mark that says something unreadable was there.

    Flask encodes the page as UTF-8 as it sends it, and the first lone surrogate
    raises: one "\\ud800" in a hand-edited title, key, platform or log entry is
    a bare 500 on whichever page draws it, and on every page that does, until the
    next weekly scan writes the file again. It is replaced here, where the file is
    read, rather than in each field a page draws: the fields a page draws are
    the ones somebody remembered, and the next one added would not be. A key with
    one is then a key the row's own button can post back, which a lone surrogate
    never could be (a form is UTF-8 too).

    An explicit stack, not a call per level: json.loads takes a value nested far
    deeper than a Python function can recurse into, and a walk that recursed
    would raise RecursionError on a file that parsed, which read_state answers as
    {}: the file read as one nobody wrote, and `known`, `added` and `resolved`
    gone at the next scan.
    """
    scrub = lambda text: _SURROGATE.sub("�", text)
    work: list = []

    def copy(item):
        # the new container is handed back empty and filled when it is popped
        if isinstance(item, str):
            return scrub(item)
        if isinstance(item, list):
            new: list | dict = []
        elif isinstance(item, dict):
            new = {}
        else:
            return item
        work.append((item, new))
        return new

    result = copy(value)
    while work:
        source, new = work.pop()
        if isinstance(source, list):
            new.extend(copy(item) for item in source)
        else:
            for k, v in source.items():
                new[scrub(k) if isinstance(k, str) else k] = copy(v)
    return result


def write_state(path: str | Path, state: dict) -> None:
    """Through statefile.replace: the loop writes it every scan and the web container on
    every add from Manage shows."""
    path = Path(path)
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        statefile.replace(path, _dumped(state).encode("utf-8"))
    except OSError as exc:
        log.warning("scan: could not write the state: %s", exc)


def _dumped(state: dict) -> str:
    """`state` as JSON. A value nested too deep for json.dumps to write is cut, and the
    rest is written.

    json.loads takes values that json.dumps cannot write back (on 3.14 a mapping is read
    to about 14,000 levels on Windows and 58,000 on Linux, and written back to 9,000 and
    30,000), so a stored scan can be read whole and be one that nothing can save:
    attempting() would raise before every scan the loop started, and the Add button
    would be a 500. It is the mirror of a file nothing can read: a file nothing can
    replace. Cut as _shallow cuts a value in the text (see _MAX_NEST), and only once
    json.dumps has refused: a state a scan wrote is four levels deep at most.
    """
    try:
        return json.dumps(state)
    except RecursionError:
        return json.dumps(_trimmed(state))


def _trimmed(value):
    """A copy of `value` with every array or object nested more than _MAX_NEST deep replaced
    by None. An explicit stack, for the reason _no_lone_surrogates has one."""
    work: list = []

    def copy(item, depth):
        if not isinstance(item, (list, dict)):
            return item
        if depth > _MAX_NEST:
            return None
        new: list | dict = [] if isinstance(item, list) else {}
        work.append((item, new, depth))
        return new

    result = copy(value, 1)
    while work:
        source, new, depth = work.pop()
        if isinstance(source, list):
            new.extend(copy(item, depth + 1) for item in source)
        else:
            for k, v in source.items():
                new[k] = copy(v, depth + 1)
    return result


# How long the loop leaves a scan that was tried and never finished before it
# tries again. A day rather than the whole interval: a failure that was one bad
# minute shouldn't cost a week of arrivals, and one that happens every time
# costs a scan a day rather than one a cycle. Never longer than the interval.
RETRY_DAYS = 1


def _waited(stamp, days: float, now: dt.datetime) -> bool:
    """Is `stamp` at least `days` ago? Missing or unreadable counts as yes."""
    if not stamp:
        return True
    try:
        when = dt.datetime.fromisoformat(stamp)
    except (TypeError, ValueError):
        return True
    if when.tzinfo is None:
        when = when.replace(tzinfo=dt.timezone.utc)
    return (now - when).total_seconds() >= days * 86400


def due(state: dict, interval_days: float, now: dt.datetime | None = None,
        attempted: str | None = None) -> bool:
    """Has it been long enough? A state with no last scan is always due.

    Long enough since the last scan, and since the last one tried as well.
    last_scan only moves once a scan has finished and been saved, which is
    right for saying when the last scan was and wrong as the only clock: a
    state file that can't be written, or a resolve that fails the same way
    every time, left it where it was, and every cycle walked the whole
    catalogue again. So a scan the loop starts is written down first (see
    attempting), and one that never finished waits RETRY_DAYS. `attempted` is
    the loop's own memory of that, for a state file it can't be written to.
    """
    now = now or dt.datetime.now(dt.timezone.utc)
    retry = min(interval_days, RETRY_DAYS)
    return (_waited(state.get("last_scan"), interval_days, now)
            and _waited(state.get("last_attempt"), retry, now)
            and _waited(attempted, retry, now))


def attempting(path: str | Path, state: dict) -> str:
    """Write down that a scan is starting, before it does. Returns when.

    A scan that finishes writes its report over this, and the report has no
    last_attempt, so this only ever outlives a scan that didn't finish. The
    flushes on the way (see resolve) write only the resolve cache, and keep it.
    Best effort, like every write of the state: see due() for what covers a
    file this can't write.
    """
    when = _now()
    write_state(path, {**state, "last_attempt": when})
    return when


# ── matching a catalogue entry to what Sonarr already has ──────────────────


def _sonarr_index(series: list[dict]) -> tuple[set, list[tuple]]:
    """(slugs, [(normalised title, series)]) — the two ways a match can be made.

    Sonarr's own `titleSlug` is the strongest signal available for iview, whose
    catalogue entries *are* slugs: "planet-america" on both sides, exactly.
    Titles are the fallback, and the only thing CuriosityStream can offer.
    """
    slugs = {(s.get("titleSlug") or "").casefold() for s in series if s.get("titleSlug")}
    titles = [(normalise(strip_qualifier(s.get("title") or "")), s) for s in series if s.get("title")]
    return slugs, titles


def lookup_title(platform: str, title: str | None,
                 read_seasons: bool) -> tuple[str | None, int | None]:
    """What to ask TVDB for, and the season the title names — if it is read at all.

    Read only where the setting is on *and* this platform's source takes a
    season (Source.takes_season), which today is CuriosityStream alone.
    Anywhere else the title is looked up whole, exactly as before: an iview
    "(Season 2)" would have nowhere to be written, and a strip nobody can carry
    through is a match loosened for nothing.
    """
    cls = REGISTRY.get(platform)
    if not read_seasons or cls is None or not cls.takes_season:
        return title, None
    return season_qualifier(title) or (title, None)


def _named(title: str | None, titles: list[tuple]) -> dict | None:
    """The Sonarr series called exactly this, once normalised — the first one."""
    wanted = normalise(strip_qualifier(title))
    return next((series for norm, series in titles if wanted and norm == wanted), None)


def in_sonarr(show: catalogues.Show, slugs: set, titles: list[tuple]) -> dict | None:
    """The Sonarr series this catalogue entry is, or None.

    Two passes, and both are exact. The slug is exact by construction, *where
    the key is a slug at all* — see Show.key_is_slug. A normalised title is
    exact once case, punctuation and a trailing disambiguator are gone — enough
    for "Walking With Dinosaurs" against "Walking With Dinosaurs (2025)", and
    for "Utopia" against "Utopia (AU)".

    A collection's "(Season 2)" is not a disambiguator and is not taken off
    here; see _named_without_season for what that name is used for instead.

    What is deliberately *not* here is a loose pass. matcher.titles_agree is the
    right tool for comparing one catalogue entry against the one series somebody
    chose on a form; run against a whole library it is far too generous in the
    other direction — "Hard Quiz Kids" satisfies every word of "Hard Quiz", and
    a loose pass over a few hundred series claimed 723 matches of which the ones spot-
    checked were all wrong.

    Being strict here over-reports: a show Sonarr has under a different name
    appears on the list as missing. That is a line to skim past. Being generous
    under-reports, which means silently omitting the show somebody wanted — the
    one thing this scan exists to surface.
    """
    if show.key_is_slug and show.key.casefold() in slugs:
        # the slug said yes, so this *is* the series — the search is only for
        # which record it is. A series Sonarr holds with a titleSlug and no
        # title isn't in `titles` at all, and the stub keeps the answer "yes,
        # it has it" rather than turning a missing field into a miss.
        return next((s for _, s in titles if (s.get("titleSlug") or "").casefold()
                     == show.key.casefold()), {"title": show.title})
    return _named(show.title, titles)


def _named_without_season(show: catalogues.Show, titles: list[tuple],
                          read_seasons: bool) -> dict | None:
    """The Sonarr series a collection's name names once its season is off, if any.

    "Deadly Science (Season 2)" is *probably* a season of the show Sonarr calls
    "Deadly Science" — probably, which is why this isn't part of in_sonarr. It
    used to be: a match here made the row a candidate, as if Sonarr had the
    show. For a collection of some other show with that name, that meant going
    nowhere at all — off the Add list, because it wasn't absent, and not a
    source either, because the series it resolved to isn't in Sonarr. Or
    dropped before it was ever looked up, where CuriosityStream already fetched
    the series the name matched.

    So a row is absent exactly as strict matching has always left it, and this
    is only written down beside it, as `for_tvdb_id`: the same "who the name
    match thought this was" a candidate carries (see _candidate). All it can do
    is refuse. Where this names one series and the lookup another, sourceable
    offers nothing — would-i-lie-to-you's rule, for a name that needed its
    season taken off to match — and without it, a collection whose lookup
    landed on another series Sonarr has would be offered on the lookup alone.
    """
    base, season = lookup_title(show.platform, show.title, read_seasons)
    if season is None:
        return None
    return _named(base, titles)


# ── the scan ───────────────────────────────────────────────────────────────


def _finding(show: catalogues.Show, **extra) -> dict:
    return {"platform": show.platform, "key": show.key, "title": show.title,
            "url": show.url, "title_exact": show.title_exact, **extra}


def _carried(state: dict) -> tuple[dict, dict, list]:
    """What a scan carries over from the last one — `known`, `resolved` and
    `added` — as far as each can be read.

    The state is a JSON file, and a hand edit can leave any of them the wrong
    shape. Read as they were, a `known` that was a list or a string raised
    AttributeError, and a `resolved` dict() couldn't take raised TypeError,
    before the report was written. attempting() writes the field back as it
    found it, so every retry fell over the same way and no scan ever finished.
    As _cached does for one cache entry: what can't be read counts as never
    seen, and the report this scan writes replaces it.

    A platform's keys are taken whole or not at all. Never seen is a baseline,
    which calls nothing new; a list missing the entries that couldn't be read
    would call those shows arrivals.
    """
    known = state.get("known")
    known = ({platform: keys for platform, keys in known.items()
              if isinstance(keys, list) and all(isinstance(k, str) for k in keys)}
             if isinstance(known, dict) else {})
    return known, cache_in(state), adds(state)


def cache_in(report: dict) -> dict:
    """A report's resolve cache — `resolved` — as far as it can be read.

    "platform:key" to one cached answer. A hand edit can leave the whole thing
    a list or a string, and every reader .get()s it, so reading it as it was
    raised before the report was written and no scan ever finished. Not a
    mapping is no cache: never asked is a baseline, and the answers come back
    one lookup apiece.

    Only the outer shape. An entry inside it is read through _cached, which is
    where an answer that isn't a mapping, or has a field that isn't what
    resolve_one writes, stops being one, for the same reason.
    Everything that reads a stored cache off disk reads it through both: a
    scan, through _carried, and tools/probe_cs_seasons.py.
    """
    resolved = report.get("resolved")
    return resolved if isinstance(resolved, dict) else {}


def adds(report: dict) -> list[dict]:
    """The adds a report remembers, as far as they can be read.

    `added` is a list of mappings, one per press of Add, and a hand edit can
    leave it something else, or leave strings in it. Kept whole, a list was
    written back by every scan, and each page that reads an add .get()s it, so
    /manage stayed a 500 for good. An entry that isn't a mapping is no add at
    all, the way _carried reads the rest, and the next scan drops it. The
    pages and the Add button read `added` through here too.

    An add's address is what hides its row: web._added_since puts (platform, key)
    in a set, for every add newer than the scan, so a platform or key that
    isn't text is not there (_addressed). A list in either is unhashable, and a
    TypeError on /manage and /manage/rows.
    """
    added = report.get("added")
    if not isinstance(added, list):
        return []
    return [_addressed(entry) for entry in added if isinstance(entry, dict)]


def remember_add(path: str | Path, entry: dict) -> None:
    """One press of Add, written onto the stored scan as it is now.

    Read just before the write, and not taken from the report the page was drawn
    from: the press waits on a Sonarr round trip of seconds, and the loop's scan
    writes this file whole. Writing that earlier report back would put an older
    scan over a newer one, and the week's arrivals with it, until the next scan.
    The window left is the one between this read and its write."""
    state = read_state(path)
    write_state(path, {**state, "added": adds(state) + [entry]})


def _adds_since(report: dict, path: str | Path) -> list[dict]:
    """`report`'s adds and every add pressed since it was read, for a writer that
    writes the stored scan whole from a report it read earlier: a scan reads `added`
    when it starts and writes when it ends, minutes later with a resolve in it. An
    add pressed between is in the file and not in the report, and writing the report
    as it stood dropped it, so the page offered that show again until the next scan.
    """
    have = adds(report)
    return have + [entry for entry in adds(read_state(path)) if entry not in have]


def _addressed(entry: dict) -> dict:
    """`entry` without a `platform` or a `key` that isn't text, or `entry` itself
    when there is nothing to take off. A copy and never an edit, for the reason
    _drawn_as_text is."""
    bad = [field for field in ("platform", "key")
           if field in entry and not isinstance(entry[field], str)]
    if not bad:
        return entry
    return {field: value for field, value in entry.items() if field not in bad}


# The most a platform's count can be and still be believed as a count of shows.
# A catalogue this tool walks is a few thousand (iview ~1600, CuriosityStream a
# few thousand), so this is a ceiling nothing real is near. It is here because
# the stored scan is hand-editable and JSON integers have no size: a 4000-digit
# one parses, and is a cell wider than the page, and past 4300 digits str() of it
# raises. Seven digits is the widest a cell is ever asked to draw.
MAX_COUNT = 9_999_999

# What a platform's name looks like: the short ASCII identifier a source calls
# itself (iview, curiositystream, youtube), at most 64 characters. The page
# draws a name it has never heard of as itself, so this is what stands between
# a hand edit and a label that lies or is unbounded.
_PLATFORM_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}")

# ...and how many platforms a page will draw a line for. A scan writes one per
# platform it walked, which is two today; this is what keeps a mapping with
# two hundred thousand short names and small numbers, every one of which passes
# the two bounds above, from being a page of fifteen megabytes for one GET. The
# same ceiling holds first_seen, which is also a line per platform.
_MAX_PLATFORMS = 32

# an ISO 8601 stamp with microseconds and a zone offset is 32 characters; this is
# room for a stamp written some other way and nothing like room for a payload
_MAX_TIMESTAMP = 64


def _is_count(value) -> bool:
    """A whole number of shows, from 0 up to MAX_COUNT. A bool is not one (it is
    an int to Python, and would be drawn "True shows"), nor is a float, a string,
    a null or a negative, which a scan never writes."""
    return isinstance(value, int) and not isinstance(value, bool) and 0 <= value <= MAX_COUNT


def _is_platform_name(name) -> bool:
    """A platform's name is an identifier, not free text: ASCII letters, digits,
    dot, underscore and hyphen, starting with a letter or digit, no longer than
    _PLATFORM_NAME allows. Every real one is `iview` or `curiositystream`.

    Free text (isprintable() and not blank) is a losing game: it closes a
    zero-width space, a newline and a bidi override, and then U+3164 (Hangul
    filler), U+2800 (braille blank) and U+034F (combining
    grapheme joiner) are letters and marks and not spaces or format characters,
    so they pass it as a row with a count and no visible label, and sixty-odd
    stacked accents on one letter pass it as a name that overflows its line. The
    class of what only looks like a name is not closed by listing what to refuse;
    an allowlist closes it. fullmatch, not match: `$` would let a trailing
    newline through.
    """
    return isinstance(name, str) and _PLATFORM_NAME.fullmatch(name) is not None


def counts_in(report: dict) -> dict[str, int]:
    """A report's `counts` — how many shows each platform's catalogue held —
    as far as it can be read: {platform: n}, or none.

    A scan writes {"iview": 1599}. /manage drew a line per entry with
    report.counts.items(), and a hand edit can leave the field an int, a string,
    a list or None, or take it out: an UndefinedError, a bare 500 until the next
    weekly scan wrote the file. Not a mapping is no counts, and a page over none
    draws no line for any platform; there is no heading over them to hide.

    Entry by entry, the way adds() keeps the good entries of a list: a platform
    whose count is unreadable is one missing line, and its neighbours are kept.
    A count is a whole number of shows, from 0 up to MAX_COUNT. A bool is not
    one (it is an int to Python, and would be drawn "True shows"), nor is a
    float, a string, or a negative, which a scan never writes, and one past the
    ceiling is something for the layout to survive rather than a number of
    shows. A name is an identifier (_is_platform_name): a scan writes the
    short name of the platform it walked. And no more than
    _MAX_PLATFORMS of them are kept, the first ones in the file's order.

    The order the scan wrote is kept. Only the page reads this off disk;
    cmd_scan prints the report scan() has just built.
    """
    counts = report.get("counts")
    if not isinstance(counts, dict):
        return {}
    good = ((platform, count) for platform, count in counts.items()
            if _is_platform_name(platform) and _is_count(count))
    return dict(islice(good, _MAX_PLATFORMS))


def first_seen_in(report: dict) -> list[str]:
    """The platforms a report says were scanned for the first time, as far as
    that can be read: a list of names, or none.

    The page draws a note over this and iterates it. `"first_seen": 5` is a
    TypeError on /manage, and `[[1]]` or `[{}]` another, an unhashable name
    handed to the platform label lookup: the same bare 500 as `counts`, off the
    same file. Entry by entry, so a list with one bad name keeps the rest, and
    bounded and read like counts_in reads its names, for the same reasons.
    """
    seen = report.get("first_seen")
    if not isinstance(seen, list):
        return []
    return list(islice((name for name in seen if _is_platform_name(name)), _MAX_PLATFORMS))


def series_in(report: dict) -> int | None:
    """How many series Sonarr held at the last scan, or None if the report does
    not say in a way that can be believed.

    A field drawn in a cell as it is found makes a 4000-digit integer a cell
    wider than the page and a string of three megabytes three megabytes of body. A count is a count (_is_count), whatever it is a count
    of. None draws no row: a number the file never gave is not invented.
    """
    series = report.get("sonarr_series")
    return series if _is_count(series) else None


def scanned_at(report: dict) -> str:
    """The stored scan's timestamp as the page may print it: a string of the
    length a timestamp is, or empty.

    Whether it parses is the page's to say (an unparseable one draws as
    nothing); this is only that a value with no size limit is not copied into
    an attribute, twice. The longest an ISO 8601 stamp with a zone and
    microseconds runs is 32 characters.
    """
    when = report.get("last_scan")
    return when if isinstance(when, str) and len(when) <= _MAX_TIMESTAMP else ""


def _mappings(found) -> list[dict]:
    """The mappings in a stored list, or none if it isn't one."""
    return [row for row in found if isinstance(row, dict)] if isinstance(found, list) else []


def _is_readable(row: dict) -> bool:
    """Does a stored row have what every reader of a row group indexes by?

    `key` and `platform` are what a row is called: (platform, key) is the dict
    key in outranked(), the set the New pills are marked from, and what every
    button matches its form against. Both must be a string with something in it
    (below), and the row's `tvdb_id`, when it has one, must be hashable: it is
    the other half of outranked()'s grouping and the lookup into Sonarr's
    library. A scan writes an int or None for it.

    A key is what a scan wrote: an iview slug, or a CuriosityStream series id
    as text (Show.key). A missing one is a KeyError in every reader that
    indexes it, and a list or a mapping (in any of the three fields) is an
    unhashable dict key, which is a TypeError in the same place. An empty or
    blank string is no address to fetch from and no row to press a button on: a
    form field left empty posts "", so a row stored with one is found by a
    press that names nothing. A key or a platform with whitespace either side is
    unusable the other way round. Both POST routes strip the form's platform
    and key and compare them with the stored ones as they are, so the button
    drawn for such a row can only ever 404. A scan does not write one.

    None of the three is a wall either: a `key` or `platform` longer than MAX_KEY,
    or a `tvdb_id` that is text and longer than it, is no row. A row's key is drawn
    twice (the button's hidden field and the address), its platform in every cell
    of its row, and a three-megabyte one is a page of eighteen. It is refused and
    not cut, for the reason a URL is: a key cut short is another row's key. A
    `tvdb_id` that is a number is not measured; the page draws it as one.

    A float infinity or NaN in `tvdb_id` (json.loads reads the bare tokens
    back) hashes, so it passes, and is kept: it is the one shape here that is
    left to the reader. tvdb_url, the only place that turns the id into
    something, answers None for it and the page shows the id as text.

    Only what would crash or be unusable. A string that is merely odd is the
    scan's business, and stays. A platform this build has no source class for is
    the readers' business too: they look it up in the registry and skip it.
    """
    for field in ("key", "platform"):
        value = row.get(field)
        if not isinstance(value, str) or not value.strip():
            return False
        if value != value.strip():
            return False
        if len(value) > MAX_KEY:
            return False
    tvdb_id = row.get("tvdb_id")
    try:
        hash(tvdb_id)
    except TypeError:
        return False
    if isinstance(tvdb_id, str) and len(tvdb_id) > MAX_KEY:
        return False
    return True


# The most a name a row is drawn and searched by can run to. A scan writes one
# from a catalogue or from TVDB, and nothing either holds is near this long. It
# is here because the file is hand-editable and a string has no size: a
# three-megabyte title is a three-megabyte page, and the page draws a row's
# names more than once.
MAX_TITLE = 300
# ...and the most a row's key or platform (and a text tvdb_id) may run to, which
# a scan writes as a slug, a collection id or a short name. Over it the row is
# no row (_is_readable): what it is called cannot be cut and still be it.
MAX_KEY = 200
_TEXT_FIELDS = ("title", "real_title", "tvdb_title", "looked_up", "network", "for_title")

# ...and the address a row's title links to. A catalogue URL is well under this.
# Past it the field is dropped rather than cut, because a name cut short is still
# a name and an address cut short is a different one.
MAX_URL = 2048

# An address the page will put in an href is an http:// or an https:// one, and
# nothing else: an allow-list, the rule config.py holds sonarr.web_url to, because
# the template's autoescape stops markup and does not stop a scheme. A scan writes
# what a catalogue returned, and every catalogue here is a web address. Anchored
# at the very start with no strip: a browser ignores a leading tab or space in an
# href, so " javascript:..." is a script link and must not get past by not matching.
_WEB_ADDRESS = re.compile(r"https?://", re.IGNORECASE)

# The counts the Sonarr table draws and sorts by. A scan does not write them:
# the page attaches them (web._with_sonarr_load), and when it could not ask
# Sonarr the file's own value is what is left on the row, so they are as
# hand-editable as the rest. No library has a million episodes outstanding.
_COUNT_FIELDS = ("missing", "cutoff_unmet")
# ...and the most a row's count, or a season, can be: a library with a million
# episodes outstanding, or a season past that, is a hand edit. Not MAX_COUNT,
# which is what a platform's count of shows is held to.
MAX_ROW_COUNT = 1_000_000


def _whole_of(value, low: int, high: int, width: int) -> int | None:
    """The whole number a stored value says, or None for one that is no such
    number: an int from `low` to `high`, or the same as up to `width` ASCII digits
    of text (one a hand edit quoted; the page sorts and draws one as
    the number it spells).

    A bool is an int to Python and is not a number here, and JSON will parse an
    int of four thousand digits and the bare tokens Infinity and NaN, so the range
    is checked and a float is never one. The digits are checked as text and not
    handed to int(): int() takes a sign, spaces and underscores, and reads
    Arabic-Indic digits, none of which is what a scan wrote, and a run of five
    thousand digits is a ValueError there.
    """
    if isinstance(value, str) and len(value) <= width and value.isascii() and value.isdigit():
        value = int(value)
    if isinstance(value, int) and not isinstance(value, bool) and low <= value <= high:
        return value
    return None


def _year_of(value) -> int | None:
    """The year a stored `year` says, or None for one that is no year: a whole
    number from 1 to 9999, or the same as digits of text. See _whole_of."""
    return _whole_of(value, 1, 9999, 4)


# A season is drawn a handful of times on a row (the Show cell, the button's label,
# a hidden input), and _season_of takes what a scan never wrote, since int() ignores
# the spaces round a number: a season padded with three megabytes of them is one, and
# is three megabytes at every draw. A scan writes an int; text longer than this is
# not one, whatever it spells.
MAX_SEASON_TEXT = 7
# what a season that is no season, and too big to draw as it is, is drawn as: still
# one _season_of cannot read, so the row is refused a season offer
NO_SEASON = "?"


def _season_drawn(value):
    """`value`, a stored season, as something a page can draw a few times without
    a hand edit choosing how big the page is.

    A number, a bool or nothing is short as it stands (an int is held to
    MAX_ROW_COUNT: JSON parses one of four thousand digits). Text of up to
    MAX_SEASON_TEXT characters is left alone, and longer text that _season_of
    reads is the whole number it spells, which is what a padded "   1" is and
    what the page draws it as. What is left, a wall that is no
    season and a list or mapping that never was, is NO_SEASON: cut text could
    read as a season it was not, and _season_of answers the same for both.
    """
    if value is None or isinstance(value, (bool, float)):
        return value
    if isinstance(value, int):
        return value if abs(value) <= MAX_ROW_COUNT else NO_SEASON
    if isinstance(value, str) and len(value) <= MAX_SEASON_TEXT:
        return value
    number = _season_of(value)
    return number if number is not None and number <= MAX_ROW_COUNT else NO_SEASON


def _drawn_as_text(row: dict) -> dict:
    """`row` with what it is drawn with reduced to what a scan writes, or `row`
    itself when there is nothing to do: a name that is not text is not there, a
    name that is text and too long is cut to MAX_TITLE, a year that is no year is
    not there (one quoted as text is the number it spells: see _year_of), so is a
    `missing` or `cutoff_unmet` that is not a whole number from 0 to MAX_ROW_COUNT, a
    `season` too big to draw a few times is drawn as NO_SEASON or as the number it
    spells (_season_drawn), and a URL that is not text, is longer than MAX_URL or
    is not an http:// or https:// address is not there.

    Not there rather than None, because a row with no TVDB title is a row that
    has no `tvdb_title` key, and every place that draws one already falls back
    through `tvdb_title or real_title or title`. web.name_differs(), the page's
    sorts, its search and the Show cell call .translate() and .casefold() on
    these, so a name that is not text has to be gone before they see it. What is
    not text is no name, and a row with no name is a row the page draws already.
    Whatever is text and merely odd (a right-to-left override, a NUL, markup, a
    wall of accents) stays: that is the scan's business, and the template
    escapes it.

    A copy, never an edit: the report is read again by whatever asks next, and a
    scan writes it back.
    """
    fixed = {}
    for field in _TEXT_FIELDS:
        if field in row:
            value = row[field]
            if not isinstance(value, str):
                fixed[field] = None
            elif len(value) > MAX_TITLE:
                fixed[field] = value[:MAX_TITLE]
    if "year" in row:
        year = _year_of(row["year"])
        if year is None or type(row["year"]) is not int:
            fixed["year"] = year   # a year quoted as text is the number it spells
    for field in _COUNT_FIELDS:
        if field in row:
            count = _whole_of(row[field], 0, MAX_ROW_COUNT, 7)
            if count is None or type(row[field]) is not int:
                fixed[field] = count
    if "season" in row:
        season = _season_drawn(row["season"])
        if season is not row["season"]:
            fixed["season"] = season
    if "url" in row:
        url = row["url"]
        if not (isinstance(url, str) and len(url) <= MAX_URL and _WEB_ADDRESS.match(url)):
            fixed["url"] = None
    if not fixed:
        return row
    out = {**row, **fixed}
    for field, value in fixed.items():
        if value is None:
            del out[field]
    return out


def rows_in(report: dict, group: str) -> list[dict]:
    """One of a report's row groups — `arrivals`, `candidates` or `absent` — as
    far as it can be read, the way adds() reads `added`.

    Each is a list of mappings, and every reader .get()s each row, so a hand
    edit that left a string in one, or a string or a number where the list
    goes, made /manage a 500, and /discover as well once believed() walked all
    three. It lasted until the next weekly scan wrote the groups again. A row
    that isn't a mapping is no row, and what isn't a list is none.

    A row that cannot be addressed is no row either (_is_readable): no usable
    `key` or `platform`, or a `tvdb_id` that is unhashable. A mapping is not
    enough to be read: a row with a tvdb_id and no `key` would get through
    addable() and sourceable() and be a KeyError in outranked(), on /manage and
    /discover alike, and the same edit left as a list or a mapping would be
    unhashable in the same place, as would one with no `platform`. It is refused
    here rather than in those two, because they are not the only readers and
    the next one would have the same gap. Its neighbours are untouched: what
    is kept of a group with some bad rows is the good ones.

    A row that can be addressed is still drawn with names, and a name is text or
    it is not there (_drawn_as_text): the row is kept, and what a hand edit left
    that is no name is a row with none.

    Everything that reads a report off disk reads its rows through here: both
    pages, the buttons behind them, and tools/probe_cs_seasons.py. resolve(),
    tally() and cmd_scan index the groups directly, and can: the only report
    any of them is ever handed is the one scan() built those groups for in the
    same call, and cmd_scan prints nothing at all on the run where scan()
    falls back to the stored report.
    """
    return [_drawn_as_text(row) for row in _mappings(report.get(group)) if _is_readable(row)]


def sourced_log(report: dict) -> list[dict]:
    """What auto_source has logged as wired up, as far as it can be read: a list
    of mappings, or none, the way adds() reads `added`.

    It is the same shape of list as the row groups, written by the one thing
    that writes config.yml unattended, so it is read like the others and never
    as it is found. "sourced": 5 read as it is found is a bare 500 on /manage
    (the page takes its length), and auto_source's own append raises TypeError
    on anything that isn't a list, which the loop's try swallows. The log would
    stop being kept, silently, and the page stay a 500 until the next weekly
    scan wrote the report again.

    An entry that isn't a mapping is no entry, and the good ones are kept: the
    log is a record of what was written to config.yml, and forgetting the
    genuine entries because a neighbour was mangled would lose it. The page
    and auto_source both read it through here.

    Not through rows_in, whose rows must be addressable: this is a log, not a row
    group, and an entry is kept whole whatever it has in it, but for the three
    fields the page draws (_SOURCED_TEXT): they are text or not there, and cut
    to MAX_TITLE, as a row's names are. A log of twenty entries with three
    megabytes in each is a hundred and eighty megabytes of page.
    """
    return [_sourced_as_text(entry) for entry in _mappings(report.get("sourced"))]


_SOURCED_TEXT = ("title", "detail", "at")


def _sourced_as_text(entry: dict) -> dict:
    """`entry` with what the log line is drawn with reduced to text of at most
    MAX_TITLE characters: what is not text is not there, the way a row's name is
    (_drawn_as_text). `entry` itself when there is nothing to do; a copy when
    there is, since auto_source appends to what this returns and writes it back."""
    fixed = {}
    for field in _SOURCED_TEXT:
        if field in entry:
            value = entry[field]
            if not isinstance(value, str):
                fixed[field] = None
            elif len(value) > MAX_TITLE:
                fixed[field] = value[:MAX_TITLE]
    if not fixed:
        return entry
    out = {**entry, **fixed}
    for field, value in fixed.items():
        if value is None:
            del out[field]
    return out


def scan(cfg, sonarr, platforms=None, timeout: int = 30,
         resolve_budget: int | None = None, resolve_seconds: float | None = None) -> dict:
    """One pass over every configured platform. Read-only; adds nothing.

    Returns the report, which is also what gets written to the state file — so
    the web UI and the CLI read the same thing, and neither has to re-scan to
    show what the last scan found.
    """
    settings = cfg.manage
    platforms = platforms or settings.platforms
    state = read_state(settings.state_file)
    known, resolved, added = _carried(state)
    first_ever = not state.get("last_scan")

    try:
        existing = sonarr.all_series()
    except Exception as exc:  # a scan is a nicety; Sonarr being down isn't fatal
        # how it failed, never requests' message, which quotes the URL it
        # asked (see _sonarr_failed), at WARNING, at every day's retry
        log.warning("scan: could not ask Sonarr what it has — skipping. %s", _sonarr_failed(exc))
        return state

    slugs, titles = _sonarr_index(existing)
    # The dict /manage builds, from the same answer, once, for both of this
    # scan's uses of it: what the tally takes off the Add list (see resolve) and
    # what is sourceable. A tally without one counts rows the page takes off
    # the Add list, which is half of how its "addable" could say 4 over a page
    # that said 2 (the other half is collections; see _split). A scan that
    # could not ask Sonarr
    # returned above, so there is always one here.
    library = {s.get("tvdbId"): s for s in existing if s.get("tvdbId")}
    configured = {spec.tvdb_id for spec in cfg.series}
    tracked = tracked_sources(cfg)

    arrivals: list[dict] = []
    absent: list[dict] = []
    candidates: list[dict] = []
    first_seen: list[str] = []
    fresh_known: dict = {}
    counts: dict = {}

    for platform in platforms:
        catalogue = catalogues.CATALOGUES.get(platform)
        if catalogue is None:
            log.warning("scan: no catalogue for %r — skipping", platform)
            continue
        login = None
        if platform in credentials.ENV_VARS:
            login = credentials.get(cfg.credentials_file, platform)
        shows = catalogue(login, timeout)
        if not shows:
            # an empty catalogue is a failed request, not a platform that shut
            # down overnight. Keeping the previous keys means the next scan
            # doesn't report the entire catalogue as newly arrived.
            #
            # This is also where a half-walked CuriosityStream lands: it returns
            # nothing rather than the pages it managed, precisely so it comes
            # through here instead of setting a short baseline. See
            # catalogues.curiositystream_catalogue.
            log.warning("scan: %s listed nothing — keeping the last known catalogue", platform)
            fresh_known[platform] = known.get(platform) or []
            continue

        # A platform nobody has walked before has no baseline to compare
        # against, so nothing on it can be said to have *arrived* — the same
        # reasoning as first_ever, at the granularity it actually applies to.
        # Without this, adding curiositystream to manage.platforms makes its
        # entire catalogue "new since the last scan", which is false about
        # every row, and the page would lead with it.
        #
        # Empty counts as absent, not as a platform that emptied: an empty
        # catalogue is a failed request (see above) and keeps its old keys, so
        # the only way to have none is never to have read any.
        seen_before = set(known.get(platform) or [])
        if not seen_before:
            first_seen.append(platform)
        fresh_known[platform] = sorted(show.key for show in shows)
        counts[platform] = len(shows)

        for show in shows:
            match = in_sonarr(show, slugs, titles)
            if match is not None:
                # Sonarr has it. That used to be the end of the row's life, but
                # a show Sonarr has and this platform carries is a second place
                # to fetch it from — worth keeping when the series is tracked
                # here and has nothing pointing at this platform yet.
                candidate = _candidate(show, match, tracked)
                if candidate is not None:
                    candidates.append(candidate)
                continue
            row = _finding(show)
            named = _named_without_season(show, titles, settings.read_seasons)
            if named is not None and named.get("tvdbId"):
                row.update(for_tvdb_id=named["tvdbId"], for_title=named.get("title"))
            absent.append(row)
            # ...but not news. "Deadly Science (Season 2)" turning up is a new
            # season of a show Sonarr has, by the name, and if it turns out to
            # be some other show it is on the Add list all the same.
            if (not first_ever and seen_before and show.key not in seen_before
                    and "for_tvdb_id" not in row):
                arrivals.append(row)

    report = {
        "last_scan": _now(),
        "first_ever": first_ever,
        # platforms walked for the first time in this scan. Their shows are in
        # `absent` but not in `arrivals`, and the page has to be able to say so
        # — "nothing new on CuriosityStream" would read as a quiet week rather
        # than as a baseline being taken.
        "first_seen": first_seen,
        "counts": counts,
        "sonarr_series": len(existing),
        "configured": len(configured),
        "arrivals": arrivals,
        "absent": absent,
        # shows Sonarr already has that might be worth a second source. Kept
        # raw, unconfirmed and unfiltered: whether one is still an offer
        # depends on config.yml, which changes between scans, so that judgement
        # is made at the point of reading. See sourceable().
        "candidates": candidates,
        "known": fresh_known,
        "added": added,
        # what each show turned out to be, keyed platform:key. Survives every
        # scan on purpose: a film does not become a series, so asking twice is
        # ~700 wasted requests a week.
        "resolved": resolved,
    }
    resolve(cfg, sonarr, report,
            budget=(cfg.manage.resolve_budget if resolve_budget is None else resolve_budget),
            seconds=(cfg.manage.resolve_seconds if resolve_seconds is None else resolve_seconds),
            timeout=timeout, library=library)
    log.info(
        "scan: %s — %d not in Sonarr (%s), %d new since the last scan%s, "
        "%d tracked show(s) also carried here",
        ", ".join(f"{p}: {n}" for p, n in counts.items()) or "nothing scanned",
        len(absent),
        ", ".join(f"{k}: {v}" for k, v in (report.get("counts_by_kind") or {}).items()),
        len(arrivals),
        " (first scan, so nothing counts as new yet)" if first_ever else "",
        len(sourceable(report, library, tracked)),
    )
    report["added"] = _adds_since(report, settings.state_file)
    write_state(settings.state_file, report)
    return report


# ── adding one, which is the part that is off by default ───────────────────


def real_title(show_or_row) -> str | None:
    """The title the platform itself gives a show, fetched if need be.

    A derived title is fine for "does Sonarr already have something like this"
    and is not fine for a TVDB lookup, where it decides what gets added to
    somebody's library. iview catalogue entries carry only a slug, so this is
    one request; CuriosityStream's carry the real title already, so it is none.
    """
    platform = show_or_row["platform"] if isinstance(show_or_row, dict) else show_or_row.platform
    key = show_or_row["key"] if isinstance(show_or_row, dict) else show_or_row.key
    exact = (show_or_row.get("title_exact") if isinstance(show_or_row, dict)
             else show_or_row.title_exact)
    # .get, not [...]: a row read through rows_in can lack a title, when the one
    # it was stored with was not text
    title = show_or_row.get("title") if isinstance(show_or_row, dict) else show_or_row.title
    if exact:
        return title
    if platform == "iview":
        return catalogues.iview_title(key) or None
    return title


def _sonarr_failed(exc: Exception) -> str:
    """How a call to Sonarr failed, and what to check, and never its message.

    requests' messages quote the URL they asked. An HTTPError's is "NNN ...
    for url: <response.url>", and response.url kept a user:password from
    sonarr.url, for a proxy with a login in front of Sonarr. The client takes
    it out of the URL now (sonarr._without_login), but an address it can't
    take apart still has it, and a URL says nothing about what to check. What
    add_to_sonarr says goes on /manage, which has no login, and into its
    ?problem=, which is the browser's history and the access log. So this is
    web._sonarr_failed's choice for every other page, in plain words: the
    status Sonarr answered with, or that something other than its API
    answered, or that nothing did and what kind of error that was, and then
    what to check for that one.

    `cause` is what the client raised, where the web UI's client wrapped it
    (web.SonarrDown). A 400 from the add itself isn't the key but Sonarr
    turning the series down, and _add_refused says that first.
    """
    exc = getattr(exc, "cause", None) or exc
    status = getattr(getattr(exc, "response", None), "status_code", None)
    if isinstance(status, int):
        said = f"Sonarr answered HTTP {status}"
        if status == 404 or 300 <= status < 400:
            check = ("Check that sonarr.url in config.yml is Sonarr's own address, with its "
                     "URL Base on the end if it has one")
        elif status >= 500:
            check = "Check Sonarr's own log, and the log of any proxy in front of it"
        else:
            check = ("Check that SONARR_API_KEY in the .env is its API key and that "
                     "sonarr.url in config.yml points at it")
    elif isinstance(exc, json.JSONDecodeError):
        said = "Something answered at sonarr.url, and it wasn't Sonarr's API"
        check = ("Check that sonarr.url in config.yml is Sonarr's own address, not a proxy's "
                 "login page or another service on that port")
    else:
        said = f"Sonarr didn't answer ({type(exc).__name__})"
        check = ("Check that Sonarr is running, that sonarr.url in config.yml points at it, "
                 "and that SONARR_API_KEY in the .env is its API key")
    return f"{said}. {check}, then try again."


# Sonarr's reasons for turning an add down, joined, are cut off past this, by
# statefile.cut. They go in ?problem=, and a Sonarr with a dozen validators
# failing at once would otherwise hand the page a URL longer than some proxies
# take. A limit of its own, for a URL: the same number as statefile.REASON_CHARS
# and not that limit, which is for a probe's reason on a form.
_REASONS_MAX = 300


def _add_refused(exc: Exception) -> str | None:
    """An add Sonarr turned down, said as that, or None for any other failure.

    POST /series answers 400 when the series fails Sonarr's validation: a root
    folder it doesn't have or can't write to, a path already taken, a value it
    can't read. _sonarr_failed reads every status short of 404 and 5xx as the
    key, and the key has just got the lookup, the check and the profiles
    through, so that sent the reader to the one thing known to be fine. This
    says what Sonarr said instead, and points at the settings the add sends
    that nothing here checks first: manage.root_folder, and manage.monitor. The
    quality profile has already been found by name in Sonarr's own list.

    Sonarr's words are each failure's errorMessage ("Root folder '/tv'
    does not exist"), and nothing else from the answer: its attemptedValue is
    whatever was sent, and this goes on a page with no login. Never str(exc),
    for the reason _sonarr_failed gives.
    """
    exc = getattr(exc, "cause", None) or exc
    response = getattr(exc, "response", None)
    status = getattr(response, "status_code", None)
    if status not in (400, 422):
        return None
    try:
        body = response.json()
    except Exception:
        body = None
    reasons: list[str] = []
    for failure in body if isinstance(body, list) else []:
        text = failure.get("errorMessage") if isinstance(failure, dict) else None
        if isinstance(text, str) and text.strip() and text.strip() not in reasons:
            reasons.append(text.strip())
    said = statefile.cut("; ".join(reasons), _REASONS_MAX)
    check = ("Check that manage.root_folder in config.yml is one of Sonarr's root folders and "
             "that manage.monitor is one of Sonarr's monitor options")
    if said:
        return (f"Sonarr answered HTTP {status} and turned the series down: {said}. {check}, "
                "then try again.")
    return (f"Sonarr answered HTTP {status} and turned the series down. {check}, and Sonarr's "
            "own log for its reason, then try again.")


def find_in_tvdb(sonarr, title: str, networks: tuple = ()) -> tuple[dict | None, str]:
    """The one TVDB match for this title, or None and why not.

    Through Sonarr's own lookup rather than TVDB directly, so this needs no
    second API key and returns exactly the records Sonarr would add.

    "Exactly one" is measured on the title, not on the result count: a lookup
    for "Bluey" comes back with Bluey, Bluey Minisodes and The Making of Bluey,
    and only one of those *is* Bluey.

    The match has to be exact, after normalising case, punctuation and a
    trailing year. There is deliberately no near-miss fallback: a lookup for
    "Hard Quiz" that returns only "Hard Quiz Kids" would satisfy any loose
    comparison and is a different show. Everything downstream of this decides
    what a row *is*, so anything short of exact ends in "pick one by hand" —
    which is a sentence on a page, not a wrong series in somebody's library.

    `title` is what gets asked for and what the results have to equal. For a
    collection that names its season, that is the show's name without it —
    see lookup_title — and the season is checked after, by the caller.
    """
    try:
        results = sonarr.lookup(title) or []
    except Exception as exc:
        # "TVDB lookup failed" is how resolve_one tells a lookup that failed
        # from an answer, and how tools/probe_cs_seasons.py counts one
        return None, f"TVDB lookup failed: {_sonarr_failed(exc)}"
    if not results:
        return None, "nothing in TVDB by that name"

    wanted = normalise(strip_qualifier(title))
    exact = [r for r in results if normalise(strip_qualifier(r.get("title") or "")) == wanted]
    if len(exact) == 1:
        return exact[0], ""
    if exact:
        # A tie on the title, broken by the network — but only when exactly one
        # candidate is on the platform's own. "The Moodys" is both an ABC show
        # and a FOX one, and this is on iview, so the ABC one it is.
        #
        # It stays deliberately weak. iview carries a lot of imported British
        # television, so a tie between two BBC entries has no ABC candidate at
        # all and must stay a tie — Poldark (1975) and Poldark (2015) are both
        # BBC One and there is no honest way to choose. The tiebreak only ever
        # picks among names that already matched exactly.
        on_platform = [r for r in exact
                       if (r.get("network") or "").strip().casefold() in networks]
        if len(on_platform) == 1:
            return on_platform[0], ""
        years = ", ".join(str(r.get("year") or "?") for r in exact)
        return None, f"{len(exact)} TVDB entries share that title ({years}) — pick one by hand"
    names = ", ".join(repr(r.get("title")) for r in results[:3])
    return None, (f"no TVDB entry is called exactly that — closest of {len(results)} "
                  f"result(s): {names}. Pick one by hand.")


def _has_season(series: dict, season: int) -> bool:
    """Does this series have that season, by Sonarr's own record of it?

    Takes either shape Sonarr hands back — a /series/lookup result or a
    /series one — because both carry `seasons: [{seasonNumber: …}]`. A record
    with no season list at all is a no: nothing about it says the season exists.
    """
    return any(s.get("seasonNumber") == season for s in series.get("seasons") or [])


def _no_such_season(match: dict, season: int) -> str:
    # not "pick one by hand": that is the recovery for a tie, and here there is
    # exactly one series and it lacks the season. Either the collection is some
    # other show with the same name, or the two number their seasons
    # differently, and only a person can tell which.
    return (f"the title says season {season}, but TVDB's {match.get('title')!r} has no "
            f"season {season}. If it is that show anyway, add it in Sonarr and set its "
            f"season by hand on the series form.")


def _season_moved(listed: int | None, season: int | None, reading: bool) -> str:
    # worded like add_to_sonarr's tvdb-shift refusal, because it is the same
    # thing: the page is out of date, and nothing was done on the strength of it
    was = f"listed as season {listed}" if listed else "listed without a season"
    now = ("manage.read_seasons is off now" if not reading
           else f"its title now says season {season}" if season
           else "its title no longer names a season")
    return f"this was {was}, but {now} — look again"


# A resolution is near-permanent: a film does not become a series, and a TVDB
# id does not change. A *miss* is worth retrying, though — TVDB gains entries —
# just not weekly, and not at the cost of re-asking about 700 films forever.
RESOLVE_RETRY_DAYS = 60

# How many shows one scan will look up. The first pass over iview would
# otherwise be ~1600 requests to ABC and ~900 to TVDB in one burst, to build a
# list whose whole point is that nobody reads it in one sitting. Resolutions are
# cached, so a weekly scan tops up and `scan --resolve-all` does the lot when
# somebody actually wants it now.
RESOLVE_BUDGET = 250

# ...and a wall-clock ceiling, which is the one that actually protects the
# fetch loop. A TVDB lookup through Sonarr's skyhook proxy measured 3.3s on
# average — 1.45s to 4.9s — so a count is a poor stand-in for "how long will
# this block everything else". 250 of them is fourteen minutes, and the scan
# rides the same loop that answers "Run now", so that's fourteen minutes a week
# of a button doing nothing. Whichever ceiling is reached first wins; the rest
# fills in next time, because the cache is per-show and permanent.
RESOLVE_SECONDS = 300

# Write the cache back every this many lookups. --resolve-all over iview is
# ~1600 requests taking several minutes; keeping the answers in memory until
# the end means one timeout throws away every one of them and the next attempt
# starts from nothing. Flushing makes a long sweep resumable, which matters
# most on the very first one. Only the cache is written: everything else in
# the state stays the last finished scan's until this one is saved.
RESOLVE_FLUSH_EVERY = 50

# Fields a resolution contributes to a row, so the copy happens in one place.
# `season` and `looked_up` are only ever set for a collection whose title named
# its season (see resolve_one); a resolution cached before those existed gives
# None for both, which is exactly what it always meant.
RESOLVED_FIELDS = ("kind", "tvdb_id", "tvdb_title", "year", "network", "why",
                   "season", "looked_up")

# Why a row read while manage.read_seasons was on is unresolved once it is off.
READING_OFF = "the title names a season, which is read only with manage.read_seasons on"

# ...and what such a row reads as: everything a read answer contributed is
# withdrawn, not just the season, because the series was only ever found by
# looking up the name without it. It is also what a read answer's cache entry
# says at the top level (see _kept).
_NOT_BELIEVED = {"tvdb_id": None, "tvdb_title": None, "year": None, "network": None,
                 "season": None, "looked_up": None, "why": READING_OFF}


def _kept(entry: dict) -> dict:
    """A resolution the way the cache keeps it.

    An answer read off a "(Season N)" title goes under `as_read`, and the fields
    beside it say it wasn't believed. Those are the fields every build before
    this one reads, and a tvdb_id there is settled for good (_stale) — so a
    build rolled back to would take a read hit as its own answer, for ever, and
    offer the collection as a CuriosityStream source with no season on it. It
    could never have resolved that title itself. Kept like this, it reads as
    what it is to that build: a title it doesn't read. Only _answer, with
    reading on, looks inside.
    """
    if "season_read" not in entry:
        return entry
    return {**entry, **_NOT_BELIEVED,
            "as_read": {field: entry.get(field) for field in _NOT_BELIEVED}}


def _answer(entry: dict, read_seasons: bool) -> dict:
    """What a cached resolution gives its row, with manage.read_seasons as it is now.

    Off, a read answer is withdrawn, which is what its top-level fields say
    already (see _kept). The answer stays in the cache, so switching back on
    costs no lookups; it just isn't believed — otherwise "off" would go on
    offering and writing seasons from the last time it was on.

    A read answer gives the row the fields _kept puts in it, and no others: what is
    copied into a row decides where it is filed (`platform`, `key`), what the page
    links to (`url`) and which series a source is written for (`for_tvdb_id`), and
    none of those is the answer's to say.
    """
    fields = {field: entry.get(field) for field in RESOLVED_FIELDS}
    if read_seasons and entry.get("as_read"):
        read = entry["as_read"]
        fields.update({field: read[field] for field in _NOT_BELIEVED if field in read})
    return fields


# What the fields of a cached answer can be, which is what resolve_one writes: text (or
# none) for these...
_ANSWER_TEXT = ("kind", "title", "tvdb_title", "network", "looked_up", "why", "at")
# ...and none or a whole number from the least it can be up to _ANSWER_MAX for these. A year
# is not held to 1 the way an id and a season are: an answer refused is a lookup asked
# again, and nothing here says a year of 0 is wrong.
_ANSWER_WHOLE = {"tvdb_id": 1, "year": 0, "season": 1, "season_read": 1}
_ANSWER_MAX = 10 ** 9
# the longest the text of one can run: a `why` is a sentence, and a title is a name
_ANSWER_TEXT_MAX = 2000


def _answer_readable(answer: dict) -> bool:
    """Are the fields of this cached answer, or of its `as_read`, that resolve_one
    writes the shapes it writes them in?

    Not dropped where they aren't: an answer with a field taken off it says
    something else (no `tvdb_id` is "TVDB has nothing by that name", which is kept
    for RESOLVE_RETRY_DAYS), so one that has a field it can't have is not believed at
    all. See _cached. A field it doesn't write at all is not looked at here, and is
    inert in an answer (_answer takes the ones it knows), which is what lets a build
    that adds one be rolled back from. An `as_read` is held to more, in _cached.

    A null is read as it stands. It is what a field that is not there is to _stale
    and _answer, which .get() them, and a scan writes `why`, `at` and `season_read`
    as text or a number and never as null, so it is the one thing a stored answer can
    hold that a scan does not write and is kept anyway: not a reason to refuse the
    answer. _unread_season, which looks at `season_read` itself, asks again about a
    null one while reading is on and the title names a season.
    """
    for field in _ANSWER_TEXT:
        value = answer.get(field)
        if value is not None and not (isinstance(value, str) and len(value) <= _ANSWER_TEXT_MAX):
            return False
    for field, least in _ANSWER_WHOLE.items():
        value = answer.get(field)
        if value is not None and not (isinstance(value, int) and not isinstance(value, bool)
                                      and least <= value <= _ANSWER_MAX):
            return False
    return True


def _cached(cache: dict, key: str) -> dict | None:
    """The cached resolution for this row, or None for one it hasn't got — or
    has, in a shape nothing here can read.

    The cache is a JSON file, and a hand edit or a half-written one can leave
    an entry that isn't a mapping, or an `as_read` that isn't. Read as it was,
    that raised from _stale on every scan, before the report was written, so
    last_scan never moved and the loop walked the whole catalogue again next
    cycle. As never asked, it costs one lookup, and the answer replaces it.

    The same for an answer with a field of a shape resolve_one never writes
    (_answer_readable): a `tvdb_id` that is a list is an unhashable dict key in
    _split, and a `why` that is a number has no .startswith for the probe. Both
    reach a row by way of _answer, so an entry is read whole or not at all.

    An `as_read` has the fields _kept puts in it (_NOT_BELIEVED) and no other: it is
    what a row is given, and a `platform` or a `for_tvdb_id` in it is a row the file
    chose the address and the series of. One that has another is asked about again,
    the same as the rest, and the answer that replaces it is a scan's own.
    """
    entry = cache.get(key)
    if not isinstance(entry, dict):
        return None
    as_read = entry.get("as_read")
    if as_read is not None and (not isinstance(as_read, dict)
                                or not as_read.keys() <= _NOT_BELIEVED.keys()):
        return None
    if not _answer_readable(entry) or (as_read is not None and not _answer_readable(as_read)):
        return None
    return entry


def _stale(entry: dict, now: dt.datetime) -> bool:
    """Is this cached resolution worth asking about again?

    Transient failures aren't cached at all (see resolve), so anything reaching
    here is a real answer: settled if it named a series or a film, and otherwise
    worth a re-ask eventually because TVDB does gain entries. A series read off
    the title counts as named whether or not reading is on — it is kept for
    switching back on, and _unread_season is what reopens one.
    """
    named = entry.get("tvdb_id") or (entry.get("as_read") or {}).get("tvdb_id")
    if named or entry.get("kind") in ("feature", "gone"):
        return False  # settled facts
    try:
        when = dt.datetime.fromisoformat(entry.get("at") or "")
    except (TypeError, ValueError):
        return True
    if when.tzinfo is None:
        when = when.replace(tzinfo=dt.timezone.utc)
    return (now - when).days >= RESOLVE_RETRY_DAYS


def _unread_season(row: dict, entry: dict, read_seasons: bool) -> bool:
    """Was this cached answer given for a season other than the one the title says?

    While reading is on, in two cases:

      * a miss cached before titles were read, on a title that names a season.
        Every "(Season N)" collection was a miss before this existed, and a
        miss is asked about again only after RESOLVE_RETRY_DAYS — so without
        this, switching reading on would change nothing for two months. A hit
        is never reopened this way: it was an exact match on the whole title,
        and nothing here improves on that.
      * an answer read for one season, on a title that now says another, or
        none. A collection renamed from "(Season 2)" to "(Season 3)" under the
        same id would otherwise go on offering season 2.

    While it's off, only an answer read for a season on a title that now names
    none. Off withdraws a read answer rather than asking again (see _answer),
    which is right while the title still names a season nobody is reading —
    and wrong once it doesn't: that title is looked up whole like any other,
    and without this it would sit withdrawn, with a why that is no longer
    true, for as long as reading stayed off.

    Either way the new answer carries `season_read` for what the title says
    now, if it is read, so each title is asked about once. Nothing else in the
    cache is touched, and a reopen is a lookup from the scan's budget like any
    other.
    """
    season = lookup_title(row["platform"], row.get("title"), True)[1]
    if not read_seasons:
        return "season_read" in entry and season is None
    if "season_read" in entry:
        return entry["season_read"] != season
    return season is not None and not entry.get("tvdb_id")


def resolve_one(sonarr, row: dict, timeout: int = 30, read_seasons: bool = False) -> dict:
    """What one catalogue row is, and the TVDB series it maps to if any.

    Two questions in order, because the first can make the second moot:

      1. What does the platform say this *is*? iview files films under /show/
         exactly as it files television, and 45% of its sitemap is films. A
         film is not a near-miss for Sonarr, it is the wrong library — so it
         gets named as one and never looked up.
      2. What is it called, really? A slug-derived title loses apostrophes and
         a leading "The" ("secret-river" is *The* Secret River), which is fine
         for "does Sonarr already have this" and not fine for deciding what to
         add. The real title lifted exact matches from 15/40 to 19/40 on a
         sample, for one request each.

    And, with `read_seasons`, a third: does the title say which season it is?
    A CuriosityStream collection that does ("Deadly Science (Season 2)") is
    looked up by the show's name and believed only if TVDB's series has that
    season. The bar is the season existing, which is not much of one — for
    "(Season 1)" it is no evidence at all, since nearly every series has a
    season 1 — so the season never breaks a tie. A name that is two TVDB
    entries is settled exactly as it was before: by find_in_tvdb's network
    tiebreak where exactly one of them is CuriosityStream's own, and otherwise
    it stays a refusal whichever of them has the season. Whichever series comes
    out of that has to have the season itself. It matters more than it looks: a
    collection with a season written against it claims every one of its
    episodes by number (see matcher.claimed_numbering), so attached to the
    wrong series it doesn't match nothing, it imports another show's episodes.
    """
    platform, key = row["platform"], row["key"]
    out: dict = {"kind": None, "title": row.get("title"), "tvdb_id": None,
                 "tvdb_title": None, "year": None, "network": None, "season": None,
                 "looked_up": None, "why": "", "at": _now()}

    if row.get("title_exact"):
        out["kind"] = "series"  # the catalogue already said so — catalogues.Show
    else:
        detail = catalogues.detail(platform, key, timeout=timeout)
        if detail is None:
            # Not a fact about the show — the request failed. Marked so it is
            # never cached: a blocked minute must not become a 60-day answer.
            out["why"] = "could not reach the platform to ask what this is"
            out["transient"] = True
            return out
        out["kind"] = detail.get("kind")
        out["title"] = detail.get("title") or row.get("title")

    if out["kind"] == "feature":
        out["why"] = "a film, not a series — Sonarr holds television"
        return out
    if out["kind"] == "gone":
        out["why"] = "in the sitemap, but the platform 404s it now"
        return out
    if out["kind"] not in (None, "series"):
        out["why"] = f"the platform calls this a {out['kind']!r}, not a series"
        return out
    if not out["title"]:
        out["why"] = "the platform gave no title to look up"
        return out

    lookup, season = lookup_title(platform, out["title"], read_seasons)
    if season is not None:
        # on every answer that leaves here, found or not: it is how resolve()
        # tells a miss from before titles were read from one after, and which
        # season a cached answer was given for. `looked_up` is the name the
        # page should compare TVDB's against — not the title, which differs
        # from it by "(Season 2)" on every one of these rows.
        out.update({"season_read": season, "looked_up": lookup})
    match, why = find_in_tvdb(sonarr, lookup,
                              catalogues.PLATFORM_NETWORKS.get(platform, ()))
    if match is None:
        out["why"] = why
        # Same distinction: TVDB having nothing called this is an answer worth
        # keeping, Sonarr being down for a moment is not.
        out["transient"] = why.startswith("TVDB lookup failed")
        return out
    if season is not None and not _has_season(match, season):
        # the name matched and the season didn't, which is exactly what a
        # collection of some other show with the same name looks like. A kept
        # answer, not a transient one: TVDB gaining that season is what
        # RESOLVE_RETRY_DAYS is for.
        out["why"] = _no_such_season(match, season)
        return out
    out.update({"tvdb_id": match.get("tvdbId"), "tvdb_title": match.get("title"),
                "year": match.get("year"), "network": match.get("network"),
                "season": season})
    if not out["tvdb_id"]:
        out["tvdb_id"] = out["season"] = None
        out["why"] = "that TVDB match has no tvdbId"
    return out


def _taking_turns(rows: list[dict]) -> list[dict]:
    """`rows` with the platforms taking turns: the first of each platform, then the
    second of each, and so on, the platforms in the order they first appear and each
    platform's rows in their own order."""
    by_platform: dict = {}
    for row in rows:
        by_platform.setdefault(row.get("platform"), []).append(row)
    turns = list(by_platform.values())
    return [queue[i] for i in range(max(map(len, turns), default=0)) for queue in turns if i < len(queue)]


def resolve(cfg, sonarr, report: dict, budget: int | None = None, timeout: int = 30,
            seconds: float | None = None, library: dict | None = None) -> dict:
    """Fill in what each absent row is, within a budget, and remember it.

    Two ceilings, whichever comes first. `budget` is how many shows may be
    looked up; `seconds` is how long the pass may take, which is the one that
    keeps a weekly scan from sitting on the fetch loop for a quarter of an hour
    (see RESOLVE_SECONDS). For both: None takes the configured default, a
    negative number means no ceiling — what --resolve-all passes — and 0
    honestly means none.

    `library` is {tvdb_id: Sonarr's series}, and is only for the tally at the
    end: what a row resolved to is only an Add if Sonarr doesn't have it, and
    that is a fact about the library and not about the row. scan() always has
    one — it stops before it gets here when Sonarr can't be asked — so None is
    a caller that doesn't, and what the tally says of that is on tally().

    Arrivals first, then the second-source candidates, then the rest. The first
    two are what the report leads with and are short enough to always fit;
    everything else fills in over successive scans, which is why the cache is
    keyed on the show rather than on the scan that happened to see it. The
    candidates have to be in here at all because a name match is not evidence
    enough to offer a source on — see sourceable() — and the lookup that makes
    it evidence is this one.

    Within each of those, the platforms take turns (_taking_turns): in scan order a
    platform with a backlog of unresolved rows spent the whole budget before the
    next platform listed in manage.platforms was looked at.
    """
    budget = RESOLVE_BUDGET if budget is None else budget
    seconds = RESOLVE_SECONDS if seconds is None else seconds
    # read per call, like everything else in cfg: the loop reloads config.yml
    # every cycle, and the web UI writes it in between
    read_seasons = cfg.manage.read_seasons
    cache = dict(report.get("resolved") or {})
    now = dt.datetime.now(dt.timezone.utc)
    started = time.monotonic()

    rows: list[dict] = []
    seen: set = set()
    for group in ("arrivals", "candidates", "absent"):
        for row in _taking_turns(report.get(group) or []):
            if (row["platform"], row["key"]) in seen:
                continue
            seen.add((row["platform"], row["key"]))
            rows.append(row)

    spent = failed = 0
    for row in rows:
        cache_key = f"{row['platform']}:{row['key']}"
        entry = _cached(cache, cache_key)
        if entry is None or _stale(entry, now) or _unread_season(row, entry, read_seasons):
            # A reopen the ceilings leave for next time is skipped like any
            # other, old answer and all, so until it is reached the row reads as
            # "not looked up yet" rather than as the miss it was. That is what a
            # stale miss past the budget does, and it's the true
            # state: the old answer is to a question nobody is asking any more.
            if 0 <= budget <= spent:
                continue
            if 0 <= seconds <= time.monotonic() - started:
                continue
            spent += 1
            entry = _kept(resolve_one(sonarr, row, timeout=timeout,
                                      read_seasons=read_seasons))
            if entry.get("transient"):
                # not an answer, so not cached — and not given to the row
                # either, or tally() counts it as needing a human and the
                # stored report goes on saying so for a week. It reads as not
                # looked up yet, like a row the ceilings left, which is the
                # truth: nothing was learnt, and the next scan asks again.
                failed += 1
                continue
            cache[cache_key] = entry
            if spent % RESOLVE_FLUSH_EVERY == 0:
                # the answers, into the state as it stands, and nothing else.
                # The rest of this report is half done until scan() saves it,
                # and written here it was on disk as a scan that had finished:
                # last_scan moved and no last_attempt, so one that died after
                # this waited the whole interval rather than RETRY_DAYS, and
                # its `known` made the arrivals it never reported old news
                write_state(cfg.manage.state_file,
                            {**read_state(cfg.manage.state_file), "resolved": cache})
        # a read answer only while reading is on (believed() does the same for
        # a page reading a report stored before the switch)
        row.update(_answer(entry, read_seasons))
        if entry.get("title"):
            row["real_title"] = entry["title"]

    report["resolved"] = cache
    # counts_by_kind carries the "not_looked_up" figure already; a second
    # field computing the same number is a second thing to drift.
    report["counts_by_kind"] = tally(report.get("absent") or [], library)
    log.info("scan: looked up %d row(s) in %.0fs, %d cached in total — %s%s",
             spent, time.monotonic() - started, len(cache), report["counts_by_kind"],
             "" if library is not None else
             " (Sonarr's library was not to hand, so addable is not checked against it)")
    if failed:
        log.warning("scan: %d lookup(s) failed on the way (the platform or Sonarr didn't "
                    "answer); they count as not looked up, and the next scan asks again", failed)
    return report


def _sonarr_has(row: dict) -> bool:
    """Did the scan find that Sonarr has the series this absent row resolved to?

    Only for a collection whose name matched a Sonarr series once its season
    was off, and whose lookup then landed on that same series (for_tvdb_id is
    the name match, see _named_without_season). It is in `absent` so that a
    lookup landing anywhere else can be an Add; landing here, it is a season of
    a series Sonarr has, and a candidate in all but the list it is on.
    """
    return bool(row.get("tvdb_id")) and row.get("for_tvdb_id") == row["tvdb_id"]


def _ident(row: dict) -> tuple:
    """(platform, key), which is how outranked() names a row.

    .get: a row _split takes off for being a season of a series Sonarr has, or
    for resolving to one the library has, comes off before anything asks what
    it is called, so a hand-edited row that has lost its key or its platform is
    a figure in the tally and not a KeyError. It comes off before its key is
    read at all, which is why this cannot index.
    """
    return row.get("platform"), row.get("key")


def _split(rows: list, library: dict | None) -> tuple[list[dict], dict]:
    """Which of these rows are an Add, and for each resolved one that isn't, why.

    (the rows that are, {(platform, key): the figure tally() counts it under}).
    This is the one place that decides it, and both /manage and the tally ask
    it. Two copies of the rule would drift apart: with the page taking three
    things off the resolved rows and the tally one, `reefarr scan` and the
    scan's log line would say 4 addable over a page that said 2, whenever an
    iview slug that doesn't read like its title (Sonarr's "Doctor Who" against
    iview's "dr-who") resolved to a series Sonarr has. In this order:

      * a season of a series the scan found Sonarr has (_sonarr_has), which is
        known without asking anybody
      * a series the library has, however the row got to it. /manage does
        this, with Sonarr's answer at the time it renders; the tally does
        it with the answer the scan was handed. An Add button under one can
        only say "already in Sonarr under a different name"
      * every collection of a show but the one on offer (outranked)

    In that order because a second collection of a series Sonarr has is Sonarr
    having it, and that is the answer somebody can do something about.
    outranked() is asked of the rows the first two left, which is the same as
    asking it of all of them: it groups by series, and either every collection
    of a series is in the library or none is.

    An empty or missing `library` takes nothing off, which is what a page whose
    Sonarr didn't answer does.

    What is not here is what only the page knows: an add made since the scan
    (web._added_since). A scan can't have one, and the row that hides is the
    page keeping faith with a button somebody pressed.
    """
    resolved: list[dict] = []
    kept_off: dict = {}
    for row in rows:
        if not row.get("tvdb_id"):
            continue  # a film, a tie, not looked up yet: not an Add, and tally() names those
        if _sonarr_has(row):
            kept_off[_ident(row)] = "season_of_a_sonarr_series"
        elif library and row["tvdb_id"] in library:
            kept_off[_ident(row)] = "in_sonarr"
        else:
            resolved.append(row)
    another = outranked(resolved)
    offered = []
    for row in resolved:
        if _ident(row) in another:
            kept_off[_ident(row)] = "another_collection"
        else:
            offered.append(row)
    return offered, kept_off


def tally(rows: list, library: dict | None = None) -> dict:
    """The only summary worth printing: how much of this could be acted on.

    `addable` is the number of rows /manage lists under "Add from sources", and
    it comes from the same function (_split) rather than from a second reading
    of the same rules. A row that is in `absent` and is not an Add has a figure
    of its own, under the reason _split gives for it, so the figures always add
    up to the rows they are the breakdown of. That is how the CLI prints them:
    "of the 12 not in Sonarr: ...".

    `library` is {tvdb_id: Sonarr's series}. Without one there is no telling
    which of the rows resolved to a series Sonarr has, so `addable` is what can
    be told without one: a season of a series the scan found Sonarr has
    (_sonarr_has) comes off, and so does a second collection, and there is no
    `in_sonarr` at all, rather than a 0 that
    would read as "and Sonarr has none of them". An empty library is not none:
    it is Sonarr answering that it has nothing, and that 0 is true.
    """
    out = {"addable": 0, "films": 0, "needs_a_human": 0, "not_looked_up": 0,
           "season_of_a_sonarr_series": 0}
    if library is not None:
        out["in_sonarr"] = 0
    out["another_collection"] = 0
    _, kept_off = _split(rows, library)
    for row in rows:
        if row.get("tvdb_id"):
            out[kept_off.get(_ident(row), "addable")] += 1
        elif row.get("kind") in ("feature", "gone"):
            out["films"] += 1
        elif not row.get("kind") and not row.get("why"):
            out["not_looked_up"] += 1
        else:
            out["needs_a_human"] += 1
    return out


def addable(rows: list, library: dict | None = None) -> list:
    """Rows Sonarr could actually take, which is the only actionable list.

    What /manage lists under "Add from sources", less what only it knows (see
    _split, which is where each thing this leaves out is named). An Add button
    on anything left out could only be refused: Sonarr has the series, or it is
    one collection of a show whose other is on offer.
    """
    return _split(rows, library)[0]


def believed(report: dict, read_seasons: bool) -> dict:
    """A stored report as manage.read_seasons stands now, not as it stood at the scan.

    resolve() already withdraws every answer read off a "(Season N)" title
    when reading is off, so a report written by a scan with it off carries no
    season at all. This is for the days in between: a report written while it
    was on, read by a page after somebody switched it off. Without this the
    page would go on offering "Fetch season 2 from CuriosityStream", and the
    button would go on writing it, until the next scan — with the setting
    saying no. The pages that draw an offer, and the route that writes one,
    read the report through here; the CLI scans first, so it never needs to.

    A copy, and only when reading is off. The stored file is untouched: the
    next scan rebuilds it anyway, and switching back on should cost nothing.
    """
    if read_seasons:
        return report
    out = dict(report)
    for group in ("arrivals", "candidates", "absent"):
        # `looked_up` is on exactly the rows whose answer came from reading the
        # title, found or not — the same rows resolve() withdraws
        out[group] = [{**row, **_NOT_BELIEVED} if row.get("looked_up") else row
                      for row in rows_in(report, group)]
    return out


# ── somewhere to fetch what Sonarr already has ─────────────────────────────


def tracked_sources(cfg) -> dict:
    """{tvdb_id: [the type of each source config.yml already has for it]}.

    Types, not addresses: Planet America has three sources and two of them are
    YouTube, so "does anything fetch this from YouTube" is the question, and
    "is this exact playlist listed" is not.

    One entry per source rather than a set of the types, because sourceable()
    asks a second question of the same list — is there room for another, or is
    this series already at the ceiling the series form edits — and Planet
    America is exactly the case where the count can't be recovered from the
    types. Anything showing the types to a reader wants them deduplicated:
    "fetched from youtube and youtube" describes nothing.
    """
    return {spec.tvdb_id: [source.type for source in spec.sources] for spec in cfg.series}


def _candidate(show: catalogues.Show, match: dict, tracked: dict) -> dict | None:
    """A row worth keeping because Sonarr has this show and we don't fetch it here.

    Sonarr is the statement of what somebody wants; this project's only job is
    finding where to get it. So the population is every series Sonarr has that
    nothing fetches from this platform — whether config.yml tracks it already
    (a second source for it) or has never heard of it (its first).

    This used to require a config.yml entry, which turned out to discard the
    larger and more useful half: 24 of iview's 34 name matches on one library
    were series Sonarr monitors and nothing here fetches at all.

    `for_tvdb_id` records who the *name* match thought this was. It is not
    trusted: it is checked against an independent lookup in sourceable(), and
    the two disagreeing is the whole reason it is written down.
    """
    tvdb_id = match.get("tvdbId")
    if not tvdb_id or show.platform in tracked.get(tvdb_id, ()):
        return None
    return _finding(show, for_tvdb_id=tvdb_id, for_title=match.get("title"))


def _season_of(value) -> int | None:
    """A stored season as the number it is, or None where it isn't one.

    resolve_one only ever stores a whole number from 1 up, but the stored scan
    is a JSON file, and a hand edit can leave "two" there, or 0, or 2.5. Read
    the way sonarr._positive reads Sonarr's numbers: a "2" is 2, and anything
    that isn't a whole number from 1 up is no season at all.
    """
    if isinstance(value, bool) or (isinstance(value, float) and not value.is_integer()):
        return None
    try:
        number = int(value)
    except (TypeError, ValueError):
        return None
    return number if number > 0 else None


def _unreadable_season(row: dict) -> bool:
    """Does this row carry a season _season_of can't read?"""
    return row.get("season") is not None and _season_of(row["season"]) is None


def outranked(rows: list[dict]) -> set:
    """(platform, key) of season collections another row for the same series outranks.

    "Deadly Science (Season 1)" and "Deadly Science (Season 2)" both resolve,
    correctly, to one TVDB series. Offering both is offering one series twice,
    and whichever is pressed second can only fail: once a series fetches from a
    platform, nothing more from that platform is offered for it (sourceable's
    "already fetched from here"). So per platform and series, one collection is
    offered — the lowest season — and the next one goes in by hand, on the
    series form.

    A row with no season outranks every collection with one. It was offered
    before any of this and still is, untouched: this only ever removes season
    rows, never a row that isn't one. Two collections claiming the same season
    go to the lower key, compared as a number — CuriosityStream's keys are ids.
    Takes resolved rows, the only kind either caller has; a row listed twice
    counts once.

    A row whose stored season can't be read as one (_unreadable_season) is
    taken off too, and outranks nothing: it isn't a season anybody could
    number episodes by, and it used to take /manage down on the int() below.
    """
    groups: dict = {}
    for row in rows:
        # The pages never get here with one: rows_in drops a row that can't be
        # addressed when it reads the file. tally() does get here, and it is
        # handed the rows as they come, so a row with no key (or an unhashable
        # one) is skipped rather than indexed: it can't outrank a collection
        # and it can't be outranked, which is all "no row" has to mean here.
        if not _is_readable(row):
            continue
        groups.setdefault((row["platform"], row.get("tvdb_id")), {})[row["key"]] = row
    out = set()
    for (platform, _), members in groups.items():
        unreadable = {key for key, r in members.items() if _unreadable_season(r)}
        out.update((platform, key) for key in unreadable)
        members = {key: r for key, r in members.items() if key not in unreadable}
        seasons = sorted((r for r in members.values() if _season_of(r.get("season"))),
                         key=lambda r: (_season_of(r["season"]), len(str(r["key"])),
                                        str(r["key"])))
        if not seasons:
            continue
        keep = seasons[0]["key"] if len(seasons) == len(members) else None
        out.update((platform, r["key"]) for r in seasons if r["key"] != keep)
    return out


def sourceable(report: dict, library: dict, tracked: dict) -> list[dict]:
    """Somewhere to fetch a show Sonarr already has. The actionable list.

    `library` is {tvdb_id: sonarr series} and is what decides membership, which
    is the whole design: Sonarr is the statement of what somebody wants, and
    nothing here proposes changing that. Two kinds come back, told apart by
    `tracked`:

      * tracked already — config.yml fetches this series from somewhere else,
        so this is a second source for it, appended after what is there
      * not tracked — Sonarr monitors it and nothing here fetches it at all,
        which is discover.py's question with the answer attached

    Computed against config.yml and Sonarr as they stand rather than stored in
    the report, because those are the things that answer it and both change
    between scans. Writing the source makes the row disappear by itself, with
    nothing to remember and nothing to go stale.

    A name match is what makes a row a candidate; it is *not* what makes an
    offer. Two real examples of why:

      * CuriosityStream's series 24 ("Curious Minds: The Future") matched
        Sonarr's *24* on a bare slug comparison — since fixed at the source
        (Show.key_is_slug), and the reason this pass is suspicious of its own
        input at all.
      * iview's `would-i-lie-to-you` title-matches two Sonarr series, the UK
        show and the tracked Australian one, and which one it gets back is
        whichever the library happens to list first.

    So the lookup decides: the row has to have resolved, through the platform's
    own title and TVDB, to exactly one series, and Sonarr has to have that
    series. Where a name match also exists it has to agree, and that asymmetry
    is the point rather than an inconsistency. Two signals naming different
    series is evidence that this show is genuinely confusable — two entries with
    the same name, as above — and refusing is right, because a human reading the
    row can't tell them apart either. No name match at all is not evidence of
    anything: it is iview's slugs being slugs, which is the normal case, and the
    lookup stands on its own (see the same distinction in add_to_sonarr, where a
    resolution that shifted under the page is a refusal rather than a new
    decision).

    Getting this wrong points a series at another show's episodes and the next
    run imports them. That is the worst outcome anything in this file can
    produce — worse than a spurious series, which is visible and reversible —
    so the bar here is the highest in the file.

    Unmonitored and untracked is left out. Sonarr isn't looking for those
    either, so there is nothing to close a gap on; the same reasoning, and the
    same exclusion, as discover.missing_series. An unmonitored series that
    *is* tracked still gets its second source, because somebody chose to track
    it and may monitor it again.

    A series already at configwriter.MAX_SOURCES is left out too. The write
    appends and is refused past that ceiling, so a row kept here is a button
    that can only ever come back as the refusal — and nothing about it changes
    on its own, so it would come back with that refusal every load and every
    scan until somebody removed a source through the series form. The same
    thought as the season check below: an offer nobody can take is worse than
    no offer, because the reader has to press it to find out.

    A collection read as one season of a show ("Deadly Science (Season 2)" —
    see lookup_title) has two more things to clear, because the season is what
    gets written and every episode in it will claim a number on the strength of
    it. Sonarr's own record of the series has to have that season: the TVDB
    check that let the row resolve was made once and cached for good, and
    Sonarr's numbering, asked fresh on every read, is the one an import lands
    against. And it is one offer per platform and series, from the lowest season
    (see outranked) — which, with "already fetched from here" above, means no
    collection is ever offered against a series something already fetches from
    its platform.
    """
    out = []
    # `absent` is in here as well as `candidates` because the two find different
    # things. A candidate matched Sonarr on a name; an absent row didn't and
    # still resolved to a series Sonarr has — which is every iview slug that
    # doesn't read like its title, and most of them don't. A collection whose
    # name only matched once its season was off is absent too, and carries
    # that match's for_tvdb_id like a candidate (see _named_without_season).
    for row in rows_in(report, "candidates") + rows_in(report, "absent"):
        tvdb_id = row.get("tvdb_id")
        series = library.get(tvdb_id)
        if not tvdb_id or series is None:
            continue  # unresolved, or a series Sonarr doesn't have: /manage/add's question
        have = tracked.get(tvdb_id)
        if have is not None and row["platform"] in have:
            continue  # already fetched from here; a second identical entry lists twice
        if have is None and not series.get("monitored", True):
            continue  # Sonarr isn't looking for it either — same as discover.missing_series
        if row.get("for_tvdb_id") and row["for_tvdb_id"] != tvdb_id:
            continue  # the name match and the lookup named different series: would-i-lie-to-you
        if have is not None and len(have) >= configwriter.MAX_SOURCES:
            continue  # no room for another and nothing here moves the ceiling — see above
        if _unreadable_season(row):
            continue  # a stored season that isn't one: offered with it or without, a guess
        season = _season_of(row.get("season"))
        if season and not _has_season(series, season):
            continue  # a season Sonarr's own numbering doesn't have — see above
        # for_slug is Sonarr's own titleSlug, off the record already in hand,
        # so it costs no request. It is the key Sonarr's UI routes a series
        # page by (/series/<titleSlug>) and it is NOT TVDB's slug — Sonarr
        # appends the tvdb id on a collision ("the-moodys-296762"), which would
        # 404 on thetvdb.com. Two different slugs with one field name; the TVDB
        # link is built from the numeric id and nothing else.
        out.append({**row, "have": sorted(set(have or [])), "tracked": have is not None,
                    "for_tvdb_id": tvdb_id,
                    "for_title": row.get("for_title") or series.get("title"),
                    "for_slug": series.get("titleSlug")})
    hidden = outranked(out)
    out = [r for r in out if (r["platform"], r["key"]) not in hidden]
    out.sort(key=lambda r: ((r.get("tvdb_title") or r.get("real_title")
                             or r.get("title") or "").casefold(), r["platform"]))
    return out


def source_entry(row: dict) -> dict | None:
    """The `sources:` entry that points at the show this row came from.

    A scan row *is* an address. The scan found this show by walking iview's
    sitemap or CuriosityStream's series list, so `key` is the slug or the
    collection id a `sources:` entry would need — there is nothing here to
    guess and nothing for anybody to retype. The option it goes under differs
    by type, and that mapping lives on the Source class (see Source.address).

    None means no configured source type can fetch from this platform, which
    would be an entry pointing nowhere. The platform names and the source type
    names are the same words on purpose — both are the service — so the lookup
    is direct.

    Every writer of one comes through here — the Add button, the two source
    buttons, /discover's, auto_source — so this is also the one place a season
    read off a collection's title gets into config.yml.
    """
    cls = REGISTRY.get(row.get("platform"))
    if cls is None or not row.get("key"):
        return None
    entry = {"type": row["platform"], cls.address: row["key"]}
    # read off the collection's title and checked against TVDB — see
    # resolve_one. Only where the source takes one (Source.takes_season): an
    # iview entry with a season on it is a line of config.yml that silently
    # does nothing. Read through _season_of, so a stored season that isn't one
    # is never written.
    season = _season_of(row.get("season"))
    if cls.takes_season and season:
        entry["season"] = season
    return entry


class Wired(tuple):
    """(wired, detail), which every caller unpacks, and whether the file was why.

    `layout_refused` is a write that configwriter._reads_back refused: config.yml
    is laid out in a way ruamel cannot write the append into. That is a fact about
    the file and not the row, so auto_source stops asking it for more of the same
    (see there). A tuple underneath so that the pages and the tests that read
    `wired, detail = wire(...)` are as they were.
    """

    def __new__(cls, wired: bool, detail: str, layout_refused: bool = False):
        self = super().__new__(cls, (wired, detail))
        self.layout_refused = layout_refused
        return self


def _wire(write, tvdb_id: int, row: dict) -> Wired:
    """Write the `sources:` entry this row describes, however it gets there.

    Returns Wired(wired, detail); detail is the address on success and the reason on
    failure. Never raises, and that is the shared reason for this being one
    function: both callers have already done the irreversible half — a series
    is in Sonarr, or a human has pressed a button about one — so a config.yml
    that could not be written is something to report, never something to undo
    the other half over.
    """
    entry = source_entry(row)
    if entry is None:
        return Wired(False, f"nothing configured can fetch from {row.get('platform')!r}")
    try:
        write(entry)
    except NotYaml as exc:
        # config.yml doesn't parse, or has a key written twice: somebody is
        # halfway through an edit, and the loop is running on the last good read
        # of it. Or this write is one that would leave it unloadable, which the
        # layout of the file causes and a hand edit ends (configwriter._reads_back).
        # Raised from here it ended auto_source at the first row, logged
        # as the whole scan failing. A ValueError as well, and ahead of that
        # branch because this one is worth a line in the log. It says where and
        # never what (configwriter._load), which matters because this goes into
        # the log, onto the page and into the redirect's ?problem=.
        log.warning("scan: could not write the source for tvdb %s: %s", tvdb_id, exc)
        return Wired(False, str(exc), isinstance(exc, configwriter.NotWritable))
    except ValueError as exc:
        # something is already there — whoever wrote it did so on purpose, and
        # it is not this scan's place to replace it. Or the entry is full:
        # appending past what the series form can edit would leave a series
        # only a hand edit could fix, and auto_source does this with nobody
        # watching (configwriter.MAX_SOURCES). Either way it's reported, not
        # forced — this is an offer that wasn't taken, not a failure.
        return Wired(False, str(exc))
    except OSError as exc:
        log.warning("scan: could not write the source for tvdb %s: %s", tvdb_id, exc)
        return Wired(False, f"could not write config.yml: {exc}")
    # the season goes in the detail as well, which is what every log and the
    # page's own record of an unattended write quote: it is the part of the
    # entry most worth checking, and nothing else would say it was written
    where = f"{entry['type']} {row['key']}"
    if "season" in entry:
        where += f" season {entry['season']}"
    return Wired(True, where)


def wire_source(config_path, tvdb_id: int, row: dict) -> Wired:
    """Give a series that was just added the source it was found on.

    Without this, adding from Manage shows left a show half-done: in Sonarr,
    fetching from nothing, and a line on screen telling you to go and write the
    `sources:` entry yourself. But choosing the show on that page *is* choosing
    the source — the row came off that platform's catalogue — so the entry is
    written here rather than asked for.
    """
    return _wire(lambda entry: configwriter.add_series_entry(
        config_path, {"tvdb_id": int(tvdb_id), "sources": [entry]}), tvdb_id, row)


def wire_alternate(config_path, tvdb_id: int, row: dict) -> Wired:
    """Add this platform as a second place to fetch a series already tracked.

    Appended, never inserted, and that is the whole of the priority question:
    runner._plan walks a series' sources in order and each one only looks at
    the episodes the ones before it missed. So the source somebody chose first
    keeps first refusal and this one covers the gaps, which is what asking for
    a second source means.
    """
    return _wire(lambda entry: configwriter.add_source_to_series(
        config_path, int(tvdb_id), entry), tvdb_id, row)


def wire(config_path, row: dict, tracked: bool) -> Wired:
    """Point config.yml at this row, whichever of the two it needs.

    One function because the caller's question is the same either way — "make
    this fetchable" — and which write that turns into is a fact about
    config.yml, not a decision. `tracked` comes from sourceable(), which read
    config.yml to work it out.
    """
    tvdb_id = int(row["for_tvdb_id"])
    if tracked:
        return wire_alternate(config_path, tvdb_id, row)
    return wire_source(config_path, tvdb_id, row)


def add_to_sonarr(cfg, sonarr, row: dict, config_path=None) -> dict:
    """Look one show up and add it. Returns {"ok": bool, "detail": str, ...}.

    With `config_path`, the show is also given the `sources:` entry for the
    platform it was found on — see wire_source. Without it, the add is
    Sonarr-only and the caller is expected to say so.

    Only ever called for a row somebody pressed a button on — nothing in this
    file adds a series unasked any more. The bar is still a single unambiguous
    TVDB match on a title the platform itself supplied, because the page named
    a specific series next to that button and adding a different one would be
    the worst kind of surprise.
    """
    settings = cfg.manage
    if not settings.root_folder:
        return {"ok": False,
                "detail": "no manage.root_folder is set — nothing says where to put it"}
    if not settings.quality_profile:
        return {"ok": False, "detail": "no manage.quality_profile is set"}

    # A film is refused before anything is looked up. This is the one check
    # that isn't about ambiguity: 45% of iview's catalogue is films, and no
    # amount of title matching makes one into something Sonarr can hold.
    if row.get("kind") in ("feature", "gone"):
        return {"ok": False, "title": row.get("real_title") or row.get("title"),
                "detail": row.get("why") or "not a series — Sonarr holds television"}

    title = row.get("real_title") or real_title(row)
    if not title:
        return {"ok": False, "detail": f"could not read the real title for {row['key']!r}"}

    # The season is read off the title again rather than taken from the row,
    # and written only if TVDB's series has it now. Same setting as the scan,
    # too: with manage.read_seasons off this looks the whole title up, so an
    # offer drawn while it was on can't go on writing seasons after it isn't.
    lookup, season = lookup_title(row["platform"], title, settings.read_seasons)
    # The page showed this season beside the button (the /manage/add route puts
    # the posted one on the row), and this would write another one, or none.
    # Same surprise as the series shifting under the page (below), and the same
    # answer — before anything is asked, added or written. Only where the
    # source takes a season: anywhere else one on the row is nothing
    # source_entry would write, so nothing to disagree with.
    cls = REGISTRY.get(row["platform"])
    listed = _season_of(row.get("season")) if cls is not None and cls.takes_season else None
    if listed and listed != season:
        return {"ok": False, "title": title,
                "detail": _season_moved(listed, season, settings.read_seasons)}
    match, why = find_in_tvdb(sonarr, lookup,
                              catalogues.PLATFORM_NETWORKS.get(row["platform"], ()))
    if match is None:
        return {"ok": False, "title": title, "detail": why}
    if season is not None and not _has_season(match, season):
        # before anything is added or written, so a refusal changes nothing
        return {"ok": False, "title": title, "detail": _no_such_season(match, season)}

    tvdb_id = match.get("tvdbId")
    if not tvdb_id:
        return {"ok": False, "title": title, "detail": "that TVDB match has no tvdbId"}
    # If the row was already resolved, the page named a specific series next to
    # the button. Adding a different one because a lookup shifted underneath us
    # would be the worst kind of surprise, so disagreement is a refusal.
    if row.get("tvdb_id") and row["tvdb_id"] != tvdb_id:
        return {"ok": False, "title": title, "tvdb_id": tvdb_id,
                "detail": f"TVDB now resolves this to {tvdb_id} ({match.get('title')!r}), "
                          f"not the {row['tvdb_id']} that was listed — look again"}
    try:
        if sonarr.series_by_tvdb(tvdb_id) is not None:
            return {"ok": False, "title": title, "tvdb_id": tvdb_id,
                    "detail": "already in Sonarr under a different name"}
        profile = _profile_id(sonarr, settings.quality_profile)
    except Exception as exc:
        return {"ok": False, "title": title, "detail": _sonarr_failed(exc)}
    if profile is None:
        return {"ok": False, "title": title,
                "detail": f"no quality profile called {settings.quality_profile!r}"}

    # A series this add gives a `sources:` entry arrives monitored, whatever
    # manage.monitor says. The fetch loop only fetches what Sonarr monitors
    # (runner skips an unmonitored series, wanted() an unmonitored episode), so
    # an unmonitored one was a show added "fetching from iview" that nothing
    # would ever fetch. Its episodes follow the setting, and "none" is read as
    # "all", since none would leave nothing to want. The entry is written after
    # the add (below), so this is decided on whether one can be, which is the
    # same test _wire makes; one written by hand already (the add then reports it
    # as there) is fetched just the same. An add with nowhere to write keeps the
    # setting, "none" and inert, as before.
    #
    # monitored and addOptions.monitor still move together, because a series
    # flagged monitored with no monitored episodes is a confusing half-state.
    fetched = config_path is not None and source_entry({**row, "season": season}) is not None
    monitor = settings.monitor
    if fetched and monitor == "none":
        monitor = "all"

    payload = dict(match)
    payload.update({
        "qualityProfileId": profile,
        "rootFolderPath": settings.root_folder,
        "monitored": monitor != "none",
        "seasonFolder": True,
        "addOptions": {"monitor": monitor,
                       "searchForMissingEpisodes": False,
                       "searchForCutoffUnmetEpisodes": False},
    })
    try:
        created = sonarr.add_series(payload)
    except Exception as exc:
        return {"ok": False, "title": title, "tvdb_id": tvdb_id,
                "detail": f"the add failed: {_add_refused(exc) or _sonarr_failed(exc)}"}

    wired, wiring = (False, "")
    if config_path is not None:
        # the season just read and verified: the one the page showed, after the
        # check above, or the title's own for a row listed without one
        wired, wiring = wire_source(config_path, tvdb_id, {**row, "season": season})

    # An entry that couldn't be written, in config.yml's own words. The series
    # is in Sonarr either way, and nothing else says which collection, or which
    # season was read off its title and checked: the row leaves the worklist
    # with the add. So the banner hands it back, and so does the page's record.
    entry = source_entry({**row, "season": season}) if wiring and not wired else None
    unwritten = ", ".join(f"{k}: {v}" for k, v in entry.items()) if entry else None

    if wired:
        detail = f"added to Sonarr, fetching from {wiring}"
    elif wiring:
        detail = (f"added to Sonarr from {row['platform']} — "
                  f"no sources: entry written ({wiring})")
        if unwritten:
            detail += f"; it needs {unwritten}"
    else:
        detail = f"added to Sonarr from {row['platform']}"

    log.info("scan: added %r (tvdb %s) — %s", title, tvdb_id, detail)
    return {"ok": True, "title": created.get("title") or title, "tvdb_id": tvdb_id,
            "detail": detail, "wired": wired, "wiring": wiring, "unwritten": unwritten,
            # the season that entry says, if it says one: the button only says
            # "Add to Sonarr", so the page's banner is where this gets said
            "season": (source_entry({**row, "season": season}) or {}).get("season")
                      if wired else None,
            "platform": row["platform"], "key": row["key"]}


def _profile_id(sonarr, name: str) -> int | None:
    for profile in sonarr.quality_profiles():
        if (profile.get("name") or "").casefold() == str(name).casefold():
            return profile["id"]
    return None


def auto_source(cfg, sonarr, report: dict, config_path) -> list[dict]:
    """Write `sources:` entries for shows Sonarr already has. Off by default.

    The automatic half of the project, and its scope is one sentence: it only
    ever acts on series Sonarr already has. It adds nothing to Sonarr and
    removes nothing from it — the library is somebody's own statement of what
    they want, and this fills in where to fetch it from.

    It used to be the other thing entirely. `auto_add` created Sonarr series
    for shows newly arrived on a platform, which meant a weekly timer deciding
    what belonged in a library: a Channel 4 documentary about Tony Blair turned
    up in one on the strength of "new on iview, one exact TVDB match", which is
    a fact about iview and not an answer to whether anybody wanted it. Adding a
    series stays a button somebody presses (add_to_sonarr), and anything added
    that way becomes eligible for this on the next scan like everything else.

    A partial pass, not all-or-nothing. The old cap refused to act at all past
    its limit, because a platform reshuffling its sitemap could otherwise put a
    hundred unasked-for series in a library. That reasoning does not carry over:
    every row here is verified against one specific series Sonarr already has,
    and the population is bounded by the library rather than by the catalogue.
    So it does what it can, says what is left, and the rest goes next week.
    """
    if not cfg.manage.auto_source:
        return []
    if config_path is None:  # nothing to write to; the caller forgot
        log.warning("scan: auto_source is on but no config path was given")
        return []

    try:
        library = {s.get("tvdbId"): s for s in sonarr.all_series() if s.get("tvdbId")}
    except Exception as exc:
        # how it failed, never its message, as scan() says it
        log.warning("scan: auto_source could not ask Sonarr what it has — skipping. %s",
                    _sonarr_failed(exc))
        return []

    # Through believed(), like the pages: `report` is usually the scan that
    # just ran, but a scan Sonarr fails hands back the stored one untouched —
    # the last scan's reading of the setting, not this cycle's — and this runs
    # on it straight after. `sourced` still goes on the report as given, so the
    # stored file keeps its cache. The season filter below also drops any read
    # row that kept its season, so this is the only thing stopping one that
    # didn't: a series found by looking up a name nobody asked for, written with
    # no season on it.
    rows = sourceable(believed(report, cfg.manage.read_seasons), library, tracked_sources(cfg))
    # ...and never a season read off a collection's title. Everything else
    # here resolved independently to one series Sonarr has, which is what
    # makes an unattended write defensible. A season adds a claim nothing
    # checks: its only bar is TVDB's series having that season, which a
    # "(Season 1)" meets whatever show it is, and nothing compares
    # CuriosityStream's numbering with TVDB's. Written wrong, it doesn't match
    # nothing — it claims every episode by number and imports another show.
    # The matcher has one check of its own once the runner is fetching
    # (numbering_match, _title_names: a number is refused when its title names
    # another episode), but it only helps where the collection's titles are
    # TVDB's, and a collection of some other show has none Sonarr knows. That
    # is a net under the write and not a reason to relax it. So these stay
    # offers on the pages, with the season on the button, for a person to
    # press. Left out before the cap, so they can't hold a plain row back a
    # week.
    seasons = [row for row in rows if row.get("season")]
    rows = [row for row in rows if not row.get("season")]
    if seasons:
        log.info("scan: %d season collection(s) left for a person to check on /manage, "
                 "since auto_source never writes a season it read off a title", len(seasons))
    if not rows:
        return []
    if len(rows) > MAX_AUTO_SOURCES:
        log.info("scan: %d shows could be sourced; doing %d this scan, the rest next",
                 len(rows), MAX_AUTO_SOURCES)

    # the cap counts attempts, not successes, and sourceable() sorts by name —
    # so a row that can't be written gets retried at the front of the queue next
    # scan rather than being skipped past. That's the right way round while every
    # failure here is either transient or somebody having written the entry by
    # hand in the meantime, which is the two there usually are. The ceiling is the
    # one that could have been a third — permanent, and so retried at the front
    # of the queue every scan for good — which is why sourceable() leaves a full
    # series out rather than letting it be attempted and refused here. What
    # still reaches this loop is a series that filled up after sourceable() read
    # config.yml, and the usual way is this loop's own earlier write: outranked()
    # collapses per (platform, tvdb_id), not per series, so one series three
    # sources deep can draw an offer on iview and another on CuriosityStream in
    # the one scan, and writing the first refuses the second. That is one
    # refusal on a row that is gone next scan, not a standing one.
    #
    # A config.yml ruamel can't write a whole series into is a standing one
    # (configwriter._reads_back), and it is a fact about the file: every untracked row
    # is refused the same way, and the tracked rows, which append a source and not a
    # series, are not refused at all. So the first refusal ends the untracked rows
    # for this scan, with one line saying how many, and the tracked ones go on. The
    # refused attempt wrote nothing, so it costs none of the cap: counted, ten of
    # them sorted ahead of the tracked rows would be all any scan ever asked.
    # Nothing is remembered from one scan to the next, so it is one attempt
    # and one line a scan until config.yml is edited, as the log says it needs to be.
    outcomes = []
    attempts = 0
    append_refused = False
    not_attempted = 0
    for row in rows:
        if attempts >= MAX_AUTO_SOURCES:
            break
        if append_refused and not row["tracked"]:
            not_attempted += 1
            continue
        wired, detail = result = wire(config_path, row, row["tracked"])
        name = row.get("for_title") or row.get("real_title") or row.get("title")
        outcomes.append({"ok": wired, "title": name, "tvdb_id": row["for_tvdb_id"],
                         "detail": detail, "platform": row["platform"], "key": row["key"],
                         "tracked": row["tracked"]})
        if wired:
            log.info("scan: %r (tvdb %s) now fetches from %s",
                     name, row["for_tvdb_id"], detail)
        else:
            log.info("scan: not sourcing %r from %s/%s — %s",
                     name, row["platform"], row["key"], detail)
        if result.layout_refused and not row["tracked"]:
            append_refused = True
        else:
            attempts += 1

    if not_attempted:
        log.info("scan: %d rows not attempted: config.yml is laid out in a way this writer "
                 "cannot append a series to; edit it by hand or restructure series:",
                 not_attempted)

    if any(o["ok"] for o in outcomes):
        report["sourced"] = sourced_log(report) + [
            {**o, "at": _now()} for o in outcomes if o["ok"]
        ]
        # each wire above is a config.yml write, and an Add pressed meanwhile is in
        # the file and not in this report
        report["added"] = _adds_since(report, cfg.manage.state_file)
        write_state(cfg.manage.state_file, report)
    return outcomes
