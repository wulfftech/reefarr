"""Every field of a stored scan, broken one at a time, against everything that reads one.

.manage.json is hand-editable, so any field in it can hold any JSON value, and the way to
know that every reader copes is to break each field and ask them all, not to read them.

VALID is one valid stored scan with every field a scan writes, and every one non-trivial:
every top-level key, every row group (`arrivals`, `candidates`, `absent`) with every field a
row carries, and the entries of `known`, `resolved` (with an `as_read` answer and a cached
miss), `added` (some newer than the scan), `sourced`, `counts` and `counts_by_kind`.
test_the_fixture_has_every_field_a_scan_writes holds it to that against a real scan, so a
field a scan learns that the fixture lacks fails there. The 149 fields to break are read off
the fixture (nodes()) and not listed.

Each is replaced, one at a time, by each value in HOSTILE: missing, null, empty and blank
text, a lone surrogate, a 100,000-character string, a `javascript:` address with markup in
it, a string with a tab, a newline and a NUL in it as they are (JSON says to escape them),
the booleans, 0, -1, 1.5, 10**30, an integer of 5,000 digits, Infinity, -Infinity and
NaN, the empty and the wrong-shaped lists and mappings, a list nested 1,000 deep (which
json.loads takes) and one nested 100,000 deep (which it takes on no interpreter: 3.12 stops
near 1,500 levels, 3.14 between 15,000 and 58,000). The 5,000 digits, like the 100,000
levels, are a value json.loads cannot take, and so is the raw control character in a string
(json.loads is strict about it). Where the interpreter has one there is a last
value, `deep-mapping`: a mapping that json.loads takes and json.dumps cannot write back
(3.14 has a range of depths for it, found by asking; 3.12 has none, and it is left out).

A list is broken at its first three elements at once (TARGETS), and the three rows in a row
group are three kinds of row (an Add, an offer to track a show, a second source), so a
variant reaches the code each kind goes through. Every list has good elements after those
three, and the tests hold the file to keeping them: a field that is broken loses only itself.

What must hold for every variant:

  * read_state does not answer {}, and everything that was not broken is still read, so a
    hostile file never loses `known`, `added`, `resolved` or `first_seen`
    (test_the_read_keeps_what_was_not_broken).
  * /manage answers 200, lists the good rows and draws nothing the field said
    (test_manage_lists_the_good_rows). That holds for a `last_scan` too, whatever it is,
    except one that is nothing (NO_STAMP): no field, null, false, 0, empty text, an empty
    list or mapping. That is a stored scan that never finished, and the page says so; a
    last_scan that says something and cannot be read is a scan that happened, and is drawn.
  * Everything else that reads a stored scan is healthy (test_every_other_consumer_stays_
    healthy): /manage/rows, /discover, /recon, the pages with Sonarr down and with
    manage.read_seasons off, the two POST routes on a plausible form (a redirect or a
    404, never a 500), the loop's scan step and `reefarr scan` (Sonarr up, down, and
    down for the scan and up for auto_source), auto_source and the source button (no write
    the unbroken fixture would not make), the rows and cached answers a scan writes (only
    what a scan writes, or, for a null, what a reader takes for a field that is not there),
    what the scan reports as new (a last_scan that is not nothing does not make it a first
    scan), tally and addable, and tools/probe_cs_seasons.py's reader with its lookups.
  * A value json.loads takes and json.dumps cannot write is written over by the scan and
    the Add button (test_a_value_read_whole_that_cannot_be_written_...): one test, and only
    the consumers that write, since the value is a big one.
  * A field a scan never wrote, put in a record that has not got it, changes nothing
    (test_a_field_a_scan_never_wrote_changes_nothing): the tiers above only replace a field
    the fixture has, and a hand edit can add one. Not what the pages draw, not the report
    the scan writes (what it carries from the stored scan, `resolved`, `added` and `sourced`,
    may keep the field, and must keep all the rest), not what auto_source writes to
    config.yml. A cached answer's `as_read` that says `for_tvdb_id` is the one that moved a
    source, and has a test of its own.

Every consumer is a page render or a scan, so crossing all 149 fields with all 27 values for
all of them is too slow, and the tiers are:

  * the read, which is cheap, crosses every field with every value (4,023 variants), as one
    test per field with the values in a loop: 4,023 tests of a few milliseconds each are
    mostly pytest's own work. The message names each field=value that failed;
  * /manage, the richest page, crosses every field with PAGE_VALUES (894);
  * every other consumer crosses every field with OTHER_VALUES (596);
  * the fields a scan never wrote go into each of 11 records (the top level, counts_by_kind,
    a row of each group, an add, a sourced entry, the three cached answers and the `as_read`
    of one), every field any of them has that it has not, with each of EXTRA_VALUES: 405
    (record, field) pairs and 2,025 variants. They are put in a record all at once, one
    file per record and value, and only a file that changes something is asked again a field
    at a time to say which.

The smaller sets hold one value of each shape a consumer can treat differently, and all of
them read the file through read_state, which the first tier crosses in full. `null` and a
mapping are in the third because they are shapes of their own: a null is not a missing field
to a reader that asks `in`, and a mapping is a container whose entries are read. Each sort
meets the data in web._sorted, which every variant of the third runs, and the routes' own
half of them is asked on the unbroken file.

MATRIX_FULL=1 crosses every value with every consumer (8,213 tests, about 2 minutes), which
is what to run when the read seam changes. It passes.

The stored scan is in memory (_InMemoryPath), which is most of what makes this fast: see
there. The whole file (1,657 tests) takes 14 to 15 seconds of CPU on Windows with Python 3.12,
and 14 to 16 by the clock on a machine with nothing else running; a run while other sessions
were busy took 24 (the clock is theirs too, the CPU is not). About 10 of the 15 are the third
tier, eleven consumers over 596 files, which is pages and scans doing real work over a file some
35 times a variant; the read tier is 2, /manage 3, and the rest import and collection. On 3.14
under WSL it is 27 seconds of CPU and 36 by the clock, 9 of them the one test of the deep mapping,
which 3.12 has no value for.
"""
from __future__ import annotations

import contextlib
import datetime as dt
import importlib.util
import io
import json
import os
import re
import types
from pathlib import Path

import pytest

from reefarr import __main__ as cli
from reefarr import catalogues, configwriter, credentials, manage, statefile
from reefarr import web as web_module
from reefarr.config import ManageSpec, NotifySpec, ProviderSpec, SeriesSpec, SourceSpec
from reefarr.sources import REGISTRY

# ── the hostile values ──────────────────────────────────────────────────────

MISSING = object()

# name -> the JSON text that goes where the field was, or MISSING for a field that is
# not there. Text and not Python values: json.dumps cannot write a list nested 5,000
# deep, or an integer of 5,000 digits, and the bare tokens are not JSON at all.
HOSTILE = {
    "missing": MISSING,
    "null": "null",
    "empty": '""',
    "blank": '" "',
    "lone-surrogate": '"\\ud800"',
    "100k-chars": json.dumps("x" * 100_000),
    # a script address and markup in one string: where it is drawn as an address it must be
    # left off, and where it is drawn as text it must be escaped
    "script": json.dumps("javascript:alert(1)<script>alert(1)</script>" + chr(0) + chr(0x202E)),
    # a tab, a newline and a NUL typed or pasted into a string as they are: JSON says to escape
    # them, json.loads is strict about it, and a title edited by hand is where it happens
    "raw-control": '"a\tb\nc' + chr(0) + 'd"',
    "true": "true",
    "false": "false",
    "zero": "0",
    "minus-one": "-1",
    "float": "1.5",
    "huge-int": str(10 ** 30),
    "5000-digit-int": "9" * 5000,
    "Infinity": "Infinity",
    "-Infinity": "-Infinity",
    "NaN": "NaN",
    "empty-list": "[]",
    "list-of-one": "[1]",
    "list-in-list": "[[]]",
    "empty-mapping": "{}",
    "mapping": '{"a": 1}',
    "nested-mapping": '{"a": {"b": {}}}',
    "wrong-element-types": '[null, true, 1.5, "x", [], {}, [[{}]]]',
    "1000-deep": "[" * 1000 + "]" * 1000,
    # deeper than json.loads takes on any interpreter (3.12 stops near 1,500 levels, 3.14 near
    # 15,000 on Windows and 58,000 on Linux), so it is the cut where it goes too deep, and it is
    # the same on all of them
    "100k-deep": "[" * 100_000 + "]" * 100_000,
}


def _a_mapping_read_whole_that_cannot_be_written():
    """The text of the shallowest mapping that json.loads takes here and json.dumps cannot
    write back, or None.

    On 3.14 there is a range of depths for it (Windows: json.loads to about 14,300 levels
    and json.dumps to about 9,300; Linux: about 58,000 and 30,700), so a stored scan can be
    read whole and be one that nothing can save. On 3.12 both stop at 1,497 and there is
    none, and the value is left out. Found by asking, since where the two limits are is the
    interpreter's, and the stack's."""
    for depth in (2_000, 5_000, 9_000, 13_000, 20_000, 28_000, 31_000, 40_000, 55_000):
        text = '{"a":' * depth + "1" + "}" * depth
        try:
            read = json.loads(text)
        except RecursionError:
            continue
        try:
            json.dumps(read)
        except RecursionError:
            return text
    return None


DEEP_MAPPING = _a_mapping_read_whole_that_cannot_be_written()
if DEEP_MAPPING is not None:
    HOSTILE["deep-mapping"] = DEEP_MAPPING

# What makes a last_scan nothing: no field, null, false, 0, empty text, an empty list or mapping,
# and an integer too long to be a number, which is read as null (manage._whole_number). That is
# a stored scan that never finished, which is what every reader takes it for and what
# the page says of it ("No scan yet"). Any other value is a stamp, one that can be read or not,
# and the scan has been.
NO_STAMP = ("missing", "null", "empty", "false", "zero", "empty-list", "empty-mapping",
            "5000-digit-int")


def never_scanned(path, name) -> bool:
    return path == ("last_scan",) and name in NO_STAMP


# The values /manage is crossed with, and the values every other consumer is: see the docstring.
# One of each shape a consumer can treat differently: no field at all, text, text that is
# hostile, text of a size, a float that is not equal to itself, and a container where a scalar
# goes (which is unhashable).
PAGE_VALUES = ("missing", "lone-surrogate", "100k-chars", "script", "NaN", "list-of-one")
# `null` is a shape of its own and not the missing field (a reader that takes a field with
# .get() cannot tell them apart, and one that asks `in` can), and a mapping is a container
# whose entries are read (a row that is one, an answer that is one), where a list is not
OTHER_VALUES = ("missing", "null", "list-of-one", "mapping")
if os.environ.get("MATRIX_FULL"):
    # every value for every consumer, which is minutes (and more where deep-mapping is one)
    PAGE_VALUES = OTHER_VALUES = tuple(HOSTILE)

# ── the one valid stored scan ───────────────────────────────────────────────

LAST_SCAN = "2026-01-15T10:00:00+00:00"   # long ago, so the loop finds the next scan due
EARLIER = "2026-01-10T10:00:00+00:00"     # an add older than the scan, which hides nothing
LATER = "2026-01-20T10:00:00+00:00"       # an add newer than it, which hides its row
# a miss cached yesterday: still within RESOLVE_RETRY_DAYS, so a scan does not ask again
RECENT = (dt.datetime.now(dt.timezone.utc) - dt.timedelta(days=1)).isoformat(timespec="seconds")

TARGETS = 3      # a list is broken at its first this many elements; the rest are the good ones
EACH = "[]"      # in a path, "the first TARGETS elements of this list"


def _row(platform, key, title, tvdb_id, **extra):
    return {"platform": platform, "key": key, "title": title, "title_exact": True,
            "url": f"https://example.invalid/{platform}/{key}", "real_title": title,
            "kind": "series", "tvdb_id": tvdb_id, "tvdb_title": title, "year": 2020,
            "network": "ABC", "why": "", "season": None, "looked_up": None, **extra}


def _full(platform, key, title, tvdb_id, season, base, **extra):
    """A row with every field a row can carry, the page's two counts included."""
    extra = {"for_tvdb_id": tvdb_id, **extra}
    return _row(platform, key, title, tvdb_id, tvdb_title=base, season=season, looked_up=base,
                for_title=f"{base} (for)", missing=3, cutoff_unmet=1, **extra)


# what the page draws under "Add from sources", "Track shows from Sonarr" and "Add a
# Second Source": the first three of each group are the ones broken, one of each kind
_ADD = _full("curiositystream", "2001", "Deadly Science (Season 2)", 9001, 2, "Deadly Science",
             for_tvdb_id=7001)
_TRACK = _full("curiositystream", "2002", "Series Two (Season 2)", 2, 2, "Series Two")
_SECOND = _full("curiositystream", "2003", "Already Configured (Season 3)", 1, 3,
                "Already Configured")
_C_TRACK = _full("curiositystream", "3001", "Series Three (Season 1)", 3, 1, "Series Three")
_C_TRACK2 = _full("curiositystream", "3002", "Series Four (Season 2)", 4, 2, "Series Four")
_C_SECOND = _full("curiositystream", "3003", "Series Six (Season 2)", 6, 2, "Series Six")

WITNESS_ADD = ["Witness Add One", "Witness Add Two"]
WITNESS_OFFER = ["Witness Track", "Witness Second"]

# an answer read off a title is stored as manage._kept stores it: the fields beside `as_read`
# say it was not believed, and it is what a scan asking again writes, but for the time
_ANSWER = {"kind": "series", "title": "Deadly Science (Season 2)", "tvdb_id": None,
           "tvdb_title": None, "year": None, "network": None, "season": None,
           "looked_up": None, "why": manage.READING_OFF, "at": EARLIER,
           "season_read": 2,
           "as_read": {"tvdb_id": 9001, "tvdb_title": "Deadly Science", "year": 2019,
                       "network": "CuriosityStream", "season": 2, "looked_up": "Deadly Science",
                       "why": ""}}
_PLAIN = {"kind": "series", "title": "Witness Add One", "tvdb_id": 9101,
          "tvdb_title": "Witness Add One", "year": 2020, "network": "ABC", "season": None,
          "looked_up": None, "why": "", "at": EARLIER}
_MISS = {"kind": "series", "title": "Witness Unresolved", "tvdb_id": None, "tvdb_title": None,
         "year": None, "network": None, "season": None, "looked_up": None,
         "why": "nothing in TVDB by that name", "at": RECENT}


def _add(platform, key, title, tvdb_id, at):
    return {"ok": True, "title": title, "tvdb_id": tvdb_id, "detail": "added to Sonarr",
            "wired": True, "wiring": f"{platform} {key}", "unwritten": None, "season": 2,
            "platform": platform, "key": key, "at": at}


def _sourced(key, tvdb_id):
    return {"ok": True, "title": "Series Five", "tvdb_id": tvdb_id, "detail": f"iview {key}",
            "platform": "iview", "key": key, "tracked": False, "at": EARLIER}


VALID = {
    "last_scan": LAST_SCAN,
    "last_attempt": EARLIER,
    "first_ever": False,
    "first_seen": ["curiositystream", "youtube", "dailymotion", "vimeo"],
    "counts": {"iview": 1599, "curiositystream": 378},
    "sonarr_series": 430,
    "configured": 16,
    "counts_by_kind": {"addable": 3, "films": 1, "needs_a_human": 0, "not_looked_up": 1,
                       "season_of_a_sonarr_series": 1, "in_sonarr": 0, "another_collection": 0},
    "arrivals": [dict(_ADD), dict(_TRACK), dict(_SECOND),
                 _row("iview", "witness-add-one", "Witness Add One", 9101)],
    "candidates": [dict(_C_TRACK), dict(_C_TRACK2), dict(_C_SECOND),
                   _row("iview", "witness-track", "Witness Track", 5, for_tvdb_id=5,
                        for_title="Series Five"),
                   _row("iview", "witness-second", "Witness Second", 7, for_tvdb_id=7,
                        for_title="Series Seven")],
    "absent": [dict(_ADD), dict(_TRACK), dict(_SECOND),
               _row("iview", "witness-add-one", "Witness Add One", 9101),
               _row("iview", "witness-add-two", "Witness Add Two", 9102),
               _row("iview", "witness-film", "Witness Film", None, kind="feature",
                    why="a film, not a series — Sonarr holds television"),
               _row("iview", "witness-unresolved", "Witness Unresolved", None, kind=None)],
    "known": {"iview": ["old-show-one", "old-show-two", "old-show-three", "witness-add-one",
                        "witness-add-two", "witness-film", "witness-second", "witness-track",
                        "witness-unresolved"],
              "curiositystream": ["2001", "2002", "2003", "3001", "3002", "3003"]},
    # the first three are newer than the scan, which is when a page hashes an add's address
    "added": [_add("curiositystream", "2001", "Deadly Science", 9001, LATER),
              _add("iview", "gone-one", "Gone One", 9201, LATER),
              _add("iview", "gone-two", "Gone Two", 9202, LATER),
              _add("iview", "gone-three", "Gone Three", 9203, EARLIER)],
    "resolved": {"curiositystream:2001": _ANSWER, "iview:witness-add-one": _PLAIN,
                 "iview:witness-unresolved": _MISS},
    "sourced": [_sourced("earlier-one", 5), _sourced("earlier-two", 5),
                _sourced("earlier-three", 5), _sourced("earlier-four", 5)],
}
# the rows an unbroken scan would offer a source for, and for which series: the oracle for
# what auto_source and the source button may write, whatever the file has been made to say
EXPECTED_TVDB = {(row["platform"], row["key"]): row["tvdb_id"]
                 for group in ("candidates", "absent") for row in VALID[group]}
EXPECTED_SEASON = {(row["platform"], row["key"]): row["season"]
                   for group in ("candidates", "absent") for row in VALID[group]}


def nodes(value, prefix=()):
    """Every field of the fixture as a path: a mapping's keys, and, for a list, the
    element that stands for its first TARGETS. The list itself and each row as a whole
    are nodes too (a row that is `null`, or a group that is a string)."""
    if isinstance(value, dict):
        for key, inner in value.items():
            yield prefix + (key,)
            yield from nodes(inner, prefix + (key,))
    elif isinstance(value, list) and value:
        yield prefix + (EACH,)
        yield from nodes(value[0], prefix + (EACH,))


PATHS = list(nodes(VALID))


def label(path) -> str:
    out = ""
    for part in path:
        out += part if part == EACH else (("." if out else "") + part)
    return out


def _break(node, path, raw):
    head, rest = path[0], path[1:]
    if head == EACH:
        if not rest and raw is MISSING:
            del node[:TARGETS]
            return
        for index in range(min(TARGETS, len(node))):
            _set(node, index, rest, raw)
    else:
        _set(node, head, rest, raw)


def _set(container, key, rest, raw):
    if rest:
        _break(container[key], rest, raw)
    elif raw is MISSING:
        del container[key]
    else:
        container[key] = _PLACE


_PLACE = "\x01hostile\x01"


_VALID_TEXT = json.dumps(VALID)


def text_of(path, name) -> str:
    """The stored scan with the one node at `path` replaced by the hostile value."""
    doc = json.loads(_VALID_TEXT)   # a copy, and a good deal cheaper than copy.deepcopy's
    raw = HOSTILE[name]
    _break(doc, path, raw)
    text = json.dumps(doc)
    return text if raw is MISSING else text.replace(json.dumps(_PLACE), raw)


def _variants(names):
    return [pytest.param(path, name, id=f"{label(path)}={name}")
            for path in PATHS for name in names]


PAGE_VARIANTS = _variants(PAGE_VALUES)
OTHER_VARIANTS = _variants(OTHER_VALUES)


# ── what stands in for the world ────────────────────────────────────────────


def _series(tvdb_id, title):
    return {"tvdbId": tvdb_id, "title": title, "id": 100 + tvdb_id, "monitored": True,
            "titleSlug": f"series-{tvdb_id}",
            "seasons": [{"seasonNumber": n} for n in (1, 2, 3)]}


LIBRARY = [_series(1, "Already Configured"), _series(2, "Series Two"), _series(3, "Series Three"),
           _series(4, "Series Four"), _series(5, "Series Five"), _series(6, "Series Six"),
           _series(7, "Series Seven")]
KNOWN_TVDB = {s["tvdbId"] for s in LIBRARY} | {9001, 9101}

LOOKUPS = {
    "Witness Add One": [{"tvdbId": 9101, "title": "Witness Add One", "year": 2020,
                         "network": "ABC", "seasons": [{"seasonNumber": 1}]}],
    "Deadly Science": [{"tvdbId": 9001, "title": "Deadly Science", "year": 2019,
                        "network": "CuriosityStream", "seasons": [{"seasonNumber": 2}]}],
    "Series Two": [{"tvdbId": 2, "title": "Series Two", "year": 2018, "network": "CuriosityStream",
                    "seasons": [{"seasonNumber": n} for n in (1, 2, 3)]}],
    "Series 3": [{"tvdbId": 3, "title": "Series 3", "year": 2017, "network": "ABC",
                  "seasons": [{"seasonNumber": 1}]}],
}


class FakeSonarr:
    """The parts of Sonarr the pages, the scan and auto_source ask. `fail` makes every
    call to all_series raise, `fail_first` only the first."""

    fail = False
    fail_first = False
    calls = 0

    def __init__(self, url=None, api_key=None):
        pass

    def all_series(self):
        type(self).calls += 1
        if type(self).fail or (type(self).fail_first and type(self).calls == 1):
            raise ConnectionError("Sonarr is down")
        return LIBRARY

    def series_by_tvdb(self, tvdb_id):
        return next((s for s in LIBRARY if s["tvdbId"] == tvdb_id), None)

    def progress_many(self, jobs, workers=8):
        return {sid: {"present": 0, "missing": 2, "total": 2} for sid, *_ in jobs}

    def lookup(self, term):
        return LOOKUPS.get(term, [])

    def quality_profiles(self):
        return [{"id": 10, "name": "Streaming Rip"}]

    def add_series(self, payload):
        return {**payload, "id": 999}


NEW_SHOW = {"iview": "brand-new-show", "curiositystream": "9999"}
_TITLES = {(row["platform"], row["key"]): row["title"]
           for group in ("candidates", "absent") for row in VALID[group]}


def _titles(platform):
    return {key: title for (where, key), title in _TITLES.items() if where == platform}


def _catalogue(platform, keys, titles=None):
    titles = titles or {}
    shows = [catalogues.Show(platform, key, titles.get(key) or key.replace("-", " ").title(),
                             f"https://example.invalid/{platform}/{key}", title_exact=True,
                             key_is_slug=platform == "iview") for key in keys]
    return lambda login, timeout: list(shows)


# The state file lives in memory. Here (Windows) the first read of a file that has just been
# written took 9ms, measured, and the matrix writes and reads it thousands of times: with the
# file on disk the disk was nine tenths of the time. manage reads and writes the file in
# two places and nowhere else (read_state's statefile.read_regular, write_state's
# statefile.replace), and those are what is replaced here, so what is parsed, and
# what is written back, is exactly what it would be. What the disk does to a file (a newline, the bytes) is
# test_manage_stored_scan_read_seam.py's.
_FILES: dict[str, str] = {}
_real_read_regular = statefile.read_regular
_real_replace = statefile.replace


def _in_memory_read_regular(path, cap, *, follow_links=False):
    """statefile.read_regular for the stored scan: the bytes of the file that lives in
    memory. Any other path goes to the real reader."""
    if str(path) not in _FILES:
        return _real_read_regular(path, cap, follow_links=follow_links)
    return _FILES[str(path)].encode("utf-8")


def _in_memory_replace(path, data):
    """statefile.replace for the stored scan: into the file that lives in memory. Any
    other path goes to the real writer."""
    if not isinstance(path, _InMemoryPath):
        return _real_replace(path, data)
    _FILES[str(path)] = data.decode("utf-8")
    return None


class _InMemoryPath(type(Path())):
    def mkdir(self, *args, **kwargs):
        return None


class Env:
    """One app, one fake Sonarr and one state file for the whole module: what changes
    between variants is the file."""

    def __init__(self, root: Path):
        self.state = _InMemoryPath(root / "manage.json")
        self.config = root / "config.yml"
        self.config.write_text("sonarr:\n  url: http://sonarr.invalid\n", encoding="utf-8")
        self.writes: list = []
        self.page_size = 0     # what /manage weighs over the unbroken fixture: see env
        self.cfg = types.SimpleNamespace(
            dns_fallback=[], sonarr_url="http://sonarr.invalid", sonarr_api_key="key", sonarr_web_url="",
            sonarr_web_url_refused="", catalogue_limit=40, validate_playability=False,
            notify=NotifySpec(), max_per_run=20, ytdl_format="bv*+ba/b",
            credentials_file=root / "credentials.json", providers={},
            provider=lambda name: ProviderSpec(),
            status_cache=root / "status.json", cutoff_cache=root / "cutoff.json",
            progress_file=root / "progress.json", schedule_file=root / "schedule.json",
            request_file=root / "requests.json", manual_file=root / "manual.json",
            series=[SeriesSpec(tvdb_id=1, sources=[SourceSpec("iview", {"show": "one"})]),
                    SeriesSpec(tvdb_id=6, sources=[SourceSpec("iview", {"show": "six"})]),
                    SeriesSpec(tvdb_id=7, sources=[SourceSpec("youtube", {"url": "https://y/7"})])],
            manage=ManageSpec(state_file=self.state, platforms=["iview", "curiositystream"],
                              read_seasons=True, auto_source=True, root_folder="/tv",
                              quality_profile="Streaming Rip", interval_days=7))
        self.client = None

    def put(self, text: str) -> None:
        _FILES[str(self.state)] = text
        self.writes.clear()
        FakeSonarr.fail = FakeSonarr.fail_first = False
        FakeSonarr.calls = 0


@pytest.fixture(autouse=True)
def _state_stays_in_tmp_path():
    """Stands in for conftest's fixture of the same name, which moves the state files a
    Config or ManageSpec defaults to under a fresh tmp_path. Every path here is named,
    under the one directory env makes, and a temp directory made and removed for each of
    thousands of variants costs more than the variant does."""


@pytest.fixture(scope="module")
def env(tmp_path_factory):
    mp = pytest.MonkeyPatch()
    root = tmp_path_factory.mktemp("stored_scan_matrix")
    holder = Env(root)
    mp.setattr(manage, "Path", _InMemoryPath)
    mp.setattr(statefile, "read_regular", _in_memory_read_regular)
    mp.setattr(statefile, "replace", _in_memory_replace)
    for service_vars in credentials.ENV_VARS.values():
        for var in service_vars:
            mp.delenv(var, raising=False)
    mp.setattr(web_module, "Config", types.SimpleNamespace(load=lambda path: holder.cfg))
    mp.setattr(web_module, "Sonarr", FakeSonarr)
    mp.setattr(web_module, "check_editable", lambda *a, **k: None)
    # nothing here may reach the network or write config.yml: what would have been
    # written is recorded, and what was recorded is what the tests judge
    mp.setattr(catalogues, "detail", lambda platform, key, timeout=30: None)
    mp.setattr(catalogues, "iview_title", lambda key, timeout=30: None)
    mp.setattr(configwriter, "add_series_entry",
               lambda path, entry: holder.writes.append(("add", entry["tvdb_id"], entry["sources"][0])))
    mp.setattr(configwriter, "add_source_to_series",
               lambda path, tvdb_id, source: holder.writes.append(("append", tvdb_id, source)))
    # the catalogue is what the fixture's `known` says plus one new show on each platform,
    # under the titles the fixture's rows have, so a cached answer is for the title it was
    # given and the scan has no reason to ask again (manage._unread_season)
    for platform in ("iview", "curiositystream"):
        mp.setitem(catalogues.CATALOGUES, platform, _catalogue(
            platform, VALID["known"][platform] + [NEW_SHOW[platform]], _titles(platform)))
    app = web_module.create_app(str(holder.config))
    app.config["PROPAGATE_EXCEPTIONS"] = True
    app.testing = True
    holder.client = app.test_client()
    holder.put(_VALID_TEXT)
    holder.page_size = len(holder.client.get("/manage").get_data(as_text=True))
    yield holder
    mp.undo()


# ── the fixture is what a scan writes ───────────────────────────────────────


def _keys(entries):
    return {key for entry in entries for key in entry}


def test_the_fixture_has_every_field_a_scan_writes(env, monkeypatch):
    """The fixture is only a fair test if it is a stored scan and not a picture of
    one. A real scan is run over a small catalogue (a collection whose season is read,
    and a show Sonarr has by its slug), then auto_source and the Add button, and what
    each wrote is compared with the fixture's fields: every top-level key, every field
    of a row in each group, and of an entry in `resolved`, `added`, `sourced` and
    `counts_by_kind`."""
    monkeypatch.setitem(catalogues.CATALOGUES, "iview", _catalogue(
        "iview", ["series-3", "witness-add-one"]))
    monkeypatch.setitem(catalogues.CATALOGUES, "curiositystream", _catalogue(
        "curiositystream", ["2002"], {"2002": "Series Two (Season 2)"}))
    # a scan that has been before, or nothing on it counts as having arrived
    env.put(json.dumps({"last_scan": LAST_SCAN, "known": {"iview": ["old-show"],
                                                          "curiositystream": ["1000"]}}))

    report = manage.scan(env.cfg, FakeSonarr())
    manage.auto_source(env.cfg, FakeSonarr(), report, config_path=env.config)
    assert env.client.post("/manage/add", data={"platform": "iview", "key": "witness-add-one",
                                                "season": ""}).status_code == 302
    stored = manage.read_state(env.state)

    # what a scan does not write on its own: the loop's note of when it tried
    assert set(VALID) == set(stored) | {"last_attempt"}
    for group in ("arrivals", "candidates", "absent"):
        assert stored[group], f"the scan wrote no {group} row to compare the fixture's with"
    assert _keys(VALID["arrivals"][:TARGETS]) == _keys(VALID["absent"][:TARGETS])
    # a scan writes a subset of what a row can hold, and the union is what a row is: the
    # fixture's rows carry all of it. `transient` is on an answer nobody stores.
    written = _keys(stored["absent"]) | _keys(stored["candidates"])
    assert written <= set(VALID["absent"][0]), written - set(VALID["absent"][0])
    assert {"season", "looked_up", "for_tvdb_id", "for_title"} <= written
    assert set(VALID["candidates"][0]) == set(VALID["absent"][0])
    assert set(VALID["counts_by_kind"]) == set(stored["counts_by_kind"])
    answers = _keys(stored["resolved"].values())
    assert answers <= set(VALID["resolved"]["curiositystream:2001"]) | {"transient"}
    assert {"season_read", "as_read"} <= set(VALID["resolved"]["curiositystream:2001"])
    assert _keys(stored["added"]) == _keys(VALID["added"])
    assert _keys(stored["sourced"]) == _keys(VALID["sourced"])
    # a page attaches two counts to the rows it draws; a row can be stored with them
    assert {"missing", "cutoff_unmet"} <= set(VALID["absent"][0])


def test_every_node_of_the_fixture_can_be_broken():
    """Each path names something in the fixture, and breaking it yields a file that
    parses (the deep and the too-long values are meant not to, and are left out)."""
    assert len(PATHS) == len(set(PATHS))
    for path in PATHS:
        changed = json.loads(text_of(path, "mapping"))
        assert changed != VALID, label(path)
        assert json.loads(text_of(path, "missing")) != VALID, label(path)


# ── 1. the read keeps what was not broken ───────────────────────────────────


def _kept(report):
    """What every reader of a stored scan takes off it, keyed by the field it is of."""
    known, resolved, added = manage._carried(report)
    return {
        "known": known,
        "resolved": resolved,
        "added": added,
        "first_seen": manage.first_seen_in(report),
        "counts": manage.counts_in(report),
        "sourced": manage.sourced_log(report),
        "arrivals": manage.rows_in(report, "arrivals"),
        "candidates": manage.rows_in(report, "candidates"),
        "absent": manage.rows_in(report, "absent"),
    }


def _same_row(a, b):
    return (a["platform"], a["key"]) == (b["platform"], b["key"])


def _good_of(name, path):
    """What of the fixture's `name` is still whole when the node at `path` is broken:
    None for "everything", () when the field itself is what is broken, and otherwise
    the entries other than the one broken."""
    if path[0] != name:
        return None
    if len(path) == 1:
        return ()
    if isinstance(VALID[name], dict):
        return [(key, value) for key, value in VALID[name].items() if key != path[1]]
    return VALID[name][TARGETS:]


def _lost(kept, path):
    """What the read dropped that it had no reason to: everything at the level of the
    broken field's siblings must come through as it was written."""
    lost = []
    for name in ("known", "resolved", "counts"):
        good = _good_of(name, path)
        entries = VALID[name].items() if good is None else good
        lost += [f"{name}[{key!r}]" for key, value in entries if kept[name].get(key) != value]
    for name in ("added", "sourced", "first_seen"):
        good = _good_of(name, path)
        entries = VALID[name] if good is None else good
        lost += [f"{name}[{n}]" for n, entry in enumerate(entries) if entry not in kept[name]]
    for name in ("arrivals", "candidates", "absent"):
        good = _good_of(name, path)
        entries = VALID[name] if good is None else good
        lost += [f"{name}: {row['key']}" for row in entries
                 if not any(_same_row(row, got) for got in kept[name])]
    return lost


def _read_problem(env, path, name) -> str:
    """Why the file with `path` broken as `name` is not read as it should be, or "" for one
    that is."""
    env.put(text_of(path, name))
    try:
        report = manage.read_state(env.state)
        if not report:
            return "read as never scanned, and the next scan would lose its history"
        kept = _kept(report)
        if lost := _lost(kept, path):
            return f"read without {', '.join(lost[:4])}"
        # what the pages and the tally put in a set or use as a dict key
        for entry in kept["added"]:
            hash((entry.get("platform"), entry.get("key")))
        for group in ("arrivals", "candidates", "absent"):
            for row in kept[group]:
                hash((row["platform"], row["key"], row.get("tvdb_id")))
        # cmd_scan compares two reads of it, and NaN is not equal to itself
        if not isinstance(report.get("last_scan", ""), str):
            return "a last_scan that is not text"
        if path == ("last_scan",) and bool(report.get("last_scan")) is (name in NO_STAMP):
            return "a stamp that says something was read as none, or one that says nothing as one"
        manage.due(report, 7)   # the first thing the fetch loop asks of it
        manage.believed(report, False)   # every page reads it so when manage.read_seasons is off
    except Exception as exc:  # noqa: BLE001 - every kind of failure is the finding
        return f"{type(exc).__name__}: {str(exc)[:150]}"
    return ""


@pytest.mark.parametrize("path", PATHS, ids=label)
def test_the_read_keeps_what_was_not_broken(env, path):
    """One test per field, with the values in a loop: it is 3,900 variants of a read that
    takes microseconds, and as tests they would be most of the time this file takes. What fails
    is named field by field here and value by value in the message."""
    problems = [f"{label(path)}={name}: {why}" for name in HOSTILE
                if (why := _read_problem(env, path, name))]
    assert not problems, f"{len(problems)} of {len(HOSTILE)} values\n" + "\n".join(problems)


# ── 2. /manage lists the good rows ──────────────────────────────────────────


# How much longer than the page of the unbroken fixture a page may be. A field drawn as it
# is found is a page as long as the field, and the longest hostile one is 100,000 characters.
MAX_GROWTH = 50_000


def _drawn_sanely(body, env):
    """What no field, however it is broken, may make the page do."""
    assert "<script>alert(1)" not in body
    assert 'href="javascript:' not in body.lower()
    assert len(body) < env.page_size + MAX_GROWTH, f"the page is {len(body)} bytes"
    # the summary table's platform and Sonarr rows: a label cell and a value cell
    # that leads with the count
    facts = body.split('<table class="facts">', 1)[-1].split("</table>", 1)[0]
    for cell in re.findall(r'<td class="title-cell">[^<]*</td><td>([^<]*)</td>', facts):
        figure = cell.split(" ", 1)[0]
        assert re.fullmatch(r"\d{1,7}", figure), f"a count drawn as {cell[:40]!r}"


@pytest.mark.parametrize("path, name", PAGE_VARIANTS)
def test_manage_lists_the_good_rows(env, path, name):
    env.put(text_of(path, name))

    resp = env.client.get("/manage")
    body = resp.get_data(as_text=True)

    assert resp.status_code == 200
    _drawn_sanely(body, env)
    if never_scanned(path, name):
        # the empty state, and not the page over a stored scan
        assert '<div class="empty">' in body and 'id="filter"' not in body
        return
    assert 'id="filter"' in body
    if path != ("absent",):
        for title in WITNESS_ADD:
            assert title in body, f"the page lost {title}, which nothing broke"
    if path != ("candidates",):
        for title in WITNESS_OFFER:
            assert title in body, f"the page lost {title}, which nothing broke"


# ── 3. every other consumer ─────────────────────────────────────────────────


def _status(env, method, url, ok, **kw):
    resp = getattr(env.client, method)(url, **kw)
    assert resp.status_code in ok, f"{method.upper()} {url} answered {resp.status_code}"
    return resp


def _fragment_and_sorts(env, path, name, text):
    """The live filter's fragment (with a search, a sort and the ?platform= a link may
    carry), and the Sonarr table in each sort and direction."""
    body = _status(env, "get", "/manage/rows?q=witness&sort=tvdb&dir=asc&platform=iview",
                   (200,)).get_data(as_text=True)
    if path != ("absent",):
        for title in WITNESS_ADD:
            assert title in body, f"the fragment lost {title}, which nothing broke"
    report = manage.believed(manage.read_state(env.state), True)
    offers = manage.sourceable(report, {s["tvdbId"]: s for s in LIBRARY},
                               manage.tracked_sources(env.cfg))
    for sort in web_module._SORTS:
        for direction in ("asc", "desc"):
            web_module._sorted(offers, sort, direction)


def _discover_and_recon(env, path, name, text):
    body = _status(env, "get", "/discover", (200,)).get_data(as_text=True)
    if path != ("candidates",):
        assert "Witness Track" in body, "/discover lost a show nothing broke"
    resp = _status(env, "get", "/recon?q=x", (302,))
    assert resp.headers["Location"].endswith("/manage?q=x")


def _sonarr_down(env, path, name, text):
    """The pages without Sonarr: nothing is taken off the Add list for being in its library.
    The page's render is the first tier's; what this asks is the list it is drawn from."""
    FakeSonarr.fail = True
    report = manage.believed(manage.read_state(env.state), True)
    listed = web_module._worklist(report, {})
    if path != ("absent",):
        for title in WITNESS_ADD:
            assert any(title in (row.get("real_title") or "") for row in listed), title
    _status(env, "get", "/manage/rows?q=witness", (200,))


def _reading_off(env, path, name, text):
    """The same file with manage.read_seasons off, which is the shipped setting and takes
    every answer that was read off a title back (manage.believed) on the pages and, in the
    scan, reopens an answer whose title no longer names a season."""
    env.cfg.manage.read_seasons = False
    try:
        _status(env, "get", "/discover", (200,))
        _status(env, "get", "/manage/rows?q=witness", (200,))
        report = _the_scan(env, path, text, FakeSonarr())
        assert report is not None
        _a_scan_writes_what_a_scan_writes(report)
        _kept_by_the_scan(env, path)
        _sane(env)
    finally:
        env.cfg.manage.read_seasons = True


_PAGE_STATE = {"q": "", "sort": "missing", "dir": "desc", "page": "1", "open": "tracked"}


def _post_add(env, path, name, text):
    """The Add button, on the row nothing breaks (which is added, and written back into
    the stored scan) and on one of each of the kinds that are broken."""
    for platform, key, season in (("iview", "witness-add-one", ""), ("curiositystream", "2001", "2"),
                                  ("curiositystream", "2002", "2")):
        _status(env, "post", "/manage/add", (302, 404, 400),
                data={"platform": platform, "key": key, "season": season, **_PAGE_STATE})
    _sane(env)
    after = manage.read_state(env.state)
    assert after and not _lost(_kept(after), path), "the Add button's write lost part of the scan"


def _post_source(env, path, name, text):
    for platform, key, season, back in (
            ("iview", "witness-track", "", "manage"), ("curiositystream", "3001", "1", "discover"),
            ("curiositystream", "2003", "3", "manage")):
        _status(env, "post", "/manage/source", (302, 404, 400),
                data={"platform": platform, "key": key, "season": season, "back": back,
                      **_PAGE_STATE})
    _sane(env)


def _sane(env):
    """Every write is a source entry for the show the unbroken fixture would put it on."""
    for kind, tvdb_id, entry in env.writes:
        assert kind in ("add", "append")
        assert isinstance(tvdb_id, int) and not isinstance(tvdb_id, bool) and tvdb_id in KNOWN_TVDB
        cls = REGISTRY.get(entry.get("type"))
        assert cls is not None, f"a source of type {entry.get('type')!r}"
        address = entry.get(cls.address)
        assert isinstance(address, str) and address.strip() == address and 0 < len(address) <= 200
        assert set(entry) <= {"type", cls.address, "season"}, entry
        where = (entry["type"], address)
        assert where in EXPECTED_TVDB, f"a source for {where}, which no row of the scan is"
        assert EXPECTED_TVDB[where] == tvdb_id, \
            f"{where} is tvdb {EXPECTED_TVDB[where]} and was written against {tvdb_id}"
        season = entry.get("season")
        assert season is None or season == EXPECTED_SEASON[where], entry


def _the_scan(env, path, text, sonarr):
    """What the fetch loop does in a cycle (cmd_run), from the same lines."""
    state = manage.read_state(env.state)
    assert state, "the stored scan read as never scanned"
    report = None
    if manage.due(state, env.cfg.manage.interval_days):
        manage.attempting(env.state, state)
        report = manage.scan(env.cfg, sonarr)
        manage.auto_source(env.cfg, sonarr, report, config_path=env.config)
    manage.read_state(env.state).get("last_scan")
    return report


def _kept_by_the_scan(env, path):
    after = manage.read_state(env.state)
    assert after, "the file after the scan read as never scanned"
    assert after.get("last_scan") != LAST_SCAN
    kept = _kept(after)
    good_added = _good_of("added", path)
    for entry in VALID["added"] if good_added is None else good_added:
        assert entry in kept["added"], "the scan dropped an add it had no reason to"
    good_resolved = _good_of("resolved", path)
    for key, value in VALID["resolved"].items() if good_resolved is None else good_resolved:
        assert kept["resolved"].get(key) == value, f"the scan dropped what it knew of {key}"


# The type each field of a row a scan writes has, and of an answer it caches. What a hand
# edit left in the stored cache that is not one of those is asked about again and does not go
# into a row (or back into the cache) as it was: a row is what the CLI prints, the page draws
# and the tally hashes, and none of them is asked to read a list where a TVDB id goes.
#
# A null is one of them for the fields a reader .get()s and finds nothing in (`why`, `at` and
# `season_read` too, which a scan always writes as text or a number): it is what a field that is
# not there is to _stale, _answer and _unread_season, and an answer that says nothing where it
# might have said something is a cache entry and not a reason to ask again (manage._cached).
_NONE = type(None)
ROW_SHAPES = {"platform": (str,), "key": (str,), "title": (str,), "url": (str,),
              "title_exact": (bool,), "kind": (str, _NONE), "real_title": (str,),
              "tvdb_id": (int, _NONE), "tvdb_title": (str, _NONE), "year": (int, _NONE),
              "network": (str, _NONE), "why": (str, _NONE), "season": (int, _NONE),
              "looked_up": (str, _NONE), "for_tvdb_id": (int,), "for_title": (str, _NONE)}
ANSWER_SHAPES = {"kind": (str, _NONE), "title": (str, _NONE), "tvdb_id": (int, _NONE),
                 "tvdb_title": (str, _NONE), "year": (int, _NONE), "network": (str, _NONE),
                 "why": (str, _NONE), "season": (int, _NONE), "looked_up": (str, _NONE),
                 "at": (str, _NONE), "season_read": (int, _NONE)}


def _misshapen(mapping, shapes):
    return [f"{field}={str(value)[:30]!r}" for field, value in mapping.items()
            if field in shapes and type(value) not in shapes[field]]


def _a_scan_writes_what_a_scan_writes(report):
    for group in ("arrivals", "candidates", "absent"):
        for row in report[group]:
            assert not _misshapen(row, ROW_SHAPES), f"a row in {group}: {_misshapen(row, ROW_SHAPES)}"
    for key, answer in report["resolved"].items():
        if not isinstance(answer, dict):
            continue   # an entry a hand edit left, that no row is looked up by
        assert not _misshapen(answer, ANSWER_SHAPES), f"the cached answer for {key}"
        as_read = answer.get("as_read")
        if isinstance(as_read, dict):
            assert not _misshapen(as_read, ANSWER_SHAPES), f"{key}'s as_read"


def _loop_scan(env, path, name, text):
    report = _the_scan(env, path, text, FakeSonarr())
    assert report is not None and report.get("last_scan") != LAST_SCAN
    _a_scan_writes_what_a_scan_writes(report)
    _kept_by_the_scan(env, path)
    _sane(env)
    # nothing turns up on a first scan, and `known` is what a scan compares with
    if path[0] != "known" and not never_scanned(path, name):
        assert {r["key"] for r in report["arrivals"]} == {"brand-new-show", "9999"}, \
            "what turned up since the last scan was not reported"


def _loop_scan_sonarr_blips(env, path, name, text):
    """The scan cannot ask Sonarr and hands back the stored report, and auto_source, which
    asks again a moment later, is answered and runs over that."""
    FakeSonarr.fail_first = True
    report = _the_scan(env, path, text, FakeSonarr())
    assert report is not None
    _sane(env)
    after = manage.read_state(env.state)
    assert after and not _lost(_kept(after), path), "auto_source's write lost part of the scan"


def _cli_scan(env, path, name, text):
    """`reefarr scan`, with Sonarr answering and with Sonarr down."""
    args = types.SimpleNamespace(config=str(env.config), platforms=None, all=True, resolve_all=False)
    for answering in (True, False):
        env.put(text)
        FakeSonarr.fail = not answering
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = cli.cmd_scan(env.cfg, FakeSonarr(), args)
        _sane(env)
        assert manage.read_state(env.state), "the stored scan read as never scanned"
        if answering:
            assert code == 0
        else:
            # nothing was scanned, and the stored report is not this run's: what it held is
            # not printed as if it were
            assert code == 1 and "nothing was scanned" in out.getvalue()


def _tally_and_addable(env, path, name, text):
    """The scan's tally, over the rows a page would be handed. It is only ever handed a
    fresh scan's, whose addresses are one row each, so where a hand edit gives two rows
    one address it and the page (which lists both) are not asked to agree."""
    report = manage.read_state(env.state)
    library = {s["tvdbId"]: s for s in LIBRARY}
    rows = manage.rows_in(report, "absent")
    kinds = manage.tally(rows, library)
    assert sum(kinds[k] for k in ("addable", "films", "needs_a_human", "not_looked_up",
                                  "season_of_a_sonarr_series", "in_sonarr",
                                  "another_collection")) == len(rows)
    if len({(row["platform"], row["key"]) for row in rows}) == len(rows):
        assert len(manage.addable(rows, library)) == kinds["addable"]


def _load_probe():
    path = Path(__file__).resolve().parent.parent / "tools" / "probe_cs_seasons.py"
    loaded = importlib.util.spec_from_file_location("probe_cs_seasons_matrix", path)
    module = importlib.util.module_from_spec(loaded)
    loaded.loader.exec_module(module)
    return module


_PROBE = _load_probe()


def _the_probe(env, path, name, text):
    """tools/probe_cs_seasons.py's reader, with its lookups (which is the same read as
    --offline's, and then the lookups)."""
    with contextlib.redirect_stdout(io.StringIO()):
        assert _PROBE.main(["--state", str(env.state)], sonarr=FakeSonarr(), cfg=env.cfg) == 0


def _rail_count(env, path, name, text):
    """The rail's count of the shows Manage shows marks new, drawn on every page
    (web._new_shows): a count, and no more than the worklist it counts. A page
    that isn't /manage draws it too."""
    counted = web_module._new_shows(env.cfg)
    report = manage.believed(manage.read_state(env.state), env.cfg.manage.read_seasons)
    assert type(counted) is int and 0 <= counted <= len(web_module._worklist(report, {}))
    _status(env, "get", "/settings", (200,))


CONSUMERS = (_fragment_and_sorts, _discover_and_recon, _sonarr_down, _reading_off, _post_add,
             _post_source, _loop_scan, _loop_scan_sonarr_blips, _cli_scan, _tally_and_addable,
             _the_probe, _rail_count)


@pytest.mark.parametrize("path, name", OTHER_VARIANTS)
def test_every_other_consumer_stays_healthy(env, path, name):
    problems = []
    text = text_of(path, name)
    for consumer in CONSUMERS:
        env.put(text)
        try:
            consumer(env, path, name, text)
        except Exception as exc:  # noqa: BLE001 - every kind of failure is the finding
            problems.append(f"{consumer.__name__.strip('_')}: {type(exc).__name__}: "
                            f"{str(exc)[:200]}")
    assert not problems, "\n".join(problems)


# ── 4. a field a scan never wrote ───────────────────────────────────────────

# The tiers above replace a field the fixture has, so none of them ever puts one where there is
# none. A hand edit can, and a record that is copied into a row whole (a cached answer's
# `as_read`) turns a `platform`, a `key`, an `url` or a `for_tvdb_id` added to it into the row's.
# Here every record (a row, an add, a sourced entry, a cached answer and its `as_read`,
# counts_by_kind, the top level) is given every field ANY record has and it has not, with a value
# of each shape, and nothing may change: not what the pages draw, not what the scan writes, not
# what auto_source writes to config.yml. The fields are read off the fixture, not listed.
#
# `known`, `counts` and `resolved` are not records: their keys are data (a platform, a cache key).
KEYED = {("known",), ("counts",), ("resolved",)}


def _mappings_at(doc, path):
    """The mappings at `path` in `doc`: the node, or for EACH the first TARGETS elements of it."""
    nodes = [doc]
    for part in path:
        if part == EACH:
            nodes = [item for node in nodes for item in node[:TARGETS]]
        else:
            nodes = [node[part] for node in nodes]
    return nodes


def _is_a_record(path) -> bool:
    nodes = _mappings_at(VALID, path)
    return path not in KEYED and bool(nodes) and all(isinstance(node, dict) for node in nodes)


RECORDS = [path for path in [()] + PATHS if _is_a_record(path)]
EXTRA_KEYS = sorted({key for path in RECORDS for node in _mappings_at(VALID, path) for key in node})
EXTRA_VALUES = {"null": "null", "list-of-one": "[1]", "mapping": '{"a": 1}',
                "script": HOSTILE["script"], "two": "2"}


def text_with_extras(path, keys, raw) -> str:
    """The stored scan with each of `keys` added, as `raw`, to every record at `path` that has
    not got it."""
    doc = json.loads(_VALID_TEXT)
    for node in _mappings_at(doc, path):
        for key in keys:
            node.setdefault(key, _PLACE)
    return json.dumps(doc).replace(json.dumps(_PLACE), raw)


_PAGES = ("/manage", "/manage/rows?q=witness", "/discover")

# What a scan carries from the stored scan into the one it writes, entry by entry as it found it
# (_carried), so a field a hand edit put in one is still there in the next. Those may hold more than
# the unbroken scan's do, and must hold all of it; everything else a scan writes afresh, and is the
# same whatever the file had in it.
CARRIED = ("resolved", "added", "sourced")


def _holds(got, expected) -> bool:
    """Whether `got` is `expected`, and perhaps more: every field `expected` has, `got` has as
    it is."""
    if isinstance(expected, dict):
        return isinstance(got, dict) and all(key in got and _holds(got[key], value)
                                             for key, value in expected.items())
    if isinstance(expected, list):
        return isinstance(got, list) and len(got) == len(expected) and \
            all(_holds(g, e) for g, e in zip(got, expected))
    return got == expected


def _without(report, groups):
    return {key: value for key, value in report.items() if key not in groups}


def _unstamped(value):
    """`value` without the times a run puts on what it writes: two runs are the same but for them."""
    if isinstance(value, dict):
        return {key: _unstamped(inner) for key, inner in value.items()
                if key not in ("at", "last_scan", "last_attempt")}
    if isinstance(value, list):
        return [_unstamped(inner) for inner in value]
    return value


def _outcome(env, text):
    """What the pages draw of this file, and then what the loop's scan step and auto_source do
    with it: the report the scan writes and the sources auto_source writes to config.yml."""
    env.put(text)
    pages = [env.client.get(url).get_data(as_text=True) for url in _PAGES]
    report = _the_scan(env, ("extra",), text, FakeSonarr())
    return pages, _unstamped(report), list(env.writes)


@pytest.fixture(scope="module")
def unbroken(env):
    return _outcome(env, _VALID_TEXT)


def _differs(env, unbroken, text) -> str:
    """Why this file is not read as the unbroken one is, or "" for a file that is."""
    try:
        pages, report, writes = _outcome(env, text)
    except Exception as exc:  # noqa: BLE001 - every kind of failure is the finding
        return f"{type(exc).__name__}: {str(exc)[:150]}"
    for url, page, expected in zip(_PAGES, pages, unbroken[0]):
        if page != expected:
            return f"{url} is not what the unbroken file's is"
    if report is None:
        return "the scan did not run"
    for group in CARRIED:
        if not _holds(report.get(group), unbroken[1].get(group)):
            return f"the scan wrote a different `{group}`"
    if _without(report, CARRIED) != _without(unbroken[1], CARRIED):
        return "the scan wrote a different report"
    if writes != unbroken[2]:
        return f"auto_source wrote {writes}, and the unbroken file's is {unbroken[2]}"
    return ""


def test_the_records_and_the_fields_are_read_off_the_fixture():
    assert len(RECORDS) >= 10 and () in RECORDS
    assert ("resolved", "curiositystream:2001", "as_read") in RECORDS
    assert not KEYED & set(RECORDS)
    assert {"platform", "key", "url", "for_tvdb_id", "season_read", "as_read"} <= set(EXTRA_KEYS)


@pytest.mark.parametrize("path", RECORDS, ids=lambda path: label(path) or "top level")
def test_a_field_a_scan_never_wrote_changes_nothing(env, unbroken, path):
    absent = [key for key in EXTRA_KEYS
              if any(key not in node for node in _mappings_at(VALID, path))]
    problems = []
    for name, raw in EXTRA_VALUES.items():
        together = _differs(env, unbroken, text_with_extras(path, absent, raw))
        if not together:
            continue
        # something changed, and with all of them at once: which of them was it
        named = [f"{key}={name}: {why}" for key in absent
                 if (why := _differs(env, unbroken, text_with_extras(path, [key], raw)))]
        problems += named or [f"all {len(absent)} together, {name}: {together}"]
    assert not problems, f"{label(path) or 'top level'}\n" + "\n".join(problems[:20])


def test_a_field_in_a_cached_answer_a_scan_never_wrote_cannot_move_a_source(env):
    """The one that writes to config.yml with nobody there. A row's for_tvdb_id is who the
    name says it is, and auto_source refuses a source where the lookup names another series
    (sourceable). An `as_read` that says `for_tvdb_id` as well, and is copied into the row
    whole, makes the two agree."""
    doc = json.loads(_VALID_TEXT)
    read_off_the_title = {"tvdb_id": 2, "tvdb_title": "Series Two", "year": 2017, "network": "ABC",
                          "season": None, "looked_up": "Series Three", "why": ""}
    answer = {"kind": "series", "title": "Series Three (Season 1)", "tvdb_id": None,
              "tvdb_title": None, "year": None, "network": None, "season": None,
              "looked_up": None, "why": manage.READING_OFF, "at": EARLIER,
              "season_read": 1, "as_read": read_off_the_title}
    written = {}
    for name, extra in (("without", {}), ("with", {"for_tvdb_id": 2, "for_title": "Series Two"})):
        doc["resolved"]["curiositystream:3001"] = {**answer, "as_read": {**read_off_the_title,
                                                                        **extra}}
        env.put(json.dumps(doc))
        _the_scan(env, ("resolved",), "", FakeSonarr())
        _sane(env)   # every source is for the series the unbroken scan matched its row to
        written[name] = list(env.writes)
    assert written["with"] == written["without"]


# ── a value that is read whole and cannot be written ────────────────────────

WRITERS = (_post_add, _loop_scan)


@pytest.mark.skipif(DEEP_MAPPING is None,
                    reason="json.loads takes no value here that json.dumps cannot write back")
def test_a_value_read_whole_that_cannot_be_written_stops_neither_the_scan_nor_the_add_button(env):
    """One test and not a variant per field, and only the consumers that write: the value is
    tens of thousands of levels and 150 KB or more of text, read a few dozen times by a
    scan, and where there is one to be had (3.14) it is the slowest thing in the file."""
    problems = []
    for path in PATHS:
        text = text_of(path, "deep-mapping")
        for consumer in WRITERS:
            env.put(text)
            try:
                consumer(env, path, "deep-mapping", text)
            except Exception as exc:  # noqa: BLE001 - every kind of failure is the finding
                problems.append(f"{label(path)}: {consumer.__name__.strip('_')}: "
                                f"{type(exc).__name__}: {str(exc)[:100]}")
    assert not problems, f"{len(problems)} of {len(PATHS) * len(WRITERS)}\n" + \
        "\n".join(problems[:30])


# ── a file that is not broken in any one field ──────────────────────────────


# what each consumer that writes a source writes, over the fixture as it is: what _sane
# judges is only worth anything if there is something written to judge
WRITES_OF_THE_FIXTURE = {_post_add: 2, _post_source: 3, _loop_scan_sonarr_blips: 2}


def test_the_unbroken_fixture_is_healthy_everywhere(env):
    """The matrix's baseline: what every consumer does with the fixture as it is, so
    that a failure above is the value and not the fixture."""
    text = json.dumps(VALID)
    for consumer in CONSUMERS:
        env.put(text)
        consumer(env, ("nothing broken",), "nothing broken", text)
        if consumer in WRITES_OF_THE_FIXTURE:
            assert len(env.writes) == WRITES_OF_THE_FIXTURE[consumer], consumer.__name__
    env.put(text)
    body = env.client.get("/manage").get_data(as_text=True)
    _drawn_sanely(body, env)
    for title in WITNESS_ADD + WITNESS_OFFER:
        assert title in body


def test_every_sort_is_a_page_and_a_fragment(env):
    """The sorts meet the data in web._sorted, which every variant of the third test runs;
    this is the routes' own half of them, on the file as it is."""
    env.put(json.dumps(VALID))
    for sort in web_module._SORTS:
        for direction in ("asc", "desc"):
            for url in (f"/manage?sort={sort}&dir={direction}&q=s&open=tracked",
                        f"/manage/rows?q=witness&sort={sort}&dir={direction}&platform=iview"):
                assert env.client.get(url).status_code == 200, url
