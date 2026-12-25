"""The download queue's file, its inbox and its read-only view.

Nothing calls downloads.py yet; the pump, the child, the Runner and the web
each will, from this module's actual code. So what's pinned here is the
contract they'll be built on: a hand-edited or corrupt file never raises and
never gets a bad field past validate_entry, nothing held in memory reaches the
file unless it's on the allowlist, the inbox survives the web and the loop
racing on it, and every question a Runner asks gets the same answer from the
functions the Pump will reuse.

`now` is always NOW, fixed and aware, as the module wants it from its callers.
"""

from __future__ import annotations

import dataclasses
import datetime as dt
import json
import logging
import os
import stat
import threading
import types

import pytest

from reefarr import downloads, naming
from reefarr.config import ProviderSpec, QueueSpec
from reefarr.downloader import temp_stem
from reefarr.manualgrab import HANDLE

from helpers import episode
from test_probecache import make_cfg

NOW = dt.datetime(2026, 9, 27, 12, tzinfo=dt.timezone.utc)
TAIL = " [WEBDL-480p][AAC 2.0][h264]-youtube"
STEM = "Mr. Men - S02E05 - Mr. Uppity" + TAIL
URL = "https://www.youtube.com/watch?v=jMC66Cq9Hd4"
KEY = "81189:2:5"
ID1 = "3c9d0e5b7a1f2468"
ID2 = "aaaaaaaaaaaaaaaa"
TOKEN = "0123456789abcdef"
TOKEN2 = "fedcba9876543210"
_ABSENT = object()


def raw_entry(**over) -> dict:
    """A valid waiting cycle entry for KEY, as the file holds it. A value of
    _ABSENT leaves that field out altogether."""
    raw = {
        "id": ID1, "state": "waiting", "origin": "cycle",
        "tvdb_id": 81189, "season": 2, "episode": 5,
        "series_title": "Mr. Men", "episode_title": "Mr. Uppity",
        "source_type": "youtube", "source": "youtube", "video_id": "jMC66Cq9Hd4",
        "url": URL, "stem": STEM, "ytdl": {"player_client": "android"},
        "enqueued_at": "2026-09-27T10:00:00+00:00", "not_before": None, "started_at": None,
        "kills": 0, "interrupted": 0, "token": None, "prior": None,
    }
    raw.update(over)
    return {k: v for k, v in raw.items() if v is not _ABSENT}


def sibling_raw() -> dict:
    """A second valid entry, under 81189:2:6, to prove a bad one next to it
    is dropped alone."""
    return raw_entry(id=ID2, episode=6, video_id="8wanaz8aj2g",
                     url="https://www.youtube.com/watch?v=8wanaz8aj2g",
                     stem="Mr. Men - S02E06 - Mr. Worry" + TAIL)


def make_entry(key=KEY, **over) -> downloads.Entry:
    entry = downloads.validate_entry(key, raw_entry(**over), NOW)
    assert entry is not None, "precondition: the builder makes a valid entry"
    return entry


def write_file(path, entries=None, **top) -> None:
    body = {"version": 1, "entries": entries if entries is not None else {}, **top}
    path.write_text(json.dumps(body), encoding="utf-8")


@pytest.fixture
def qfile(tmp_path):
    return tmp_path / ".downloads.json"


# ── D1: a file that isn't one ────────────────────────────────────────────

GARBAGE = {
    "empty": b"",
    "not json": b"x",
    "a list": b"[]",
    "null": b"null",
    "entries a number": b'{"entries":7}',
    "an entry a string": b'{"entries":{"1:1:1":"s"}}',
    "nested too deep": b"[" * 5000,
    "not utf-8": b'{"version": 1, "holding": "\xff"}',
}


@pytest.mark.parametrize("body", list(GARBAGE.values()), ids=list(GARBAGE))
def test_a_garbage_file_loads_empty_and_keeps_a_copy_to_recover_from(qfile, body):
    """'[' * 5000 is RecursionError, which is neither of json's own errors, so
    catching (OSError, ValueError) would let it through into the pump's open.
    The copy is what a person puts a broken hand edit right from; the pump's
    next store replaces the original."""
    qfile.write_bytes(body)

    snap = downloads.load(qfile, NOW)

    assert snap.entries == {} and snap.dead == {} and snap.recent == [] and snap.last_start == {}
    assert snap.unreadable
    assert qfile.with_name(".downloads.json.unreadable").read_bytes() == body


def test_a_file_over_two_megabytes_is_unreadable_however_valid_it_is(qfile):
    """The cap is the only thing that refuses this: it's a valid version-1
    file, padded out with whitespace well past the cap, so the copy's length
    says how much was read. A file only one byte over would read the same
    whole as capped, and couldn't tell a read of everything from a read of
    MAX_FILE_BYTES + 1."""
    body = json.dumps({"version": 1, "entries": {KEY: raw_entry()}})
    qfile.write_text(body + " " * (downloads.MAX_FILE_BYTES - len(body) + 4096), encoding="utf-8")

    snap = downloads.load(qfile, NOW)

    assert snap.entries == {}
    assert "2 MB" in snap.unreadable
    copy = qfile.with_name(".downloads.json.unreadable").read_bytes()
    assert len(copy) == downloads.MAX_FILE_BYTES + 1, "the bytes read, not the whole thing"


def test_a_file_at_exactly_two_megabytes_is_read(qfile):
    body = json.dumps({"version": 1, "entries": {KEY: raw_entry()}})
    qfile.write_text(body + " " * (downloads.MAX_FILE_BYTES - len(body)), encoding="utf-8")

    assert list(downloads.load(qfile, NOW).entries) == [KEY]


@pytest.mark.parametrize("version", [None, 2, True, 1.0, "1"])
def test_only_version_1_is_read(qfile, version):
    """true == 1 and 1.0 == 1 to Python, so an equality check alone reads a
    file that says `"version": true` as this one."""
    body = {"entries": {KEY: raw_entry()}}
    if version is not None:
        body["version"] = version
    qfile.write_text(json.dumps(body), encoding="utf-8")

    snap = downloads.load(qfile, NOW)

    assert snap.entries == {}
    assert snap.unreadable == "it isn't version 1 of this file"


def test_a_missing_file_is_empty_and_not_unreadable(qfile):
    snap = downloads.load(qfile, NOW)

    assert snap == downloads.Snapshot()
    assert not qfile.with_name(".downloads.json.unreadable").exists()


def test_a_path_that_cant_be_opened_is_unreadable_without_raising(tmp_path):
    """A directory where the file should be: lstat says it isn't a regular
    file, which is an OSError that isn't FileNotFoundError."""
    snap = downloads.load(tmp_path, NOW)

    assert snap.entries == {} and snap.unreadable.startswith("it couldn't be opened")


def _lstat_says(monkeypatch, kind):
    """Make lstat report every path as `kind` (stat.S_IFIFO, S_IFLNK), for a
    box that can't make one: what lstat says is what's trusted."""
    real = os.lstat

    def lying(path, *a, **k):
        st = real(path, *a, **k)
        return os.stat_result((kind | 0o644, *tuple(st)[1:]))

    monkeypatch.setattr(downloads.os, "lstat", lying)


@pytest.mark.parametrize("kind", [stat.S_IFIFO, stat.S_IFLNK], ids=["fifo", "symlink"])
def test_a_queue_file_that_isnt_a_regular_file_is_unreadable_and_never_opened(qfile, monkeypatch,
                                                                                kind):
    """A FIFO under the name would block a plain open until somebody wrote to
    it: the pump's load, has_active and every page view would hang there. A
    symlink could point the reader anywhere. Both are refused on lstat's word
    before anything opens them, and nothing is copied, since nothing was
    read. The file itself is a valid one, so only the lstat check refuses it."""
    write_file(qfile, entries={KEY: raw_entry()})
    _lstat_says(monkeypatch, kind)

    def no_open(*a, **k):
        raise AssertionError("opened a path lstat said wasn't a regular file")

    monkeypatch.setattr(downloads.os, "open", no_open)

    snap = downloads.load(qfile, NOW)

    assert snap.entries == {} and "not a regular file" in snap.unreadable
    assert not qfile.with_name(".downloads.json.unreadable").exists()
    assert downloads.read_view(qfile, NOW).unreadable and not downloads.has_active(qfile, NOW)


def test_a_queue_file_swapped_for_something_else_after_the_lstat_is_not_read(qfile, monkeypatch):
    """fstat on what was actually opened: the swap between the two calls."""
    write_file(qfile, entries={KEY: raw_entry()})
    real = os.fstat

    def as_fifo(fd):
        st = real(fd)
        return os.stat_result((stat.S_IFIFO | 0o600, *tuple(st)[1:]))

    monkeypatch.setattr(downloads.os, "fstat", as_fifo)

    assert downloads.load(qfile, NOW).unreadable


def _returns_within(fn, seconds=5):
    """fn's result, or a failure if it's still blocked after `seconds`: a
    FIFO test that regressed fails rather than hanging the suite."""
    out: dict = {}
    worker = threading.Thread(target=lambda: out.setdefault("value", fn()), daemon=True)
    worker.start()
    worker.join(seconds)
    assert not worker.is_alive(), "blocked on the FIFO"
    return out["value"]


@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="POSIX only: no FIFOs here")
def test_a_real_fifo_where_the_queue_file_or_the_inbox_goes_blocks_nothing(tmp_path):
    qfile = tmp_path / ".downloads.json"
    inbox = downloads.asks_file_for(qfile)
    os.mkfifo(qfile)
    os.mkfifo(inbox)

    assert _returns_within(lambda: downloads.load(qfile, NOW)).unreadable
    assert _returns_within(lambda: downloads.read_view(qfile, NOW)).unreadable
    assert _returns_within(lambda: downloads.has_active(qfile, NOW)) is False
    assert _returns_within(lambda: downloads.take_asks(inbox)) == downloads.Asks()
    assert _returns_within(lambda: downloads.pending_asks(inbox)) == downloads.Asks()


@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="POSIX only: no FIFOs here")
def test_a_fifo_swapped_in_after_the_lstat_doesnt_block_the_open(tmp_path, monkeypatch):
    """The window between the lstat and the open: lstat is made to say
    "regular file" about a real FIFO, so only O_NONBLOCK stops the open
    waiting for a writer, and fstat then refuses what was opened."""
    qfile = tmp_path / ".downloads.json"
    os.mkfifo(qfile)
    _lstat_says(monkeypatch, stat.S_IFREG)

    assert _returns_within(lambda: downloads.load(qfile, NOW)).unreadable


def test_a_reader_that_isnt_the_owner_keeps_no_copy_and_only_logs_at_debug(qfile, caplog):
    """The web and a one-shot run read the same file on every request. Neither
    writes it, and a garbage file isn't news to them every time."""
    qfile.write_bytes(b"x")
    caplog.set_level(logging.DEBUG, logger="reefarr.downloads")

    snap = downloads.load(qfile, NOW, owner=False)

    assert snap.unreadable
    assert not qfile.with_name(".downloads.json.unreadable").exists()
    assert not [r for r in caplog.records if r.levelno >= logging.WARNING]


def test_the_owner_warns_about_an_unreadable_file(qfile, caplog):
    qfile.write_bytes(b"x")
    with caplog.at_level(logging.WARNING, logger="reefarr.downloads"):
        downloads.load(qfile, NOW)

    assert "can't be read" in caplog.text


def test_a_copy_that_cant_be_written_doesnt_stop_the_load(qfile):
    qfile.write_bytes(b"x")
    qfile.with_name(".downloads.json.unreadable").mkdir()  # nothing can be written there

    assert downloads.load(qfile, NOW).unreadable


@pytest.mark.parametrize("recent", [{"a": {"state": "grabbed"}}, 5, "grabbed"])
def test_containers_of_the_wrong_shape_are_emptied_not_trusted(qfile, recent):
    """Version 1, so it's read; every container is the wrong type, and each
    reads as empty instead of failing one layer further in. `recent` gets
    three: a dict iterates as its keys, a string as its letters, and a
    number doesn't iterate at all, so only the list check handles all of
    them."""
    write_file(qfile, entries=7, dead=[1], recent=recent, last_start=["youtube"])

    snap = downloads.load(qfile, NOW)

    assert (snap.entries, snap.dead, snap.recent, snap.last_start) == ({}, {}, [], {})
    assert snap.unreadable is None


def test_members_of_the_wrong_shape_are_dropped_and_the_rest_kept(qfile):
    write_file(qfile, entries={"1:1:1": "s", "81189:2:6": sibling_raw()},
               dead={"youtube:abc": "s"}, recent=["s", {"state": "grabbed", "key": KEY}])

    snap = downloads.load(qfile, NOW)

    assert list(snap.entries) == ["81189:2:6"]
    assert snap.dead == {}
    assert [e.state for e in snap.recent] == ["grabbed"]


def test_a_check_that_raises_drops_that_entry_and_not_the_file(qfile, monkeypatch):
    """Only a bug in a check can raise, but one entry lost beats a pump that
    can't open its own file."""
    write_file(qfile, entries={KEY: raw_entry(), "81189:2:6": sibling_raw()})
    real = downloads._identity

    def flaky(key, raw):
        if key == KEY:
            raise KeyError("a bug")
        return real(key, raw)

    monkeypatch.setattr(downloads, "_identity", flaky)

    assert list(downloads.load(qfile, NOW).entries) == ["81189:2:6"]


def test_a_naive_now_is_refused_at_once(qfile):
    """Rather than let through to compare with an aware stamp later."""
    with pytest.raises(ValueError):
        downloads.load(qfile, dt.datetime(2026, 9, 27, 12))
    with pytest.raises(ValueError):
        downloads.validate_entry(KEY, raw_entry(), dt.datetime(2026, 9, 27, 12))


# ── D2: one bad field each ───────────────────────────────────────────────

# (case, key, overrides). Each is written so that, where it can be, the rule
# named is the only one it breaks, and removing that rule lets it through.
BAD = [
    ("stem ../x", KEY, {"stem": "../x" + TAIL}),
    ("stem with a slash", KEY, {"stem": "a/b" + TAIL}),
    ("stem starting with a dot", KEY, {"stem": ".x" + TAIL}),
    ("stem with a NUL", KEY, {"stem": "x\x00" + TAIL}),
    ("stem with no release tail", KEY, {"stem": "Mr. Men - S02E05 - Mr. Uppity"}),
    ("stem over 240 bytes", KEY, {"stem": "x" * 300 + TAIL}),
    ("stem over 240 bytes in fewer characters", KEY, {"stem": "é" * 110 + TAIL}),
    ("stem a lone surrogate", KEY, {"stem": "\ud800" + TAIL}),
    ("stem not a string", KEY, {"stem": 7}),
    ("video_id with a path in it", KEY, {"video_id": "a/../b"}),
    ("video_id a template", KEY, {"video_id": "%(title)s"}),
    ("video_id an environment variable", KEY, {"video_id": "$SONARR_API_KEY"}),
    ("video_id blank", KEY, {"video_id": ""}),
    ("video_id with a trailing newline", KEY, {"video_id": "abc\n"}),
    ("manual source with a space", KEY, {"origin": "manual", "source_type": None, "source": "a b"}),
    ("url a local file", KEY, {"url": "file:///etc/passwd"}),
    ("url with a trailing newline", KEY, {"url": "http://h/\n"}),
    ("url with a login", KEY, {"url": "http://u:p@h/"}),
    ("url not a string", KEY, {"url": ["http://h/"]}),
    ("key not matching its fields", "81189:2:6", {}),
    ("key out of the key pattern", "81189:-1:5", {"season": -1}),
    ("key too long for the pattern", "10000000000:2:5", {"tvdb_id": 10000000000}),
    ("tvdb true", "1:2:5", {"tvdb_id": True}),
    ("season a string", KEY, {"season": "2"}),
    ("episode a float", KEY, {"episode": 5.0}),
    ("id not hex", KEY, {"id": "Z" * 16}),
    ("id upper-case hex", KEY, {"id": ID1.upper()}),
    ("id too short", KEY, {"id": ID1[:15]}),
    ("token a path", KEY, {"token": "../x"}),
    ("token a number", KEY, {"token": 7}),
    ("ytdl an option that runs something", KEY, {"ytdl": {"exec_cmd": "x"}}),
    ("ytdl a scalar", KEY, {"ytdl": "android"}),
    ("state killed", KEY, {"state": "killed"}),
    ("origin robot", KEY, {"origin": "robot"}),
    ("source_type unknown", KEY, {"source_type": "rtmp", "source": "rtmp"}),
    ("source_type not the source", KEY, {"source_type": "youtube", "source": "iview"}),
    ("source_type missing on a scan's entry", KEY, {"source_type": None}),
    ("source_type on a manual entry", KEY, {"origin": "manual", "source_type": "youtube"}),
    ("source_type unhashable", KEY, {"source_type": []}),
]


@pytest.mark.parametrize("key,over", [(k, o) for _, k, o in BAD], ids=[c for c, _, _ in BAD])
def test_an_entry_with_one_bad_field_is_dropped_and_its_sibling_kept(qfile, key, over):
    write_file(qfile, entries={key: raw_entry(**over), "81189:2:6": sibling_raw()})

    assert list(downloads.load(qfile, NOW).entries) == ["81189:2:6"]


@pytest.mark.parametrize("key,over", [(k, o) for _, k, o in BAD], ids=[c for c, _, _ in BAD])
def test_validate_entry_refuses_the_same_without_raising(key, over):
    """Directly, because load() guards each entry with an except: a check that
    raised on hostile input would pass the test above for the wrong reason,
    and the child's payload check has no such guard around it."""
    assert downloads.validate_entry(key, raw_entry(**over), NOW) is None


def test_a_dropped_entry_is_named_by_key_and_never_by_value(qfile, caplog):
    write_file(qfile, entries={KEY: raw_entry(video_id="$SONARR_API_KEY")})
    with caplog.at_level(logging.WARNING, logger="reefarr.downloads"):
        downloads.load(qfile, NOW)

    assert KEY in caplog.text
    assert "video_id" in caplog.text
    assert "SONARR_API_KEY" not in caplog.text


def test_a_dropped_result_or_last_start_is_said_as_an_entry_is(qfile, caplog):
    """The README: a line that fails a check is dropped with a warning that
    says which. Results and last-start times went without a word."""
    write_file(qfile, recent=["s", {"state": "grabbed", "key": KEY}, {"state": "nope", "key": KEY}],
               last_start={"not-a-provider": "2026-09-27T11:00:00+00:00",
                           "youtube": "2026-09-27T11:00:00+00:00"})
    with caplog.at_level(logging.WARNING, logger="reefarr.downloads"):
        snap = downloads.load(qfile, NOW)

    assert [e.state for e in snap.recent] == ["grabbed"] and list(snap.last_start) == ["youtube"]
    said = [r.getMessage() for r in caplog.records]
    assert "download queue: dropped result 1 of recent" in said
    assert "download queue: dropped result 3 of recent" in said
    assert "download queue: dropped the last start under 'not-a-provider': not a provider" in said
    assert len(said) == 3

    caplog.clear()
    with caplog.at_level(logging.WARNING, logger="reefarr.downloads"):
        downloads.load(qfile, NOW, owner=False)
    assert caplog.records == [], "a reader that isn't the pump says it at debug"


def test_a_valid_entry_reads_back_as_every_field_it_had():
    entry = make_entry(state="running", started_at="2026-09-27T09:00:00+00:00", token=TOKEN,
                       prior=[12, 34], kills=1, interrupted=2,
                       not_before="2026-09-27T12:30:00+00:00")

    assert entry == downloads.Entry(
        key=KEY, id=ID1, state="running", origin="cycle", tvdb_id=81189, season=2, episode=5,
        series_title="Mr. Men", episode_title="Mr. Uppity", source_type="youtube",
        source="youtube", video_id="jMC66Cq9Hd4", url=URL, stem=STEM,
        ytdl={"player_client": "android"},
        enqueued_at=dt.datetime(2026, 9, 27, 10, tzinfo=dt.timezone.utc),
        not_before=dt.datetime(2026, 9, 27, 12, 30, tzinfo=dt.timezone.utc),
        started_at=dt.datetime(2026, 9, 27, 9, tzinfo=dt.timezone.utc),
        kills=1, interrupted=2, token=TOKEN, prior=(12, 34),
    )


def test_a_manual_entry_has_no_source_type_and_any_handle_for_a_source():
    entry = make_entry(origin="manual", source_type=None, source="abciview",
                       url="https://iview.abc.net.au/video/NC2607H023S00", video_id="NC2607H023S00")

    assert entry.source_type is None and entry.source == "abciview"
    assert entry.provider == "iview"


def test_ytdl_is_kept_in_its_cleaned_form():
    entry = make_entry(ytdl={"player_client": " android , ios ", "format": ""})

    assert entry.ytdl == {"player_client": "android,ios"}


def test_a_missing_ytdl_block_is_an_empty_one():
    assert make_entry(ytdl=_ABSENT).ytdl == {}


def test_titles_are_cut_and_a_title_that_isnt_text_is_blank():
    entry = make_entry(series_title="t" * 400, episode_title=["x"])

    assert entry.series_title == "t" * 300
    assert entry.episode_title == ""


def test_a_key_that_isnt_a_string_is_refused_rather_than_raising():
    """A file's keys are always strings, since JSON's are; a key handed in
    any other way (a payload's "key" field is one) must be a reason, not a
    TypeError out of the regex."""
    for key in (81189, None, ["81189:2:5"]):
        assert downloads.validate_entry(key, raw_entry(), NOW) is None


def test_a_stem_of_exactly_240_bytes_is_one():
    stem = "x" * (downloads.STEM_BYTES - len(TAIL.encode())) + TAIL

    assert make_entry(stem=stem).stem == stem


@pytest.mark.parametrize("kills,expected", [(0, 0), (1, 1), (2, 0), (True, 0), ("1", 0), (None, 0)])
def test_kills_is_0_or_1_and_anything_else_0(kills, expected):
    """true is 1 to Python, and a kill it never had would skip the video after
    the next one."""
    assert make_entry(kills=kills).kills == expected


@pytest.mark.parametrize("value,expected", [(7, 7), (-3, 0), (500, 99), (99, 99), ("5", 0),
                                            (True, 0), (None, 0)])
def test_interrupted_is_clamped_to_0_to_99(value, expected):
    assert make_entry(interrupted=value).interrupted == expected


@pytest.mark.parametrize("prior,expected", [
    (None, None),
    ([12, 34], (12, 34)),
    ([0, 0], (0, 0)),
    ([-1, 34], downloads.PRIOR_UNKNOWN),
    ([True, 34], downloads.PRIOR_UNKNOWN),
    ([12, 34, 56], downloads.PRIOR_UNKNOWN),
    ([12], downloads.PRIOR_UNKNOWN),
    ("12,34", downloads.PRIOR_UNKNOWN),
    (_ABSENT, downloads.PRIOR_UNKNOWN),
])
def test_prior_is_none_a_pair_of_counts_or_unknown(prior, expected):
    """Absent is unknown, not None: None says nothing was in staging at spawn,
    which would make any file there proof of a download."""
    assert make_entry(prior=prior).prior == expected


def test_two_entries_on_one_id_keep_only_the_first(qfile):
    """A copied line brings its id: a cancel for one would cancel both."""
    write_file(qfile, entries={KEY: raw_entry(), "81189:2:6": {**sibling_raw(), "id": ID1}})

    assert list(downloads.load(qfile, NOW).entries) == [KEY]


def test_two_entries_on_one_token_keep_only_the_first(qfile):
    """...and its token: both would read the one child's report."""
    running = {"state": "running", "started_at": "2026-09-27T11:00:00+00:00", "token": TOKEN}
    write_file(qfile, entries={KEY: raw_entry(**running), "81189:2:6": {**sibling_raw(), **running}})

    assert list(downloads.load(qfile, NOW).entries) == [KEY]


def test_entries_with_no_token_are_not_duplicates_of_each_other(qfile):
    write_file(qfile, entries={KEY: raw_entry(), "81189:2:6": sibling_raw()})

    assert len(downloads.load(qfile, NOW).entries) == 2


# ── D3: an id for an address whose own id can't be used ─────────────────


def test_url_id_is_stable_filename_safe_and_different_per_address():
    one = downloads.url_id("https://example.com/v/1?x=%20")

    assert one == downloads.url_id("https://example.com/v/1?x=%20")
    assert one.startswith("url-") and len(one) == 20
    assert HANDLE.fullmatch(one)
    assert one != downloads.url_id("https://example.com/v/2?x=%20")


def test_url_id_is_the_first_sixteen_hex_digits_of_the_addresss_sha256():
    import hashlib
    url = "https://example.com/v/1"

    assert downloads.url_id(url) == "url-" + hashlib.sha256(url.encode()).hexdigest()[:16]


def test_a_manual_entry_keyed_by_url_id_loads(qfile):
    url = "https://example.com/v/1"
    write_file(qfile, entries={KEY: raw_entry(origin="manual", source_type=None, source="manual",
                                              url=url, video_id=downloads.url_id(url))})

    assert downloads.load(qfile, NOW).entries[KEY].video_id == downloads.url_id(url)


# ── D4: times ────────────────────────────────────────────────────────────


@pytest.mark.parametrize("started", [
    "2026-09-27T10:00:00",              # naive
    "yesterday",
    7,
    "2026-09-27T12:06:00+00:00",        # six minutes ahead
    "1999-12-31T23:00:00+00:00",
    "2201-01-01T00:00:00+00:00",
])
def test_an_unreadable_or_future_start_counts_the_cap_from_now(started, caplog):
    """Read as long ago it kills at once; read as the future it never kills."""
    with caplog.at_level(logging.WARNING, logger="reefarr.downloads"):
        entry = make_entry(state="running", token=TOKEN, started_at=started)

    assert entry.started_at == NOW
    assert f"unreadable start time for {KEY}; its cap counts from now" in caplog.text


def test_a_start_five_minutes_ahead_is_within_the_slack():
    ahead = NOW + dt.timedelta(minutes=5)

    assert make_entry(state="running", token=TOKEN, started_at=downloads.iso(ahead)).started_at == ahead


@pytest.mark.parametrize("year", [2000, 2200])
def test_the_years_2000_and_2200_are_readable(year):
    """Both ends of YEARS: kept, so the range isn't narrower than it says.
    enqueued_at because nothing clamps it for being in the future."""
    stamp = f"{year}-06-01T00:00:00+00:00"

    assert make_entry(enqueued_at=stamp).enqueued_at.year == year


def test_a_start_with_an_offset_is_read_as_utc():
    entry = make_entry(state="running", token=TOKEN, started_at="2026-09-27T10:00:00+02:00")

    assert entry.started_at == dt.datetime(2026, 9, 27, 8, tzinfo=dt.timezone.utc)
    assert entry.started_at.utcoffset() == dt.timedelta(0)


def test_a_running_entry_with_no_start_counts_from_now_and_a_waiting_one_has_none(caplog):
    """Running with no start is a download nothing could ever stop."""
    with caplog.at_level(logging.WARNING, logger="reefarr.downloads"):
        assert make_entry(state="running", token=TOKEN, started_at=None).started_at == NOW
        assert make_entry(state="importing", token=TOKEN, started_at=_ABSENT).started_at == NOW
    caplog.clear()
    with caplog.at_level(logging.WARNING, logger="reefarr.downloads"):
        assert make_entry(state="waiting", started_at=None).started_at is None
    assert caplog.text == ""


def test_a_waiting_entry_keeps_the_start_of_the_attempt_it_was_interrupted_in():
    entry = make_entry(started_at="2026-09-27T01:00:00+00:00", interrupted=1)

    assert entry.started_at == dt.datetime(2026, 9, 27, 1, tzinfo=dt.timezone.utc)


def test_an_unreadable_enqueue_time_is_now():
    assert make_entry(enqueued_at="soon").enqueued_at == NOW


@pytest.mark.parametrize("not_before,expected", [
    ("2026-09-27T13:01:00+00:00", None),      # more than an hour ahead
    ("2026-09-27T12:59:00+00:00", dt.datetime(2026, 9, 27, 12, 59, tzinfo=dt.timezone.utc)),
    ("2026-09-27T13:00:00+00:00", dt.datetime(2026, 9, 27, 13, tzinfo=dt.timezone.utc)),
    ("later", None),
    ("2026-09-27T12:30:00", None),            # naive
    (None, None),
])
def test_not_before_further_than_an_hour_ahead_or_unreadable_is_dropped(not_before, expected):
    assert make_entry(not_before=not_before).not_before == expected


def test_last_start_keeps_known_providers_and_reads_the_rest_as_now(qfile):
    """Unreadable or future is now: that holds off one gap and lets go.
    Dropped, a start would go straight through; left in the future, the
    provider would wait for as long as it stayed there."""
    write_file(qfile, last_start={
        "youtube": "2026-09-27T11:50:00+00:00",
        "iview": "2026-09-27T13:00:00+00:00",
        "curiositystream": "whenever",
        "other": 7,
        "rtmp": "2026-09-27T11:50:00+00:00",
    })

    last = downloads.load(qfile, NOW).last_start

    assert last == {"youtube": dt.datetime(2026, 9, 27, 11, 50, tzinfo=dt.timezone.utc),
                    "iview": NOW, "curiositystream": NOW, "other": NOW}


def test_last_start_exactly_now_is_kept(qfile):
    write_file(qfile, last_start={"youtube": downloads.iso(NOW)})

    assert downloads.load(qfile, NOW).last_start == {"youtube": NOW}


def _dead(**over) -> dict:
    raw = {"until": "2026-09-30T12:00:00+00:00", "reason": "killed", "key": KEY,
           "series_title": "Mr. Men", "ident": "S02E05", "at": "2026-09-23T12:00:00+00:00"}
    raw.update(over)
    return raw


def test_a_dead_record_reads_back_as_written():
    record = downloads.validate_dead("youtube:WDNH9z_hJAw", _dead(), NOW)

    assert record == downloads.DeadRecord(
        video="youtube:WDNH9z_hJAw", until=dt.datetime(2026, 9, 30, 12, tzinfo=dt.timezone.utc),
        reason="killed", key=KEY, series_title="Mr. Men", ident="S02E05",
        at=dt.datetime(2026, 9, 23, 12, tzinfo=dt.timezone.utc))


def test_a_dead_record_beyond_the_window_is_clamped_to_it():
    far = downloads.validate_dead("youtube:x", _dead(until="2027-01-01T00:00:00+00:00"), NOW,
                                  retry_days=3)

    assert far.until == NOW + dt.timedelta(days=3)


def test_the_dead_window_defaults_to_configs_probe_retry_days():
    far = downloads.validate_dead("youtube:x", _dead(until="2027-01-01T00:00:00+00:00"), NOW)

    assert far.until == NOW + dt.timedelta(days=7)


@pytest.mark.parametrize("video,over", [
    ("youtube:x", {"until": "someday"}),
    ("youtube:x", {"until": "2026-09-30T12:00:00"}),
    ("youtube:x", {"reason": "bored"}),
    ("youtube:x", {"reason": ["killed"]}),
    ("YouTube:x", {}),
    ("youtube:a b", {}),
    ("youtube", {}),
    ("youtube:x\n", {}),
    ("p" * 33 + ":x", {}),
])
def test_a_dead_record_that_cant_be_read_is_dropped(video, over):
    assert downloads.validate_dead(video, _dead(**over), NOW) is None


def test_a_dead_record_that_isnt_a_dict_is_dropped():
    assert downloads.validate_dead("youtube:x", "killed", NOW) is None


def test_a_dead_record_with_an_unreadable_episode_still_excludes_its_video():
    record = downloads.validate_dead("youtube:x", _dead(key="nope", series_title=7, at="x",
                                                        ident="i" * 400), NOW)

    assert (record.key, record.series_title, record.at) == ("", "", None)
    assert len(record.ident) == downloads.TITLE_CHARS


def test_dead_records_go_through_validation_on_load(qfile):
    write_file(qfile, dead={"youtube:x": _dead(), "youtube:y": _dead(reason="bored")})

    assert list(downloads.load(qfile, NOW).dead) == ["youtube:x"]


# ── recent events ────────────────────────────────────────────────────────


def _event(**over) -> dict:
    raw = {"id": ID1, "key": KEY, "series_title": "Mr. Men", "ident": "S02E05",
           "episode_title": "Mr. Uppity", "origin": "cycle", "provider": "youtube",
           "video_id": "jMC66Cq9Hd4", "url": URL, "state": "grabbed", "detail": "fine",
           "at": "2026-09-27T11:00:00+00:00"}
    raw.update(over)
    return raw


def test_an_event_reads_back_as_written():
    assert downloads.validate_event(_event()) == downloads.Event(
        id=ID1, key=KEY, series_title="Mr. Men", ident="S02E05", episode_title="Mr. Uppity",
        origin="cycle", provider="youtube", video_id="jMC66Cq9Hd4", url=URL, state="grabbed",
        detail="fine", at=dt.datetime(2026, 9, 27, 11, tzinfo=dt.timezone.utc))


def test_an_event_with_an_unknown_state_is_dropped():
    assert downloads.validate_event(_event(state="exploded")) is None
    assert downloads.validate_event("grabbed") is None


def test_every_other_field_of_an_event_is_blanked_rather_than_trusted():
    """They go onto a page and into key comparisons. An event with a bad
    field still says what happened; the field just says nothing."""
    event = downloads.validate_event(_event(
        id="../x", key="1:x:1", series_title=7, ident=["S"], episode_title=None,
        origin="robot", provider="You Tube", video_id="$HOME", url="javascript:alert(1)",
        detail="d" * 600, at="2026-09-27T11:00:00"))

    assert dataclasses.astuple(event) == (
        "", "", "", "", "", "", "", "", "", "grabbed", "d" * downloads.DETAIL_CHARS, None)


def test_recent_keeps_the_newest_thirty_on_load(qfile):
    write_file(qfile, recent=[_event(detail=str(n)) for n in range(35)])

    recent = downloads.load(qfile, NOW).recent

    assert [e.detail for e in recent] == [str(n) for n in range(5, 35)]


def test_the_top_level_fields_are_read_and_checked(qfile):
    write_file(qfile, admitting=True, holding="h" * 300, updated="2026-09-27T11:59:00+00:00")

    snap = downloads.load(qfile, NOW)

    assert snap.admitting is True
    assert snap.holding == "h" * downloads.HOLDING_CHARS
    assert snap.updated == dt.datetime(2026, 9, 27, 11, 59, tzinfo=dt.timezone.utc)


def test_admitting_is_only_a_real_true(qfile):
    write_file(qfile, admitting="true", holding=7, updated="now")

    snap = downloads.load(qfile, NOW)

    assert (snap.admitting, snap.holding, snap.updated) == (False, "", None)


# ── D5: what reaches the file ────────────────────────────────────────────


def _full_snapshot() -> downloads.Snapshot:
    entry = make_entry(state="running", started_at="2026-09-27T09:00:00+00:00", token=TOKEN,
                       prior=[12, 34], kills=1, interrupted=2,
                       not_before="2026-09-27T12:30:00+00:00")
    manual = downloads.validate_entry("81189:2:6", {
        **sibling_raw(), "origin": "manual", "source_type": None, "source": "abciview",
        "prior": "unknown"}, NOW)
    return downloads.Snapshot(
        entries={KEY: entry, "81189:2:6": manual},
        dead={"youtube:x": downloads.validate_dead("youtube:x", _dead(), NOW)},
        recent=[downloads.validate_event(_event())],
        last_start={"youtube": dt.datetime(2026, 9, 27, 11, tzinfo=dt.timezone.utc)},
        admitting=True, holding="dry run",
        updated=dt.datetime(2026, 9, 27, 11, 59, tzinfo=dt.timezone.utc),
    )


def test_a_stored_snapshot_loads_back_identical(qfile):
    """Every field, each set to something other than its default, so a field
    left off the allowlist comes back different."""
    snap = _full_snapshot()

    assert downloads.store(qfile, snap)

    assert downloads.load(qfile, NOW) == snap


def test_the_allowlist_is_every_declared_field_but_the_key():
    """The key is the entries dict's own key, not a field inside it."""
    declared = {f.name for f in dataclasses.fields(downloads.Entry)} - {"key"}

    assert set(downloads.ENTRY_FIELDS) == declared


def test_nothing_off_the_allowlist_reaches_the_file(qfile):
    """What a Runner or the pump might one day hang on an entry — the resolved
    options with a paid source's password, yt-dlp's info dict, a pid — stays
    in memory. That includes a password put into the stored ytdl block, which
    is dropped while the player_client beside it is kept."""
    snap = _full_snapshot()
    entry = snap.entries[KEY]
    entry.password = "hunter2"
    entry.pid = 4242
    entry.info = {"title": "x"}
    entry.ytdl_opts = {"username": "me", "password": "hunter2"}
    entry.ytdl["password"] = "hunter2"
    snap.password = "hunter2"

    downloads.store(qfile, snap)
    text = qfile.read_text(encoding="utf-8")

    for word in ("hunter2", "pid", "4242", '"info"', "ytdl_opts", "password", "username"):
        assert word not in text
    assert json.loads(text)["entries"][KEY]["ytdl"] == {"player_client": "android"}


def test_a_ytdl_block_gone_bad_in_memory_is_written_empty(qfile):
    snap = _full_snapshot()
    snap.entries[KEY].ytdl = {"format": "a\nb"}
    snap.entries["81189:2:6"].ytdl = "android"

    downloads.store(qfile, snap)
    entries = json.loads(qfile.read_text(encoding="utf-8"))["entries"]

    assert entries[KEY]["ytdl"] == {} and entries["81189:2:6"]["ytdl"] == {}


def test_a_pid_in_the_file_is_not_written_back(qfile):
    write_file(qfile, entries={KEY: {**raw_entry(), "pid": 4242}}, pid=1)

    downloads.store(qfile, downloads.load(qfile, NOW))

    assert "pid" not in qfile.read_text(encoding="utf-8")


def test_unreadable_is_never_written(qfile):
    downloads.store(qfile, downloads.Snapshot(unreadable="it isn't JSON"))

    assert "unreadable" not in qfile.read_text(encoding="utf-8")


def test_dump_writes_only_known_providers_and_the_newest_thirty_events():
    snap = downloads.Snapshot(
        last_start={"youtube": NOW, "rtmp": NOW},
        recent=[downloads.validate_event(_event(detail=str(n))) for n in range(31)],
        admitting=1, holding="h" * 300)

    body = downloads.dump(snap)

    assert list(body["last_start"]) == ["youtube"]
    assert [e["detail"] for e in body["recent"]] == [str(n) for n in range(1, 31)]
    assert body["admitting"] is False
    assert len(body["holding"]) == downloads.HOLDING_CHARS
    assert body["version"] == 1


def test_store_replaces_the_file_and_leaves_no_tmp(tmp_path):
    path = tmp_path / "deep" / "er" / ".downloads.json"

    assert downloads.store(path, _full_snapshot())
    assert path.exists()
    assert not path.with_name(".downloads.json.tmp").exists()


def test_a_store_that_fails_says_so_and_leaves_the_old_file(qfile, monkeypatch):
    downloads.store(qfile, _full_snapshot())
    before = qfile.read_bytes()

    def full(src, dst):
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(downloads.os, "replace", full)

    assert downloads.store(qfile, downloads.Snapshot()) is False
    assert qfile.read_bytes() == before


def test_a_store_of_something_unwritable_says_so_rather_than_raising(qfile):
    snap = _full_snapshot()
    snap.entries[KEY].series_title = object()

    assert downloads.store(qfile, snap) is False


# ── nothing written through a link somebody left ─────────────────────────
#
# Every name this module writes is in a directory the web can write too, and
# the pump is root. A hard link stands in for a symlink on a box that can't
# make one (this one can't without developer mode): writing through either
# lands on the file it names, and unlinking either leaves that file alone.


def _plant_link(at, victim, *, symbolic=False):
    victim.write_bytes(b"original contents\n")
    try:
        (os.symlink if symbolic else os.link)(victim, at)
    except (OSError, NotImplementedError):
        pytest.skip("this box can't make that kind of link")


def _writes(tmp_path):
    """(what's written, how) for each of the four writers: the unreadable
    copy, store's .tmp, a report's .tmp, and the inbox's .tmp."""
    qfile = tmp_path / ".downloads.json"
    child_dir = tmp_path / ".downloads.d"
    child_dir.mkdir()
    asks = downloads.asks_file_for(qfile)

    def copy():
        qfile.write_bytes(b"#!/bin/sh\necho somebody else's bytes\n")
        downloads.load(qfile, NOW)

    return {
        "unreadable copy": (qfile.with_name(".downloads.json.unreadable"), copy),
        "store": (qfile.with_name(".downloads.json.tmp"),
                  lambda: downloads.store(qfile, _full_snapshot())),
        "report": (child_dir / f"{TOKEN}.json.tmp",
                   lambda: downloads.write_report(child_dir, TOKEN,
                                                  downloads.Report(TOKEN, "starting"))),
        "inbox": (asks.with_name(asks.name + ".tmp"),
                  lambda: downloads.ask(asks, "cancel", ID1, now=NOW)),
    }


WRITERS = ["unreadable copy", "store", "report", "inbox"]


@pytest.mark.parametrize("writer", WRITERS)
def test_a_hard_link_under_a_name_this_writes_is_replaced_not_written_through(tmp_path, writer):
    """The .unreadable copy's bytes are whatever the broken file held, so a
    write through a link there is anybody's content in any file the link
    names; the .tmp names carry this module's own JSON, which is still no
    business of the file a link names."""
    name, write = _writes(tmp_path)[writer]
    victim = tmp_path / "victim.txt"
    _plant_link(name, victim)

    write()

    assert victim.read_bytes() == b"original contents\n"


@pytest.mark.parametrize("writer", WRITERS)
def test_a_symlink_under_a_name_this_writes_is_replaced_not_followed(tmp_path, writer):
    """The same, with the symlink itself: POSIX, or Windows with the right
    to make one."""
    name, write = _writes(tmp_path)[writer]
    victim = tmp_path / "victim.txt"
    _plant_link(name, victim, symbolic=True)

    write()

    assert victim.read_bytes() == b"original contents\n"
    assert not (tmp_path / ".downloads.json").is_symlink()


def test_the_copy_replaces_whatever_was_under_its_name(qfile):
    """A regular file there is simply the last copy, and it's overwritten."""
    qfile.with_name(".downloads.json.unreadable").write_bytes(b"an older copy, much longer")
    qfile.write_bytes(b"x")

    downloads.load(qfile, NOW)

    assert qfile.with_name(".downloads.json.unreadable").read_bytes() == b"x"


def test_a_name_that_reappears_between_the_unlink_and_the_create_fails_the_write(qfile, monkeypatch):
    """O_EXCL: whatever is put back under the name in that window, the open
    refuses it rather than following it, and the store says it failed."""
    real = os.unlink

    def unlink_then_replant(path, *a, **k):
        try:
            real(path, *a, **k)
        finally:
            with open(path, "wb") as fh:   # somebody else, straight back in
                fh.write(b"planted")

    monkeypatch.setattr(downloads.os, "unlink", unlink_then_replant)

    assert downloads.store(qfile, _full_snapshot()) is False
    assert qfile.with_name(".downloads.json.tmp").read_bytes() == b"planted"


# ── D6-D8: the inbox ─────────────────────────────────────────────────────


@pytest.fixture
def asks(tmp_path):
    return tmp_path / ".downloads-asks.json"


@pytest.mark.parametrize("kind,ident_", [
    ("cancel", "../x"),
    ("cancel", ID1[:15]),
    ("cancel", ID1 + "a"),
    ("cancel", ID1.upper()),
    ("cancel", ID1 + "\n"),
    ("cancel", 7),
    ("cancel", "youtube:x"),
    ("forgive", "a:b c"),
    ("forgive", "YouTube:x"),
    ("forgive", "youtube"),
    ("forgive", ID1),
    ("delete", ID1),
    ("delete", "youtube:x"),
    (["cancel"], ID1),
])
def test_a_refused_ask_leaves_the_inbox_exactly_as_it_was(asks, kind, ident_):
    """Checked before anything is read or written: the page posting it has no
    auth in front of it."""
    assert downloads.ask(asks, kind, ident_, now=NOW) is False
    assert not asks.exists()

    downloads.ask(asks, "cancel", ID2, now=NOW)
    before = asks.read_bytes()
    assert downloads.ask(asks, kind, ident_, now=NOW) is False
    assert asks.read_bytes() == before


def test_an_ask_is_written_and_taken(asks):
    assert downloads.ask(asks, "cancel", ID1, now=NOW)
    assert downloads.ask(asks, "forgive", "youtube:WDNH9z_hJAw", now=NOW)

    taken = downloads.take_asks(asks)

    assert taken == downloads.Asks(cancel=frozenset({ID1}), forgive=frozenset({"youtube:WDNH9z_hJAw"}))
    assert json.loads(asks.read_text(encoding="utf-8")) == {"cancel": {}, "forgive": {}}
    assert not downloads.take_asks(asks)


def test_an_ask_records_when_it_was_made(asks):
    downloads.ask(asks, "cancel", ID1, now=NOW)

    assert json.loads(asks.read_text(encoding="utf-8"))["cancel"] == {ID1: downloads.iso(NOW)}


def test_an_ask_with_no_time_given_stamps_the_clock(asks):
    downloads.ask(asks, "cancel", ID1)

    stamp = dt.datetime.fromisoformat(json.loads(asks.read_text(encoding="utf-8"))["cancel"][ID1])
    assert abs(stamp - downloads.utcnow()) < dt.timedelta(minutes=1)


def test_the_inbox_keeps_the_newest_64_of_each_kind(asks):
    """And a second press moves an ask to the back, so it's the other one that
    ages out."""
    first, second = "1" * 16, "2" * 16
    downloads.ask(asks, "cancel", first, now=NOW)
    downloads.ask(asks, "cancel", second, now=NOW)
    downloads.ask(asks, "cancel", first, now=NOW)
    for n in range(63):
        downloads.ask(asks, "cancel", f"{n:016x}", now=NOW)
    downloads.ask(asks, "forgive", "youtube:x", now=NOW)

    held = json.loads(asks.read_text(encoding="utf-8"))

    assert len(held["cancel"]) == downloads.MAX_ASKS
    assert first in held["cancel"] and second not in held["cancel"]
    assert held["forgive"] == {"youtube:x": downloads.iso(NOW)}


def test_an_ask_that_cant_be_stored_says_so(asks, monkeypatch):
    def full(src, dst):
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(downloads.os, "replace", full)

    assert downloads.ask(asks, "cancel", ID1, now=NOW) is False


def test_take_does_not_swallow_an_ask_that_lands_while_it_is_claiming(asks, monkeypatch):
    """D7. The web and the loop read-modify-write this with no lock. take
    re-reads before clearing and removes only what it claimed, so a press that
    lands in between is still there afterwards."""
    downloads.ask(asks, "cancel", ID1, now=NOW)
    real = downloads._load_asks
    raced: list = []

    def load_then_race(p):
        data = real(p)
        if not raced:
            raced.append(1)
            downloads.ask(p, "cancel", ID2, now=NOW)
            downloads.ask(p, "forgive", "youtube:x", now=NOW)
        return data

    monkeypatch.setattr(downloads, "_load_asks", load_then_race)

    assert downloads.take_asks(asks) == downloads.Asks(cancel=frozenset({ID1}))
    assert downloads.take_asks(asks) == downloads.Asks(cancel=frozenset({ID2}),
                                                       forgive=frozenset({"youtube:x"}))


def test_an_ask_that_cant_be_cleared_is_left_where_it_is_not_handed_out(asks, monkeypatch):
    """D8. Nothing is claimed that couldn't be cleared."""
    downloads.ask(asks, "cancel", ID1, now=NOW)
    before = asks.read_bytes()

    def full(src, dst):
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(downloads.os, "replace", full)

    assert not downloads.take_asks(asks)
    assert asks.read_bytes() == before

    monkeypatch.undo()
    assert downloads.take_asks(asks).cancel == {ID1}


def test_taking_from_an_empty_inbox_writes_nothing(asks):
    assert downloads.take_asks(asks) == downloads.Asks()
    assert not asks.exists()


@pytest.mark.parametrize("body", [b"", b"x", b"[]", b"null", b"[" * 5000,
                                  b'{"cancel": 7, "forgive": ["youtube:x"]}'])
def test_a_garbage_inbox_holds_no_asks(asks, body):
    asks.write_bytes(body)

    assert downloads.take_asks(asks) == downloads.Asks()


def test_an_inbox_over_its_cap_holds_no_asks(asks):
    body = json.dumps({"cancel": {ID1: ""}})
    asks.write_text(body + " " * (downloads.MAX_ASKS_BYTES - len(body) + 1), encoding="utf-8")

    assert downloads.take_asks(asks) == downloads.Asks()


def test_asks_of_the_wrong_shape_are_never_handed_out(asks):
    """Somebody else's write can put anything in the halves; take hands the
    pump only idents it can use, each in its own half."""
    asks.write_text(json.dumps({
        "cancel": {ID1: "t", "../x": "t", "youtube:x": "t", ID2: ["t"]},
        "forgive": {"youtube:x": "t", ID1 + "0": "t", "a b:c": "t"},
    }), encoding="utf-8")

    assert downloads.take_asks(asks) == downloads.Asks(cancel=frozenset({ID1, ID2}),
                                                       forgive=frozenset({"youtube:x"}))


@pytest.mark.parametrize("kind", [stat.S_IFIFO, stat.S_IFLNK], ids=["fifo", "symlink"])
def test_an_inbox_that_isnt_a_regular_file_holds_no_asks(asks, monkeypatch, kind):
    """A FIFO there would hang the loop's take until somebody wrote to it. The
    inbox holds a real ask, so only the lstat check can make it read empty."""
    downloads.ask(asks, "cancel", ID1, now=NOW)
    _lstat_says(monkeypatch, kind)

    assert downloads.take_asks(asks) == downloads.Asks()
    assert downloads.pending_asks(asks) == downloads.Asks()


def test_pending_asks_are_what_is_waiting_and_reading_them_claims_nothing(asks):
    """The web's banner reads this: "asked to cancel" while the id is still
    here. Reading must neither clear the inbox nor write it at all."""
    assert downloads.pending_asks(asks) == downloads.Asks()
    assert not asks.exists()

    downloads.ask(asks, "cancel", ID1, now=NOW)
    downloads.ask(asks, "forgive", "youtube:x", now=NOW)
    before = asks.read_bytes()

    expected = downloads.Asks(cancel=frozenset({ID1}), forgive=frozenset({"youtube:x"}))
    assert downloads.pending_asks(asks) == expected
    assert asks.read_bytes() == before
    assert downloads.take_asks(asks) == expected
    assert downloads.pending_asks(asks) == downloads.Asks()


def test_pending_asks_are_filtered_as_take_filters_them(asks):
    asks.write_text(json.dumps({"cancel": {ID1: "t", "../x": "t"}, "forgive": {"a b:c": "t"}}),
                    encoding="utf-8")

    assert downloads.pending_asks(asks) == downloads.Asks(cancel=frozenset({ID1}))
    asks.write_bytes(b"[" * 5000)
    assert downloads.pending_asks(asks) == downloads.Asks()


# ── D9: whose servers ────────────────────────────────────────────────────


@pytest.mark.parametrize("source_type,url,expected", [
    (None, "https://m.youtube.com/watch?v=x", "youtube"),
    (None, "https://youtu.be/x", "youtube"),
    (None, "https://youtube.com/watch?v=x", "youtube"),
    (None, "https://WWW.YouTube.com./watch?v=x", "youtube"),
    (None, "https://www.youtube-nocookie.com/embed/x", "youtube"),
    (None, "https://iview.abc.net.au/video/X", "iview"),
    (None, "https://curiositystream.com/video/1", "curiositystream"),
    (None, "https://app.curiositystream.com/video/1", "curiositystream"),
    (None, "https://evil-youtube.com/watch?v=x", "other"),
    (None, "https://youtube.com.evil/watch?v=x", "other"),
    (None, "https://notyoutu.be/x", "other"),
    (None, "https://abc.net.au/iview", "other"),
    (None, "http://[::1", "other"),
    (None, None, "other"),
    ("iview", "https://www.youtube.com/watch?v=x", "iview"),
    ("youtube", "https://iview.abc.net.au/video/X", "youtube"),
    ("abciview", "https://iview.abc.net.au/video/X", "iview"),
    (["youtube"], "https://iview.abc.net.au/video/X", "iview"),
])
def test_provider_for(source_type, url, expected):
    assert downloads.provider_for(source_type, url) == expected


def test_the_built_in_gaps_and_caps_and_configs_overrides(tmp_path):
    cfg = make_cfg(tmp_path)

    assert [downloads.gap_minutes(cfg, p) for p in ("youtube", "iview", "curiositystream", "tenplay", "other")] \
        == [10, 5, 30, 15, 10]
    assert downloads.gap_minutes(cfg, "vimeo") == downloads.OTHER_GAP_MINUTES
    assert downloads.max_concurrent(cfg, "curiositystream") == 1
    assert downloads.max_concurrent(cfg, "tenplay") == 1
    assert downloads.max_concurrent(cfg, "youtube") is None

    cfg = make_cfg(tmp_path, providers={
        "youtube": ProviderSpec(gap_minutes=0, max_concurrent=3),
        "curiositystream": ProviderSpec(max_concurrent=50),
        "other": ProviderSpec(gap_minutes=2.5),
    })

    assert downloads.gap_minutes(cfg, "youtube") == 0, "0 is no gap, not the default"
    assert downloads.gap_minutes(cfg, "other") == 2.5
    assert downloads.gap_minutes(cfg, "curiositystream") == 30
    assert downloads.max_concurrent(cfg, "youtube") == 3
    assert downloads.max_concurrent(cfg, "curiositystream") == 50


# ── D10: the questions, over a snapshot and through a View ───────────────

STEM6 = "Mr. Men - S02E06 - Mr. Worry" + TAIL
STEM7 = "Mr. Men - S02E07 - Mr. Dizzy" + TAIL


def _query_snapshot() -> downloads.Snapshot:
    def entry(ep, eid, video, **over):
        over.setdefault("url", f"https://www.youtube.com/watch?v={video}")
        return downloads.validate_entry(f"81189:2:{ep}", raw_entry(
            id=eid, episode=ep, video_id=video, **over), NOW)

    running = {"state": "running", "started_at": "2026-09-27T11:00:00+00:00"}
    entries = [
        entry(5, "1" * 16, "aaa"),
        entry(6, "2" * 16, "bbb", stem=STEM6, token=TOKEN, **running),
        entry(7, "3" * 16, "ccc", stem=STEM7, token=TOKEN2, state="importing",
              started_at="2026-09-27T11:00:00+00:00"),
        entry(8, "4" * 16, "ABC123", origin="manual", source_type=None, source="abciview",
              url="https://iview.abc.net.au/video/ABC123"),
    ]
    dead = {
        "youtube:ddd": _dead(key="81189:2:9", until="2026-09-28T12:00:00+00:00"),
        "youtube:eee": _dead(key="81189:2:9", until="2026-09-27T11:00:00+00:00"),
        "youtube:fff": _dead(key="81189:2:9", until="2026-09-30T12:00:00+00:00"),
        "youtube:ggg": _dead(key="81189:2:10", until=downloads.iso(NOW)),
    }
    return downloads.Snapshot(
        entries={e.key: e for e in entries},
        dead={v: downloads.validate_dead(v, r, NOW) for v, r in dead.items()})


def test_partition_holds_what_the_queue_has_and_keeps_the_order():
    snap = _query_snapshot()
    wanted = [episode(season=2, number=n) for n in (10, 6, 5, 11)]

    held, rest = downloads.partition(snap, 81189, wanted)

    assert [(ep.number, entry.key) for ep, entry in held] == [(6, "81189:2:6"), (5, "81189:2:5")]
    assert [ep.number for ep in rest] == [10, 11]
    assert downloads.partition(snap, 1, wanted) == ([], wanted)


def test_excluded_videos_are_the_active_ones_and_the_live_dead_ones():
    """Expired isn't excluded, and until == now has expired. A manual abciview
    entry is listed under its source and its provider, which is what a
    scheduled iview candidate's source is."""
    assert downloads.excluded_videos(_query_snapshot(), NOW) == {
        "youtube:aaa", "youtube:bbb", "youtube:ccc", "abciview:ABC123", "iview:ABC123",
        "youtube:ddd", "youtube:fff"}


def test_temp_stems_are_every_active_entrys_and_owned_stems_only_the_started():
    snap = _query_snapshot()

    assert downloads.temp_stems(snap) == {
        temp_stem("youtube", "aaa"), temp_stem("youtube", "bbb"), temp_stem("youtube", "ccc"),
        temp_stem("abciview", "ABC123")}
    assert downloads.owned_stems(snap) == {STEM6, STEM7}


def test_dead_for_finds_the_longest_live_record_for_the_episode():
    snap = _query_snapshot()

    assert downloads.dead_for(snap, "81189:2:9", NOW).video == "youtube:fff"
    assert downloads.dead_for(snap, "81189:2:10", NOW) is None, "until == now has expired"
    assert downloads.dead_for(snap, KEY, NOW) is None


def test_dead_for_skips_an_expired_record_even_when_it_is_the_only_one():
    snap = downloads.Snapshot(dead={"youtube:eee": downloads.validate_dead(
        "youtube:eee", _dead(until="2026-09-27T11:00:00+00:00"), NOW)})

    assert downloads.dead_for(snap, KEY, NOW) is None


def test_entry_for():
    snap = _query_snapshot()

    assert downloads.entry_for(snap, "81189:2:6").video_id == "bbb"
    assert downloads.entry_for(snap, "1:1:1") is None


@pytest.mark.parametrize("history,expected", [
    ([("failed", KEY), ("grabbed", KEY)], None),
    ([("grabbed", KEY), ("failed", KEY)], "failed"),
    ([("failed", KEY), ("grabbed", "81189:2:6")], "failed"),
    ([("failed", "81189:2:6")], None),
    ([("killed", KEY)], None),
    ([], None),
])
def test_last_failure_is_the_newest_event_for_the_episode_if_it_failed(history, expected):
    snap = downloads.Snapshot(recent=[downloads.validate_event(_event(state=s, key=k))
                                      for s, k in history])

    found = downloads.last_failure(snap, KEY)

    assert (found.state if found else None) == expected


def _report(child_dir, token, phase, **extra):
    child_dir.mkdir(parents=True, exist_ok=True)
    (child_dir / f"{token}.json").write_text(json.dumps({"token": token, "phase": phase, **extra}),
                                             encoding="utf-8")


def test_unfinished_counts_waiting_and_running_until_the_child_says_importing(tmp_path):
    """Importing holds no place, and nor does a child that says it finished
    before the pump has reaped it."""
    tokens = [f"{n:016x}" for n in range(4)]
    phases = ["downloading", "importing", "finished", None]
    entries = {}
    for n, (token, phase) in enumerate(zip(tokens, phases), start=10):
        entries[f"81189:2:{n}"] = downloads.validate_entry(f"81189:2:{n}", raw_entry(
            id=token, episode=n, state="running", token=token,
            started_at="2026-09-27T11:00:00+00:00"), NOW)
        if phase:
            _report(tmp_path, token, phase)
    snap = downloads.Snapshot(entries={
        **entries,
        KEY: make_entry(id="a" * 16),
        "81189:2:6": downloads.validate_entry("81189:2:6", {**sibling_raw(), "state": "importing",
                                                            "token": "b" * 16}, NOW),
        "81189:2:7": downloads.validate_entry("81189:2:7", raw_entry(
            id="c" * 16, episode=7, state="running", token=None), NOW),
    })

    # waiting, running downloading, running with no report, running with no token
    assert downloads.unfinished(snap, tmp_path) == 4


def test_tally_counts_every_state():
    assert downloads.tally(_query_snapshot()) == {"waiting": 2, "running": 1, "importing": 1}
    assert downloads.tally(downloads.Snapshot()) == {"waiting": 0, "running": 0, "importing": 0}


def test_the_view_answers_every_question_as_the_functions_do_and_changes_nothing():
    snap = _query_snapshot()
    view = downloads.View(snap, NOW)
    before = dataclasses.replace(snap, entries=dict(snap.entries))

    assert isinstance(view, downloads.Queue)
    assert view.admitting(types.SimpleNamespace(queue=QueueSpec(enabled=True))) is False
    wanted = [episode(season=2, number=n) for n in (5, 10)]
    assert view.partition(81189, wanted) == downloads.partition(snap, 81189, wanted)
    assert view.excluded_videos() == downloads.excluded_videos(snap, NOW)
    assert view.dead_for("81189:2:9").video == "youtube:fff"
    assert view.temp_stems() == downloads.temp_stems(snap)
    assert view.owned_stems() == {STEM6, STEM7}
    assert view.entry_for("81189:2:5").video_id == "aaa"
    assert view.last_failure(KEY) is None
    with pytest.raises(RuntimeError):
        view.offer(None, None)
    assert view.promote("81189:2:5", "run-now") is None
    assert snap == before
    assert snap.entries["81189:2:5"].origin == "cycle"


def test_a_view_uses_the_time_it_was_given_for_expiry():
    """Its `now` is fixed when it's read, not the wall clock's."""
    snap = _query_snapshot()

    assert downloads.View(snap, NOW + dt.timedelta(days=2)).dead_for("81189:2:9").video == "youtube:fff"
    assert downloads.View(snap, NOW + dt.timedelta(days=4)).dead_for("81189:2:9") is None
    assert "youtube:ddd" not in downloads.View(snap, NOW + dt.timedelta(days=2)).excluded_videos()


def test_a_view_is_only_loaded_when_there_is_a_file(qfile):
    assert downloads.View.load_if_present(None, NOW) is None
    assert downloads.View.load_if_present(qfile, NOW) is None

    write_file(qfile, entries={KEY: raw_entry()})
    view = downloads.View.load_if_present(qfile, NOW)

    assert view.entry_for(KEY).video_id == "jMC66Cq9Hd4"


def test_a_view_of_a_garbage_file_is_empty_and_writes_nothing(qfile):
    qfile.write_bytes(b"x")

    view = downloads.View.load_if_present(qfile, NOW)

    assert view.temp_stems() == frozenset()
    assert qfile.read_bytes() == b"x"
    assert not qfile.with_name(".downloads.json.unreadable").exists()


def test_a_view_honours_the_dead_window_it_is_given(qfile):
    write_file(qfile, dead={"youtube:x": _dead(until="2026-10-27T00:00:00+00:00")})

    view = downloads.View.load_if_present(qfile, NOW, retry_days=1)

    assert view.snapshot.dead["youtube:x"].until == NOW + dt.timedelta(days=1)


# ── start order, and the changes the pump makes ──────────────────────────


def test_priority_is_manual_then_run_now_then_a_scan_then_time_then_key():
    def entry(key, origin, enqueued, not_before=None):
        tvdb, season, ep = map(int, key.split(":"))
        return downloads.Entry(
            key=key, id=ID1, state="waiting", origin=origin, tvdb_id=tvdb, season=season,
            episode=ep, series_title="", episode_title="", source_type=None, source="s",
            video_id="v", url=URL, stem=STEM, ytdl={},
            enqueued_at=NOW + dt.timedelta(minutes=enqueued),
            not_before=None if not_before is None else NOW + dt.timedelta(minutes=not_before))

    entries = [
        entry("1:1:9", "cycle", 0),
        entry("1:1:8", "cycle", 0),
        entry("1:1:7", "cycle", -5, not_before=20),
        entry("1:1:6", "cycle", 5),
        entry("1:1:5", "run-now", 30),
        entry("1:1:4", "manual", 60),
        entry("1:1:66", "cycle", 2, not_before=5),
    ]

    # 66 and 6 may both start at +5; 66 was queued first, and goes first
    # though its key sorts after. 8 and 9 tie on both times and go by key.
    # 7 was queued first of all but may not start till +20
    assert [e.key for e in sorted(entries, key=downloads.priority)] == [
        "1:1:4", "1:1:5", "1:1:8", "1:1:9", "1:1:66", "1:1:6", "1:1:7"]


def test_prune_drops_expired_dead_records_and_trims_recent():
    snap = _query_snapshot()
    snap.recent = [downloads.validate_event(_event(detail=str(n))) for n in range(35)]

    assert downloads.prune(snap, NOW) is True

    assert set(snap.dead) == {"youtube:ddd", "youtube:fff"}
    assert [e.detail for e in snap.recent] == [str(n) for n in range(5, 35)]
    assert downloads.prune(snap, NOW) is False


def test_prune_with_only_expired_records_or_only_long_recent_says_it_changed():
    snap = downloads.Snapshot(dead={"youtube:x": downloads.validate_dead(
        "youtube:x", _dead(until=downloads.iso(NOW)), NOW)})
    assert downloads.prune(snap, NOW) is True and snap.dead == {}

    snap = downloads.Snapshot(recent=[downloads.validate_event(_event())] * 31)
    assert downloads.prune(snap, NOW) is True and len(snap.recent) == 30


def test_add_event_keeps_the_newest_thirty():
    snap = downloads.Snapshot(recent=[downloads.validate_event(_event(detail=str(n)))
                                      for n in range(30)])

    downloads.add_event(snap, downloads.validate_event(_event(detail="new")))

    assert len(snap.recent) == 30
    assert snap.recent[0].detail == "1" and snap.recent[-1].detail == "new"


def test_an_event_for_a_manual_iview_grab_names_its_provider_by_host():
    entry = make_entry(origin="manual", source_type=None, source="abciview",
                       url="https://iview.abc.net.au/video/NC1", video_id="NC1")

    event = downloads.event_for(entry, "failed", "x" * 600, NOW)

    assert (event.id, event.key, event.ident, event.provider, event.video_id, event.state) == (
        ID1, KEY, "S02E05", "iview", "NC1", "failed")
    assert event.detail == "x" * downloads.DETAIL_CHARS
    assert event.at == NOW
    assert downloads.validate_event(downloads.dump(downloads.Snapshot(recent=[event]))["recent"][0]) \
        == event


def test_remember_dead_keys_by_provider_not_source():
    """A manual iview grab's source is abciview; a scan's iview candidate for
    the same house number must still find it skipped."""
    snap = downloads.Snapshot()
    entry = make_entry(origin="manual", source_type=None, source="abciview",
                       url="https://iview.abc.net.au/video/NC1", video_id="NC1")

    record = downloads.remember_dead(snap, entry, "killed", NOW, retry_days=3)

    assert snap.dead == {"iview:NC1": record}
    assert record.until == NOW + dt.timedelta(days=3)
    assert (record.reason, record.key, record.ident, record.at) == ("killed", KEY, "S02E05", NOW)
    assert "iview:NC1" in downloads.excluded_videos(snap, NOW)


@pytest.mark.parametrize("days", [100_000_000, 3_000_000, downloads.RETRY_DAYS_CEILING + 1])
def test_a_window_too_big_for_a_date_is_a_century_not_an_overflow(days):
    """probe_retry_days is loaded with a bare int(), and for the probe cache a
    huge one is a fair way to say "never again". Added to a datetime it is past
    year 9999: the pump's second kill raised OverflowError on every tick trying
    to remember the video, and the load of any file holding a dead record did
    the same. Both go through retry_window now."""
    snap = downloads.Snapshot()
    entry = make_entry()
    ceiling = NOW + dt.timedelta(days=downloads.RETRY_DAYS_CEILING)

    record = downloads.remember_dead(snap, entry, "killed", NOW, retry_days=days)
    loaded = downloads.validate_dead("youtube:x", _dead(until="2199-01-01T00:00:00+00:00"), NOW,
                                     retry_days=days)

    # 2199 is further off than a century from 2026, so the loaded record is
    # held to the same ceiling rather than overflowing on the way there
    assert record.until == ceiling
    assert loaded.until == ceiling


@pytest.mark.parametrize("days", [0, -1, None, True, 7.5, "7"])
def test_a_window_that_isnt_a_positive_whole_number_is_configs_default(days):
    """0 would clamp every record's until to now and expire the lot as they
    were written; a stand-in config's None would be a TypeError."""
    assert downloads.retry_window(days) == downloads.DEFAULT_RETRY_DAYS
    record = downloads.remember_dead(downloads.Snapshot(), make_entry(), "killed", NOW,
                                     retry_days=days)
    assert record.until == NOW + dt.timedelta(days=downloads.DEFAULT_RETRY_DAYS)


def test_the_exit_codes_both_ends_use_are_one_definition():
    """fetchone sets them and the pump reads them. Each used to keep its own
    four constants, which agreed only because nobody had changed one yet."""
    from reefarr import fetchone, pump

    for name in ("EXIT_OK", "EXIT_FAILED", "EXIT_REFUSED", "EXIT_NOT_STARTED"):
        assert getattr(fetchone, name) is getattr(downloads, name)
        assert getattr(pump, name) is getattr(downloads, name)
    assert (downloads.EXIT_OK, downloads.EXIT_FAILED, downloads.EXIT_REFUSED,
            downloads.EXIT_NOT_STARTED) == (0, 20, 21, 22)


def test_entry_properties():
    entry = make_entry()

    assert entry.provider == "youtube"
    assert entry.temp_stem == temp_stem("youtube", "jMC66Cq9Hd4")
    assert entry.dead_key == "youtube:jMC66Cq9Hd4"
    assert entry.ident == "S02E05"
    assert downloads.ident(2026, 3) == "S2026E03"


# ── offers ───────────────────────────────────────────────────────────────


def _offer(**over) -> downloads.Offer:
    fields = dict(key=KEY, tvdb_id=81189, season=2, episode=5, series_title="Mr. Men",
                  episode_title="Mr. Uppity", stem=STEM, source="youtube", source_type="youtube",
                  video_id="jMC66Cq9Hd4", url=URL, ytdl={"player_client": "android"}, origin="cycle")
    fields.update(over)
    return downloads.Offer(**fields)


def test_an_offer_becomes_a_new_waiting_entry():
    entry = downloads.entry_from_offer(_offer(), NOW, ID2)

    assert entry == downloads.Entry(
        key=KEY, id=ID2, state="waiting", origin="cycle", tvdb_id=81189, season=2, episode=5,
        series_title="Mr. Men", episode_title="Mr. Uppity", source_type="youtube",
        source="youtube", video_id="jMC66Cq9Hd4", url=URL, stem=STEM,
        ytdl={"player_client": "android"}, enqueued_at=NOW, prior=None)


@pytest.mark.parametrize("over", [{"stem": "../x"}, {"ytdl": {"exec_cmd": "x"}},
                                  {"origin": "robot"}, {"key": "81189:2:6"}])
def test_an_offer_that_fails_validation_is_no_entry(over):
    assert downloads.entry_from_offer(_offer(**over), NOW, ID2) is None


def test_a_real_release_name_can_be_too_long_for_the_queue():
    """naming.release_name has no length limit, and a real episode title can
    push the name past STEM_BYTES while the name and ".mkv" still fit in 255
    bytes, so it would have downloaded inline. `unusable` is a verdict the
    Runner meets, and this pins that the docstring saying so stays true."""
    title ="Warum fährt ein Müllwagen " + "den ganzen Tag " * 9 + "durchs Dorf?"   # 248 bytes
    stem = naming.release_name("Die Sendung mit der Maus", 2026, 23, title, 720, "avc1", "mp4a",
                               "youtube")
    size = len(stem.encode("utf-8"))
    assert downloads.STEM_BYTES < size and size + len(".mkv") <= 255, size

    offer = _offer(key="100:2026:23", tvdb_id=100, season=2026, episode=23, stem=stem)

    assert downloads.entry_from_offer(offer, NOW, ID2) is None
    shorter = naming.release_name("Die Sendung mit der Maus", 2026, 23, title, 720, "avc1", "mp4a",
                                  "youtube", include_title=False)
    assert downloads.entry_from_offer(_offer(key="100:2026:23", tvdb_id=100, season=2026,
                                             episode=23, stem=shorter), NOW, ID2) is not None


def test_an_offer_has_nowhere_to_put_resolved_options():
    names = {f.name for f in dataclasses.fields(downloads.Offer)}

    assert not names & {"ytdl_opts", "password", "username", "info"}
    assert downloads.VERDICTS == ("queued", "full", "held", "unusable", "unsaved")


# ── the child's payload ──────────────────────────────────────────────────


def _running(**over) -> downloads.Entry:
    return make_entry(state="running", token=TOKEN, started_at="2026-09-27T11:00:00+00:00", **over)


def test_a_payload_carries_the_entry_and_the_protected_stems_and_parses_back():
    sib = temp_stem("youtube", "8wanaz8aj2g")
    data = downloads.child_payload(_running(), [sib, "garbage", "../x", ".tvg-", sib, 7])

    payload = downloads.parse_payload(data)

    assert payload == downloads.Payload(
        key=KEY, id=ID1, origin="cycle", tvdb_id=81189, season=2, episode=5,
        series_title="Mr. Men", episode_title="Mr. Uppity", source_type="youtube",
        source="youtube", video_id="jMC66Cq9Hd4", url=URL, stem=STEM,
        ytdl={"player_client": "android"}, token=TOKEN,
        started_at=dt.datetime(2026, 9, 27, 11, tzinfo=dt.timezone.utc), protect=(sib,))
    assert payload.ident == "S02E05"
    assert set(json.loads(data)) == {*downloads.PAYLOAD_FIELDS, "protect"}


def test_a_payload_never_carries_what_isnt_on_its_list():
    entry = _running()
    entry.ytdl_opts = {"username": "me", "password": "hunter2"}
    entry.ytdl["password"] = "hunter2"
    entry.pid = 4242

    text = downloads.child_payload(entry, []).decode()

    for word in ("hunter2", "password", "ytdl_opts", "4242", "pid", "prior", "kills"):
        assert word not in text
    assert json.loads(text)["ytdl"] == {"player_client": "android"}


def test_an_entry_without_a_token_or_a_start_isnt_sent():
    with pytest.raises(ValueError):
        downloads.child_payload(make_entry(started_at="2026-09-27T11:00:00+00:00"), [])
    entry = _running()
    entry.started_at = None
    with pytest.raises(ValueError):
        downloads.child_payload(entry, [])


def test_a_payload_of_64_kib_or_more_isnt_built():
    many = [f".tvg-{'a' * 200}-{n}" for n in range(400)]

    with pytest.raises(ValueError):
        downloads.child_payload(_running(), many)


def _payload(**over) -> bytes:
    body = json.loads(downloads.child_payload(_running(), []))
    body.update(over)
    return json.dumps({k: v for k, v in body.items() if v is not _ABSENT}).encode()


@pytest.mark.parametrize("data", [
    _payload(stem="../evil"),
    _payload(token="../x"),
    _payload(token=None),
    _payload(token=_ABSENT),
    _payload(started_at=_ABSENT),
    _payload(started_at="2026-09-27T11:00:00"),
    _payload(protect="x"),
    _payload(protect=""),
    _payload(protect=["../x"]),
    _payload(protect=[".tvg-"]),
    _payload(protect=[".tvg-youtube-abc\n"]),
    _payload(protect=_ABSENT),
    _payload(key="81189:2:6"),
    _payload(key=81189),
    _payload(key=None),
    _payload(key=["81189:2:5"]),
    _payload(source_type="rtmp"),
    b"x",
    b"[" * 5000,
    b"[]",
    b"\xff",
    "a str, not bytes",
])
def test_a_hostile_payload_is_refused_with_a_reason(data):
    reason = downloads.parse_payload(data)

    assert isinstance(reason, str) and reason


def test_a_payload_of_64_kib_is_refused_and_one_byte_less_is_read():
    body = _payload()
    padded = body[:-1] + b" " * (downloads.MAX_PAYLOAD_BYTES - len(body)) + b"}"

    assert len(padded) == downloads.MAX_PAYLOAD_BYTES
    assert "64 KiB" in downloads.parse_payload(padded)
    assert isinstance(downloads.parse_payload(padded[:-2] + b"}"), downloads.Payload)


def test_whatever_protect_list_the_pump_builds_the_child_accepts():
    """Manual grabs are admitted past the queue's limit, so the number of
    siblings has no ceiling but the payload's 64 KiB. A count the child held
    the list to and the pump didn't would make every child past it refuse
    its own payload (exit 21, and each entry dropped as refused) rather than
    download. 300 is past any count a reader might pick from the limit."""
    siblings = [temp_stem("manual", f"url-{n:016x}") for n in range(300)]

    payload = downloads.parse_payload(downloads.child_payload(_running(), siblings))

    assert isinstance(payload, downloads.Payload)
    assert payload.protect == tuple(sorted(siblings))


def test_a_payload_that_isnt_bytes_says_so():
    """Not just refused as not-JSON by accident of bytes() raising: the child
    reads stdin as bytes, and anything else is a bug worth naming."""
    assert downloads.parse_payload(_payload().decode()) == "the payload isn't bytes"


def test_a_payload_names_the_field_and_not_the_value():
    reason = downloads.parse_payload(_payload(video_id="$SONARR_API_KEY"))

    assert "video_id" in reason and "SONARR" not in reason


# ── D11: the child's report ──────────────────────────────────────────────


def test_a_report_written_by_the_child_reads_back_whole(tmp_path):
    entry = _running()
    report = downloads.Report(
        token=TOKEN, phase="finished", updated=NOW, last_bytes_at=NOW - dt.timedelta(seconds=5),
        downloaded_bytes=123, total_bytes=456, speed=1.5e5, eta=30, percent=27.0,
        final_name=STEM + ".mkv", outcome=downloads.Outcome("stuck", "Sonarr wouldn't take it"))

    assert downloads.write_report(tmp_path / ".downloads.d", TOKEN, report)

    assert downloads.read_report(tmp_path / ".downloads.d", TOKEN, entry) == report
    assert not (tmp_path / ".downloads.d" / f"{TOKEN}.json.tmp").exists()


def test_a_report_is_written_with_its_numbers_made_safe(tmp_path):
    report = downloads.Report(token=TOKEN, phase="downloading", speed=float("nan"),
                              eta=float("inf"), percent=float("nan"), downloaded_bytes=-1,
                              total_bytes=True)

    assert downloads.write_report(tmp_path, TOKEN, report)

    raw = json.loads((tmp_path / f"{TOKEN}.json").read_text(encoding="utf-8"))
    assert (raw["speed"], raw["eta"], raw["percent"], raw["downloaded_bytes"], raw["total_bytes"]) \
        == (None, None, None, None, None)


@pytest.mark.parametrize("token,report_token", [("../x", "../x"), (TOKEN, TOKEN2), (None, None)])
def test_a_report_under_the_wrong_name_isnt_written(tmp_path, token, report_token):
    report = downloads.Report(token=report_token, phase="starting")

    assert downloads.write_report(tmp_path, token, report) is False
    assert list(tmp_path.iterdir()) == []


def test_a_report_that_cant_be_written_says_so_and_doesnt_raise(tmp_path, monkeypatch):
    def full(src, dst):
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(downloads.os, "replace", full)

    assert downloads.write_report(tmp_path, TOKEN, downloads.Report(TOKEN, "starting")) is False


def test_report_paths_come_from_a_valid_token_only(tmp_path):
    assert downloads.report_path(tmp_path, TOKEN) == tmp_path / f"{TOKEN}.json"
    for bad in ("../x", TOKEN.upper(), TOKEN + "\n", None):
        with pytest.raises(ValueError):
            downloads.report_path(tmp_path, bad)


@pytest.mark.parametrize("name,matches", [
    (f"{TOKEN}.json", True), (f"{TOKEN}.json.tmp", True), (f"{TOKEN.upper()}.json", False),
    ("x.json", False), (f"{TOKEN}.json.bak", False), (f"{TOKEN}.json\n", False)])
def test_report_names(name, matches):
    assert bool(downloads.REPORT_NAME.fullmatch(name)) is matches


def _read(tmp_path, body, entry=None, token=TOKEN):
    path = tmp_path / f"{token}.json"
    path.write_bytes(body if isinstance(body, bytes) else json.dumps(body).encode())
    return downloads.read_report(tmp_path, token, entry or _running())


def test_a_report_under_another_token_says_nothing(tmp_path):
    """Copied to another entry's name, it would vouch for that entry."""
    assert _read(tmp_path, {"token": TOKEN2, "phase": "finished"}) is None


def test_a_report_for_a_token_that_isnt_the_entrys_isnt_read(tmp_path):
    (tmp_path / f"{TOKEN2}.json").write_text(json.dumps({"token": TOKEN2, "phase": "importing"}))

    assert downloads.read_report(tmp_path, TOKEN2, _running()) is None
    assert downloads.read_report(tmp_path, None, make_entry()) is None


def test_a_report_is_only_looked_for_under_a_valid_token(tmp_path):
    """Even when the entry agrees: an entry built in memory with a path for a
    token must not point the read outside the directory."""
    child_dir = tmp_path / ".downloads.d"
    child_dir.mkdir()
    (tmp_path / "x.json").write_text(json.dumps({"token": "../x", "phase": "finished"}))
    entry = dataclasses.replace(_running(), token="../x")

    assert downloads.read_report(child_dir, "../x", entry) is None


@pytest.mark.parametrize("body", [b"", b"x", b"[" * 5000, b"[]", b"\xff",
                                  json.dumps({"token": TOKEN, "phase": "exploded"}).encode(),
                                  json.dumps({"token": TOKEN}).encode()])
def test_a_report_that_says_nothing_readable_is_none(tmp_path, body):
    assert _read(tmp_path, body) is None


def test_a_report_over_64_kib_is_none(tmp_path):
    body = json.dumps({"token": TOKEN, "phase": "starting"})
    padded = body + " " * (downloads.MAX_REPORT_BYTES - len(body) + 1)

    assert _read(tmp_path, padded.encode()) is None
    assert _read(tmp_path, padded[:-1].encode()).phase == "starting"


def test_a_report_that_isnt_a_regular_file_is_none(tmp_path):
    (tmp_path / f"{TOKEN}.json").mkdir()

    assert downloads.read_report(tmp_path, TOKEN, _running()) is None


def test_a_symlinked_report_is_not_followed(tmp_path):
    target = tmp_path / "elsewhere.json"
    target.write_text(json.dumps({"token": TOKEN, "phase": "finished"}), encoding="utf-8")
    try:
        os.symlink(target, tmp_path / f"{TOKEN}.json")
    except (OSError, NotImplementedError):
        pytest.skip("this box can't make symlinks; the lstat test below stands in")

    assert downloads.read_report(tmp_path, TOKEN, _running()) is None


def test_a_report_that_lstat_says_is_a_link_is_not_opened(tmp_path, monkeypatch):
    """Runs where symlinks can't be made: what lstat says is what's trusted."""
    (tmp_path / f"{TOKEN}.json").write_text(json.dumps({"token": TOKEN, "phase": "finished"}))
    real = os.lstat

    def as_link(path, *a, **k):
        st = real(path, *a, **k)
        return os.stat_result((stat.S_IFLNK | 0o777, *tuple(st)[1:]))

    monkeypatch.setattr(downloads.os, "lstat", as_link)

    assert downloads.read_report(tmp_path, TOKEN, _running()) is None


def test_a_report_swapped_for_something_else_after_the_lstat_is_not_read(tmp_path, monkeypatch):
    """fstat on what was actually opened: the swap between the two calls."""
    (tmp_path / f"{TOKEN}.json").write_text(json.dumps({"token": TOKEN, "phase": "finished"}))
    real = os.fstat

    def as_fifo(fd):
        st = real(fd)
        return os.stat_result((stat.S_IFIFO | 0o600, *tuple(st)[1:]))

    monkeypatch.setattr(downloads.os, "fstat", as_fifo)

    assert downloads.read_report(tmp_path, TOKEN, _running()) is None


@pytest.mark.parametrize("percent,expected", [
    ('"><script>', None), (250, 100.0), (-5, 0.0), (27.5, 27.5), (100, 100.0), (0, 0.0),
    (True, None), (None, None), ([1], None), (10 ** 400, 100.0)])
def test_percent_is_a_clamped_number_or_none(tmp_path, percent, expected):
    assert _read(tmp_path, {"token": TOKEN, "phase": "downloading", "percent": percent}).percent \
        == expected


@pytest.mark.parametrize("token", ["NaN", "Infinity", "-Infinity"])
def test_percent_that_isnt_finite_is_none(tmp_path, token):
    body = f'{{"token": "{TOKEN}", "phase": "downloading", "percent": {token}, "speed": {token}}}'
    report = _read(tmp_path, body.encode())

    assert report.percent is None and report.speed is None


CEILING = downloads.REPORT_NUMBER_MAX


@pytest.mark.parametrize("value,expected", [(10, 10), (0, 0), (-1, None), (1.5, None),
                                            (True, None), ("10", None), (CEILING, CEILING),
                                            (CEILING + 1, None), (10 ** 4000, None)])
def test_byte_counts_are_whole_numbers_from_zero_to_the_ceiling(tmp_path, value, expected):
    """10**4000 is an int json.loads reads without complaint, and past
    float's range: the page dividing it to show a size would raise."""
    report = _read(tmp_path, {"token": TOKEN, "phase": "downloading",
                              "downloaded_bytes": value, "total_bytes": value})

    assert (report.downloaded_bytes, report.total_bytes) == (expected, expected)


@pytest.mark.parametrize("value,expected", [(1.5, 1.5), (0, 0), (30, 30), (-1, None),
                                            ("fast", None), (False, None), (CEILING, CEILING),
                                            (CEILING + 1, None), (1e300, None),
                                            (10 ** 4000, None)])
def test_speed_and_eta_are_numbers_from_zero_to_the_ceiling(tmp_path, value, expected):
    report = _read(tmp_path, {"token": TOKEN, "phase": "downloading", "speed": value, "eta": value})

    assert (report.speed, report.eta) == (expected, expected)


def test_every_number_a_report_can_carry_is_safe_for_the_page_to_format(tmp_path):
    """What the page will do with them: a rate or a size in MB, a time left.
    None of it may raise for a number read_report let through."""
    report = _read(tmp_path, {"token": TOKEN, "phase": "downloading", "downloaded_bytes": CEILING,
                              "total_bytes": CEILING, "speed": CEILING, "eta": CEILING})

    for value in (report.downloaded_bytes, report.total_bytes, report.speed, report.eta):
        format(value / 1e6, ".1f")
    dt.timedelta(seconds=report.eta)


@pytest.mark.parametrize("name,kept", [
    (STEM + ".mkv", True), (STEM + ".MP4", True), (STEM + ".webm", True),
    (STEM + ".txt", False), (STEM + ".part", False), (STEM + ".x.mkv", False),
    (STEM + "/../x.mkv", False), ("Other" + TAIL + ".mkv", False), (STEM, False),
    ("x" + STEM + ".mkv", False), ("Y" + STEM[1:] + ".mkv", False), (7, False)])
def test_final_name_is_the_entrys_own_stem_and_a_media_suffix(tmp_path, name, kept):
    report = _read(tmp_path, {"token": TOKEN, "phase": "importing", "final_name": name})

    assert report.final_name == (name if kept else None)


@pytest.mark.parametrize("outcome,expected", [
    ({"state": "stuck", "detail": "d" * 600}, downloads.Outcome("stuck", "d" * 500)),
    ({"state": "imported", "detail": 7}, downloads.Outcome("imported", "")),
    ({"state": "imported"}, downloads.Outcome("imported", "")),
    ({"state": "exploded", "detail": "x"}, None),
    ({"state": ["stuck"]}, None),
    ("stuck", None),
    (None, None)])
def test_an_outcome_is_a_known_state_and_a_cut_detail(tmp_path, outcome, expected):
    assert _read(tmp_path, {"token": TOKEN, "phase": "finished", "outcome": outcome}).outcome \
        == expected


def test_report_times_are_aware_or_none(tmp_path):
    report = _read(tmp_path, {"token": TOKEN, "phase": "downloading",
                              "updated": "2026-09-27T11:59:00+00:00",
                              "last_bytes_at": "2026-09-27T11:59:00"})

    assert report.updated == dt.datetime(2026, 9, 27, 11, 59, tzinfo=dt.timezone.utc)
    assert report.last_bytes_at is None


# ── the web's read ───────────────────────────────────────────────────────


def test_no_path_is_no_queue():
    model = downloads.read_view(None, NOW)

    assert model == downloads.ViewModel() and not model.active


def test_the_view_model_joins_reports_and_orders_everything_for_the_page(qfile):
    running = raw_entry(id="2" * 16, episode=6, video_id="bbb", stem=STEM6,
                        url="https://www.youtube.com/watch?v=bbb", state="running",
                        started_at="2026-09-27T11:00:00+00:00", token=TOKEN)
    manual = raw_entry(id="4" * 16, episode=8, video_id="NC1", origin="manual", source_type=None,
                       source="abciview", url="https://iview.abc.net.au/video/NC1",
                       token=TOKEN2)
    write_file(qfile, entries={KEY: raw_entry(), "81189:2:6": running, "81189:2:8": manual},
               dead={"youtube:x": _dead(until="2026-09-29T00:00:00+00:00"),
                     "youtube:y": _dead(until="2026-09-28T00:00:00+00:00"),
                     "youtube:z": _dead(until="2026-09-27T11:00:00+00:00")},
               recent=[_event(detail="old"), _event(detail="new")],
               last_start={"youtube": "2026-09-27T11:00:00+00:00"},
               admitting=True, holding="dry run", updated="2026-09-27T11:59:00+00:00")
    child_dir = qfile.with_name(".downloads.d")
    _report(child_dir, TOKEN, "downloading", percent=43)
    _report(child_dir, TOKEN2, "finished")   # a waiting entry's: not read

    model = downloads.read_view(qfile, NOW)

    assert [(v.entry.key, v.provider) for v in model.entries] == [
        ("81189:2:8", "iview"), (KEY, "youtube"), ("81189:2:6", "youtube")]
    assert model.entries[0].report is None and model.entries[1].report is None
    assert model.entries[2].report.percent == 43.0
    assert [e.detail for e in model.recent] == ["new", "old"]
    assert [r.video for r in model.dead] == ["youtube:y", "youtube:x"]
    assert model.last_start == {"youtube": dt.datetime(2026, 9, 27, 11, tzinfo=dt.timezone.utc)}
    assert (model.admitting, model.holding, model.unreadable) == (True, "dry run", None)
    assert model.updated == dt.datetime(2026, 9, 27, 11, 59, tzinfo=dt.timezone.utc)
    assert model.active


def test_an_importing_entry_is_joined_to_its_report_too(qfile):
    """The page shows "Sonarr is importing it" and the file's name from the
    report, so the join is for everything that has started, not only what's
    still downloading."""
    importing = raw_entry(state="importing", started_at="2026-09-27T11:00:00+00:00", token=TOKEN)
    write_file(qfile, entries={KEY: importing})
    _report(qfile.with_name(".downloads.d"), TOKEN, "importing", final_name=STEM + ".mkv")

    (view,) = downloads.read_view(qfile, NOW).entries

    assert view.entry.state == "importing"
    assert view.report is not None and view.report.final_name == STEM + ".mkv"


def _strings(value):
    """Every str anywhere inside a dataclasses.asdict() of the view model."""
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for k, v in value.items():
            yield from _strings(k)
            yield from _strings(v)
    elif isinstance(value, (list, tuple)):
        for v in value:
            yield from _strings(v)


def test_a_lone_surrogate_in_any_text_field_reaches_the_page_as_a_replacement_mark(qfile):
    r"""JSON's \ud800 escape survives json.loads as a lone surrogate, and the
    first UTF-8 encode of it raises: Flask's, sending the page, which would
    500 over one character in a hand edit or a child's outcome detail. Every
    text field the page shows has one here, and all of the model encodes."""
    lone, other = "\ud800", "\udfff"
    running = raw_entry(state="running", started_at="2026-09-27T11:00:00+00:00", token=TOKEN,
                        series_title="Mr. Men " + lone, episode_title=other + "Uppity")
    write_file(qfile, entries={KEY: running}, holding="x" + other,
               dead={"youtube:x": _dead(series_title=lone, ident=other)},
               recent=[_event(series_title=lone, ident=other, episode_title=lone,
                              detail="failed: " + other)])
    _report(qfile.with_name(".downloads.d"), TOKEN, "finished",
            outcome={"state": "failed", "detail": "yt-dlp said " + lone})

    model = downloads.read_view(qfile, NOW)

    assert model.unreadable is None and len(model.entries) == 1
    "".join(_strings(dataclasses.asdict(model))).encode("utf-8")
    mark = "\N{REPLACEMENT CHARACTER}"
    assert model.entries[0].entry.series_title == "Mr. Men " + mark
    assert model.holding == "x" + mark
    assert model.entries[0].report.outcome.detail == "yt-dlp said " + mark
    assert (model.dead[0].series_title, model.recent[0].detail) == (mark, "failed: " + mark)


def test_a_surrogate_pair_is_one_character_and_is_kept():
    """json joins a valid pair into one character before _text sees it, so
    only a half on its own is ever replaced."""
    entry = make_entry(series_title=json.loads('"Mr. Men \\ud83d\\ude00"'))

    assert entry.series_title == "Mr. Men \U0001f600"


@pytest.mark.parametrize("body", list(GARBAGE.values()), ids=list(GARBAGE))
def test_a_garbage_file_is_a_page_that_says_so_and_writes_nothing(qfile, body):
    qfile.write_bytes(body)

    model = downloads.read_view(qfile, NOW)

    assert model.unreadable and not model.active
    assert qfile.read_bytes() == body
    assert not qfile.with_name(".downloads.json.unreadable").exists()


def test_the_page_read_never_raises(qfile, monkeypatch):
    write_file(qfile, entries={KEY: raw_entry()})

    def broken(*a, **k):
        raise RuntimeError("a bug nobody found yet")

    monkeypatch.setattr(downloads, "read_report", broken)
    monkeypatch.setattr(downloads, "load", broken)

    assert downloads.read_view(qfile, NOW).unreadable == "it couldn't be read"


def test_the_page_read_honours_the_dead_window_it_is_given(qfile):
    write_file(qfile, dead={"youtube:x": _dead(until="2026-10-27T00:00:00+00:00")})

    assert downloads.read_view(qfile, NOW, retry_days=1).dead[0].until == NOW + dt.timedelta(days=1)


# ── switches and paths ───────────────────────────────────────────────────


def test_enabled_is_only_a_real_true(tmp_path):
    assert downloads.enabled(make_cfg(tmp_path, queue=QueueSpec(enabled=True)))
    assert not downloads.enabled(make_cfg(tmp_path))
    assert not downloads.enabled(types.SimpleNamespace())
    assert not downloads.enabled(types.SimpleNamespace(queue=None))
    assert not downloads.enabled(types.SimpleNamespace(queue=types.SimpleNamespace(enabled="true")))
    assert not downloads.enabled(types.SimpleNamespace(queue=types.SimpleNamespace(enabled=1)))


def test_has_active_only_for_a_file_with_entries_in_it(qfile):
    assert downloads.has_active(None) is False
    assert downloads.has_active(qfile, NOW) is False
    write_file(qfile, dead={"youtube:x": _dead()})
    assert downloads.has_active(qfile, NOW) is False
    write_file(qfile, entries={KEY: raw_entry()})
    assert downloads.has_active(qfile, NOW) is True
    assert downloads.has_active(qfile) is True


def test_has_active_with_no_path_never_looks_at_the_default(monkeypatch):
    """A config with no downloads_file must not fall back to /config, which
    from a test is D:\\config and in a container is live state. Here every
    path "exists" and every load has entries, so only the None check itself
    can answer False."""
    class Everywhere(type(downloads.Path())):
        def exists(self, *a, **k):
            return True

    monkeypatch.setattr(downloads, "Path", Everywhere)
    monkeypatch.setattr(downloads, "load", lambda *a, **k: downloads.Snapshot(
        entries={KEY: make_entry()}))

    assert downloads.has_active(None, NOW) is False


def test_has_active_on_a_garbage_file_is_false_and_writes_nothing(qfile):
    qfile.write_bytes(b"x")

    assert downloads.has_active(qfile, NOW) is False
    assert not qfile.with_name(".downloads.json.unreadable").exists()


def test_the_child_dir_and_the_inbox_sit_beside_the_queue_file(tmp_path):
    path = tmp_path / "state" / ".downloads.json"

    assert downloads.child_dir_for(path) == tmp_path / "state" / ".downloads.d"
    assert downloads.asks_file_for(path) == tmp_path / "state" / ".downloads-asks.json"


def test_utcnow_is_aware():
    assert downloads.utcnow().utcoffset() == dt.timedelta(0)
