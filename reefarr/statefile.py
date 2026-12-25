"""Reading a state file that anybody can have edited.

Everything under /config that a page or the fetch loop reads was written by one
process and is read by another, and any of it can be truncated, hand-edited or
overwritten with junk. Each reader's rule is the same one: a value of the wrong
shape is no value, the good parts around it are kept, and nothing the file holds
makes a caller raise. What differs between the readers is only which fields
there are, so what they share is here.

`load` reads and parses, and hands back a document in which the three things
json.loads accepts that no writer here ever wrote have already gone: NaN and
the infinities (bare tokens json.dumps writes and a browser's JSON.parse
refuses, so one in /progress.json stops every open tab's poll), a number wider
than an int64 (a caller that divides it by a float, or hands it to timedelta,
raises OverflowError), and a lone surrogate in a string (the first UTF-8 encode
of a page raises on it). They read as null, or as U+FFFD for the surrogate, so
the field is missing or it is text with a mark in it, and each reader's own
check goes on from there.

`parse` is the same over text a reader has already read, for the one that says
something of its own about a file it can't use (the download queue's) and
`exact=True` is for the reader that holds every field to a rule of its own.

`read_regular` is how the bytes are got, for `load`, for `read_text` and for the
download queue's own readers: it opens only what is a regular file. Every one of these files is
where the web container can write, and several are read on every page view and
every open tab's 3-second poll, so a FIFO put under the name would be a worker
thread that never comes back. How much of a file is read is the caller's: the
download queue's readers pass the cap each of its files has, and `load` and
`read_text` read the whole of the file.

`read_text` is the same for the two files that are read as text and not as a
parsed document: config.yml (Config.load, which says a parse error by line) and
the stored scan, .manage.json (manage.read_state, which says what it refused of
the file). That makes every read of a file under /config by the fetch loop or a
page one of these three, but for one: configwriter opens config.yml itself, with
ruamel, when a save from the web UI edits it.

The rest are the small checks a reader makes of a field once it has the
document: `text`, `whole`, `number`, `percent`, `stamp`, `day`, and `id_key` for
a key. Each answers None (or False) for what isn't the thing, so a reader says
"this or nothing" per field and the caller never sees a hostile value.

`cut` is the one way a text is shortened to a length with a mark that it was,
for a text that is cut by what writes it and again by what reads it back: a
reason (REASON_CHARS) is cut where it is made and again on its way to a page,
and the two have to agree, or the second cuts what the first already did.

Nothing here deletes, rewrites or logs about a file it can't use. That is the
reader's, and the loop polls some of these every few seconds.

`replace` is the one writer here, for the files more than one process writes:
each write through a temp file of its own (`temp_name`), then os.replace.
"""

from __future__ import annotations

import contextlib
import datetime as dt
import errno
import json
import math
import os
import re
import secrets
import stat
import threading
import time
from pathlib import Path

try:
    import fcntl
except ImportError:     # Windows: a checkout there runs the tests, never the containers
    fcntl = None

# The widest number this program writes is an mtime in nanoseconds (about 1.8e18,
# which an int64 holds), so nothing wider is a value any caller was written for.
# A caller that divides one by a float, or gives it to timedelta or range,
# raises OverflowError past its own limits; below this none of them does.
INT_LIMIT = 2 ** 63

# A size, a rate or a time left, from a download's progress hook or its report:
# 2**40 is a terabyte, a terabyte a second, and 35,000 years to go, so nothing
# real comes near, and everything below it is safe to divide, round and print.
NUMBER_MAX = 2 ** 40

# Sonarr's tvdbId and its own series id are both int32s. An id past that is not one
# Sonarr has.
ID_MAX = 2 ** 31 - 1

# The most an id is ever written as: ten digits hold an int32.
ID_KEY_CHARS = 10

# How much of a title, a message or a name a reader will hand on. The longest
# thing any writer here stores on purpose is a release name (255 bytes) or a
# title cut at 300; this is past both and short of a page-sized string.
TEXT_LIMIT = 500

# How long a reason is, wherever it goes: what yt-dlp said about a probe it
# refused, as sources.base.failure_reason makes it for the add form and for the
# grab look-up, as the look-up's child hands it back (manualgrab._parse_answer)
# and as the probe cache keeps it (probecache.clean_reason); and the message of
# a series that raised, on its row (Runner._series_failed). Room for a sentence
# or two of a form's text to wrap. Every one of those cuts to this with `cut`,
# so a reason one of them cut goes through the rest as it is.
REASON_CHARS = 300

# how much read_regular asks for at a time, when it has a cap to stop at
_CHUNK = 64 * 1024

# JSON writes a surrogate half as \ud800 to \udfff. A pair (an emoji) is joined
# by json.loads into one character, so what is left after parsing is a half on
# its own, which nothing can encode. The escape is looked for in the text first,
# so a file with none (every file this program writes) is not walked at all.
_SURROGATE_ESCAPE = re.compile(r"\\u[dD][89a-fA-F][0-9a-fA-F]{2}")
_SURROGATE = re.compile("[\ud800-\udfff]")


def _constant(token: str):
    """NaN, Infinity and -Infinity, as json.loads hands them to parse_constant."""
    return None


def _int(token: str):
    """An integer as json.loads reads it, or None for one past INT_LIMIT. The
    widest int64 is twenty characters (a sign and nineteen digits), and a longer
    token is checked for first, so that a digit string past Python's own
    4,300-digit limit is None and not a ValueError that would take the whole file
    with it."""
    if len(token) > 20:
        return None
    n = int(token)
    return n if -INT_LIMIT < n < INT_LIMIT else None


def _float(token: str):
    """A float as json.loads reads it: 1e999 is infinity, and None."""
    n = float(token)
    return n if math.isfinite(n) else None


def _scrub(document):
    """`document` with every lone surrogate in a string or a key replaced by U+FFFD.

    In place, and with a stack of its own rather than a call per level: a
    document nested as far as json.loads will go is deep enough to reach the
    recursion limit from inside a test or a request.

    Two keys can come out as one ("a\\ud800" and "a\\ud801" are both "a\\ufffd",
    and so is a key that was "a\\ufffd" all along). The one that had that name
    already keeps it, and otherwise the first; the rest are left out, as any
    value a reader can't use is, rather than a later one quietly taking the
    place of whichever came first.
    """
    def clean(text: str) -> str:
        return _SURROGATE.sub("\N{REPLACEMENT CHARACTER}", text)

    if isinstance(document, str):
        return clean(document)
    stack = [document]
    while stack:
        node = stack.pop()
        if isinstance(node, dict):
            for key in list(node):
                value = node[key]
                fixed = clean(key)
                if fixed != key:
                    del node[key]
                    if fixed in node:
                        continue
                    node[fixed] = value
                if isinstance(value, str):
                    node[fixed] = clean(value)
                elif isinstance(value, (dict, list)):
                    stack.append(value)
        elif isinstance(node, list):
            for index, value in enumerate(node):
                if isinstance(value, str):
                    node[index] = clean(value)
                elif isinstance(value, (dict, list)):
                    stack.append(value)
    return document


def _exact_int(token: str):
    """An integer as it was written, so long as Python will convert it, which it
    stops doing at 4,300 digits (a ValueError from int(), and json.loads gives up
    on the whole file). Past that it is null. Nothing else is bounded here."""
    return int(token) if len(token) <= 4300 else None


def parse(text: str, *, exact: bool = False):
    """The document in `text`, as json.loads reads it and with what no writer here
    wrote taken out (see the top of this module). Raises what json.loads raises,
    a RecursionError for one nested too deep included, for a reader that says
    something of its own about a file it cannot use: the download queue's does,
    and starts empty with a note. The rest go through load().

    `exact` is for a reader that holds every field to a rule of its own, and
    refuses what it does not like by name: numbers as they were written (a
    percent of 10**400 is a percent of 100, by its rule), and a string with a
    surrogate in it as it was, which its rule for a release name refuses. NaN and
    the infinities are null all the same, and an int too long for Python to
    convert is null and not the whole file. What that reader gets from here is
    that a file with one such number in it is not thrown away for it.
    """
    document = json.loads(text, parse_int=_exact_int if exact else _int,
                          parse_float=_float, parse_constant=_constant)
    if exact or not _SURROGATE_ESCAPE.search(text):
        return document
    return _scrub(document)


def read_regular(path: str | Path, cap: int | None, *, follow_links: bool = False) -> bytes:
    """Up to cap + 1 bytes of a regular file, so the caller can tell "over the
    cap" from "at it", or the whole of it for a cap of None. OSError for
    anything else, FileNotFoundError included.

    lstat first: a symlink is refused before anything opens it, since one
    could point the reader at anything on the box. O_NOFOLLOW (POSIX only)
    closes the window between the two, and O_NONBLOCK stops a FIFO put there
    in that window blocking the open until somebody writes to it. A FIFO
    that blocked would hang the pump, and with it every cap the pump
    enforces, or a web request thread per page view. fstat then checks what
    was actually opened. A capped read costs cap bytes of memory and no more,
    on every page view.

    `follow_links` is for a file that is read through a link (a
    Docker secret mounted under a state file's name): the lstat and the
    O_NOFOLLOW are left out, and fstat still refuses whatever the link leads to
    that is not a regular file, so a link to a FIFO is as harmless as a FIFO.
    """
    if not follow_links and not stat.S_ISREG(os.lstat(path).st_mode):
        raise OSError(errno.EINVAL, "not a regular file", str(path))
    flags = os.O_RDONLY | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_BINARY", 0)
    if not follow_links:
        flags |= getattr(os, "O_NOFOLLOW", 0)
    fd = os.open(path, flags)
    with os.fdopen(fd, "rb") as fh:
        if not stat.S_ISREG(os.fstat(fh.fileno()).st_mode):
            raise OSError(errno.EINVAL, "not a regular file", str(path))
        if cap is None:
            return fh.read()
        # a piece at a time: read(cap + 1) makes a buffer of that size before it
        # reads a byte, which for the queue file's cap of two mebibytes is a
        # millisecond of allocating for every few-kilobyte file read on every poll
        chunks: list[bytes] = []
        left = cap + 1
        while left > 0:
            chunk = fh.read(min(left, _CHUNK))
            if not chunk:
                break
            chunks.append(chunk)
            left -= len(chunk)
        return b"".join(chunks)


def read_text(path: str | Path) -> str:
    """A regular file as UTF-8 text, with the line endings Path.read_text gave it (CR
    and CR LF as LF). For the two readers that keep the text and not just what it
    parses to: the stored scan's, which says what it refused of the file, and
    Config.load, whose parse errors are said by line. Raises OSError for anything
    that is not a regular file and UnicodeDecodeError for what is not UTF-8. A link is
    followed: see read_regular."""
    text = read_regular(path, None, follow_links=True).decode("utf-8")
    return text.replace("\r\n", "\n").replace("\r", "\n")


def load(path: str | Path):
    """The parsed file, or None for anything that isn't one: missing, unreadable,
    not a regular file (a FIFO, a directory, a device), not UTF-8, not JSON,
    nested too deep for json.loads (a RecursionError, which is neither of json's
    own exceptions), or JSON that is null.

    Never raises. The file is left where it is, and nothing is logged: several
    of these are read every few seconds by the loop and by every open tab.
    """
    try:
        return parse(read_regular(path, None, follow_links=True).decode("utf-8"))
    except Exception:
        return None


# ── writing one that two processes write ─────────────────────────────────────


def temp_name(path: str | Path) -> Path:
    """The name one write of `path` goes through: beside it, and no other write's.

    Beside it, because os.replace only works within one filesystem: across two
    mounts it raises EXDEV and nothing is written. Its own because two writes on one
    name are one file being written twice, and whichever renames it first leaves the
    other with nothing to rename, or puts the other's half-written file in place. The
    process and thread say who to look for when one is found left over. The random
    part is what makes it unique: the containers share one mount, each numbering its
    own processes and threads, so a pid and a thread id do not tell their writers
    apart.
    """
    path = Path(path)
    return path.with_name(
        f"{path.name}.{os.getpid()}.{threading.get_ident()}.{secrets.token_hex(4)}.tmp")


def replace(path: str | Path, data: bytes, mode: int = 0o666) -> None:
    """`data` as the whole of `path`, for a file more than one process writes (the web
    container and the loop or the fallback, or two of the web's request threads).
    Through a temp_name, then os.replace, so a reader sees the old file or the new one
    and a write in the middle of another is two whole files, the later rename winning.
    OSError if it can't be written.

    Made with O_CREAT | O_EXCL, so nothing already under the name is written through
    (a planted link included), and removed when the write fails: a name of its own is
    never reused, so a full /config would otherwise leave one behind per press of a
    button. A process killed between the two leaves one, and nothing reads it.

    Every state file is written this way, the ones with a single writer too: a fixed
    "<name>.tmp" opened as it stands writes through a link planted under it. `mode` is
    the new file's, less the umask, set as it is made (credentials: 0o600), so the
    bytes are never on disk under looser bits.
    """
    path = Path(path)
    tmp = temp_name(path)
    flags = (os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0)
             | getattr(os, "O_BINARY", 0))
    fd = os.open(tmp, flags, mode)
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
        os.replace(tmp, path)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(tmp)
        raise


def write_new(path: str | Path, data: bytes) -> None:
    """Write data as a new file under this name. OSError if it can't be.

    Opening the name as it stands writes through whatever is there. A symlink
    planted under it points a writer's bytes at any file in the container,
    and a hard link does the same to any file on this volume. For downloads'
    .unreadable copy that's somebody else's content in any file they like,
    since its bytes are whatever the broken file held. So whatever is under
    the name is unlinked first, which removes a link and never its target,
    and the file is then made with O_CREAT | O_EXCL. If anything reappears
    under the name in between, that open fails rather than following it, and
    the caller's write fails as it would on a full disk. O_EXCL refuses a
    symlink on its own; O_NOFOLLOW says so again where there is one. The
    mode is 0o666 less the umask, which is what open() gives a new file, so
    the permissions are what they always were.
    """
    try:
        os.unlink(path)
    except FileNotFoundError:
        pass
    flags = (os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0)
             | getattr(os, "O_BINARY", 0))
    fd = os.open(path, flags, 0o666)
    with os.fdopen(fd, "wb") as fh:
        fh.write(data)


# How long held() waits for another writer to finish before going on without it.
# A holder reads and writes one small file, so this is many times that; a holder
# stopped in the middle (a frozen container) costs a writer this long and no more.
HOLD_WAIT = 5.0


@contextlib.contextmanager
def held(path: str | Path, wait: float | None = None):
    """An exclusive lock around a read-modify-write of `path`, across processes:
    for a file more than one process adds to, where replace() alone keeps every
    write whole and still lets the later of two lose the earlier's change. Yields
    whether the lock was had.

    The lock is an flock on "<name>.lock" beside the file, and never on the file,
    which os.replace swaps out from under any lock taken on it. Every writer
    opens it afresh, so two threads in one process wait for each other as two
    processes do. It is opened read-only with O_NOFOLLOW and O_NONBLOCK: a link
    planted under the name isn't followed, a FIFO doesn't hang the open, and
    nothing is ever written to it, whatever it is.

    Where it can't be had (no fcntl, which is a Windows checkout; a name that
    can't be opened or flocked; another writer holding it past `wait` seconds,
    HOLD_WAIT by default) the caller goes on without it, which is what it had
    before there was a lock: a race that can lose one change, rather than a
    writer held up or failed over a file of record-keeping.
    """
    fd = _lock(Path(path), HOLD_WAIT if wait is None else wait) if fcntl is not None else None
    try:
        yield fd is not None
    finally:
        if fd is not None:
            os.close(fd)    # closing the descriptor releases the flock


def _lock(path: Path, wait: float) -> int | None:
    flags = os.O_RDONLY | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    try:
        fd = os.open(path.with_name(path.name + ".lock"), flags, 0o666)
    except OSError:
        return None
    try:
        deadline = time.monotonic() + wait
        while True:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                return fd
            except BlockingIOError:
                if time.monotonic() >= deadline:
                    raise
                time.sleep(0.02)
    except OSError:
        os.close(fd)
        return None


# ── one field at a time ──────────────────────────────────────────────────────


def id_key(key) -> bool:
    """A JSON key that is an id in the way str() spells one: what the web UI and
    the loop write when a file is keyed by series, by tvdb id or by Sonarr's own.
    Not "7 ", "007", "1_0" or Arabic-Indic digits, which int() reads as numbers
    and which would name the same series under two keys, and not one past the
    size Sonarr numbers a series to. The length is checked first: int() of a key
    of thousands of digits is a ValueError."""
    return (isinstance(key, str) and 0 < len(key) <= ID_KEY_CHARS and key.isascii()
            and key.isdigit() and key == str(int(key)) and 0 < int(key) <= ID_MAX)


def text(value, limit: int = TEXT_LIMIT) -> str | None:
    """A string, cut to `limit`, or None for anything that isn't one."""
    return value[:limit] if isinstance(value, str) else None


def cut(text: str, limit: int) -> str:
    """`text` as it is when it is `limit` characters or fewer, or else as much of
    it as fits with "…" after it to say it was cut: never more than `limit`
    characters, the ellipsis one of them.

    The ellipsis counts against the limit so that a text cut once is no longer
    than any later cut to the same limit allows, and goes through it as it is.
    One that kept the limit and added its ellipsis after would be a character
    too long for every cut after it, and a bare cut there takes the ellipsis off
    and leaves a word broken where nothing says it was. White space where the cut
    ends goes, so the ellipsis is never put after a space. A limit below 1 leaves
    no room even for the ellipsis, and gives nothing: text[:limit - 1] would count
    from the end of the text there, and hand back nearly all of it.
    """
    if len(text) <= limit:
        return text
    if limit < 1:
        return ""
    return text[:limit - 1].rstrip() + "…"


def whole(value, low: int = 0, high: int = INT_LIMIT - 1) -> int | None:
    """An int from `low` to `high`, or None. Not a bool, which Python calls an
    int and a page would draw as 1, and not a float that happens to be whole:
    what was written as 5 reads as 5 and nothing else does."""
    return value if type(value) is int and low <= value <= high else None


def number(value, low: float = 0, high: float = NUMBER_MAX) -> int | float | None:
    """An int or a float from `low` to `high`, or None. NaN is compared false with
    everything and so is None, whichever way it got here."""
    if type(value) not in (int, float):
        return None
    return value if low <= value <= high else None


def percent(value) -> float | None:
    """A percentage from 0 to 100 as a float, or None for what isn't a number.

    The one rule for every percent a page draws: the Run's own download
    (progress.read), a queued download's report (downloads, as the child writes
    it and as the pump and the web read it) and what the strip is given of that
    (web._percent_out). It goes into a style attribute and into the JSON the
    strip's tick paints from, so "not a number" is None and never a string passed
    through, and what is a number is a float, which the page draws one way.

    Clamped rather than refused: when yt-dlp only has an estimate of a stream's
    size more can arrive than it estimated, and past 100 means 100, as the tick's
    own pctOf reads it. However far past, too: 2**40 is NUMBER_MAX's bound for a
    size or a rate, and nothing about a percent changes there. Only a hand edit
    gets that far, and what reaches here draws as a full meter, in the tick as
    well. Not everything does: the Run's .progress.json is read through load(),
    which makes an int at or past ±2**63 null before this sees it, so the strip
    shows no percent for one, where a queue report, parsed whole, draws 100 (or 0).
    Clamped before float(), because an int past a float's range is an
    OverflowError there and a number here. Not a bool, and not a subclass of int
    or float, which JSON never writes and which `whole` and `number` refuse too.
    """
    if type(value) not in (int, float) or (type(value) is float and not math.isfinite(value)):
        return None
    return float(min(max(value, 0), 100))


def stamp(value, *, aware: bool = False) -> str | None:
    """A timestamp as an ISO string, or None. Kept as the string it was, since
    what reads it parses it again.

    What fromisoformat takes is wider than what this program writes, which is
    always UTC and says so: a date alone, a time with no zone, the basic and the
    week forms, year 1 and year 9999. Most readers of a stamp go through
    web._parse, which reads one with no zone as UTC and draws it as it would any
    other, so they take it as it is. `aware` is for the reader whose caller
    subtracts the stamp from an aware now (progress.is_stale), where one with no
    zone is a TypeError, and is out by however many hours the zone was.
    """
    if not isinstance(value, str) or len(value) > 64:
        return None
    try:
        when = dt.datetime.fromisoformat(value)
    except (ValueError, OverflowError):
        return None
    if aware and when.utcoffset() is None:
        return None
    return value


def day(value) -> str | None:
    """A calendar date as an ISO string, or None. Kept as it was, for the same
    reason as stamp: what reads it is date.fromisoformat."""
    if not isinstance(value, str):
        return None
    try:
        dt.date.fromisoformat(value)
    except (ValueError, OverflowError):
        return None
    return value
