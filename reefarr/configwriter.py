"""Changes one part of config.yml without disturbing anything else in it —
hand-written comments included.

Plain PyYAML (what config.py reads with) round-trips through a dict: load,
mutate, dump, and every comment the owner wrote evaporates. config.example.yml
is full of exactly that kind of comment, and a real config.yml is gitignored
specifically so people can hand-annotate their own library layout in it — so
a save from the web UI (reefarr/web/) that silently deleted all of it would
be a genuinely hostile thing to do.

ruamel.yaml's round-trip mode keeps a document's original formatting, key
order and comments intact, and only changes the parts a caller actually
touches. That's the whole reason this module exists as a separate thing from
config.py's yaml.safe_load: every write in here is a targeted edit to one
node, not a full rewrite, and it's the only place in the project that writes
config.yml rather than just reading it.

The edits get gentler further down the tree, which is worth knowing when
choosing between them: update_series_entry swaps a whole entry, so it takes the
comments written inside that entry with it — its end-of-line notes and the lines
between its keys — and no others. Every other comment and blank line that ruamel
itself keeps stays, in the order it was in and above what it was above: the
comment above the entry, the one above the next series, the paragraph after
`series:`. An entry the form changed nothing in isn't written at all.
add_source_to_series appends inside one and leaves everything — including the
comments inside — where it was, and add_series_entry appends after the last;
neither costs a comment, and both put what they add above the lines hanging under
the last thing rather than below them. update_provider edits its block key by key,
so a value that changes keeps the note beside it, and what a save costs is what the
form took out: a key it left out goes with its end-of-line note and, if it was a
block, the comments written inside it, but for the lines between its key and its
first key, which are handed on (see _drop_at) unless the key has a note of its own.
The values it cannot edit key by key it replaces whole, and those take the comments
inside them, the notes on keys that did not change included: a list (an item's note
goes when any item changes), a block that is anchored or merges keys in (see
_shared; an anchored one's comments go on being written wherever another place
still aliases it), and a block or a list that becomes another kind of value.
update_settings sets a scalar in place, and a block a hand edit put where a scalar
belongs is replaced whole, as those are. update_sonarr_web_url is the gentlest of
the lot: one key, set or removed, with the block it lives in left standing either
way.

That is a promise about the comments ruamel keeps, and not about bytes. A load and
dump with nothing changed already drops a few kinds, and no write here can give
back what was gone before it started: a comment between two flow items of a block
list when the second has an end-of-line note (`- {a: 1}`, `# c`, `- {b: 2}  # eol`),
every comment written inside a flow collection that spreads over more than one line
(the note after an item, a line of its own between two, the note after the opening
bracket: `seasons: [1,   # first`, then `2]`, comes back as `seasons: [1, 2]`, and
only the note after the closing bracket is kept), one above an explicit `---` (the
`---` and `...` markers go too, and whatever follows a `...`), one on a line of
nothing but spaces in the middle of a run of comments (a line with nothing on it
stays), one after a list nested in a list that ends in an empty `-`, and every
comment in a file that has nothing else, which has no document for them to hang on
and is read as an empty one. It moves a few as well: a note at the end of the line
of an alias (`c: *x`), of a merge (`<<: *x`), of an anchor on a block (`a: &x`) or of
an empty `-` item comes back on a line of its own next to it, where it reads as
being about whatever comes after. tests/test_configwriter_ruamel_losses.py pins each
of them against the real writers, so this list is what was measured and not what
was remembered. It comes from putting a comment in every place a line offers one,
alone and in random pairs, in config.example.yml and in files of odd shapes. That
is a search, and a shape it did not meet is not thereby safe. A ruamel that drops
one more is one to add to this list, and no write's to fix.

Nor is it a promise about layout. ruamel writes the whole file back in the layout
_new_yaml gives it (two-space mappings, sequence dashes two in), so a file laid out
another way is re-indented by any save at all, its comments keeping the column they
were written at, a plain scalar wrapped over several lines is re-flowed to the
width, and a flow collection spread over several lines comes back on one. Line
endings are the one thing given back: _load reads through universal newlines, so
ruamel never sees a CR, and _dump writes every line with the ending the file's
first line had (see _line_ending). None of the rest is any one write's doing; it
is _load and _dump.

Every one of those depends on knowing which comment lines are somebody else's.
ruamel files the lines that follow a block under the block's deepest last key,
or, where that is written on one line or not at all, on the block collection it
ends, so the lines after an entry hang inside it, and replacing or removing it
takes them along: see _tail_cells for where they are found and _hand_on for where
they go.

One shape is worse than a loss: ruamel writes text that isn't YAML. A list whose
key has something of its own before the first item (a note beside the key,
`sources:  # order` or `series:  # mine`, or a comment line or a blank line between
the key and the first item) and whose first item is a one-line `{...}` with a note
of its own (`- {type: iview, show: a}  # canonical`) comes back with a line joined
to the one above it: the second key of a block item after it
(`- type: youtube url: https://...`), or the dash of an item after a block item that
has no note. Both halves are needed, and neither alone does it: a comment above the
key, or nothing under it, or an item with no note, is a list like any other. A load
and dump with nothing changed does that, so every write refuses that file. A file
that dumps back as it was can still fail on an append: what has two keys does it
after the one-line item alone, and that is what add_source_to_series (a source) and
add_series_entry (a series) write. The scan writes both with nobody watching: auto_source
gives a series config.yml fetches a second source, and one Sonarr monitors that it does not
fetch yet a whole entry with its first (manage.wire; nothing is added to Sonarr). Nothing here
can give the file back, so _dump
reads what it is about to write, with ruamel and with PyYAML (what Config.load
reads with), and a write that wouldn't load is refused as NotWritable, a NotYaml,
with config.yml as it was: see _reads_back. Whatever is on or under the key off, or
the item's note off, or the one-line item written out over several lines, is the
way out. Those are the shapes found, and the guard asks of the text, so that a shape
that wasn't is refused too. check_editable asks it of the file ahead of a write that
has something that can't be taken back to do first (Manage shows' Add puts the
series in Sonarr). tests/test_configwriter_unloadable_output.py pins them against
the real writers.

Two saves at once are another way to lose an edit, and the web app makes them: it is
threaded, and a double-click on Save is two read-modify-writes in two threads. Every
function here that reads config.yml to decide something or to change it holds one
lock, the process's, for the whole of the call (see _lock); every parse and every
dump has a ruamel of its own (_new_yaml); and every write goes through a temp file of
its own (_tmp_name), made beside config.yml 0600 and given config.yml's permission
bits before a byte goes into it. Serialised, the second of two identical saves loads
what the first wrote, finds its entry already as posted and writes nothing (an add's
is let through by repeat_ok, which only the add form asks for). The lock is this
process's and no one else's. The scan's auto_source appends to the same file from the
fetch loop's container, and a web save and one of those appends can still lose each
other's update: whichever replaces last wins. And the lock is held for the whole of a
call, so a save that takes long makes every page that goes through these functions wait
for it (the series add and edit forms, Manage shows' Add, every save; the pages that
read with Config.load never take it). What a form can make one cost is capped where the
form is read: the request body as a whole, and how far a seasons list may grow (web
MAX_FORM_BYTES and MAX_SEASONS). tests/test_configwriter_concurrent_saves.py pins the
rest, tests/test_web_form_caps.py the caps.

A second is a string that comes back as something else. ruamel writes YAML 1.2 and
PyYAML reads 1.1, and they disagree about `yes`, `no`, `on` and `off` (words to the
first, bools to the second, in any of their casings) and about `1:30` (text to the first, the
int 90 to the second). A title_strip or a source address of `yes` written bare comes back
from PyYAML as True, and Config.load refuses the whole file for it (config.SOURCE_OPTIONS). So
the three entry writers and update_provider put double quotes round a string PyYAML would read as
anything but text and ruamel would otherwise write bare (_as_text), and leave every
other string to ruamel, which already quotes `2024`, `true` and `5001`. The write is
refused, by field, if a string still comes back as anything else (_reads_as_text).
A `yes` typed into config.yml by hand is Config.load's to say and none of this.

Which ruamel: every comment move here goes through its private comment layout
(`ca.items` slots, `ca.end`, CommentToken), and a release that files comments
differently would still write YAML, so _reads_back would not notice a comment that
had moved. The layout was tested on 0.18 up to 0.19; requirements.txt caps it there
and tests/test_ruamel_canary.py fails when the installed one is outside that, or
when a small document holding the common comment shapes loads with any of them
somewhere this file doesn't read (the note on a key, the lines between two entries
and after a block scalar, under a key that holds a block, and on the `ca.end` of a
list that ends in a flow map or an empty item). A shape it doesn't hold is caught
by tests/test_configwriter*.py and nothing else.
"""

from __future__ import annotations

import contextlib
import datetime
import functools
import io
import os
import shutil
import threading
from pathlib import Path

try:
    import fcntl
except ImportError:     # Windows: a checkout there runs the tests, never the containers
    fcntl = None

import yaml
from ruamel.yaml import YAML
from ruamel.yaml.comments import CommentedMap, CommentedSeq, merge_attrib
from ruamel.yaml.constructor import DuplicateKeyError
from ruamel.yaml.error import CommentMark, YAMLError
from ruamel.yaml.scalarstring import (DoubleQuotedScalarString, FoldedScalarString,
                                      LiteralScalarString)
from ruamel.yaml.tokens import CommentToken

from . import statefile
from .config import NotYaml, _unmarked, _where


def _new_yaml() -> YAML:
    """The ruamel that reads or writes config.yml, for one call and no other.

    A YAML() keeps the state of the parse or the dump it is in the middle of, and
    two threads in one of them at once break each other's: an IndexError out of the
    scanner, an EmitterError, a file that isn't YAML. So there is no module-level
    one, and the lock below is not what makes this safe: _load, _render and
    _reads_back are each safe with no lock held.
    """
    rt = YAML()
    rt.preserve_quotes = True
    rt.width = 100
    rt.indent(mapping=2, sequence=4, offset=2)
    return rt


# One lock for the process, held for the whole of every call here that reads
# config.yml to decide something or to change it: the load, the change, the read
# back and the write. The web app is threaded (Flask's app.run), so a double-click
# on Save is two read-modify-writes at once. Unlocked, the second loads what the
# first is about to replace and then replaces it with a file that never had the
# first's change in it. Held, the second loads what the first wrote: an identical
# one finds its entry already as posted (update_series_entry, and add_series_entry
# where the caller says repeat_ok) and writes nothing, a different one lands on top.
# Readers take it too (check_editable, get_series_entry, check_settings): what they
# answer is decided from the file, and a save that starts between the question and
# the answer is what they must not see half of. An RLock, so an entry point that one
# day calls another does not wait on itself.
#
# Every page that goes through here waits for a save that is under way (the series add
# and edit forms, Manage shows' Add, every save), so how long a save takes is how long
# they wait. The pages that read with Config.load don't take the lock. A save costs what
# the whole file weighs (all of it is loaded, dumped and read back), and one form could
# add an entry of any weight: 400 KB of seasons held the lock for seven seconds and left
# a file every later Config.load was slow on. The web layer caps what one form can add
# (MAX_FORM_BYTES for the body, MAX_SEASONS for how far a list may grow); it bounds a
# form and not the file, so what is left is that many forms make a heavy file. Nothing
# here caps anything, because the loop's scan writes through the same calls and its
# entries are small by construction.
#
# _lock is one process's. The fetch loop is another process, in another container on
# the same mount, and with manage.auto_source on (it is in the deployment this was
# written for) it appends through add_series_entry and add_source_to_series. Without
# more, a web save and one of those appends could lose each other's update, whichever
# replaced last winning with no message. So each call also holds an flock on the
# directory config.yml is in (_across_processes), and a save and an append wait for each
# other. Manage shows' Add asks Sonarr between its check and its write and holds no
# lock across that wait, so a scan's append in that window can still be the one Add's
# "already in config.yml" check didn't see; Add's write itself is locked like any.
#
# A refusal is never a race's. NotYaml and NotWritable say that config.yml, or what
# would be written to it, isn't YAML, and they are only ever said of the file: what
# reads or replaces it in this process never overlaps another call, each call parses
# with a ruamel of its own, and the loop's writes arrive by os.replace, so a reader
# sees the file before one or after and never in the middle. A message that blamed the
# operator's file for two saves treading on one parser would send them to fix a file
# that was fine.
#
# Across processes, the same calls also hold an flock on the directory the file is in
# (_lock_dir), so the loop's appends and a web save wait for each other instead of
# the later rename winning. Manage shows' Add is still not covered: it asks Sonarr
# between its check and its write, and that wait is not held under a lock.
_lock = threading.RLock()
_depth = 0


def _lock_dir(path: str | Path) -> Path:
    """What _across_processes locks: the directory config.yml is in, which both
    containers mount, and never the file, which os.replace swaps out from under any
    lock taken on it. A directory, not a lock file beside config.yml, so nothing new
    appears in /config and there is no name to plant a link under."""
    return Path(path).absolute().parent


@contextlib.contextmanager
def _across_processes(path):
    """An exclusive flock on _lock_dir(path) for the outermost locked call in this
    process. A nested call already holds it: an flock taken again on a second
    descriptor in one process would wait for itself. Where there is no fcntl (a
    Windows checkout) or the directory can't be opened, the process lock alone is
    what there was before."""
    global _depth
    if _depth or fcntl is None:
        _depth += 1
        try:
            yield
        finally:
            _depth -= 1
        return
    fd = None
    try:
        fd = os.open(_lock_dir(path), os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
        fcntl.flock(fd, fcntl.LOCK_EX)
    except OSError:
        if fd is not None:
            os.close(fd)
        fd = None
    _depth += 1
    try:
        yield
    finally:
        _depth -= 1
        if fd is not None:
            os.close(fd)    # closing the descriptor releases the flock


def _locked(call):
    """`call`, run with _lock held from its first line to its last, and the lock
    directory config.yml (its first argument) is in held across processes."""

    @functools.wraps(call)
    def held(path, *args, **kwargs):
        with _lock, _across_processes(path):
            return call(path, *args, **kwargs)

    return held


# The most sources one series entry can have and still be editable. Three
# because Planet America needs three (iview, the official playlist, and a
# channel search for the strays); one spare on top so another can always be
# added without editing the file by hand.
#
# It lives here, rather than with the form that draws that many rows, because
# the form is not the only thing that decides a series' source count: the scan's
# "Also fetch from X" and auto_source both append through
# add_source_to_series, and a series past this number is one the form refuses
# to save at all (web._too_many_sources). Config.load still reads a longer
# `sources:` and the fetch loop still walks it — an existing file is not
# broken by this — but nothing in here will write the fifth one.
MAX_SOURCES = 4


def _said(exc, text: str | None = None) -> str:
    """A parse error as what went wrong and where, and never as what is on the line.

    config._where for anything with a mark, which is every ruamel error and nearly
    every PyYAML one. The exception is a key written twice, whose ruamel problem
    quotes both values and is said as itself. PyYAML's one without a mark
    (config._unmarked) needs the `text` it was raised over to find a line in; with
    none given, or from anything else, it is the error's kind.
    """
    if getattr(exc, "problem_mark", None) is not None:
        problem = "a key that appears twice" if isinstance(exc, DuplicateKeyError) else None
        return _where(exc, problem)
    if text is not None and isinstance(exc, yaml.YAMLError):
        return _unmarked(exc, text)
    return type(exc).__name__


def _load(path: Path) -> CommentedMap:
    """config.yml as ruamel reads it, or NotYaml saying where it can't.

    Mostly that's a hand edit halfway done, which Config.load refuses too. The
    one it doesn't is a key written twice: PyYAML keeps the second copy without
    a word, so the fetch loop and every page that only reads carry on, and this
    is the only thing that objects. Its DuplicateKeyError quotes both copies of
    the value, and for a block written twice that's the whole block: a second
    `sonarr:` pasted under the example's put its api_key in the web container's
    log, in the traceback of a bare 500, on every save anybody tried.

    So it's said the way Config.load says a parse error, by line and never by
    what's on it (config._where), and as NotYaml, a ValueError, which every
    caller of a write here already reports as the thing it couldn't write.
    `from None`, or a traceback quotes the original anyway.
    """
    if not path.exists():
        return CommentedMap()
    with path.open("r", encoding="utf-8") as f:
        try:
            doc = _new_yaml().load(f)
        except YAMLError as exc:
            raise NotYaml(f"config.yml isn't valid YAML: {_said(exc)}") from None
    return doc if doc is not None else CommentedMap()


@_locked
def check_editable(path: str | Path, adding: bool = False) -> None:
    """NotYaml if every write here would refuse config.yml as it stands, or with
    `adding`, if add_series_entry would.

    For a caller with work to do before it writes. The series form lists each
    source and can probe its videos before it saves (web._save), and it would do
    all of that, and could stop on a playback warning, for a file the write
    is always going to refuse. Manage shows' Add is the one that can't take it
    back: the series is in Sonarr before the write that finds out.

    That is a file ruamel won't load (_load), and one it loads and can't write
    back as YAML, which a load and dump with nothing changed shows (_reads_back).
    An append can come out invalid where the file itself round-trips, and the two
    callers that add a series (the series form's add, Manage shows' Add) say so with
    `adding`: a stand-in entry is appended to what was loaded, through the same
    _append_series the real add goes through, and that is read back too. It has what
    every entry an add makes has, a second key after tvdb_id, and that is the line an
    emitter that joins lines goes wrong on, so it is refused wherever the real one
    would be. An edit isn't asked: nothing that can't be taken back happens before
    update_series_entry writes, and what it swaps in is the form's, which a stand-in
    can't be. That refusal is _dump's, as is any other that a check made before the
    entry is known can't see.

    The two questions are told apart: a file that can't be written back at all is
    refused as it is, and one that only the append refuses says `only_adding`, so
    that the add page can say the edits still work.
    """
    doc = _load(Path(path))
    _reads_back(_render(doc))
    if adding:
        _append_series(doc, {"tvdb_id": 0, "sources": [{"type": "iview", "show": "x"}]})
        _reads_back(_render(doc), adding=True)


def _load_for_writing(path: Path) -> CommentedMap:
    """_load, for a write: a config.yml that isn't there is refused, never
    started afresh.

    Every write in this file is an edit to the config somebody already has.
    Started from nothing, one saved a config.yml holding only what was being
    added — and the fetch loop, which carries on with its last good config
    while config.yml is missing (__main__._reload), then loaded that at its
    next cycle as the real one: Sonarr's default address, every other series
    gone. The scan's auto_source, the one writer with nobody watching, did exactly
    that. A new install starts from config.example.yml, not from a write.

    FileNotFoundError, so the scan's writers report it as the file they couldn't
    write (manage._wire) and carry on.
    """
    if not path.exists():
        raise FileNotFoundError(f"{path} isn't there, so nothing was written to it")
    return _load(path)


def _line_ending(path: Path) -> str:
    """The line ending the file at `path` starts with: "\\r\\n" or "\\n".

    _load reads through universal newlines, so ruamel never sees a CR, and the
    file's own ending has to be found out separately if it is to be written back.
    By the first line's, because that is what a person who made the file with one
    editor and appended to it with another most likely meant it to be: a file with
    both comes back with one, and the same one every save, rather than flipping
    whichever way the last line went. A file with no line ending in it, or none
    there at all, is LF.
    """
    try:
        with path.open("rb") as f:
            return "\r\n" if f.readline().endswith(b"\r\n") else "\n"
    except FileNotFoundError:
        return "\n"


def _render(doc: CommentedMap) -> str:
    """The text ruamel writes for `doc`, with the "\\n" it always uses."""
    out = io.StringIO()
    _new_yaml().dump(doc, out)
    return out.getvalue()


class NotWritable(NotYaml):
    """A write ruamel would leave as text that isn't YAML (_reads_back).

    A NotYaml, so everything that reports one reports this. It comes in three
    pieces: `problem`, what went wrong and where; `layout`, what is known to do it;
    and `way_out`, what ends it. str() is the three as sentences, for a log line or
    a page that has nothing to add. A caller that has something to say about what
    the refusal left undone puts it between the problem and the layout, as its own
    sentence (web._refusal): hung on the end of the way out it reads as the
    consequence of writing the item out.

    The layout is said by kind and never by what is on a line of config.yml. The
    line number in the problem is in the text that would have been written, which for
    an append is not in the file. Tried on every list of up to three items of six
    kinds, with each of nine things on or under the key: taking off what is on the
    key, or the note on the first item, or writing that item over several lines, each
    ends it for every one that came out invalid.

    `only_adding` is check_editable's answer for a file that writes back as it is and
    can't take a series added to it: every edit still saves, and the add page says so.
    """

    layout = ("The layout known to write invalid YAML is a list whose key has a note beside it, or a "
              "comment line or a blank line under it (`sources:  # ...`), and whose first item "
              "is written on one line with a note of its own (`- {...}  # ...`)")
    way_out = ("Take the note, comment or blank line off the key, or the note off that item, "
               "or write that item out over several lines")

    def __init__(self, problem: str, only_adding: bool = False):
        super().__init__(f"{problem}. {self.layout}. {self.way_out}.")
        self.problem = problem
        self.only_adding = only_adding


def _reads_back(text: str, adding: bool = False) -> None:
    """NotWritable unless `text`, the file a write is about to leave, loads through
    both parsers that read config.yml: ruamel, which every write here starts from,
    and PyYAML, which Config.load and so the fetch loop and every page read with.

    ruamel writes text that is not YAML for some hand-annotated files, and a write
    that let it leaves config.yml unloadable: every web save is refused after it
    (_load) and Config.load fails at the fetch loop's next cycle. The scan runs both
    appends with nobody watching: add_source_to_series, a second source for a series
    config.yml already fetches, and add_series_entry, a whole series for one Sonarr
    monitors and config.yml does not fetch yet (manage.wire), so a scan is refused on
    either. The emitter keeps a flag that means
    "the next line follows a `- ` on the same line". A list whose key has anything of
    its own to write before the first item sets it for that item: a note beside the
    key (`sources:  # order`), or a comment line or a blank line between the key and
    the item, with no note beside the key at all. A block item's first key uses it up.
    A one-line `{...}` item has no such key, and with a note of its own it leaves the
    flag set (without one it is cleared), so the next line that has no note before it
    is written on the end of the line above: the second key of a block item
    (`- type: youtube url: https://...`), or the dash of an item that follows a
    block item with no note of its own (`- type: iview   -`, which PyYAML reads as
    a key written twice and quietly keeps the last of, so a source is lost, and ruamel
    refuses). A load and dump does that to such a file with nothing changed, and an
    append does it to one where the flag is still set at the end of the list, so a list
    that is only the one-line item is enough. `series:  # mine` with a one-line series
    first in it is the same list one level up, and the append of a whole series comes
    out wrong there (`- tvdb_id: 3 sources:`). ruamel 0.19 does all of it; those are
    the shapes found, and this asks of the text so that one that wasn't is refused too.

    Both loaders, because each takes text the other won't. ruamel refuses a key
    written twice and PyYAML keeps the second; PyYAML can't build a key that is
    itself a list and ruamel can. The one that fails is said the way _load says a
    parse error, by line and never by what's on it. The line is the one of what would
    have been written, and ruamel re-lays the file out, so it is only near the one in
    the file, and for an append it can be past the end of it: which is why what the
    layout is, and what ends it, is said in the error as well (NotWritable). `adding`
    says the text is the file with a series appended (check_editable), so that when
    it is the append that fails, and not the file, the error says that. `from None`,
    or a traceback quotes the original.
    """
    for load in (_new_yaml().load, yaml.safe_load):
        try:
            load(text)
        except Exception as exc:
            subject = ("config.yml can't take another series in the layout it has" if adding
                       else "config.yml can't be written back in the layout it has")
            raise NotWritable(f"{subject}: it would come out as invalid YAML "
                              f"({_said(exc, text)} of what it would write)", adding) from None


def _tmp_name(path: Path) -> Path:
    """The name of the file `path` is written through: beside it, and no other
    write's (statefile.temp_name says why each part is there). config.yml is written
    by the web container and, with manage.auto_source on, the loop."""
    return statefile.temp_name(path)


def _private(name, flags) -> int:
    """open()'s opener for the temp file: made 0600, whatever the umask says.

    The default is 0666 less the umask, 0644 nearly everywhere, and the whole text of
    config.yml sits in the file under that name for as long as a write takes. A
    config.yml narrowed to 0600 (a pasted sonarr.api_key is why someone would) would
    be readable by anybody on the mount for that long. _dump gives the file what
    config.yml has before it writes a byte. Windows has no bits to give.
    """
    return os.open(name, flags, 0o600)


def _discard(tmp: Path) -> None:
    """Take the temp file away again after a write that failed, and never raise.

    The caller is re-raising what went wrong, and that is the error worth seeing: a
    clean-up that fails in its turn must not stand in for it. Windows will not delete
    a read-only file, and the temp file has config.yml's bits, so with a read-only
    config.yml (which is how somebody stops the UI editing it) every refused save
    would leave one behind under a name of its own. Made writable first, it goes.
    Where it can't be removed at all there is nothing more to try.
    """
    try:
        tmp.unlink(missing_ok=True)
    except PermissionError:
        try:
            tmp.chmod(0o600)
            tmp.unlink(missing_ok=True)
        except OSError:
            pass
    except OSError:
        pass

# What PyYAML makes of a plain scalar that isn't text. YAML 1.1 has more of these than
# the 1.2 ruamel writes: yes, no, on and off in any of their three casings are bools,
# and 1:30 is the int 90 (base 60, for minutes and seconds).
_NOT_TEXT = (int, float, datetime.date, type(None))    # a bool is an int


def _writes_bare(value: str) -> bool:
    """ruamel writes `value` as a plain scalar, with nothing round it."""
    out = io.StringIO()
    _new_yaml().dump({"k": value}, out)
    return out.getvalue() == f"k: {value}\n"


def _as_text(node):
    """`node`, the entry a form or a scan built, with each string in it that
    PyYAML would read as something else written in double quotes.

    Config.load reads config.yml with PyYAML and every writer here writes it with
    ruamel, and the two disagree about a few words: a title_strip or an address of
    `yes` is written bare, comes back from PyYAML as True, and Config.load refuses
    the whole file for it (config.SOURCE_OPTIONS). Only what the two disagree about
    is quoted, and a string ruamel already quotes (`'2024'`, `'true'`, `'5001'`) or
    writes as it is (`Foo -`) is left to it, so a save that sets nothing of the kind
    writes what ruamel would. Keys are the form's and the scan's own, and are left as
    they are.
    """
    if isinstance(node, str):
        if _writes_bare(node):
            try:
                loaded = yaml.safe_load(node)
            except Exception:
                return node    # a backstop: no plain scalar tried raises here, and _reads_as_text asks anyway
            if isinstance(loaded, _NOT_TEXT):
                return DoubleQuotedScalarString(node)
        return node
    if type(node) is dict:
        return {key: _as_text(value) for key, value in node.items()}
    if type(node) is list:
        return [_as_text(value) for value in node]
    return node


def _field(path: tuple) -> str:
    """Where in an entry `path` is, as an operator would say it: "the note",
    "source 2's title_strip"."""
    if len(path) == 3 and path[0] == "sources":
        return f"source {path[1] + 1}'s {path[2]}"
    return "the " + " ".join(str(part) for part in path)


def _reads_as_text(node) -> None:
    """ValueError, naming the field, unless every string in `node` is read back by
    PyYAML as a string once it has been written.

    _as_text decides what to quote from what PyYAML makes of each value on its own,
    and this asks of what ruamel writes, so that a shape _as_text missed is refused
    and never written into a config.yml that then loads as something else. Said by
    field and by kind, never by value: it goes onto a page and into the log. The
    entry is written on its own, because asking of the whole file would cost a
    second parse of it on every save.
    """
    out = io.StringIO()
    _new_yaml().dump({"entry": node}, out)
    loaded = yaml.safe_load(out.getvalue())
    if not isinstance(loaded, dict) or "entry" not in loaded:
        return    # not a reading of it at all; _reads_back is what refuses text it can't read
    _compare(node, loaded["entry"], ())


def _compare(wrote, read, path: tuple) -> None:
    if isinstance(wrote, str):
        if not isinstance(read, str):
            kind = ("a yes or no" if isinstance(read, bool) else
                    "a number" if isinstance(read, (int, float)) else "something that isn't text")
            raise ValueError(f"{_field(path)} would be read as {kind} and not as text, so "
                             f"nothing was written. Put something else in it")
    elif isinstance(wrote, dict) and isinstance(read, dict):
        for key, value in wrote.items():
            if key in read:
                _compare(value, read[key], path + (key,))
    elif isinstance(wrote, list) and isinstance(read, list):
        for i, value in enumerate(wrote[:len(read)]):
            _compare(value, read[i], path + (i,))



def _dump(path: Path, doc: CommentedMap) -> None:
    """Write beside the real file, then os.replace — same pattern as
    cataloguecache.py/probecache.py, so a crash mid-write leaves the old
    config.yml intact instead of a half-written one nothing can load.

    Nothing is touched until the text has been read back (_reads_back): a write
    that would leave config.yml unloadable raises NotWritable first, with the file as
    it was, not even a .tmp beside it. A write that fails after that takes its .tmp
    with it. A crash after the file is made and before the replace is the one way a
    config.yml.<pid>.<thread>.<hex>.tmp stays, and nothing sweeps it or reads it.
    """
    text = _render(doc)
    _reads_back(text)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = _tmp_name(path)
    # Written with the line ending the file already had, and by hand. ruamel emits
    # "\n" and only "\n", and there are two ways to get that wrong. Text mode on
    # Windows turns every one into "\r\n": one checkbox saved from a Windows
    # checkout would rewrite the line endings of the whole LF file, and the one line
    # that really changed would be invisible in the diff. The container is Linux and
    # never does this, so only a Windows checkout shows it. And newline="", which is
    # what stops that, writes them as LF whatever the file had, so a CRLF file
    # (edited on Windows and copied to the box) would change every line ending it
    # had for one edited entry, the same whole-file diff the other way round. So it is
    # newline="" for the write and the translation is done here. That is safe
    # because every "\n" in what
    # ruamel emits is a line break of the document, the ones inside a block or a
    # folded scalar included, and reads back as one through universal newlines. No
    # value brings a CR of its own to stand in front of the one this adds: what was
    # loaded came through universal newlines and has none, and one in a string the
    # form posted is written as an escape.
    ending = _line_ending(path)
    # "x", so a name that is already taken is a FileExistsError and not somebody
    # else's file written through. It is opened outside the try below for the same
    # reason: what is removed on a failure is only ever what this call made. Not
    # Path.open, which takes no opener, and the opener is what makes the file 0600.
    handle = open(tmp, "x", encoding="utf-8", newline="", opener=_private)
    try:
        with handle as f:
            # os.replace puts this file where config.yml was, so a save would change
            # who can read what the loop and the web container share unless it has
            # the bits of the file it replaces. Given before the first byte is
            # written, so the text is never on disk under bits looser than its own.
            try:
                shutil.copymode(path, tmp)
            except FileNotFoundError:
                pass    # config.yml went just now: there are no bits to keep
            f.write(text if ending == "\n" else text.replace("\n", ending))
            # On disk before the rename is. A filesystem can journal the rename ahead of
            # the data, and a power cut between the two leaves config.yml the right name
            # for an empty or a short file, which Config.load refuses as "cut short" and
            # so the loop won't start. The state files tolerate losing a write; this is
            # the one file somebody wrote by hand, and saves are rare enough that the
            # wait costs nothing.
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    except BaseException:
        _discard(tmp)
        raise


def _index_of(doc: CommentedMap, tvdb_id: int) -> int | None:
    for i, existing in enumerate(doc.get("series") or []):
        if int(existing.get("tvdb_id", -1)) == tvdb_id:
            return i
    return None


def _own_keys(mapping: CommentedMap) -> list:
    """The keys a mapping writes for itself, in the order it writes them.

    Not `list(mapping)`, which also yields whatever a `<<:` merged in — those
    come from the anchor and are never emitted here, so a comment hung above one
    is a comment thrown away.
    """
    return [key for key, _ in mapping.non_merged_items()]


def _hang_above(holder: CommentedMap | CommentedSeq, key: str | int, tokens: list) -> None:
    """Put comment lines directly above `key` (or the item at index `key`, in a
    sequence), ahead of anything already there.

    ruamel keeps the lines above a key in a list of their own, separately from the
    ones below it — and the below list is shared with the key's own end-of-line
    comment, which is what makes it the wrong slot to move somebody else's prose
    into. Every caller here moves lines that are not the key's, so all use this.
    """
    slot = holder.ca.items.setdefault(key, [None, None, None, None])
    if slot[1] is None:
        slot[1] = []
    slot[1][:0] = tokens


def _is_flow(node) -> bool:
    """Whether `node` is written on one line, as `{...}` or `[...]`."""
    flow = getattr(node, "fa", None)
    return flow is not None and flow.flow_style() is True


def _last_of(node):
    """The key a mapping writes last, or the index a sequence does; None when it
    writes nothing (an empty one, or a mapping that is nothing but a merge)."""
    if isinstance(node, CommentedMap):
        own = _own_keys(node)
        return own[-1] if own else None
    if isinstance(node, CommentedSeq):
        return len(node) - 1 if len(node) else None
    return None


def _anchored(node) -> bool:
    """Whether `node` carries an anchor (`&s`): it is written once, where the
    anchor is, and every other place it turns up is an alias (`*s`) that loads as
    the very same object."""
    anchor = getattr(node, "anchor", None)
    return anchor is not None and anchor.value is not None


def _site(doc: CommentedMap, node):
    """Where `node` is first written, as the (chain, path) that _next_home takes:
    `chain[i]` holds `path[i]`, from the document down, and the last of them holds
    the node. None where the document doesn't hold it.

    First, because that is where an anchor is. ruamel writes `&s` at the first
    place an object occurs and `*s` at the rest, and once loaded they are the same
    object, so the node can't say which of them it was reached by. Walked in the
    order the file is written. Asked only of a node that may be shared or is about
    to be appended to, which is rare enough that a walk of the document is not a
    cost worth a cache.
    """
    seen = set()

    def walk(container, chain, path):
        if id(container) in seen:
            return None
        seen.add(id(container))
        pairs = ([(k, container[k]) for k in _own_keys(container)]
                 if isinstance(container, CommentedMap) else enumerate(container))
        for k, child in pairs:
            if child is node:
                return chain + [container], path + [k]
            if isinstance(child, (CommentedMap, CommentedSeq)):
                found = walk(child, chain + [container], path + [k])
                if found is not None:
                    return found
        return None

    return walk(doc, [], [])


def _defines(doc: CommentedMap, holder, key) -> bool:
    """Whether `holder[key]` is the place its node is written, and not an alias of
    a node written earlier."""
    site = _site(doc, holder[key])
    return site is not None and site[0][-1] is holder and site[1][-1] == key


# The three places the lines after something are found in, as the first item of
# each cell _tail_cells makes: a token with an end-of-line note in front of them, a
# token that is nothing but them, and a whole block collection's list of them.
_EOL, _LINES, _END = "eol", "lines", "end"


def _inside_cells(doc: CommentedMap, node) -> list:
    """The cells for the lines after a block collection's last item, as the last
    item's own and then the collection's `ca.end`, which is written after them."""
    last = _last_of(node)
    if last is None:
        return []
    cells = _tail_cells(doc, node, last)
    if node.ca.end:
        cells.append((_END, node, None))
    return cells


def _tail_cells(doc: CommentedMap, holder, key) -> list:
    """Where ruamel filed the comment lines that follow `holder[key]`, as cells
    of (kind, owner, at) in the order they are written, or none where there are
    none.

    Which place they land in depends on the last thing written before them, and
    there are four of those:

    A block collection holds nothing after itself. They are filed under its last
    key or item, and that under its own, all the way down: which is why replacing
    or removing a provider or a series took the next thing's comments with it, when
    nothing of that thing's was anywhere near the one being thrown away.

    A scalar has them in its own token, after its end-of-line note: at [2] on a
    mapping's key and at [0] on a sequence's item.

    A block scalar (`|`, `>`) has no end-of-line note after its last line, because
    that line is text, so its token is nothing but the lines: there is no first
    line in it to skip. It has a note in its header, which is a list of its own at
    [3] and is the scalar's.

    A flow collection, an empty item (`-`) and a null value hold none, and give
    them up in one of two places. With an end-of-line note they share its token,
    on the key or item that holds them, which is a scalar's case. Without one
    ruamel files them on the `ca.end` of the block collection they end, which is
    inside whatever is being replaced. Looking in only one of the two misses the
    other, and a test that writes only the note can not tell.

    An anchored node that is reached by an alias is somebody else's: the lines
    under the anchor's own definition are filed on it, and are not after this
    place. It is treated as the scalar it looks like here, and its comments are
    left with the anchor.
    """
    value = holder[key]
    if (isinstance(value, (CommentedMap, CommentedSeq)) and not _is_flow(value)
            and _last_of(value) is not None
            and not (_anchored(value) and not _defines(doc, holder, key))):
        return _inside_cells(doc, value)
    slot = holder.ca.items.get(key)
    at = 0 if isinstance(holder, CommentedSeq) else 2
    if slot is None or len(slot) <= at or slot[at] is None:
        return []
    kind = _LINES if isinstance(value, (LiteralScalarString, FoldedScalarString)) else _EOL
    return [(kind, slot, at)]


def _line_text(token) -> str:
    """One token's lines as text, indented as they were written.

    The first line of a token that starts at a `#` has lost its indentation to
    the column the token records: the lines after it have kept theirs. One that
    starts with a newline is a blank line, and gets none, which is the emitter's
    own rule for writing it back.
    """
    text = token.value
    return text if text.startswith("\n") else " " * token.start_mark.column + text


def _take_cells(cells: list) -> str:
    """The lines in `cells` (see _tail_cells), as text, and taken off where they
    were hanging.

    The lines are the whole of a block scalar's token and of a `ca.end` list, and
    everything after the first line of any other, which is the end-of-line note on
    the last line before them. That stays where it is, with the key it was written
    after. Blank lines are among them, which is why a paragraph handed on with
    these keeps the space above it.
    """
    lines = ""
    for kind, owner, at in cells:
        if kind == _END:
            lines += "".join(_line_text(token) for token in owner.ca.end)
            owner.ca.end = []
        elif kind == _LINES:
            lines += _line_text(owner[at])
            owner[at] = None
        else:
            head, _, below = owner[at].value.partition("\n")
            lines += below
            if below:
                owner[at].value = head + "\n"
    return lines


def _take_lines_below(doc: CommentedMap, holder, key) -> str:
    """The comment lines after `holder[key]`'s last line, somebody else's, taken
    off where they were hanging: see _tail_cells for where that is.

    For a caller about to throw the node away, which is going to hand them on
    (_hand_on). They come off rather than being copied because a node that is
    anchored elsewhere outlives the swap, and would write them again wherever it
    is still used.
    """
    return _take_cells(_tail_cells(doc, holder, key))


def _take_lines_inside(doc: CommentedMap, node) -> str:
    """The comment lines after a list's last item, taken off for a caller that
    is about to add an item: whatever is hung on the last one is written before the
    next, so an item appended under it went in below the next series' comment or
    the paragraph after series:. The paragraph read as though it were about the
    entry just added, and the next series' comment ended up inside the entry above
    it. They are handed on once the item is in.

    A list written on one line has none to take, whichever way it is asked: what
    follows it is filed on the key that holds it, outside the bracket.
    """
    return _take_cells(_inside_cells(doc, node))


def _following(holder, key):
    """The key `holder` writes after `key`, or the index it does; None when
    `key` is its last, or is one it doesn't write itself.

    A key needn't be one of its parent's own keys: a `<<:` merges a whole block
    in, and then it is emitted inside the anchor rather than where it is looked
    up, with nothing at that level standing after it to hang lines above. So no
    next key, the same as running off the end — and not `.index` raising
    `'sonarr' is not in list`, which the form renders at the operator as the
    reason their address wouldn't clear.
    """
    if isinstance(holder, CommentedSeq):
        return key + 1 if key + 1 < len(holder) else None
    own = _own_keys(holder)
    if key not in own:
        return None
    after = own[own.index(key) + 1:]
    return after[0] if after else None


def _next_home(chain: list, path: list):
    """The (holder, key) that is written next after `chain[-1][path[-1]]`, going
    up a level at a time until something follows; None where nothing does and
    what follows is the end of the document.

    `chain[i]` holds `path[i]`, from the document down, so that a caller that
    means to remove the last one can ask before it does.
    """
    for depth in range(len(chain) - 1, -1, -1):
        following = _following(chain[depth], path[depth])
        if following is not None:
            return chain[depth], following
    return None


def _hand_on(doc: CommentedMap, home, tokens: list) -> None:
    """Hang comment lines above `home`, a (holder, key) from _next_home, or at
    the end of the document where that is None.

    That is where they were: the lines that follow a thing are the ones above the
    next. Nothing following anywhere means what was removed or replaced was the
    last thing in the file, or it was merged in above and has no place at the root
    at all; either way these are end-of-document lines. ruamel only writes ca.end
    off a document that has a comment list of its own, and one with nothing
    written above its first key hasn't got one.
    """
    if not tokens:
        return
    if home is not None:
        _hang_above(home[0], home[1], tokens)
        return
    if doc.ca.comment is None:
        doc.ca.comment = [None, None]
    doc.ca.end = tokens + list(doc.ca.end)


def _tokens(text: str) -> list:
    """`text` as the one token _hand_on hangs, or none for an empty one."""
    return [CommentToken(text, CommentMark(0))] if text else []


def _assign(doc: CommentedMap, path: list, value) -> None:
    """Set the key or item at `path` (keys from the root down) to `value`, leaving
    every comment line after the old one where the owner wrote it.

    A scalar over a scalar is a plain assignment, and right: the key keeps its own
    token, end-of-line note and lines after it together. Anything else swaps a
    node, and the lines after the old one are not where the swap can leave them.
    Hung inside a block or a list they go with it, which is how a provider save
    would lose the paragraph after `providers:`; hung on a scalar key they stay,
    and the block written over it goes in below them. So they come off first and
    go above whatever comes next, as update_series_entry does: see _tail_cells
    for where they are.
    """
    chain = [doc]
    for key in path[:-1]:
        chain.append(chain[-1][key])
    holder, key = chain[-1], path[-1]
    if not isinstance(holder[key], (dict, list)) and not isinstance(value, (dict, list)):
        holder[key] = value
        return
    home = _next_home(chain, path)
    below = _take_lines_below(doc, holder, key)
    holder[key] = value
    _hand_on(doc, home, _tokens(below))


def _drop_at(doc: CommentedMap, path: list) -> None:
    """Remove the key at `path` (keys from the root down), leaving every comment
    line that isn't its own where the owner wrote it.

    ruamel hangs every comment line that follows a key off that key, in the same
    token as the key's own end-of-line comment: the blank line after it and the
    next top-level key's whole documentation paragraph included. So a plain `del`
    on a key in the middle of a hand-annotated file throws away four lines of
    somebody else's prose for every one of its own, and says nothing about it.
    Uncomment config.example.yml's `# web_url:` line and that is exactly the
    shape you get — the paragraph warning about the two staging directories
    hanging off the one key a form can clear.

    So the lines below go back above whatever comes next in the emission order:
    the next key in the same block, else the next key after the enclosing block
    at each level up, else the end of the document. That is where they already
    were, so the file reads as it did minus the lines that were asked for.

    Lines hung above the key by an earlier removal, and a comment on a removed
    block's own first line, go the same way. Neither is provably the removed
    key's — the first line under `providers:` is as likely to be about the
    whole block as about the provider that happens to come first — and a
    comment that ends up above the wrong key can be moved by whoever wrote it,
    whereas one that has been deleted can't be got back.
    """
    chain = [doc]
    for key in path[:-1]:
        chain.append(chain[-1][key])
    block, name = chain[-1], path[-1]
    # asked before the removal, while the key is still there to be found
    home = _next_home(chain, path)

    moved = []
    slot = block.ca.items.get(name)
    if slot is not None and slot[1]:
        moved.extend(slot[1])
    if slot is not None and len(slot) > 3 and slot[3]:
        moved.extend(slot[3])
    moved.extend(_tokens(_take_lines_below(doc, block, name)))
    block.ca.items.pop(name, None)
    del block[name]
    _hand_on(doc, home, moved)


def _drop_key(doc: CommentedMap, parent: str, name: str) -> None:
    """Remove `doc[parent][name]` without the comment lines under it: _drop_at
    for the one depth the Sonarr address lives at."""
    _drop_at(doc, [parent, name])


def _insert_first(doc: CommentedMap, block_name: str, block: CommentedMap,
                  key: str, value) -> None:
    """Put `key` at the top of `block`, keeping the block's own first line with
    the key it was written for.

    First rather than appended because ruamel attaches the comment lines
    *following* a key to that key — so a key appended to the end of a block
    lands under the paragraph documenting the setting above it, reading as
    though it belonged to it. See update_sonarr_web_url, where this was learnt.

    The other end isn't free either: whatever is written on the block's own
    first line is ruamel's for the block, and slipping a key in front of it
    files the new key under it just as surely. So the comment moves down with
    the key it belongs to rather than the key going in below it.
    """
    leading = doc.ca.items.get(block_name)
    above = list(leading[3]) if leading is not None and leading[3] else []
    displaced = next(iter(_own_keys(block)), None)
    block.insert(0, key, value)
    if above and displaced is not None:
        leading[3].clear()
        _hang_above(block, displaced, above)


def _usable_block(doc: CommentedMap, block: str | None):
    """`doc[block]` as a mapping, None where the file hasn't got it — or
    ValueError where it holds something that isn't a block.

    Config.load refuses this shape by name too (config._block), so the page
    drawing the form is already a refusal and this is the hand edit that landed
    between opening it and saving. Without the guard the write reached
    holder[key] as a TypeError and a bare 500.
    """
    if block is None:
        return doc
    holder = doc.get(block)
    if holder is not None and not isinstance(holder, dict):
        raise ValueError(f"config.yml: {block}: has to be a block of settings, each "
                         f"indented under it, as in config.example.yml")
    return holder


@_locked
def check_settings(path: str | Path, block: str | None) -> None:
    """ValueError if a write to `block` would be refused — asked before writing.

    For a caller with two writes behind one button (web.save_check_settings).
    Written in order, the first landed and the second raised, so the page said
    the save was refused while half of it had already happened. The same
    instinct as check_editable: everything that can be refused, refused before
    anything is written.
    """
    _usable_block(_load_for_writing(Path(path)), block)


@_locked
def update_settings(path: str | Path, block: str | None, values: dict,
                    defaults: dict | None = None) -> None:
    """Set several settings at once, in one block of config.yml or at its root.

    What the Settings page writes for everything that isn't a provider: the
    `manage:` block behind Manage shows, `notify:`, and the root-level flags.
    Every one of those is a single scalar somebody ticked or typed, which is
    what makes one function enough — and why this removes no key. Compare
    update_provider, which removes the keys its form left out, because that form
    submits the whole block.

    A key already in the file is set in place, so a second save moves nothing.
    A key that isn't there is only written when the value differs from
    `defaults`: config.yml is live shared state that a person annotated by
    hand, and `auto_source: false` added to it by a form nobody changed would be
    a line saying what the absence of the line already said. Which also means a
    save that changes nothing writes nothing at all — the file's mtime is what
    the fetch loop's own reload logging reads, and a form submission is not an
    edit.

    An explicit `false` for a setting whose default is true is a real statement
    and is written, which is the whole reason `defaults` is compared against
    rather than falsiness.
    """
    path = Path(path)
    doc = _load_for_writing(path)

    holder = _usable_block(doc, block)
    fresh = block is not None and holder is None
    if fresh:
        holder = CommentedMap()

    changed = False
    for key, value in values.items():
        if key in _own_keys(holder):
            if holder[key] != value:
                _assign(doc, ([] if block is None else [block]) + [key], value)
                changed = True
            continue
        if defaults is not None and key in defaults and defaults[key] == value:
            continue  # the file says nothing and the default already says this
        changed = True
        if block is None or fresh:
            # At the root, appended: a new top-level key goes after the last
            # block's trailing prose, which is where the end of the file is. A
            # block being created has no comments of its own to disturb yet.
            holder[key] = value
        else:
            _insert_first(doc, block, holder, key, value)

    if not changed:
        return
    if fresh:
        # ...and a block invented for nothing is never written: see above
        doc[block] = holder
    _dump(path, doc)


def _shared(node) -> bool:
    """Whether editing `node` in place would edit more than the one key it
    was found under: it's anchored (`&slow`), so an alias (`*slow`) or a
    merge (`<<: *slow`) elsewhere may be this very node, or it merges keys
    in itself, which live in the anchor it merges and can't be removed from
    here. Edited key by key, saving youtube's max_per_run changed iview's
    too when iview was `*slow`, and a max_per_run cleared on the form stayed
    in force from the anchor while the page said saved. Either way the one
    faithful write is what assigning did before _set_block: a new node in
    its place, which no alias shares and which says only what it's given.
    The comments inside it go, which is the lesser loss, unless another place
    still aliases the anchor: the old node is written there, comments and all.
    The lines after it are not its own, and _assign hands them on."""
    if not isinstance(node, CommentedMap):
        return False
    return node.anchor.value is not None or bool(getattr(node, merge_attrib, None))


def _set_block(doc: CommentedMap, path: list, block: CommentedMap, settings: dict) -> bool:
    """Make `block` (found at `path`) say exactly `settings`, key by key, in place.

    The same outcome as assigning `settings` over it and none of the damage.
    Assignment swapped the node for a plain dict, and every comment ruamel had
    hung inside it went with the old one: the owner's end-of-line notes, the
    line above the next provider, and — for the last block under `providers:` —
    the next top-level key's whole documentation paragraph, because ruamel files
    that under the deepest last key of whatever comes before it.

    A key `settings` leaves out is removed, which is still the contract: the form
    submits the whole block, so an absent key was cleared on purpose. A key
    already there is set where it is, so its comments stay beside it, and a new
    key goes first rather than appended under the paragraph that follows — see
    _insert_first. A block below it that's anchored or merges keys in is
    replaced whole rather than edited: see _shared. So is a list, and so is a
    block or a list that becomes another kind of value, and the comments
    inside each go with the old node. Returns whether anything changed, so an
    unchanged save can write nothing.
    """
    changed = False
    for key in [k for k in _own_keys(block) if k not in settings]:
        _drop_at(doc, path + [key])
        changed = True
    fresh = []
    for key, value in settings.items():
        if key not in _own_keys(block):
            fresh.append((key, value))
            continue
        current = block[key]
        if _shared(current):
            # a `yt_dlp: *opts` or `yt_dlp: {<<: *opts}`: see _shared
            if current != value:
                _assign(doc, path + [key], value)
                changed = True
        elif isinstance(value, dict) and isinstance(current, CommentedMap):
            changed |= _set_block(doc, path + [key], current, value)
        elif isinstance(current, CommentedMap):
            # a block becoming a scalar: its comments go the way a removal's do
            _drop_at(doc, path + [key])
            fresh.append((key, value))
        elif current != value:
            _assign(doc, path + [key], value)
            changed = True
    parent = doc
    for key in path[:-1]:
        parent = parent[key]
    # reversed, because each one goes in first: this way round they end up in
    # the order the form gave them
    for key, value in reversed(fresh):
        _insert_first(parent, path[-1], block, key, value)
        changed = True
    return changed


@_locked
def update_provider(path: str | Path, name: str, settings: dict) -> None:
    """Make one `providers:` block say `settings`, leaving the rest of the file
    alone — the comments in and around that block included.

    The settings form submits the whole block every time, so a key it left out
    was cleared on purpose and is removed. That much is update_series_entry's
    contract too, but this one edits the block key by key rather than replacing
    it: see _set_block for the three kinds of comment replacing it threw away.
    Except where the block is anchored or merges keys in, which is replaced
    after all, and one merged into `providers:` from elsewhere, which gets
    an override of its own: see _shared for what editing those in place did.
    A list is replaced whole too, there being no key in it to edit. What is
    written inside anything replaced goes, the notes on the keys that did
    not change included: the module docstring says which those are.

    An empty `settings` removes the block entirely rather than leaving
    `youtube: {}` behind — a provider with no settings is the absence of a
    block, and writing an empty one would be writing down that somebody visited
    a form. The same goes for `providers:` once its last block goes. A save that
    changes nothing writes nothing, as update_settings does and for its reason:
    config.yml is live shared state, and a form submission is not an edit.
    """
    path = Path(path)
    doc = _load_for_writing(path)

    providers = _usable_block(doc, "providers")
    block = providers.get(name) if providers is not None else None
    if block is not None and not isinstance(block, dict):
        # Config.load refuses this by name (config._block), so this is the hand
        # edit that landed between drawing the form and saving it
        raise ValueError(f"config.yml: providers.{name}: has to be a block of settings, "
                         f"each indented under it (max_per_run:, gap_minutes:, "
                         f"max_concurrent:, yt_dlp:)")

    if not settings:
        if block is None:
            return
        _drop_at(doc, ["providers", name])
        if not _own_keys(providers):
            _drop_at(doc, ["providers"])
        _dump(path, doc)
        return

    # yt_dlp.format and player_client are free text off the Settings form: a `yes`
    # written bare comes back from Config.load as True, and it refuses the whole file
    # at start, with no page left to fix it from (see _as_text)
    settings = _as_text(settings)
    _reads_as_text(settings)

    if providers is None:
        # `providers:` with nothing under it comes through here as well as one
        # that's absent, and assigning to the key it already has keeps its place.
        # A new top-level key is appended, as update_settings appends one: the
        # end of the file is the one place nobody's paragraph is hanging.
        doc["providers"] = CommentedMap([(name, settings)])
    elif block is None or name not in _own_keys(providers):
        # One that's only merged in (`providers: {<<: *p}`) is the anchor's:
        # edited in place, the save would rewrite p, and everything else that
        # merges p with it. An override of its own is what's being asked for.
        if block == settings:
            return
        _insert_first(doc, "providers", providers, name, settings)
    elif _shared(block):
        # see _shared
        if block == settings:
            return
        _assign(doc, ["providers", name], settings)
    elif not _set_block(doc, ["providers", name], block, settings):
        return
    _dump(path, doc)


@_locked
def update_split_series(path: str | Path, tvdb_id: int, settings: dict) -> None:
    """Make `split.series.<tvdb_id>` say `settings`, leaving the rest of the file alone: the
    Episode splitter page's rule form for one series, and its "Leave this one out".

    update_provider's contract one level down. The form submits the series' whole entry, so a
    key it left out was cleared on purpose and is removed; a key already there is set in place,
    comments and all (_set_block); an entry anchored or merging keys in is replaced whole
    (_shared). An empty `settings` removes the entry: a series with no rule is cut by `middle`,
    which is the absence of an entry. A save that changes nothing writes nothing.

    The key is the TVDB id as a number, which is what Config.load reads back. One a hand edit
    wrote in quotes is found and edited where it is, rather than given a twin that the loader
    refuses as the same series twice. `series: {}`, as config.example.yml ships it, takes its
    first entry as a block: ruamel gives an empty `{}` no style of its own. One written by hand on
    one line with entries in it keeps that style.
    """
    path = Path(path)
    doc = _load_for_writing(path)

    split = _usable_block(doc, "split")
    series = split.get("series") if split is not None else None
    if series is not None and not isinstance(series, dict):
        raise ValueError("config.yml: split.series: has to be a block of settings, one per TVDB "
                         "id, as in config.example.yml")
    key = None
    if series is not None:
        key = next((k for k in _own_keys(series) if str(k) == str(tvdb_id)), None)
    block = series.get(key) if key is not None else None
    if block is not None and not isinstance(block, dict):
        raise ValueError(f"config.yml: split.series.{tvdb_id}: has to be a block of settings "
                         "(rule:, at:, ...)")

    if not settings:
        if key is None:
            return
        _drop_at(doc, ["split", "series", key])
        _dump(path, doc)
        return

    if split is None:
        doc["split"] = CommentedMap([("series", CommentedMap([(tvdb_id, settings)]))])
    elif series is None:
        _insert_first(doc, "split", split, "series", CommentedMap([(tvdb_id, settings)]))
    elif key is None:
        _insert_first(split, "series", series, tvdb_id, settings)
    elif _shared(block):
        if block == settings:
            return
        _assign(doc, ["split", "series", key], settings)
    elif not _set_block(doc, ["split", "series", key], block, settings):
        return
    _dump(path, doc)


@_locked
def update_sonarr_web_url(path: str | Path, web_url: str) -> None:
    """Set or clear `sonarr.web_url`, touching nothing else under `sonarr:`.

    One key and nothing else under `sonarr:`, because of what it shares the
    block with. `url:` is the address the fetch
    loop asks, and in config.example.yml the paragraph documenting both keys is
    attached to it — so clearing removes `web_url` and stops, and an emptied
    `sonarr:` stays. That is the deliberate difference from update_provider,
    which deletes an emptied `providers:`: that block exists only to hold
    provider blocks, whereas `sonarr:` with nothing under it is the defaults
    (config._block) and not the record of somebody visiting a form. An empty one
    round-trips as `sonarr: {}`, which is ruamel's spelling for it and loads the
    same.

    A new key goes first, directly under `sonarr:`, rather than being appended.
    ruamel attaches the comment lines following a block to that block's last
    key — the *next* top-level key's own comment included — so appending filed
    `web_url` below the paragraph documenting `staging_dir:`, reading as though
    it belonged to it. The costs of going first instead are that `url:` moves
    down a line and that the paragraph documenting web_url ends up under the live
    key instead of above it. Both are cosmetic, and both beat a key filed under
    another setting's documentation.

    Neither end of the block is free, though. A comment on the block's *first*
    line is ruamel's for the block itself rather than anything attached to
    `url:`, so slipping a key in front of that comment files the new key under it
    just as surely — and the line most likely to be written there is the one
    saying `url:` is the container's address and not the browser's, which is the
    worst sentence in the file to hang off this key. Both directions are handled
    by moving the comment rather than the key: see _drop_key and _hang_above.

    An address long enough to push the line past ruamel's width is written
    folded onto a continuation line. That parses back to the same string, and
    can only do so because an address has no space in it to fold on — see
    config.web_url's character allow-list, which is what guarantees that.
    """
    path = Path(path)
    doc = _load_for_writing(path)

    block = doc.get("sonarr")
    if block is not None and not isinstance(block, dict):
        # Config.load refuses this by name too (config._block), so the page that
        # draws the form is already a refusal and this is the hand edit that
        # lands between opening the form and saving it. Without the guard that
        # save reached block["web_url"] as a TypeError and a bare 500.
        raise ValueError("config.yml: sonarr: has to be a block of settings, each indented "
                         "under it (url:) as in config.example.yml")

    if not web_url:
        if isinstance(block, dict) and "web_url" in block:
            _drop_key(doc, "sonarr", "web_url")
            _dump(path, doc)
        # ...and nothing to remove writes nothing. config.yml is live shared
        # state, so it isn't rewritten to record that a form was submitted.
        return

    if block is None:
        # `sonarr:` with nothing under it comes through here as well as one
        # that's absent, and assigning to the key it already has keeps its place
        doc["sonarr"] = block = CommentedMap()
    if "web_url" in block:
        _assign(doc, ["sonarr", "web_url"], web_url)    # in place, so a second save moves nothing
    else:
        _insert_first(doc, "sonarr", block, "web_url", web_url)
    _dump(path, doc)


@_locked
def get_series_entry(path: str | Path, tvdb_id: int) -> dict | None:
    """One series entry as it currently stands, for prefilling an edit form.

    Returns the ruamel node rather than a plain dict on purpose — it reads like
    a dict, and the caller only ever reads from it. Anything that writes goes
    through update_series_entry so the comment-preserving path is the only path.
    """
    doc = _load(Path(path))
    index = _index_of(doc, int(tvdb_id))
    return None if index is None else doc["series"][index]


@_locked
def update_series_entry(path: str | Path, tvdb_id: int, entry: dict) -> None:
    """Replace one series entry in place, leaving the rest of the file alone.

    Replaces rather than merges: the edit form submits the whole entry every
    time, so a key the form left out was removed on purpose (clearing
    min_duration back to "work it out" is a real thing somebody wants to do,
    and a merge could never express it).

    The cost of replacing is that comments written *inside* this one entry go
    with it — its end-of-line notes and the lines between its keys, which
    ruamel attaches to the node being swapped out — and that it is written in
    block style, whatever it was. A `note:` is the supported way to say
    something about a series that lasts. An entry the form changed nothing in
    is not written at all, so opening the edit page and pressing Save costs
    those comments nothing either, and neither does the file's mtime move.

    Every comment that isn't the entry's, and that ruamel keeps to begin with (the
    module docstring has the few it doesn't), is left where it was: the lines above
    it, and the lines after it. ruamel files those under the entry's deepest
    last key — the blank line and comment above the next series, or the
    paragraph after `series:` that documents the next top-level key — so
    assigning over the entry deletes them with it: saving the first of two
    series would lose the second's comment, and saving the last the paragraph
    after the list. They are handed on to whatever comes next: see _hand_on.
    The rest of the file's layout is ruamel's: see the module
    docstring for what a save changes there.
    """
    path = Path(path)
    doc = _load_for_writing(path)
    index = _index_of(doc, int(tvdb_id))
    if index is None:
        raise ValueError(f"tvdb_id {tvdb_id} is not in config.yml")
    if int(entry["tvdb_id"]) != int(tvdb_id):
        # renumbering an entry is how you end up with two series pointing at
        # one Sonarr show, or none pointing at this one
        raise ValueError("an edit cannot change which series the entry is for")
    series = doc["series"]
    if series[index] == entry:
        return    # config.yml is live shared state: a form submission is not an edit
    entry = _as_text(entry)
    _reads_as_text(entry)
    _assign(doc, ["series", index], entry)
    # A flow entry, `- {tvdb_id: 1, ...}`, keeps its own end-of-line note in a token
    # on the sequence item rather than in the entry, and the lines after it are in
    # that token too (they have been taken off). Left where it is, the note is
    # written after the new entry's dash, and it is the old entry's.
    slot = series.ca.items.get(index)
    if slot is not None:
        slot[0] = None
    _dump(path, doc)


@_locked
def add_source_to_series(path: str | Path, tvdb_id: int, source: dict) -> None:
    """Append one source to a series entry that is already there.

    The gentlest of the three writes in this file: it appends to a list inside
    one entry rather than swapping the entry out, so even the comments written
    *inside* that entry survive — which update_series_entry cannot promise.

    Refuses an exact duplicate. "Exact" means every key the new source carries
    matches, which for a scan-written source is its type and its address —
    deliberately not "a source of this type exists", because a series legitimately
    has two of them (Planet America has a playlist and a channel search, both
    YouTube). Pressing the button twice should be the second press doing nothing,
    not a second identical entry making every listing happen twice.

    Every key but `season`. That one says how to number what is at the address,
    not where it is — a collection is one season, so the same collection with a
    season (or another one) is still the same collection listed twice. And it
    is the one key the scan writes that a person usually doesn't: it can read
    "(Season 2)" off a CuriosityStream title (manage.read_seasons), so without
    this a hand-written `{type: curiositystream, series: "1234"}` added while a
    scan was running would not stop the scan appending the same collection again
    with `season: 2` on it. The scan decides what to offer from the config it
    loaded at the start of the cycle; this is the check that reads the file as
    it is now.

    Refuses a series that already has MAX_SOURCES of them too — see that
    constant. Both refusals are a ValueError with a reason, never a raise the
    caller has to interpret: manage._wire reports either one and neither is
    worth undoing the half that already happened.
    """
    path = Path(path)
    doc = _load_for_writing(path)

    index = _index_of(doc, int(tvdb_id))
    if index is None:
        raise ValueError(f"tvdb_id {tvdb_id} is not in config.yml")

    series = doc["series"]
    entry = series[index]
    # The lines after the list's last item are hung on it, and ruamel writes a new
    # item after them: appended there, the source went in below the next series'
    # comment or the paragraph after series:, or below the comment above the next
    # key of the entry. So they come off first, and go back above whatever follows
    # the list once the append is done. The list is not always this entry's: a
    # `sources: *s` is a list written where its anchor is, and that is where what
    # follows it is found (see _site). And a `sources:` created below is a new
    # last key, which is written after the lines under the entry's last one.
    sources = entry.get("sources")
    site = _site(doc, sources) if isinstance(sources, CommentedSeq) else None
    if site is not None:
        home = _next_home(*site)
        below = _take_lines_inside(doc, sources)
    else:
        home = _next_home([doc, series], ["series", index])
        below = _take_lines_below(doc, series, index)
    if entry.get("sources") is None:
        # config.py refuses to load a series with no sources, so this is a
        # hand-edit in progress rather than a normal state — still, appending
        # to it is exactly what was wanted
        entry["sources"] = []
    source = _as_text(source)
    _reads_as_text(source)
    address = {k: v for k, v in source.items() if k != "season"}
    for existing in entry["sources"]:
        if all(str(existing.get(k)) == str(v) for k, v in address.items()):
            label = source.get("type", "that source")
            raise ValueError(f"tvdb_id {tvdb_id} already fetches from {label} at that address")
    # ...and refused past the ceiling, for the reason in MAX_SOURCES: the two
    # callers of this are Manage shows' "Also fetch from X" button and auto_source,
    # and neither of them is the person who would have to unpick the result.
    # Said as a ValueError like the duplicate above, because manage._wire turns
    # one into the refusal the page shows and the scan logs.
    if len(entry["sources"]) >= MAX_SOURCES:
        # ...and the recovery is stated as the number to get back to, not as
        # "remove one". Past the ceiling, removing one lands on this same
        # refusal: at six, one fewer is five, which is still refused and still
        # won't save from the form. A reader who does what the banner says
        # would get the same banner with a smaller number in it.
        raise ValueError(f"tvdb_id {tvdb_id} already has {len(entry['sources'])} sources and "
                         f"the series form edits {MAX_SOURCES} of them, so it has to be back "
                         f"to {MAX_SOURCES - 1} before another goes on")
    entry["sources"].append(source)
    _hand_on(doc, home, _tokens(below))
    _dump(path, doc)


@_locked
def add_series_entry(path: str | Path, entry: dict, *, repeat_ok: bool = False) -> None:
    """Append one series entry, in the shape config.py's Config.load expects:
    {tvdb_id, note?, seasons?, seasons_from?, min_duration?, check_air_date?, ignore_air_date?,
    placeholder_numbering_veto?, sources: [{type, ...}, ...]}.

    Refuses a tvdb_id that's already present rather than writing a second
    entry Config.load would silently let shadow (or double-process) the
    first — the web UI's own missing_series() check should already keep this
    from happening in the normal flow, but a stale page or a second tab
    racing this one shouldn't be able to corrupt the file.

    `repeat_ok`: an entry that is already there exactly as given is done, not
    refused, and nothing is written. That is what the add form's second click
    is (the button reads Save this series, and a double-click posts it twice; the
    lock makes the second one load the first's result): the browser shows the
    later answer, and "already in config.yml" over a series that was just added
    is the wrong one. Only the form asks. The scan's add doesn't: what it finds
    there was put there on purpose, and it reports that and moves on
    (manage._wire). An entry that differs is refused either way, so a stale tab
    can't replace what another one saved.
    """
    path = Path(path)
    doc = _load_for_writing(path)

    new_id = int(entry["tvdb_id"])
    for existing in doc.get("series") or []:
        if int(existing.get("tvdb_id", -1)) == new_id:
            if repeat_ok and existing == entry:
                return
            raise ValueError(f"tvdb_id {new_id} is already in config.yml")

    entry = _as_text(entry)
    _reads_as_text(entry)
    _append_series(doc, entry)
    _dump(path, doc)


def _append_series(doc: CommentedMap, entry: dict) -> None:
    """`entry` after the last series of `doc`, which is what add_series_entry writes
    and what check_editable(adding=True) asks whether it could.

    One function for both so that the check is of the text the add would write and
    not of a copy of how it gets there. Leaves the duplicate check to the caller,
    which has an id to be refused for and the check has none.
    """
    if doc.get("series") is None:
        doc["series"] = []

    # The paragraph after `series:` hangs under the last entry's last key, so an
    # entry appended goes in below it, and the paragraph reads as though it were
    # about the entry just added. Off before the append and above whatever follows
    # `series:` after it, as it was.
    home = _next_home([doc], ["series"])
    below = _take_lines_below(doc, doc, "series")
    doc["series"].append(entry)
    _hand_on(doc, home, _tokens(below))
