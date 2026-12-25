"""The hostile-state-file matrix: one valid file, one value changed at a time.

Every state file under config/ is written by one process and read by another,
and any of them can be hand-edited, truncated or overwritten with junk. What
each reader has to do about that is one rule, said the same way everywhere: a
value of the wrong shape is no value, the good parts around it are kept, and
nothing that reads the file raises. This module is the table that checks the
rule, so that a new state file or a new field is one more row and not one more
hand-written case.

A Family is one file and everything that reads it. Its `write` makes a valid
file the way the program does (the program's own writer, never a hand-made
shape), and the matrix then walks the parsed document and makes one edit at a
time:

  * the value at every path replaced by each of VALUES that can mean something
    there (see WHERE), or taken out;
  * the value at every path that holds a timestamp or a date replaced by each of
    MOMENTS, the forms of one that parse and are still wrong for somebody;
  * every dict key at every level renamed to each of KEYS (NAME_KEYS, where the
    keys are names and not ids);
  * the whole file replaced by each of SHAPES.

Each edited file is put through, in this order:

  reader   `read` returns, and left the file exactly as it was, because a
           reader that deletes or rewrites what it cannot use is destroying the
           operator's evidence
  clean    what came back holds nothing any caller could trip over: no NaN or
           infinity, no int past an int64, no lone surrogate, no string past
           STRING_LIMIT, nothing nested past DEPTH_LIMIT (assert_clean, on every
           family)
  contract `check` holds it to the shape its callers need
  kept     `parts` says what survived, and every part the edit did not touch
           must read exactly as it did from the unedited file
  callers  `use` does what the loop does with it, and `pages` renders every page
           that shows it

The first four are the reader half and need nothing but what came back, so they
run WORKERS at a time, each variant in a directory of its own. The last two need
the real file at its real path and run one at a time, once per distinct reading
(`snapshot`): two files that read the same are the same page and the same loop,
because both go through the reader. That last half is most of the time the matrix
takes, on a machine that scans every file it writes, and it is why the values
above are not put everywhere: a value that says nothing another value at that
path does not say is a variant that costs the reader half and nothing the
callers would have found (see WHERE, PARSE_TOKENS and READER_ONLY).

Nothing is asserted about the good parts of a file that json.loads gives up on
whole (nested past the recursion limit, which is a SHAPE): there is nothing left
to keep, and the answer is the reader's safe default, which `check` still holds.

Failures are collected rather than raised at the first, so one run names every
(file, field, value) that breaks and how, and the count is the thing to quote.
TVG_HOSTILE_TABLE names a file each family's table of failures is appended to.
"""

from __future__ import annotations

import copy
import dataclasses
import datetime as dt
import json
import math
import os
import shutil
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

# ── what goes in ─────────────────────────────────────────────────────────────

# Raw JSON text, so the tokens json.dumps would never write (Infinity, NaN, a
# number too big for a float, a lone surrogate escape) go in as they would come
# out of a hand edit. None takes the value out of its container.
DEEP = 5000  # past the recursion limit: json.loads gives up on the file
VALUES: dict[str, str | None] = {
    "missing": None,
    "null": "null",
    "empty string": '""',
    "lone surrogate": '"\\ud800"',
    "100k string": '"' + "x" * 100_000 + '"',
    "true": "true",
    "false": "false",
    "zero": "0",
    "-1": "-1",
    "1.5": "1.5",
    "10**30": str(10 ** 30),
    "1e999": "1e999",
    "Infinity": "Infinity",
    "-Infinity": "-Infinity",
    "NaN": "NaN",
    "4000-digit int": "9" * 4000,
    "5000-digit int": "9" * 5000,
    "numeric string": '"7"',
    "empty list": "[]",
    "empty dict": "{}",
    "[1]": "[1]",
    '{"a": 1}': '{"a": 1}',
    "mixed list": '[null, true, "x", 1.5, [], {}, [[]], {"a": [1]}]',
    "list of dicts": '[{"a": 1}, {}, {"a": null}]',
    "900 deep": "[" * 900 + "]" * 900,
}

# Where a value is put, by what the valid file holds there: "text", "number",
# "container", "flag", or "any" for a null, which a field of any kind may be. A
# value not named here goes everywhere. What is left out is what could say nothing
# more than another value at that path already says:
#
#   * a 100,000-character string is the probe for a string passed on unbounded, so
#     it needs a string there to be one;
#   * a list of records with the wrong things in them needs a list there;
#   * the numbers no int64 or float holds and the tokens json.dumps never writes
#     are read as null by the parser's own hooks, so a field that is not a number
#     sees the same null it would from `null`, and refuses them without needing a
#     hook. They go at every number, and at the first PARSE_ELSEWHERE
#     paths that are not one, so that a file with no number in it (a note, an
#     inbox, a set of logins) still meets each.
#
# A file nested past the recursion limit is one edit whatever field it is put in:
# json.loads gives up on the whole file, so it is a SHAPE and not a value.
WHERE: dict[str, frozenset[str]] = {
    "100k string": frozenset({"text", "any"}),
    "mixed list": frozenset({"container", "any"}),
    "list of dicts": frozenset({"container", "any"}),
}
PARSE_TOKENS = ("10**30", "1e999", "Infinity", "-Infinity", "NaN", "4000-digit int", "5000-digit int")
PARSE_ELSEWHERE = 2

# What a page or the loop does with a value is what the reader hands it, so two
# values that read as different text are one reading for them. These two are
# checked by the reader half everywhere they go (the reader returns, leaves the
# file alone, scrubs or cuts what it must, keeps the good parts); where the field
# is text they are text, and it is the 100,000-character one, the longest a name
# or a title can be made, that is put to the callers.
READER_ONLY = frozenset({"lone surrogate", "numeric string"})


def kind(value: Any) -> str:
    """What the valid file holds at a path, as WHERE names it."""
    if value is None:
        return "any"
    if isinstance(value, bool):
        return "flag"
    if isinstance(value, (int, float)):
        return "number"
    return "text" if isinstance(value, str) else "container"


# Timestamps and dates that are the right type and parse, and are still wrong for
# somebody: the forms datetime.fromisoformat takes that this program never writes
# (everything it writes is UTC and says so), and the two ends of the calendar. A
# value of the wrong type says so in its type and the table above covers it; these
# are the ones a type check passes, so they are put only where the valid file holds
# a timestamp or a date (see is_moment), where the code that reads it can do
# arithmetic on it.
MOMENTS: dict[str, str] = {
    "naive stamp": '"2026-09-29T10:00:00"',
    "date only": '"2026-09-29"',
    "year 1": '"0001-01-01T00:00:00"',
    "year 9999": '"9999-12-31T23:59:59"',
    "year 1 with a zone": '"0001-01-01T00:00:00+05:00"',
    "year 9999 with a zone": '"9999-12-31T23:59:59-23:00"',
    "far future date": '"9999-12-31"',
}


def is_moment(value: Any) -> bool:
    """Whether the valid file holds a timestamp or a date here: text that
    datetime.fromisoformat reads."""
    if not isinstance(value, str) or len(value) > 64:
        return False
    try:
        dt.datetime.fromisoformat(value)
    except ValueError:
        return False
    return True

# a dict key is always a string in JSON, and these are the strings a hand edit
# or a bad writer could put where a key goes
KEYS: dict[str, str] = {
    "empty": "",
    "lone surrogate": "\ud800",
    "100k": "k" * 100_000,
    "Infinity": "Infinity",
    "NaN": "NaN",
    "-1": "-1",
    "zero": "0",
    "1.5": "1.5",
    "10**30": str(10 ** 30),
    "padded": " 7 ",
    "underscored": "1_0",
    "arabic-indic digits": "\u0661\u0662",
    "slash": "a/b",
    "dots": "..",
    "long digits": "9" * 5000,
}

# a dict whose keys are the schema's own (a snapshot's fields) is only ever handed
# a stranger as an extra key, and the two that matter are the ones a page cannot
# draw and the one nobody should be sent
SCHEMA_KEYS = ("lone surrogate", "100k")

# what is left of KEYS for a dict whose keys are names (a file name, a cache key, a
# service, a note's slot) and not ids: the number-shaped ones (a padded id, an
# underscored one, Arabic-Indic digits, a float, a wide int, NaN) are the ways an
# id is misread by int(), and a name is not read by it
NAME_KEYS = ("empty", "lone surrogate", "100k", "slash", "dots")

# the whole file
SHAPES: dict[str, bytes] = {
    "empty file": b"",
    "whitespace only": b" \r\n\t ",
    "[]": b"[]",
    "null": b"null",
    "5": b"5",
    "true": b"true",
    '"str"': b'"str"',
    "{}": b"{}",
    "Infinity": b"Infinity",
    "NaN": b"NaN",
    "truncated": b'{"a": [1, 2',
    "garbage": b"{this is not json at all",
    "invalid UTF-8": b"\xff\xfe\x00\x80\x93\x94\x00\xc3\x28",
    "UTF-8 BOM": b"\xef\xbb\xbf{}",
    "1 MB string": b'"' + b"x" * 1_000_000 + b'"',
    "5000 deep": b"[" * DEEP,
    "5000 deep, closed": b"[" * DEEP + b"]" * DEEP,
    "5000 deep in a field": b'{"a":' + b"[" * DEEP + b"]" * DEEP + b"}",
    "100000 deep": b"[" * 100_000,
    "deep object": b'{"a":' * DEEP + b"1" + b"}" * DEEP,
    "NUL bytes": b"\x00" * 64,
}

_SENTINEL = "\x01HOSTILE\x01"


# ── walking a document ───────────────────────────────────────────────────────


def paths(doc: Any, prefix: tuple = (), deep: Callable[[tuple], bool] = lambda path: True):
    """Every node below the root of a parsed document: (path, value), depth first.
    A path is a tuple of dict keys and list indexes. `deep(path)` False stops the
    walk at that node: it is still yielded, its children are not."""
    if isinstance(doc, dict):
        children = doc.items()
    elif isinstance(doc, list):
        children = enumerate(doc)
    else:
        return
    for key, value in children:
        path = prefix + (key,)
        yield path, value
        if deep(path):
            yield from paths(value, path, deep)


def _parent(doc: Any, path: tuple) -> Any:
    node = doc
    for step in path[:-1]:
        node = node[step]
    return node


def with_value(doc: Any, path: tuple, raw: str | None) -> bytes:
    """`doc` as JSON with the node at `path` replaced by the JSON text `raw`, or
    left out (a dict key dropped, a list element removed) when raw is None."""
    edited = copy.deepcopy(doc)
    parent = _parent(edited, path)
    if raw is None:
        del parent[path[-1]]
        return json.dumps(edited).encode("utf-8")
    parent[path[-1]] = _SENTINEL
    text = json.dumps(edited).replace(json.dumps(_SENTINEL), raw)
    return text.encode("utf-8")


def with_key(doc: Any, path: tuple, new_key: str) -> bytes | None:
    """`doc` with the dict key at `path` renamed, keeping its place in the order;
    None when the rename would land on a key that is already there."""
    edited = copy.deepcopy(doc)
    parent = _parent(edited, path)
    if new_key in parent:
        return None
    renamed = {(new_key if key == path[-1] else key): value for key, value in parent.items()}
    parent.clear()
    parent.update(renamed)
    return json.dumps(edited).encode("utf-8")


# ── what no reader may hand on ───────────────────────────────────────────────

# The widest number this program writes is an mtime in nanoseconds, about
# 1.8e18, which an int64 holds; nothing wider is a value any caller can have
# been written for, and the ones that do arithmetic on a number (a float
# division, a timedelta) raise on it.
INT_LIMIT = 2 ** 63
# A string a reader hands to a page or a log is bounded. The longest one this
# program stores on purpose is a pasted address, 2048 characters.
STRING_LIMIT = 4096
# nothing a state file holds nests further than a mapping of records of fields
DEPTH_LIMIT = 8


def assert_clean(value: Any, where: str = "value", depth: int = 0,
                 limit: int | None = STRING_LIMIT) -> None:
    """Nothing hostile survives a reader, whatever the file: no NaN or infinity,
    no int wider than an int64, no lone surrogate (which the first UTF-8 encode
    of a page raises on), no string past `limit` (STRING_LIMIT; None for a reader
    that hands a value on whole, and says why), no nesting past DEPTH_LIMIT.
    Applies to dict keys too. Raises AssertionError naming where."""
    assert depth <= DEPTH_LIMIT, f"{where}: nested past {DEPTH_LIMIT}"
    if isinstance(value, bool) or value is None:
        return
    if isinstance(value, float):
        assert math.isfinite(value), f"{where}: {value!r}"
    elif isinstance(value, int):
        assert -INT_LIMIT < value < INT_LIMIT, f"{where}: an int of {value.bit_length()} bits"
    elif isinstance(value, str):
        assert limit is None or len(value) <= limit, f"{where}: a string of {len(value)} characters"
        try:
            value.encode("utf-8")
        except UnicodeEncodeError:
            raise AssertionError(f"{where}: a lone surrogate") from None
    elif isinstance(value, dict):
        for key, item in value.items():
            assert_clean(key, f"{where} key", depth + 1, limit)
            assert_clean(item, f"{where}[{str(key)[:30]!r}]", depth + 1, limit)
    elif isinstance(value, (list, tuple, set, frozenset)):
        for index, item in enumerate(value):
            assert_clean(item, f"{where}[{index}]", depth + 1, limit)
    elif dataclasses.is_dataclass(value) and not isinstance(value, type):
        for f in dataclasses.fields(value):
            assert_clean(getattr(value, f.name), f"{where}.{f.name}", depth + 1, limit)
    else:
        assert_clean(getattr(value, "__dict__", None) or {}, f"{where} <{type(value).__name__}>",
                     depth + 1, limit)


def shape(value: Any) -> str:
    """The types in a value and how they nest, and nothing of what they hold: for
    a caller whose result depends on what a reading is made of and not on its
    values (a save, which fails on a type it cannot write and on nothing else)."""
    if isinstance(value, dict):
        return "{" + ",".join(sorted({shape(v) for v in value.values()})) + "}"
    if isinstance(value, (list, tuple)):
        return "[" + ",".join(sorted({shape(v) for v in value})) + "]"
    return type(value).__name__


def is_int(value: Any) -> bool:
    """An int and not a bool, which Python calls an int and a page would draw as 1."""
    return type(value) is int


def is_number(value: Any) -> bool:
    return type(value) in (int, float)


@dataclass
class Variant:
    path: tuple
    label: str
    data: bytes
    # what the valid file holds at the path, as WHERE names it
    here: str = "any"

    @property
    def field(self) -> str:
        return "/".join(str(p) for p in self.path) or "(file)"


def variants(doc: Any, keyed: Callable[[tuple], bool] = lambda parent: False,
             deep: Callable[[tuple], bool] = lambda path: True, names: bool = False):
    """Every edit of `doc`. `keyed(parent)` says whether the dict at path `parent`
    is one whose keys are data (a tvdb id, a file name, a cache key) and so gets
    the whole of KEYS, or NAME_KEYS where `names` says they are names and not ids;
    every other dict is only given SCHEMA_KEYS."""
    elsewhere: dict[str, int] = {}
    for path, value in paths(doc, deep=deep):
        here = kind(value)
        for label, raw in VALUES.items():
            if label in PARSE_TOKENS:
                if here not in ("number", "any"):
                    if elsewhere.get(label, 0) >= PARSE_ELSEWHERE:
                        continue
                    elsewhere[label] = elsewhere.get(label, 0) + 1
            elif here not in WHERE.get(label, (here,)):
                continue
            yield Variant(path, label, with_value(doc, path, raw), here)
        if is_moment(value):
            for label, raw in MOMENTS.items():
                yield Variant(path, label, with_value(doc, path, raw), here)
        if isinstance(path[-1], str):
            for label, key in KEYS.items():
                if label not in SCHEMA_KEYS and (not keyed(path[:-1]) or (names and label not in NAME_KEYS)):
                    continue
                data = with_key(doc, path, key)
                if data is not None:
                    yield Variant(path, f"key: {label}", data, here)
    for label, data in SHAPES.items():
        yield Variant((), label, data)


# ── one file, and everything that reads it ───────────────────────────────────


@dataclass
class Family:
    """One state file. Only `name`, `path`, `write` and `read` are required; a
    step left as None is one this file has no caller for."""

    name: str
    path: Path
    # makes the valid file, through the program's own writer
    write: Callable[[], None]
    # the reader, over the file at the path it is handed (the matrix reads many
    # variants at once, each from a file of its own): returns whatever it
    # returns, and must not raise
    read: Callable[[Path], Any]
    # holds what came back to the shape its callers need: raises AssertionError.
    # assert_clean has already run over it, on every family
    check: Callable[[Any], None] | None = None
    # what the loop, or a format string, does with what came back
    use: Callable[[Any], None] | None = None
    # renders every page that shows it, and raises on a 500
    pages: Callable[[], None] | None = None
    # what `pages` depends on, so a reading seen before is not rendered again
    snapshot: Callable[[Any], str] = repr
    # the same for `use`, when it depends on less than the pages do
    use_snapshot: Callable[[Any], str] | None = None
    # what survived, by named part (a record, a top-level field); every part an
    # edit did not touch must read exactly as it did from the unedited file
    parts: Callable[[Any], dict] | None = None
    # which parts an edit at `path` may change, given the valid document. By
    # default the top-level field the path starts in
    touches: Callable[[Any, tuple], set] = lambda doc, path: {path[0]}
    # says whether the dict at a path holds data as its keys: see variants()
    keyed: Callable[[tuple], bool] = lambda parent: False
    # True where those keys are names (file names, cache keys, services) and not ids
    names: bool = False
    # a reader that refuses a file past this many bytes (a cap on what it will
    # read, said in its own docstring) is not asked to keep the good parts of one
    cap: int | None = None
    # False for a node whose insides are not worth editing: a second record of
    # the same shape as the first, which is there so that an edit to the first
    # has a neighbour to leave alone. The node itself is still edited
    deep: Callable[[tuple], bool] = lambda path: True
    # the longest string the reader may hand on; None for one that hands a value
    # on whole because cutting it would change what it means (a password)
    text_limit: int | None = STRING_LIMIT


@dataclass
class Failure:
    family: str
    field: str
    value: str
    step: str
    error: str

    def __str__(self) -> str:
        return f"{self.family}: {self.field} = {self.value}: {self.step}: {self.error}"


# the steps at which a failure is an exception, and not only a value that was passed on
RAISED = ("reader raised", "callers", "a page")


@dataclass
class Result:
    family: str
    variants: int = 0
    failures: list[Failure] = field(default_factory=list)
    seconds: float = 0.0
    pages_rendered: int = 0

    @property
    def failed_variants(self) -> int:
        return len({(f.field, f.value) for f in self.failures})

    @property
    def raised_variants(self) -> int:
        """Variants where something raised or a page would have been a 500, as
        against the ones that only read as a value no caller may be handed."""
        return len({(f.field, f.value) for f in self.failures
                    if f.step in RAISED and not f.error.startswith("AssertionError")})

    def summary(self) -> str:
        return (f"{self.family}: {self.variants} variants, {self.failed_variants} failed "
                f"({self.raised_variants} raised or 500'd; {self.pages_rendered} distinct page renders, "
                f"{self.seconds:.1f}s)")

    def table(self) -> str:
        """The failures as (field, step, error class): the values that break it."""
        rows: dict[tuple, list] = {}
        for f in self.failures:
            cls = f.error.split(":")[0] if f.step != "hostile value handed on" else f.error.split(": ", 1)[-1][:40]
            rows.setdefault((f.field, f.step, cls), [])
            if f.value not in rows[(f.field, f.step, cls)]:
                rows[(f.field, f.step, cls)].append(f.value)
        lines = [self.summary()]
        for (fld, step, cls), values in rows.items():
            lines.append(f"  {fld} [{step}: {cls}] <- {', '.join(values)}")
        return "\n".join(lines)

    def report(self, limit: int = 60) -> str:
        lines = [self.summary()]
        seen = set()
        for f in self.failures:
            key = (f.field, f.value, f.step)
            if key in seen:
                continue
            seen.add(key)
            lines.append("  " + str(f))
            if len(lines) > limit:
                lines.append(f"  ... and {len(self.failures) - limit} more")
                break
        return "\n".join(lines)


def _signature(path: Path):
    """Size and modification time, which is what says a file was written to when
    reading it back to compare would cost a scan on every variant. None if it is
    gone, which is a change too."""
    try:
        stat = path.stat()
    except OSError:
        return None
    return stat.st_size, stat.st_mtime_ns


def _err(exc: BaseException) -> str:
    text = f"{type(exc).__name__}: {exc}"
    return text if len(text) <= 160 else text[:157] + "..."


# How many variants are read at once. The reader half of a variant is a file
# written and read back, and on a machine that scans new files (Windows, with
# Defender) that costs milliseconds of waiting and no work, so it overlaps.
WORKERS = 24


@dataclass
class _Read:
    """What one variant's reader half found. Failures are (step, error) pairs."""

    variant: Variant
    path: Path | None = None
    out: Any = None
    failures: list = field(default_factory=list)
    raised: bool = False
    key: str | None = None
    use_key: str | None = None


def run_matrix(fam: Family) -> Result:
    """Every variant of the family's valid file through every step. Never raises
    for a failure: they come back in the Result.

    The reader half (write the variant, read it, hold what came back to the
    checks that need nothing but what came back) runs WORKERS at a time, each
    over a file of its own beside the real one. What needs the real file, the
    caller and the pages, runs afterwards and one at a time, once per distinct
    reading: two files that read the same are the same page and the same loop,
    since both go through the reader.
    """
    started = time.perf_counter()
    result = Result(fam.name)
    fam.write()
    valid = fam.path.read_bytes()
    doc = json.loads(valid.decode("utf-8"))
    baseline = fam.read(fam.path)
    base_parts = fam.parts(baseline) if fam.parts else {}
    scratch = fam.path.parent / f".hostile-{fam.path.name}"

    def read_half(numbered: tuple[int, Variant]) -> _Read:
        n, v = numbered
        r = _Read(v)
        # a directory of its own, under the file's own name: a reader that names
        # a neighbour of its file (the queue's reports) finds it beside this one
        directory = scratch / str(n)
        directory.mkdir(parents=True, exist_ok=True)
        path = r.path = directory / fam.path.name
        path.write_bytes(v.data)
        written = _signature(path)
        try:
            r.out = fam.read(path)
        except BaseException as exc:  # noqa: BLE001 — a reader that raises is the finding
            r.failures.append(("reader raised", _err(exc)))
            r.raised = True
            return r
        if _signature(path) != written or path.read_bytes() != v.data:
            r.failures.append(("reader changed the file", "the bytes on disk are not what was written"))
        try:
            assert_clean(r.out, "read()", limit=fam.text_limit)
        except BaseException as exc:  # noqa: BLE001
            r.failures.append(("hostile value handed on", _err(exc)))
        if fam.check is not None:
            try:
                fam.check(r.out)
            except BaseException as exc:  # noqa: BLE001
                r.failures.append(("contract", _err(exc)))
        if (fam.parts is not None and v.path and v.label not in SHAPES
                and (fam.cap is None or len(v.data) <= fam.cap)):
            try:
                got = fam.parts(r.out)
                changeable = fam.touches(doc, v.path)
                for name, want in base_parts.items():
                    if name in changeable:
                        continue
                    assert got.get(name) == want, f"part {name!r} changed: {got.get(name)!r}"
            except BaseException as exc:  # noqa: BLE001
                r.failures.append(("good parts lost", _err(exc)))
        if (fam.use is not None or fam.pages is not None) and not (
                v.label in READER_ONLY and v.here in ("text", "any")):
            try:
                r.key = fam.snapshot(r.out)
                r.use_key = fam.use_snapshot(r.out) if fam.use_snapshot else r.key
            except BaseException as exc:  # noqa: BLE001
                r.failures.append(("snapshot", _err(exc)))
        return r

    with ThreadPoolExecutor(WORKERS) as pool:
        reads = list(pool.map(read_half, enumerate(variants(doc, fam.keyed, fam.deep, fam.names))))
    result.variants = len(reads)

    # what `use` and `pages` said of a reading already seen, by its snapshot
    seen: dict[tuple, str | None] = {}
    for r in reads:
        v = r.variant
        for step, error in r.failures:
            result.failures.append(Failure(fam.name, v.field, v.label, step, error))
        if r.raised or r.key is None:
            continue
        # the pages before the caller, because a caller that saves (the loop's
        # pump and Schedule do) writes over the file it was given
        work = [(step, call, key) for step, call, key in
                (("a page", fam.pages, r.key), ("callers", fam.use, r.use_key))
                if call is not None and (step, key) not in seen]
        if work:
            # moved into place, not written: this file was written a moment ago
            # to be read, which is what a scan of new files has already finished
            os.replace(r.path, fam.path)
        for step, call, key in work:
            if step == "a page":
                result.pages_rendered += 1
            try:
                call(r.out) if step == "callers" else call()
                seen[(step, key)] = None
            except BaseException as exc:  # noqa: BLE001
                seen[(step, key)] = _err(exc)
        for step, call, key in (("a page", fam.pages, r.key), ("callers", fam.use, r.use_key)):
            if call is not None and seen[(step, key)] is not None:
                result.failures.append(Failure(fam.name, v.field, v.label, step, seen[(step, key)]))
    fam.path.write_bytes(valid)
    # the variants' files are left where pytest would have to delete them one at a
    # time when the session ends, which on a machine that scans every file is
    # seconds of the run; WORKERS at a time it is a fraction of that
    with ThreadPoolExecutor(WORKERS) as pool:
        list(pool.map(lambda d: shutil.rmtree(d, ignore_errors=True), scratch.iterdir()))
    shutil.rmtree(scratch, ignore_errors=True)
    result.seconds = time.perf_counter() - started
    return result


def assert_holds(result: Result) -> None:
    """The assertion every family's test ends on. TVG_HOSTILE_TABLE, set to a
    path, has each family's table of failures appended there as well, which is
    how a before-and-after of the whole matrix is made without rerunning it."""
    print(result.summary())
    out = os.environ.get("TVG_HOSTILE_TABLE")
    if out:
        with open(out, "a", encoding="utf-8") as fh:
            fh.write(result.table() + "\n")
    assert not result.failures, result.report()
