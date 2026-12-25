"""A save that would leave config.yml unloadable is refused, and config.yml is left as it was.

ruamel's emitter writes text that is not YAML for a few shapes of hand-annotated
file. A config.yml holding it fails Config.load at the loop's next cycle and every
web save is refused after it, and nobody is watching when a scan's
add_source_to_series or add_series_entry is the write that put it there. So _dump reads the text back
before anything is replaced, with ruamel (what every writer loads with) and with
PyYAML (what Config.load reads with), and raises NotYaml if either objects.

The shape is a list whose key has something of its own before the first item, which
is a note beside the key (`sources:  # order`, `series:  # mine`) or a comment line
or a blank line under it, and whose first item is a one-line `{...}` with a note of
its own. Both halves: a comment above the key, or nothing under it, or an item with
no note, and it is a list like any other. After it ruamel joins a line to the one
above it:

  * an item in block style with two keys has its second key written on the first's
    line (`- type: youtube url: https://...`), and so does a plain load and dump, so
    every writer refuses the file;
  * a block item with no note has the dash of the next item written on its line
    (`- type: iview   -`), which PyYAML takes as a key written twice and keeps the
    last of, so a source goes without a word, and ruamel refuses;
  * with nothing that has put the flag out after it, an append of two keys does it,
    a source (add_source_to_series) or a series (add_series_entry), which a scan
    writes as a second source or as the first source of a series nothing fetches, and
    it is only that append that is refused, so check_editable(adding=True) asks it
    beforehand.

Each is pinned as ruamel's doing. A ruamel that stops writing them fails the first
test here, which is the moment to take the shape out of configwriter's docstring
and the README, and to leave the guard where it is.

PyYAML is the real one in this file (see _PYYAML): conftest stubs it for the suite,
and a stub whose safe_load answers {} would let the second half of the guard pass
anything.
"""

from __future__ import annotations

import json
import logging
import re
from urllib.parse import unquote_plus

import pytest

from reefarr import configwriter, manage
from reefarr import web as web_module
from reefarr.config import NotYaml
from reefarr.configwriter import (add_series_entry, add_source_to_series, check_editable,
                                     update_provider, update_series_entry, update_settings,
                                     update_sonarr_web_url)

# names, never test functions, or they would be collected twice
from test_configwriter import _PYYAML
from test_manage import _Sonarr, offer_row, report_with, series, sourcing_cfg, spec
from test_manage_season import _SonarrThatAdds, _collection, adding_client, reading_client  # noqa: F401
from test_web import (_alternate, _FakeCheck, _FakeSonarr, _in_sonarr,  # noqa: F401
                      _manage_state, web_client)

pytestmark = pytest.mark.skipif(_PYYAML is None, reason="needs the real PyYAML installed")

# A note on `sources:`, a one-line item with a note, then an item in block style
# with two keys. ruamel writes this back as `- type: youtube url: https://...`,
# which is not YAML: a plain load and dump does it, so every writer refuses the file.
_ROUND_TRIP = (
    "sonarr:\n  url: http://sonarr:8989\n"
    "series:\n"
    "  - tvdb_id: 1\n"
    "    sources:  # order matters\n"
    "      - {type: iview, show: a}  # canonical\n"
    "      - type: youtube\n"
    "        url: https://www.youtube.com/@x\n"
    "  - tvdb_id: 2\n"
    "    sources:\n"
    "      - type: iview\n"
    "        show: b\n"
)

# The same list with nothing after the first item. That loads and dumps as it
# was; appending a source with two keys to it is what comes out invalid.
_APPEND = (
    "series:\n"
    "  - tvdb_id: 1\n"
    "    sources:  # order\n"
    "      - {type: iview, show: a}  # canonical\n"
)
_TWO_KEYS = {"type": "youtube", "url": "https://x"}

# Lists that leave the flag set the same way, each with more than the one item. The
# append is refused for both, and a second one-line item does not put the flag out.
_TWO_NOTED = (
    "series:\n"
    "  - tvdb_id: 1\n"
    "    sources:  # order\n"
    "      - {type: iview, show: a}  # first\n"
    "      - {type: youtube, url: https://y}  # backup\n"
)
# A block item with one key after it: the round trip is text, and it is the dash of
# whatever comes next that lands on that item's line.
_ONE_KEY_AFTER = (
    "series:\n"
    "  - tvdb_id: 1\n"
    "    sources:  # order\n"
    "      - {type: iview, show: a}  # first\n"
    "      - type: iview\n"
)
# A one-line item with no note after the first puts the flag out: the same list is fine.
_CLEARED = (
    "series:\n"
    "  - tvdb_id: 1\n"
    "    sources:  # order\n"
    "      - {type: iview, show: a}  # first\n"
    "      - {type: youtube, url: https://y}\n"
)

# The same list one level up: a note on `series:` and a one-line series first in it.
# The file round-trips; what is refused is adding a series to it (two keys).
_SERIES_NOTED = (
    "sonarr:\n  url: http://sonarr.invalid\n"
    "series:  # mine\n"
    "  - {tvdb_id: 10, note: x}  # n0\n"
)
_NEW_SERIES = {"tvdb_id": 3, "sources": [{"type": "iview", "show": "c"}]}

# The words every refusal carries: what does it, and what ends it. Spelled out here
# and not read off configwriter.NotWritable, so that a change to either is a change
# to what the operator is told, and shows up as one.
_LAYOUT = ("a list whose key has a note beside it, or a comment line or a blank line "
           "under it (`sources:  # ...`)",
           "and whose first item is written on one line with a note of its own (`- {...}  # ...`)")
_WAY_OUT = ("Take the note, comment or blank line off the key, or the note off that item, "
            "or write that item out over several lines")
_SAID = _LAYOUT + (_WAY_OUT,)

# What a list's key can have before its first item, each of which sets the emitter's
# flag: a note beside the key, a comment line under it, a blank line under it.
_KINDS = ["note", "comment-line", "blank-line"]
_KEY_NOTE = re.compile(r"^( *)(sources|series):  #.*\n", re.M)
_KEY_AS = {"note": r"\1\2:  # order\n", "comment-line": r"\1\2:\n\1  # canonical first\n",
           "blank-line": r"\1\2:\n\n"}


def _key_as(text: str, kind: str) -> str:
    """`text` with the note on each of its list keys written as `kind` instead."""
    return _KEY_NOTE.sub(_KEY_AS[kind], text)

# Every writer, as a call that changes something in a file with series `sid` in it.
_WRITERS = {
    "update_settings-block": lambda p, sid: update_settings(
        p, "manage", {"enabled": True}, {"enabled": False}),
    "update_settings-root": lambda p, sid: update_settings(
        p, None, {"validate_playability": True}, {"validate_playability": False}),
    "update_provider": lambda p, sid: update_provider(p, "youtube", {"max_per_run": 3}),
    "update_sonarr_web_url": lambda p, sid: update_sonarr_web_url(p, "http://sonarr.lan:8989"),
    "add_series_entry": lambda p, sid: add_series_entry(
        p, {"tvdb_id": 3, "sources": [{"type": "iview", "show": "c"}]}),
    "update_series_entry": lambda p, sid: update_series_entry(
        p, sid, {"tvdb_id": sid, "note": "n", "sources": [{"type": "iview", "show": "b"}]}),
    "add_source_to_series": lambda p, sid: add_source_to_series(p, sid, _TWO_KEYS),
}


@pytest.fixture(autouse=True)
def _real_pyyaml(monkeypatch):
    """The loader the guard's second half asks, the one Config.load uses."""
    monkeypatch.setattr(configwriter, "yaml", _PYYAML)


def _put(path, text: str, newline: str = "\n") -> bytes:
    """The file as bytes, in the line ending asked for: the working tree of this
    repo is CRLF and the box's config.yml is LF, and a byte-for-byte check has to
    hold on both."""
    raw = text.replace("\n", newline).encode("utf-8")
    path.write_bytes(raw)
    return raw


def _reads(text: str) -> bool:
    try:
        _PYYAML.safe_load(text)
    except Exception:
        return False
    return True


def _refused(path, write) -> str:
    """What `write(path)` refuses with, having checked that it left the file exactly
    as it was — bytes and mtime — and no half-written sibling beside it."""
    before, stamp = path.read_bytes(), path.stat().st_mtime_ns

    with pytest.raises(NotYaml) as refusal:
        write(path)

    assert path.read_bytes() == before
    assert path.stat().st_mtime_ns == stamp
    assert [p.name for p in path.parent.iterdir()] == [path.name], "a .tmp was left behind"
    return str(refusal.value)


# ── the shapes are what the docs say they are ──────────────────────────────


def test_ruamel_writes_both_shapes_as_text_that_is_not_yaml():
    round_trip = configwriter._render(configwriter._new_yaml().load(_ROUND_TRIP))
    assert "- type: youtube url: https://www.youtube.com/@x" in round_trip
    assert _reads(_ROUND_TRIP) and not _reads(round_trip)

    doc = configwriter._new_yaml().load(_APPEND)
    assert _reads(configwriter._render(doc)), "the file itself round-trips"
    doc["series"][0]["sources"].append(dict(_TWO_KEYS))
    appended = configwriter._render(doc)
    assert "- type: youtube url: https://x" in appended
    assert not _reads(appended)


def test_ruamel_writes_a_series_added_to_a_noted_list_as_text_that_is_not_yaml():
    doc = configwriter._new_yaml().load(_SERIES_NOTED)
    assert _reads(configwriter._render(doc)), "the file itself round-trips"

    doc["series"].append(dict(_NEW_SERIES))
    appended = configwriter._render(doc)

    assert "- tvdb_id: 3 sources:" in appended
    assert not _reads(appended)


@pytest.mark.parametrize("kind", _KINDS)
def test_ruamel_writes_the_shape_whatever_sits_on_or_under_the_key(kind):
    """A note beside the key is the usual way to reach the shape, and not the only one:
    a comment line under the key sets the same flag, and so does a blank one."""
    round_trip = configwriter._render(configwriter._new_yaml().load(_key_as(_ROUND_TRIP, kind)))
    assert "- type: youtube url: https://www.youtube.com/@x" in round_trip
    assert not _reads(round_trip)

    doc = configwriter._new_yaml().load(_key_as(_APPEND, kind))
    assert _reads(configwriter._render(doc)), "the file itself round-trips"
    doc["series"][0]["sources"].append(dict(_TWO_KEYS))
    assert "- type: youtube url: https://x" in configwriter._render(doc)

    doc = configwriter._new_yaml().load(_key_as(_SERIES_NOTED, kind))
    assert _reads(configwriter._render(doc)), "the file itself round-trips"
    doc["series"].append(dict(_NEW_SERIES))
    assert "- tvdb_id: 3 sources:" in configwriter._render(doc)


@pytest.mark.parametrize("text", [
    _APPEND.replace("    sources:  # order\n", "    # above the key\n    sources:\n"),
    _APPEND.replace("  # order", ""),
    _APPEND.replace("  # canonical", ""),
    _key_as(_APPEND, "comment-line").replace("  # canonical\n", "\n"),
    _key_as(_APPEND, "blank-line").replace("  # canonical\n", "\n"),
], ids=["comment-above-the-key", "nothing-on-or-under-the-key", "no-note-on-the-item",
        "comment-line-and-no-note-on-the-item", "blank-line-and-no-note-on-the-item"])
def test_it_takes_both_halves_of_the_shape_and_neither_alone_does_it(tmp_path, text):
    path = tmp_path / "config.yml"
    _put(path, text)

    add_source_to_series(path, 1, dict(_TWO_KEYS))

    sources = _PYYAML.safe_load(path.read_text(encoding="utf-8"))["series"][0]["sources"]
    assert [s["type"] for s in sources] == ["iview", "youtube"]


def test_ruamel_writes_a_dash_on_the_line_above_it_and_pyyaml_takes_it_and_drops_a_source():
    """The ruamel half of the guard is what stands between this and a config.yml that
    loads, with one source fewer than it had."""
    doc = configwriter._new_yaml().load(_ONE_KEY_AFTER)
    doc["series"][0]["sources"].append({"type": "youtube"})

    text = configwriter._render(doc)

    assert "- type: iview   -\n" in text
    # three sources went in and two come out, the middle one's type overwritten
    assert len(_PYYAML.safe_load(text)["series"][0]["sources"]) == 2
    with pytest.raises(Exception, match="while constructing a mapping"):
        configwriter._new_yaml().load(text)


# ── every writer, both shapes ───────────────────────────────────────────────


@pytest.mark.parametrize("kind", _KINDS)
@pytest.mark.parametrize("name", _WRITERS)
def test_every_writer_refuses_a_file_ruamel_cannot_write_back(tmp_path, name, kind):
    path = tmp_path / "config.yml"
    _put(path, _key_as(_ROUND_TRIP, kind))

    said = _refused(path, lambda p: _WRITERS[name](p, 2))

    assert "line " in said
    # by where and never by what: this goes into the log and onto a page
    assert "youtube" not in said and "@x" not in said and "canonical" not in said


@pytest.mark.parametrize("name", ["update_settings-block", "add_source_to_series"])
def test_a_crlf_file_is_refused_byte_for_byte_too(tmp_path, name):
    path = tmp_path / "config.yml"
    _put(path, _ROUND_TRIP, "\r\n")

    _refused(path, lambda p: _WRITERS[name](p, 2))


@pytest.mark.parametrize("kind, line", [("note", 5), ("comment-line", 6), ("blank-line", 6)])
def test_an_append_that_would_not_be_yaml_is_refused(tmp_path, kind, line):
    path = tmp_path / "config.yml"
    _put(path, _key_as(_APPEND, kind))

    said = _refused(path, lambda p: add_source_to_series(p, 1, dict(_TWO_KEYS)))

    assert said.startswith("config.yml can't be written back in the layout it has")
    assert f"mapping values are not allowed here at line {line}" in said
    assert "of what it would write" in said


@pytest.mark.parametrize("kind, kept", [("note", "# order"), ("comment-line", "# canonical first"),
                                        ("blank-line", "sources:\n\n")])
@pytest.mark.parametrize("name", [n for n in _WRITERS if n != "add_source_to_series"])
def test_the_same_file_takes_every_other_write(tmp_path, name, kind, kept):
    """The append is what fails there, not the file: the guard asks about the text
    a write would leave, so a write that leaves valid text goes through."""
    path = tmp_path / "config.yml"
    _put(path, _key_as(_APPEND, kind))

    _WRITERS[name](path, 1)

    text = path.read_text(encoding="utf-8")
    assert _reads(text)
    if name != "update_series_entry":    # which takes the entry's own notes with it
        assert "# canonical\n" in text and kept in text


def test_a_source_with_one_key_goes_on_the_list_with_the_note_too(tmp_path):
    """Nothing in the emitter's output is wrong for one key, so nothing is refused."""
    path = tmp_path / "config.yml"
    _put(path, _APPEND)

    add_source_to_series(path, 1, {"type": "youtube"})

    text = path.read_text(encoding="utf-8")
    assert _reads(text) and "# canonical" in text
    assert _PYYAML.safe_load(text)["series"][0]["sources"][1] == {"type": "youtube"}


# ── more than the shapes first found ────────────────────────────────────────


@pytest.mark.parametrize("text", [_TWO_NOTED, _ONE_KEY_AFTER], ids=["two-noted", "one-key-after"])
def test_an_append_is_refused_for_every_list_that_leaves_the_flag_set(tmp_path, text):
    path = tmp_path / "config.yml"
    _put(path, text)

    said = _refused(path, lambda p: add_source_to_series(p, 1, dict(_TWO_KEYS)))

    assert "of what it would write" in said


def test_a_dash_written_over_a_source_is_refused_though_pyyaml_takes_it(tmp_path):
    """One key is all that goes on after a block item with no note, and the text is
    what PyYAML loads with a source gone. Only ruamel says so, as a key written twice."""
    path = tmp_path / "config.yml"
    _put(path, _ONE_KEY_AFTER)

    said = _refused(path, lambda p: add_source_to_series(p, 1, {"type": "youtube"}))

    assert "a key that appears twice at line 6" in said


def test_a_one_line_item_with_no_note_puts_the_flag_out(tmp_path):
    path = tmp_path / "config.yml"
    _put(path, _CLEARED)

    add_source_to_series(path, 1, dict(_TWO_KEYS))

    sources = _PYYAML.safe_load(path.read_text(encoding="utf-8"))["series"][0]["sources"]
    assert [s["type"] for s in sources] == ["iview", "youtube", "youtube"]


@pytest.mark.parametrize("kind, line", [("note", 5), ("comment-line", 6), ("blank-line", 6)])
def test_a_series_added_to_a_noted_list_is_refused_and_the_file_is_as_it_was(tmp_path, kind, line):
    path = tmp_path / "config.yml"
    _put(path, _key_as(_SERIES_NOTED, kind))

    said = _refused(path, lambda p: add_series_entry(p, dict(_NEW_SERIES)))

    assert f"mapping values are not allowed here at line {line}" in said


@pytest.mark.parametrize("kind", _KINDS)
@pytest.mark.parametrize("name", [n for n in _WRITERS if not n.startswith("add_")])
def test_the_file_with_the_noted_series_list_takes_every_write_but_an_add(tmp_path, name, kind):
    """The list is fine as it stands: it is what is added to it that has two keys."""
    path = tmp_path / "config.yml"
    _put(path, _key_as(_SERIES_NOTED, kind))

    _WRITERS[name](path, 10)

    assert _reads(path.read_text(encoding="utf-8"))


@pytest.mark.parametrize("kind", _KINDS)
def test_a_series_list_with_a_block_series_after_the_one_line_one_refuses_every_write(tmp_path, kind):
    """The round trip of it is the invalid text, as it is for a source list, so a
    settings save is refused too and not only an add."""
    path = tmp_path / "config.yml"
    _put(path, _key_as(_SERIES_NOTED, kind) + "  - tvdb_id: 11\n    sources:\n"
               "      - type: iview\n        show: a\n")

    said = _refused(path, lambda p: update_settings(
        p, None, {"validate_playability": True}, {"validate_playability": False}))

    assert "mapping values are not allowed here" in said


def test_saving_the_one_line_series_from_its_form_writes_it_out_and_an_add_then_goes_through(tmp_path):
    path = tmp_path / "config.yml"
    _put(path, _SERIES_NOTED)

    update_series_entry(path, 10, {"tvdb_id": 10, "sources": [{"type": "iview", "show": "b"}]})
    add_series_entry(path, dict(_NEW_SERIES))

    series = _PYYAML.safe_load(path.read_text(encoding="utf-8"))["series"]
    assert [s["tvdb_id"] for s in series] == [10, 3]


def _key_off(text: str) -> str:
    """Whatever is on the key or under it, off: the note beside it, and the comment
    lines and blank lines between it and the first item."""
    text = re.sub(r"^( *(?:sources|series)):  #.*$", r"\1:", text, flags=re.M)
    return re.sub(r"^( *(?:sources|series):)\n(?: *#.*\n|\n)+", r"\1\n", text, flags=re.M)


def _first_item_note_off(text: str) -> str:
    return re.sub(r"^(\s*- \{.*\})  #.*$", r"\1", text, count=1, flags=re.M)


def _first_item_written_out(text: str) -> str:
    return re.sub(r"^(\s*)- \{(\w+): ([^,]+), (\w+): ([^}]+)\}  #.*$", r"\1- \2: \3\n\1  \4: \5",
                  text, count=1, flags=re.M)


_WAYS_OUT = {"key-off": _key_off, "first-item-note-off": _first_item_note_off,
             "first-item-written-out": _first_item_written_out}


@pytest.mark.parametrize("kind", _KINDS)
@pytest.mark.parametrize("way", _WAYS_OUT)
@pytest.mark.parametrize("text, write, sid", [
    (_APPEND, lambda p, sid: add_source_to_series(p, sid, dict(_TWO_KEYS)), 1),
    (_TWO_NOTED, lambda p, sid: add_source_to_series(p, sid, dict(_TWO_KEYS)), 1),
    (_ONE_KEY_AFTER, lambda p, sid: add_source_to_series(p, sid, {"type": "youtube"}), 1),
    (_SERIES_NOTED, lambda p, sid: add_series_entry(p, dict(_NEW_SERIES)), 10),
    (_ROUND_TRIP, lambda p, sid: update_settings(
        p, "manage", {"enabled": True}, {"enabled": False}), 2),
], ids=["append", "two-noted", "one-key-after", "series", "round-trip"])
def test_what_is_on_the_key_or_the_items_note_off_or_the_item_written_out_ends_it(
        tmp_path, text, write, sid, way, kind):
    """What the README says to do, for each of the shapes it names and whatever is
    on or under the key. The second one-line item's note stays in the two-noted
    list: it is the first's that counts."""
    path = tmp_path / "config.yml"
    shaped = _key_as(text, kind)
    _put(path, shaped)
    _refused(path, lambda p: write(p, sid))
    fixed = _WAYS_OUT[way](shaped)
    assert fixed != shaped
    _put(path, fixed)

    write(path, sid)

    assert _reads(path.read_text(encoding="utf-8"))
    if text is _TWO_NOTED:
        assert "# backup" in path.read_text(encoding="utf-8")


@pytest.mark.parametrize("kind, line", [("note", 6), ("comment-line", 7), ("blank-line", 7)])
def test_the_refusal_says_what_the_layout_is_and_what_ends_it_and_none_of_the_file(
        tmp_path, kind, line):
    path = tmp_path / "config.yml"
    _put(path, _key_as(_TWO_NOTED, kind))

    said = _refused(path, lambda p: add_source_to_series(p, 1, dict(_TWO_KEYS)))

    for part in _SAID:
        assert part in said
    assert f"at line {line}" in said
    # sentences, in this order, and the message ends on the way out
    assert said.index("it would come out as invalid YAML") < said.index("The layout known")
    assert said.index("The layout known") < said.index(_WAY_OUT)
    assert said.endswith(_WAY_OUT + ".")
    for content in ("# first", "backup", "youtube", "https://y", "iview"):
        assert content not in said


# ── what is read back is what is written ────────────────────────────────────


def test_a_text_ruamel_will_not_load_is_refused_though_pyyaml_takes_it(tmp_path, monkeypatch):
    """PyYAML keeps the second copy of a key written twice without a word, so
    only ruamel objects, and its problem text quotes both values."""
    doubled = "sonarr:\n  url: SECRET1\n  url: SECRET2\n"
    assert _PYYAML.safe_load(doubled) == {"sonarr": {"url": "SECRET2"}}
    path = tmp_path / "config.yml"
    _put(path, "sonarr:\n  url: http://sonarr:8989\n")
    monkeypatch.setattr(configwriter, "_render", lambda doc: doubled)

    said = _refused(path, lambda p: update_settings(
        p, None, {"validate_playability": True}, {"validate_playability": False}))

    assert "a key that appears twice at line 3, column 3" in said
    assert "SECRET" not in said


def test_a_text_pyyaml_will_not_load_is_refused_though_ruamel_takes_it(tmp_path, monkeypatch):
    """A key that is itself a list: ruamel round-trips it, and PyYAML's safe_load,
    which is what the loop and every page read with, cannot build it."""
    complex_key = "sonarr:\n  url: x\n? [1, 2]\n: y\n"
    assert configwriter._new_yaml().load(complex_key) is not None
    assert not _reads(complex_key)
    path = tmp_path / "config.yml"
    _put(path, "sonarr:\n  url: http://sonarr:8989\n")
    monkeypatch.setattr(configwriter, "_render", lambda doc: complex_key)

    said = _refused(path, lambda p: update_settings(
        p, None, {"validate_playability": True}, {"validate_playability": False}))

    assert "found unhashable key at line 3, column 3" in said


@pytest.mark.parametrize("text, leaked", [
    ("a: !!int SECRETVALUE\n", "SECRET"),
    ("a: 2026-13-45\n", "month"),
], ids=["bad-int", "bad-date"])
def test_a_text_that_fails_with_something_that_is_not_a_yaml_error_is_refused_and_not_quoted(
        tmp_path, monkeypatch, text, leaked):
    """Both loaders raise a plain ValueError for a tagged scalar they cannot build,
    and its message quotes the value (`invalid literal for int() ... 'SECRETVALUE'`).
    That is refused like any other unloadable text, and said as its kind and no more:
    a narrower catch lets the ValueError out of a write that promises NotYaml, and
    saying str(exc) puts a value from config.yml in the log."""
    path = tmp_path / "config.yml"
    _put(path, "sonarr:\n  url: http://sonarr:8989\n")
    monkeypatch.setattr(configwriter, "_render", lambda doc: text)

    said = _refused(path, lambda p: update_settings(
        p, None, {"validate_playability": True}, {"validate_playability": False}))

    assert "ValueError of what it would write" in said
    assert leaked not in said


class _RuamelThatTakesText:
    """configwriter._new_yaml()'s ruamel, except that it reads any text it is handed as fine: the
    file a write starts from is a stream and goes to the real loader. Real text that
    PyYAML answers with a ReaderError is refused by ruamel first, with a ReaderError
    of its own, so this is how the PyYAML half of the guard is the one that objects."""

    def __init__(self, real):
        self._real = real

    def load(self, source):
        return self._real.load(source) if hasattr(source, "read") else None

    def __getattr__(self, name):
        return getattr(self._real, name)


@pytest.mark.parametrize("char, code", [("\x00", "U+0000"), ("\x1b", "U+001B")], ids=["nul", "esc"])
def test_a_character_pyyaml_will_not_read_is_said_as_a_line_and_a_column(
        tmp_path, monkeypatch, char, code):
    """PyYAML's ReaderError has no mark, only a count of characters into the text. It
    is said as a line and a column, the way every other parse error is, and never as
    the line: config._unmarked."""
    text = f"a: 1\nb: SECRETVALUE{char}x\n"
    path = tmp_path / "config.yml"
    _put(path, "sonarr:\n  url: http://sonarr:8989\n")
    monkeypatch.setattr(configwriter, "_render", lambda doc: text)
    real = configwriter._new_yaml
    monkeypatch.setattr(configwriter, "_new_yaml", lambda: _RuamelThatTakesText(real()))

    said = _refused(path, lambda p: update_settings(
        p, None, {"validate_playability": True}, {"validate_playability": False}))

    assert f"a character YAML doesn't allow ({code}) at line 2, column 15" in said
    assert "SECRET" not in said


@pytest.mark.parametrize("char", ["\x00", "\x1b"], ids=["nul", "esc"])
def test_a_character_no_yaml_allows_is_refused_and_not_quoted(tmp_path, monkeypatch, char):
    """The same text with nothing standing in for ruamel: its own ReaderError is what
    is said, by kind, and the file is as it was."""
    path = tmp_path / "config.yml"
    _put(path, "sonarr:\n  url: http://sonarr:8989\n")
    monkeypatch.setattr(configwriter, "_render", lambda doc: f"b: SECRETVALUE{char}x\n")

    said = _refused(path, lambda p: update_settings(
        p, None, {"validate_playability": True}, {"validate_playability": False}))

    assert "ReaderError of what it would write" in said
    assert "SECRET" not in said


@pytest.mark.parametrize("newline", ["\n", "\r\n"], ids=["lf", "crlf"])
def test_the_text_that_was_read_back_is_the_text_that_is_on_disk(tmp_path, monkeypatch, newline):
    """The check is worth nothing if what it read is not what gets written."""
    read = []
    real = configwriter._reads_back
    monkeypatch.setattr(configwriter, "_reads_back", lambda text: (read.append(text), real(text)))
    path = tmp_path / "config.yml"
    _put(path, "sonarr:\n  url: http://sonarr:8989\n", newline)

    update_settings(path, None, {"validate_playability": True}, {"validate_playability": False})

    assert len(read) == 1
    assert path.read_bytes().decode("utf-8").replace("\r\n", "\n") == read[0]
    assert ("\r\n" in path.read_bytes().decode("utf-8")) == (newline == "\r\n")


# ── check_editable asks the same question of the file as it stands ─────────


@pytest.mark.parametrize("kind", _KINDS)
def test_check_editable_refuses_a_file_every_write_would_refuse(tmp_path, kind):
    path = tmp_path / "config.yml"
    _put(path, _key_as(_ROUND_TRIP, kind))

    with pytest.raises(NotYaml, match="can't be written back in the layout it has") as refusal:
        check_editable(path)
    assert refusal.value.only_adding is False

    # asked of an add, it is still the file that is refused, and not the series
    with pytest.raises(NotYaml, match="can't be written back in the layout it has") as refusal:
        check_editable(path, adding=True)
    assert refusal.value.only_adding is False


@pytest.mark.parametrize("text", [_APPEND, _ROUND_TRIP.replace("  # canonical", "")],
                         ids=["append-shape", "note-off"])
def test_check_editable_takes_a_file_that_writes_back(tmp_path, text):
    path = tmp_path / "config.yml"
    _put(path, text)

    check_editable(path)


@pytest.mark.parametrize("kind", _KINDS)
def test_check_editable_asked_of_an_add_refuses_a_file_only_the_add_is_refused_by(tmp_path, kind):
    """The file round-trips, so every other write takes it and check_editable(path)
    passes: what fails is the append, which is what Manage shows' Add makes after it
    has put the series in Sonarr. It says the series is what can't go in, and that
    it is only that: the add page tells the operator that edits still work."""
    path = tmp_path / "config.yml"
    before = _put(path, _key_as(_SERIES_NOTED, kind))

    check_editable(path)
    with pytest.raises(NotYaml) as refusal:
        check_editable(path, adding=True)

    assert str(refusal.value).startswith("config.yml can't take another series in the layout it has")
    assert all(part in str(refusal.value) for part in _SAID)
    assert refusal.value.only_adding is True
    assert path.read_bytes() == before, "asking wrote something"


@pytest.mark.parametrize("text", [
    _APPEND, _CLEARED, _SERIES_NOTED.replace("  # n0", ""), _SERIES_NOTED.replace("  # mine", ""),
    _key_as(_SERIES_NOTED, "comment-line").replace("  # n0", ""),
    _key_as(_SERIES_NOTED, "blank-line").replace("  # n0", ""),
    "sonarr:\n  url: http://sonarr.invalid\n", "series:\n",
], ids=["noted-sources", "cleared", "series-item-note-off", "series-key-note-off",
        "comment-line-item-note-off", "blank-line-item-note-off", "no-series", "empty"])
def test_check_editable_asked_of_an_add_takes_a_file_the_add_writes_to(tmp_path, text):
    path = tmp_path / "config.yml"
    _put(path, text)

    check_editable(path, adding=True)
    add_series_entry(path, dict(_NEW_SERIES))

    assert _reads(path.read_text(encoding="utf-8"))


def test_check_editable_asked_of_an_add_says_whatever_the_add_would(tmp_path):
    """The stand-in it appends is not the entry, and it has to refuse wherever any
    entry would be refused: files with anything on `series:` or not, up to two series
    of four kinds (one-line with a note or without, in blocks, and in blocks with the
    noted `sources:` list inside), and entries of the shapes an add makes. The key has
    nothing on it, a note, a comment line under it or a blank line. It costs a couple
    of seconds because it is the only thing that says a stand-in is enough."""
    kinds = [
        "  - {tvdb_id: 10, note: x}  # n0\n",
        "  - {tvdb_id: 10, note: x}\n",
        "  - tvdb_id: 10\n    sources:\n      - type: iview\n        show: a\n",
        "  - tvdb_id: 10\n    sources:  # order\n      - {type: iview, show: a}  # canonical\n"
        "      - type: youtube\n        url: https://y\n",
    ]
    entries = [
        {"tvdb_id": 3, "sources": [{"type": "iview", "show": "c"}]},
        {"tvdb_id": 3, "note": "n", "seasons": [1, 2], "min_duration": 600,
         "sources": [{"type": "iview", "show": "c"}, {"type": "youtube", "url": "https://y"}]},
    ]
    path = tmp_path / "config.yml"
    refused_by_add = refused_by_check = only_the_add = 0
    for key_note in ("", "  # mine", "\n  # mine", "\n"):
        for chosen in [()] + [(a,) for a in kinds] + [(a, b) for a in kinds for b in kinds]:
            text = f"series:{key_note}\n" + "".join(chosen) + "manage:  # m\n  enabled: false\n"
            _put(path, text)
            try:
                check_editable(path, adding=True)
                check_passes = True
            except NotYaml:
                check_passes = False
            try:
                check_editable(path)
                round_trips = True
            except NotYaml:
                round_trips = False
            refused_by_check += not check_passes
            only_the_add += round_trips and not check_passes
            for entry in entries:
                try:
                    add_series_entry(path, json.loads(json.dumps(entry)))
                except NotYaml:
                    refused_by_add += 1
                    assert not check_passes, f"{text!r} passes the check and the add of {entry} is refused"
                _put(path, text)

    # the search has to have found some, or it has said nothing
    assert refused_by_add > 30 and refused_by_check > 10 and only_the_add >= 2


# ── the callers ─────────────────────────────────────────────────────────────


@pytest.mark.parametrize("kind", _KINDS)
def test_wire_alternate_reports_the_refusal_and_never_raises(tmp_path, caplog, kind):
    path = tmp_path / "config.yml"
    before = _put(path, _key_as(_APPEND, kind))
    row = offer_row("gruen", "Gruen", platform="curiositystream", tvdb_id=1)

    with caplog.at_level(logging.WARNING, logger="reefarr.manage"):
        wired, detail = manage.wire_alternate(path, 1, row)

    assert wired is False
    assert detail.startswith("config.yml can't be written back in the layout it has")
    assert all(part in detail for part in _SAID)
    assert "could not write the source for tvdb 1" in caplog.text
    assert path.read_bytes() == before


@pytest.mark.parametrize("kind", _KINDS)
def test_auto_source_says_which_show_and_goes_on_to_the_next(tmp_path, caplog, kind):
    """The unattended writer. The first series' write is refused, and the second's
    goes through: nothing is raised, so the loop's scan is not logged as failed, and
    what is left of the pass is not lost to one series' layout."""
    path = tmp_path / "config.yml"
    _put(path, _key_as(_APPEND, kind) + "  - tvdb_id: 2\n    sources:\n      - type: iview\n        show: b\n")
    cfg = sourcing_cfg(tmp_path, spec(1, "iview"), spec(2, "iview"))
    rows = [offer_row("bluey", "Bluey", tvdb_id=1), offer_row("gruen", "Gruen", tvdb_id=2)]
    library = _Sonarr(existing=[series("Bluey", tvdb_id=1), series("Gruen", tvdb_id=2)])
    report = report_with(candidates=rows)

    with caplog.at_level(logging.INFO, logger="reefarr.manage"):
        outcomes = manage.auto_source(cfg, library, report, path)

    assert [(o["title"], o["ok"]) for o in outcomes] == [("Bluey", False), ("Gruen", True)]
    assert outcomes[0]["detail"].startswith("config.yml can't be written back")
    assert "scan: not sourcing 'Bluey' from curiositystream/bluey" in caplog.text
    # what the log says is enough to fix it from: which series, what, and what ends it
    assert "could not write the source for tvdb 1" in caplog.text
    assert all(part in caplog.text for part in _SAID)
    assert [s["title"] for s in report["sourced"]] == ["Gruen"]
    doc = _PYYAML.safe_load(path.read_text(encoding="utf-8"))
    assert [len(s["sources"]) for s in doc["series"]] == [1, 2]


def test_auto_source_tries_the_same_row_again_at_the_next_scan_and_writes_nothing(tmp_path):
    """Nothing is remembered about a refusal, so each scan asks again, says why by
    name, and changes nothing: one line a scan, weekly by default, until the
    layout is changed by hand or the row goes."""
    path = tmp_path / "config.yml"
    before = _put(path, _APPEND)
    cfg = sourcing_cfg(tmp_path, spec(1, "iview"))
    rows = [offer_row("bluey", "Bluey", tvdb_id=1)]

    for _scan in range(3):
        outcomes = manage.auto_source(cfg, _Sonarr(existing=[series("Bluey", tvdb_id=1)]),
                                      report_with(candidates=rows), path)
        assert [o["ok"] for o in outcomes] == [False]
        assert path.read_bytes() == before


def test_auto_source_refuses_a_whole_series_for_an_untracked_row_and_goes_on_to_the_next(
        tmp_path, caplog):
    """The scan appends a whole series, as well as a source: a row for a series Sonarr
    monitors and config.yml does not fetch is wired with add_series_entry. Over
    `series:  # mine` with a one-line series first in it that append is the one
    refused, so nothing is written for that row, it says so by name, and the row after
    it is written as it would have been with nothing before it."""
    untracked = offer_row("bluey", "Bluey", platform="iview", tvdb_id=331757)
    tracked = offer_row("gruen", "Gruen", tvdb_id=10)
    library = [series("Bluey", tvdb_id=331757), series("Gruen", tvdb_id=10)]

    def scan(name, rows):
        path = tmp_path / name
        before = _put(path, _SERIES_NOTED)
        cfg = sourcing_cfg(tmp_path, spec(10, "iview"))
        outcomes = manage.auto_source(cfg, _Sonarr(existing=library),
                                      report_with(candidates=rows), path)
        return path, before, outcomes

    with caplog.at_level(logging.INFO, logger="reefarr.manage"):
        path, before, outcomes = scan("both.yml", [untracked, tracked])
    alone, _, _ = scan("alone.yml", [tracked])

    assert [(o["title"], o["ok"], o["tracked"]) for o in outcomes] == [
        ("Bluey", False, False), ("Gruen", True, True)]
    assert outcomes[0]["detail"].startswith("config.yml can't be written back in the layout it has")
    assert all(part in caplog.text for part in _SAID)
    assert "scan: not sourcing 'Bluey' from iview/bluey" in caplog.text
    assert "could not write the source for tvdb 331757" in caplog.text
    assert path.read_bytes() != before
    assert path.read_bytes() == alone.read_bytes(), "the refused row left something behind"
    assert 331757 not in [s["tvdb_id"] for s in _PYYAML.safe_load(path.read_text(encoding="utf-8"))["series"]]


def test_auto_source_writes_nothing_when_the_only_row_is_an_untracked_one(tmp_path):
    path = tmp_path / "config.yml"
    before = _put(path, _SERIES_NOTED)
    cfg = sourcing_cfg(tmp_path, spec(10, "iview"))
    row = offer_row("bluey", "Bluey", platform="iview", tvdb_id=331757)

    outcomes = manage.auto_source(cfg, _Sonarr(existing=[series("Bluey", tvdb_id=331757)]),
                                  report_with(candidates=[row]), path)

    assert [(o["ok"], o["tracked"]) for o in outcomes] == [(False, False)]
    assert path.read_bytes() == before


# ── the pages ───────────────────────────────────────────────────────────────


def _said_on(resp) -> str:
    import html

    return html.unescape(" ".join(resp.get_data(as_text=True).split()))


def _error_on(resp) -> str:
    """The page's one error, as text."""
    (said,) = re.findall(r'<p class="error">(.*?)</p>', _said_on(resp), re.S)
    return re.sub(r"<[^>]+>", "", said)


# the words above as a page has them, which collapses runs of spaces
_SAID_ON_A_PAGE = tuple(" ".join(part.split()) for part in _SAID)


def _names_the_layout_and_the_way_out(said: str, subject: str) -> None:
    """A refused write as configwriter says it, whatever the page adds around it: the problem,
    then the layout that does it, then the way out. Where it is said, never what is on a line
    of config.yml."""
    at = [said.index(subject), *(said.index(part) for part in _SAID_ON_A_PAGE)]
    assert at == sorted(at), said


_WRITTEN_BACK = "config.yml can't be written back in the layout it has"
_ANOTHER_SERIES = "config.yml can't take another series in the layout it has"


@pytest.mark.parametrize("url, data", [
    ("/settings", {"provider": "youtube", "max_per_run": "3"}),
    ("/settings/sonarr", {"sonarr_web_url": "http://10.0.0.5:8989"}),
    ("/settings/scanning", {"enabled": "1", "interval_days": "3"}),
    ("/settings/checks", {"validate_playability": "1"}),
    ("/settings/queue", {"queue_enabled": "1"}),
], ids=["provider", "sonarr-address", "scanning", "checks", "queue"])
def test_a_settings_save_over_it_says_so_on_the_page_and_writes_nothing(web_client, url, data):
    client, config_path, _ = web_client
    before = _put(config_path, _ROUND_TRIP)
    # a real server logs what nothing handled, rather than raising it at the caller
    client.application.testing = False

    resp = client.post(url, data=data)

    assert resp.status_code == 400
    _names_the_layout_and_the_way_out(_error_on(resp), _WRITTEN_BACK)
    assert "@x" not in _said_on(resp)
    assert config_path.read_bytes() == before


@pytest.mark.parametrize("kind", ["comment-line", "blank-line"])
def test_a_comment_line_or_a_blank_line_under_the_key_is_refused_on_the_pages_too(web_client, kind):
    client, config_path, _ = web_client
    before = _put(config_path, _key_as(_ROUND_TRIP, kind))
    client.application.testing = False

    resp = client.post("/settings/checks", data={"validate_playability": "1"})

    assert resp.status_code == 400
    _names_the_layout_and_the_way_out(_error_on(resp), _WRITTEN_BACK)
    assert "canonical" not in _said_on(resp)
    assert config_path.read_bytes() == before


@pytest.mark.parametrize("url", ["/series/3", "/series/2/edit", "/series/1/edit"],
                         ids=["add", "edit-another", "edit-the-one-with-the-note"])
def test_a_series_save_over_it_probes_nothing_and_writes_nothing(web_client, url):
    """Checked of the file before anything is listed, which makes the save of the
    entry that carries the shape a refusal too, though replacing that entry would
    have written valid text: the check can't tell which entry it is without
    writing. The way out is the same, an edit to config.yml itself."""
    client, config_path, _ = web_client
    before = _put(config_path, _ROUND_TRIP)
    _FakeSonarr.series = [{"tvdbId": t, "title": f"Show {t}", "monitored": True}
                          for t in (1, 2, 3)]
    client.application.testing = False

    resp = client.post(url, data={"source_count": "1", "s1_type": "iview", "s1_value": "x"})

    assert resp.status_code == 400
    _names_the_layout_and_the_way_out(_error_on(resp), _WRITTEN_BACK)
    assert _FakeCheck.calls == [], "listed a source for a save that can't be written"
    assert config_path.read_bytes() == before


@pytest.mark.parametrize("url", ["/series/3", "/series/2/edit"], ids=["add", "edit"])
def test_a_series_save_whose_write_is_what_refuses_says_so_on_the_form(web_client, monkeypatch, url):
    """The route's own catch, reached past the check made before it: what the write
    itself refuses is a 400 on the form with what was typed still in it, not a 500."""
    client, config_path, _ = web_client
    before = _put(config_path, _ROUND_TRIP)
    _FakeSonarr.series = [{"tvdbId": t, "title": f"Show {t}", "monitored": True}
                          for t in (1, 2, 3)]
    monkeypatch.setattr(web_module, "check_editable", lambda path, adding=False: None)
    client.application.testing = False

    resp = client.post(url, data={"source_count": "1", "s1_type": "iview", "s1_value": "typed-here",
                                  "confirm": "1"})
    body = _said_on(resp)

    assert resp.status_code == 400
    assert _WRITTEN_BACK in body
    assert "typed-here" in body
    assert config_path.read_bytes() == before


def _refused_page(client, config_path, text):
    """The add form's page over `text`: (its title, its heading, the box under it)."""
    _put(config_path, text)
    _FakeSonarr.series = [{"tvdbId": 3, "title": "Missing Show", "monitored": True}]
    client.application.testing = False
    resp = client.get("/series/3")
    assert resp.status_code == 500
    body = _said_on(resp)
    return resp, (re.search(r"<title>(.*?)</title>", body).group(1),
                  re.search(r"<h1>(.*?)</h1>", body).group(1),
                  body.split('<div class="empty">', 1)[1].split("</div>", 1)[0])


@pytest.mark.parametrize("kind", _KINDS)
def test_the_add_form_refuses_up_front_like_it_does_for_a_key_written_twice(web_client, kind):
    """A file no write can go through is the page every editing form draws over it, not the
    one for a file that only an add is refused by."""
    client, config_path, _ = web_client
    _, only_adding = _refused_page(client, config_path, _key_as(_SERIES_NOTED, kind))

    resp, page = _refused_page(client, config_path, _key_as(_ROUND_TRIP, kind))

    _names_the_layout_and_the_way_out(_error_on(resp), _WRITTEN_BACK)
    assert all(this != that for this, that in zip(page, only_adding)), \
        "its title, its heading and what it says still works are not the add-only page's"


@pytest.mark.parametrize("kind", _KINDS)
def test_the_add_form_of_a_file_only_an_add_is_refused_by_draws_a_page_of_its_own(
        web_client, kind):
    """The page for a file that writes back as it is and can't take a series added:
    what is refused is the add, and every other save still goes through (the settings, a
    series edit). So its title, its heading and what it says still works are its own,
    where the page for a file nothing can be written to would say no edit goes through."""
    client, config_path, _ = web_client
    _, no_writes = _refused_page(client, config_path, _key_as(_ROUND_TRIP, kind))

    resp, page = _refused_page(client, config_path, _key_as(_SERIES_NOTED, kind))

    _names_the_layout_and_the_way_out(_error_on(resp), _ANOTHER_SERIES)
    assert all(this != that for this, that in zip(page, no_writes))


def test_a_file_only_an_append_is_refused_by_takes_an_edit_and_then_an_add(web_client):
    """The add form is refused up front and a save from it writes nothing, probes
    nothing. The edit form of the series with the one-line item draws and saves, which
    writes the item out over several lines, and the add then goes through."""
    client, config_path, _ = web_client
    before = _put(config_path, _SERIES_NOTED)
    _FakeSonarr.series = [{"tvdbId": t, "title": f"Show {t}", "monitored": True} for t in (3, 10)]
    client.application.testing = False
    form = {"source_count": "1", "s1_type": "iview", "s1_value": "x"}

    refused = client.post("/series/3", data=form)

    assert refused.status_code == 400
    _names_the_layout_and_the_way_out(_error_on(refused), _ANOTHER_SERIES)
    assert _FakeCheck.calls == [], "listed a source for a save that can't be written"
    assert config_path.read_bytes() == before

    assert client.get("/series/10/edit").status_code == 200
    assert client.post("/series/10/edit", data={**form, "confirm": "1"}).status_code == 302
    assert client.post("/series/3", data={**form, "confirm": "1"}).status_code == 302

    series = _PYYAML.safe_load(config_path.read_text(encoding="utf-8"))["series"]
    assert [s["tvdb_id"] for s in series] == [10, 3]


@pytest.mark.parametrize("text, subject", [
    (_ROUND_TRIP, _WRITTEN_BACK),
    (_SERIES_NOTED, _ANOTHER_SERIES),
    (_key_as(_SERIES_NOTED, "comment-line"), _ANOTHER_SERIES),
    (_key_as(_SERIES_NOTED, "blank-line"), _ANOTHER_SERIES),
], ids=["round-trip", "append-only", "comment-line", "blank-line"])
def test_an_add_over_it_adds_nothing_to_sonarr(adding_client, tmp_path, text, subject):
    """The add can't be taken back, and the write that follows it is where this
    is found otherwise: a series in Sonarr fetching from nothing. A file that only the
    append is refused by is asked as the append: the file round-trips."""
    client, config_path, _ = adding_client
    before = _put(config_path, text)
    _SonarrThatAdds.lookups = {"Deadly Science": [{
        "title": "Deadly Science", "tvdbId": 777, "year": 2019, "network": "CuriosityStream",
        "seasons": [{"seasonNumber": 1, "monitored": False}]}]}
    _manage_state(tmp_path / "manage.json", absent=[_collection("5001", 1, tvdb_id=777)])

    resp = client.post("/manage/add",
                       data={"platform": "curiositystream", "key": "5001", "season": "1"})

    assert resp.status_code == 302
    where = unquote_plus(resp.headers["Location"])
    assert f"problem={subject}" in where
    at = [where.index(subject), *(where.index(part) for part in _SAID)]
    assert at == sorted(at), where
    assert "added=" not in where
    assert _SonarrThatAdds.added == []
    assert config_path.read_bytes() == before


def test_the_fetch_button_says_so_in_the_banner(web_client, tmp_path):
    """Manage shows' "also fetch from X": the append is what is refused here, and
    it is refused after the page drew its offer, so it comes back as the banner."""
    client, config_path, _ = web_client
    before = _put(config_path, _APPEND)
    _in_sonarr(1)
    _manage_state(tmp_path / "manage.json", candidates=[_alternate()])
    client.application.testing = False

    resp = client.post("/manage/source", data={"platform": "curiositystream", "key": "4242"})
    page = _said_on(client.get(resp.headers["Location"]))

    assert resp.status_code == 302
    assert "config.yml can't be written back in the layout it has" in page
    assert "sourced=" not in unquote_plus(resp.headers["Location"])
    assert config_path.read_bytes() == before
