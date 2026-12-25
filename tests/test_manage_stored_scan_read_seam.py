"""What read_state keeps of a file that has one value in it json.loads cannot take.

{} is what read_state answers for a file it cannot read, and {} is what the next scan starts
from: `known`, `added` and `resolved` gone, every platform a first scan and every show asked
about again. That is right for a file with nothing in it to keep and wrong for one that has a
single value in a single field that stops json.loads, and three do: a value nested past what it
can decode (a RecursionError, which is neither OSError nor ValueError), an integer of more
digits than int() will read (a ValueError, which is also what a file that is not JSON raises),
and a tab, newline or NUL typed into a string as it is, which JSON says to escape. The rest of
the file is read: the integer as none, the deep value cut where it goes too deep, the control
character as a character.

What json.loads takes is the interpreter's: it stops near 1,500 levels on 3.12 and near 14,000
on 3.14, and the depths here are ones no interpreter takes (DEEP), or are found by asking it.

test_manage_stored_scan_matrix.py puts both in every field and asks everything that reads a
stored scan whether it survived, on a file that lives in memory. This is the disk, the pieces
(_shallow against a reading of the same text a character at a time), and the other things
the seam decides: what `last_scan` may be, what a cached answer may hold, and what write_state
does with a value it was handed that json.dumps cannot write.
"""
from __future__ import annotations

import json
import logging
import random
import sys
import time
import types

import pytest

from reefarr import __main__ as cli
from reefarr import catalogues, manage

from test_manage import _Sonarr, cfg_for, catalogue_of, show

STAMP = "2026-01-15T10:00:00+00:00"
ADD = {"ok": True, "platform": "iview", "key": "hard-quiz", "title": "Hard Quiz", "tvdb_id": 5,
       "at": "2026-01-10T10:00:00+00:00"}
ANSWER = {"kind": "series", "title": "Hard Quiz", "tvdb_id": 5, "tvdb_title": "Hard Quiz",
          "year": 2016, "network": "ABC", "season": None, "looked_up": None, "why": "",
          "at": "2026-01-10T10:00:00+00:00"}
GOOD = {"last_scan": STAMP, "known": {"iview": ["gruen", "hard-quiz"]}, "counts": {"iview": 2},
        "added": [ADD], "resolved": {"iview:hard-quiz": ANSWER}}

SENTINEL = "SENTINEL"
LIMIT = manage._MAX_NEST
# a depth json.loads refuses on every interpreter (3.14 takes a value nested 14,000 deep)
DEEP = 100_000


def write(path, text):
    path.write_text(text, encoding="utf-8")
    return path


def text_with(**fields) -> str:
    """GOOD as text, plus `fields` (names to the raw JSON text of their values)."""
    tail = "".join(f", {json.dumps(name)}: {raw}" for name, raw in fields.items())
    return json.dumps(GOOD)[:-1] + tail + "}"


def deep(kind: str, depth: int = DEEP) -> str:
    return "[" * depth + "]" * depth if kind == "list" else '{"a":' * depth + "1" + "}" * depth


def digits_past_the_limit() -> str:
    limit = sys.get_int_max_str_digits()
    if not limit:
        pytest.skip("this interpreter reads an integer of any length")
    return "9" * (limit + 1)


# ── an integer int() will not read ──────────────────────────────────────────


def test_an_integer_past_the_digit_limit_is_no_number_and_the_rest_of_the_file_is_read(tmp_path):
    state = manage.read_state(write(tmp_path / "s.json", text_with(
        configured=digits_past_the_limit())))

    assert state["configured"] is None
    assert {name: state[name] for name in GOOD} == GOOD


def test_an_integer_at_the_digit_limit_is_still_a_number(tmp_path):
    digits = digits_past_the_limit()[:-1]

    state = manage.read_state(write(tmp_path / "s.json", text_with(configured=digits)))

    assert state["configured"] == int(digits)


def test_a_count_past_the_digit_limit_is_no_count_and_its_neighbour_is_kept(tmp_path):
    counts = json.dumps({"iview": 2, "curiositystream": SENTINEL}).replace(
        json.dumps(SENTINEL), digits_past_the_limit())
    text = json.dumps({**GOOD, "counts": SENTINEL}).replace(json.dumps(SENTINEL), counts)

    state = manage.read_state(write(tmp_path / "s.json", text))

    assert manage.counts_in(state) == {"iview": 2}


# ── a value nested past what json.loads decodes ─────────────────────────────


def levels(value):
    """(how many levels of list or mapping it has, what is at the bottom of them)."""
    count = 0
    while isinstance(value, (list, dict)):
        value = next(iter(value.values())) if isinstance(value, dict) else value[0]
        count += 1
    return count, value


@pytest.mark.parametrize("kind", ["list", "dict"])
def test_a_value_nested_past_what_json_decodes_is_cut_where_it_goes_too_deep_and_the_rest_is_read(
        tmp_path, kind):
    state = manage.read_state(write(tmp_path / "s.json", text_with(junk=deep(kind))))

    assert levels(state["junk"]) == (LIMIT - 1, None)
    assert {name: state[name] for name in GOOD} == GOOD


def test_a_deep_value_and_a_long_integer_and_a_lone_surrogate_in_one_file(tmp_path):
    text = text_with(junk=deep("list"), configured=digits_past_the_limit(),
                     title='"a\\ud800b"')

    state = manage.read_state(write(tmp_path / "s.json", text))

    assert state["title"] == "a\N{REPLACEMENT CHARACTER}b"
    assert {name: state[name] for name in GOOD} == GOOD


def test_a_long_integer_ahead_of_a_deep_value_in_one_file(tmp_path):
    """json.loads stops at the first of them it meets, and the integer is met first."""
    text = text_with(configured=digits_past_the_limit(), junk=deep("list"))

    state = manage.read_state(write(tmp_path / "s.json", text))

    assert state["configured"] is None
    assert levels(state["junk"]) == (LIMIT - 1, None)
    assert {name: state[name] for name in GOOD} == GOOD


def test_a_deep_value_that_never_closes_is_a_file_that_cannot_be_read(tmp_path):
    """Nothing after where it begins is left to say what belongs to what."""
    assert manage.read_state(write(tmp_path / "s.json", '{"a": ' + "[" * 100_000)) == {}


# ── _shallow ────────────────────────────────────────────────────────────────


def nested(depth: int, inner: str = "1") -> str:
    return "[" * depth + inner + "]" * depth


def test_a_value_nested_32_deep_is_kept():
    assert manage._shallow(nested(32)) == nested(32)


def test_the_first_level_past_32_is_null():
    assert manage._shallow(nested(33)) == "[" * 32 + "null" + "]" * 32


def test_what_is_beside_a_value_that_is_too_deep_is_kept():
    text = f'[1, {nested(LIMIT + 40)}, 2, {{"a": "x"}}]'

    read = json.loads(manage._shallow(text))

    assert read[0] == 1 and read[2] == 2 and read[3] == {"a": "x"}
    inner = read[1]
    for _ in range(LIMIT - 2):
        inner = inner[0]
    assert inner == [None]


def test_a_bracket_in_a_string_is_not_counted():
    text = json.dumps({"a": "[" * 500 + "]" * 3, "b": "{{{"})

    assert manage._shallow(text) == text


def test_an_escaped_quote_does_not_end_a_string():
    text = json.dumps({"a": '"' + "[" * 500, "b": nested(LIMIT)})

    assert manage._shallow(text) == text


def test_a_deep_value_that_never_closes_is_cut_and_nothing_after_it_is_kept():
    assert manage._shallow('{"a": ' + "[" * 100 + ', "b": 1') == \
        '{"a": ' + "[" * (LIMIT - 1) + "null"


def by_hand(text: str) -> str:
    """The same rule as _shallow, read a character at a time."""
    out, depth, in_string, escaped, cutting = [], 0, False, False, False
    for char in text:
        if in_string:
            if not cutting:
                out.append(char)
            if escaped:
                escaped = False
            elif char == "\\":
                escaped = True
            elif char == '"':
                in_string = False
        elif char == '"':
            in_string = True
            if not cutting:
                out.append(char)
        elif char in "[{":
            depth += 1
            if depth == LIMIT + 1:
                cutting = True
                out.append("null")
            elif not cutting:
                out.append(char)
        elif char in "]}":
            if depth == LIMIT + 1:
                cutting = False
            elif not cutting:
                out.append(char)
            depth = max(0, depth - 1)
        elif not cutting:
            out.append(char)
    return "".join(out)


def test_it_agrees_with_a_reading_of_the_same_text_a_character_at_a_time():
    """Runs of brackets are one step for _shallow and many for this, so the text has
    runs, strings that hold brackets and an escaped quote, and depth that goes past the
    limit. Whole strings only: where a quote is never closed there is no JSON for the two
    to agree about."""
    chance = random.Random(20260929)
    pieces = ["[", "[[[", "{", "{{", "]", "]]]", "}", "}}", '"[{"', '"\\""', '"a"', '"]}"', "a",
              ",", ":"]
    weights = [6, 5, 4, 3, 3, 3, 2, 2, 2, 2, 2, 1, 3, 2, 2]
    deeper = 0
    for _ in range(300):
        text = "".join(chance.choices(pieces, weights, k=chance.randint(20, 400)))
        assert manage._shallow(text) == by_hand(text), text
        deeper += "null" in by_hand(text)
    assert deeper > 30, "the texts are not deep enough to say anything"


# ── a string that never closes ──────────────────────────────────────────────


@pytest.mark.parametrize("tail", ['\\"' * 20_000, '\\"' * 20_000 + "\\\n"],
                         ids=["escaped quotes", "escaped quotes and a backslash before a newline"])
def test_a_string_that_never_closes_is_one_step_and_not_one_per_quote_in_it(tmp_path, tail):
    """A deep value makes json.loads raise, and _shallow then walks the text. An escaped
    quote in a string that never closes is a place a string could begin, and each one that
    is tried reads on to the end of the file before it fails: 20,000 of them is the square
    of that, seconds of CPU on the fetch loop and on every page that reads the file, from
    a file of 40 KB."""
    text = '{"d": ' + deep("list") + ', "s": "' + tail
    path = tmp_path / "s.json"
    path.write_bytes(text.encode("utf-8"))   # a newline stays one byte, on Windows too

    started = time.perf_counter()
    state = manage.read_state(path)
    took = time.perf_counter() - started

    assert state == {}, "the string never closes, so there is no file to read"
    assert took < 1.0, f"{took:.1f}s"


def test_a_string_that_never_closes_ends_where_the_text_does():
    """It is one token that runs to the end, so a bracket in it is not counted, and a
    backslash that is the last character of the text is no reason to stop."""
    assert manage._shallow('["a' + "[" * 100) == '["a' + "[" * 100
    assert manage._shallow('["a\\') == '["a\\'
    assert manage._shallow('{"a": ' + "[" * 100 + ', "b": "c\\"[[[') == \
        '{"a": ' + "[" * (LIMIT - 1) + "null"


# ── a control character in a string ─────────────────────────────────────────


def with_raw(char: str, **fields) -> bytes:
    """GOOD with `fields` (raw JSON text, in the order given) and then a title with `char` in
    it as it is. Bytes, so that a newline stays one on Windows too."""
    text = text_with(**fields, title=json.dumps("a?b"))
    return text.replace("?", char).encode("utf-8")


# every character below U+0020, which is what json.loads is strict about; a carriage return is
# read as a newline, which is what reading a file as text does with one, on any system
CONTROL = ["\t", "\n", "\r", "\x00", "\x01", "\x1f"]


@pytest.mark.parametrize("char", CONTROL, ids=["tab", "newline", "return", "NUL", "SOH", "US"])
def test_a_raw_control_character_in_a_string_is_a_character_in_it(tmp_path, char):
    """A title typed or pasted into the file by hand. json.loads is strict about it by
    default, so read as found it is a file that is not JSON: {}, with known, added and
    resolved gone at the next scan."""
    path = tmp_path / "s.json"
    path.write_bytes(with_raw(char))

    state = manage.read_state(path)

    assert state["title"] == "a" + ("\n" if char == "\r" else char) + "b"
    assert {name: state[name] for name in GOOD} == GOOD


# what json.loads meets first, in the order it is written: it stops at the first value it
# cannot take, so each of these sends the control character after it through another call
LAYOUTS = {
    "alone": lambda: {},
    "after a deep value": lambda: {"junk": deep("list")},
    "after a long integer and a deep value": lambda: {"configured": digits_past_the_limit(),
                                                        "junk": deep("list")},
}


@pytest.mark.parametrize("layout", list(LAYOUTS))
def test_a_raw_control_character_beside_the_values_json_loads_stops_at(tmp_path, layout):
    """Each of the three calls in _parsed reads it: the plain one, the one that takes a long
    integer as none, and the one that reads what _shallow has cut."""
    path = tmp_path / "s.json"
    path.write_bytes(with_raw("\t", **LAYOUTS[layout]()))

    state = manage.read_state(path)

    assert state["title"] == "a\tb"
    assert {name: state[name] for name in GOOD} == GOOD


def test_a_control_character_is_written_back_escaped(tmp_path):
    """The next scan replaces the file, and what it writes is JSON."""
    path = tmp_path / "s.json"
    path.write_bytes(with_raw("\t"))

    manage.write_state(path, manage.read_state(path))

    assert b"\t" not in path.read_bytes()
    assert manage.read_state(path)["title"] == "a\tb"


# ── last_scan ───────────────────────────────────────────────────────────────


# A last_scan is text. What is not text and is something (a number, a list) is a scan at a
# time nobody can read, and what is not text and is nothing is a scan that never happened.
UNREADABLE_STAMPS = ["NaN", "Infinity", "-Infinity", "5", "-1", "1.5", "true", "[1]", "[[]]",
                     '{"a": 1}']
NO_STAMP = ["null", "0", "0.0", "false", "[]", "{}"]


def with_last_scan(raw: str) -> str:
    return json.dumps({**GOOD, "last_scan": SENTINEL}).replace(json.dumps(SENTINEL), raw)


@pytest.fixture(autouse=True)
def _forget_what_was_examined():
    manage._examined.clear()
    yield
    manage._examined.clear()


@pytest.mark.parametrize("bad", UNREADABLE_STAMPS)
def test_a_last_scan_that_is_not_text_reads_as_a_stamp_nobody_can_read(tmp_path, bad):
    """Not as no last_scan: every reader takes that for a scan that never happened, and a
    whole stored report hidden and a first scan (which reports nothing as new) are a lot
    to lose to one hand-broken field. Text is what every reader of it takes: due() finds
    it unparseable and so due, scanned_at draws it as it is, and it equals itself."""
    state = manage.read_state(write(tmp_path / "s.json", with_last_scan(bad)))

    assert state["last_scan"] == manage.UNREADABLE_STAMP
    assert state["last_scan"] == state["last_scan"]
    assert manage.due(state, 7) is True
    assert manage.scanned_at(state) == manage.UNREADABLE_STAMP
    assert {name: state[name] for name in GOOD if name != "last_scan"} == \
        {name: GOOD[name] for name in GOOD if name != "last_scan"}


@pytest.mark.parametrize("bad", NO_STAMP)
def test_a_last_scan_that_is_not_text_and_is_nothing_is_no_last_scan(tmp_path, bad):
    """It reads as no last scan, which is a scan that never happened."""
    state = manage.read_state(write(tmp_path / "s.json", with_last_scan(bad)))

    assert "last_scan" not in state
    assert state["known"] == GOOD["known"]


@pytest.mark.parametrize("stamp", ["", " ", "not a date", "x" * (manage._MAX_TIMESTAMP + 1)])
def test_a_last_scan_that_is_text_is_kept_whatever_it_says(tmp_path, stamp):
    """What a page draws of it is scanned_at's, and the table is drawn over a stamp that
    says nothing (test_manage_counts)."""
    state = manage.read_state(write(tmp_path / "s.json",
                                    json.dumps({**GOOD, "last_scan": stamp})))

    assert state["last_scan"] == stamp


def test_a_scan_that_could_not_happen_is_not_printed_as_one_over_a_nan_last_scan(
        tmp_path, monkeypatch, capsys):
    """cmd_scan reads last_scan before the scan and out of the report after it, and tells
    a scan that could not ask Sonarr (which hands back the stored report) by the two being
    the same. NaN is not equal to itself, so a NaN last_scan makes the stored report print
    as a scan."""
    state = write(tmp_path / "manage.json", text_with(n="1").replace(
        json.dumps(STAMP), "NaN", 1))
    cfg = types.SimpleNamespace(manage=types.SimpleNamespace(state_file=state))
    monkeypatch.setattr(cli.manage_module, "scan",
                        lambda *a, **k: manage.read_state(state))
    args = types.SimpleNamespace(config=str(tmp_path / "config.yml"), platforms=None, all=False,
                                 resolve_all=False)

    code = cli.cmd_scan(cfg, sonarr=None, args=args)

    assert code == 1
    assert "nothing was scanned" in capsys.readouterr().out


def scan_over(tmp_path, monkeypatch, last_scan: str) -> dict:
    """A scan of iview, which listed two shows last time and lists a third now, over a
    stored scan with `last_scan` as the raw JSON text given."""
    monkeypatch.setitem(catalogues.CATALOGUES, "iview", catalogue_of(
        show("hard-quiz", "Hard Quiz", exact=True), show("gruen", "Gruen", exact=True),
        show("the-new-one", "The New One", exact=True)))
    cfg = cfg_for(tmp_path)
    write(cfg.manage.state_file, with_last_scan(last_scan))
    return manage.scan(cfg, _Sonarr())


@pytest.mark.parametrize("stamp", UNREADABLE_STAMPS + ['"not a date"', json.dumps(STAMP)])
def test_a_scan_over_a_last_scan_it_cannot_read_still_reports_what_is_new(
        tmp_path, monkeypatch, stamp):
    """The scan has a `known` to compare with, so what turned up since is news. A hand-broken
    last_scan that made it a first scan would drop this week's arrivals and say so as
    "first scan, so nothing counts as new yet" in the log."""
    report = scan_over(tmp_path, monkeypatch, stamp)

    assert report["first_ever"] is False
    assert [row["key"] for row in report["arrivals"]] == ["the-new-one"]


@pytest.mark.parametrize("stamp", NO_STAMP + ['""'])
def test_a_scan_over_a_last_scan_that_says_nothing_is_a_first_scan(tmp_path, monkeypatch, stamp):
    """A stored scan with no last_scan is one that never finished, which is what is
    read from one, and what a page says of it ("No scan yet")."""
    report = scan_over(tmp_path, monkeypatch, stamp)

    assert report["first_ever"] is True
    assert report["arrivals"] == []


# ── what the log says of it ─────────────────────────────────────────────────


def said(caplog) -> list[str]:
    return [r.getMessage() for r in caplog.records
            if r.name == manage.log.name and r.levelno == logging.WARNING]


@pytest.mark.parametrize("raw", UNREADABLE_STAMPS + NO_STAMP)
def test_a_last_scan_that_is_not_text_is_said_once_and_never_by_what_it_held(
        tmp_path, caplog, raw):
    caplog.set_level(logging.DEBUG, logger=manage.log.name)
    path = write(tmp_path / "s.json", with_last_scan(raw))

    manage.read_state(path)
    manage.read_state(path)

    (line,) = said(caplog)
    assert "last_scan" in line and "not text" in line


def test_what_a_last_scan_held_is_not_written_to_the_log(tmp_path, caplog):
    caplog.set_level(logging.DEBUG, logger=manage.log.name)

    manage.read_state(write(tmp_path / "s.json", with_last_scan('{"PLANTED-MARKER": 1}')))

    assert "PLANTED-MARKER" not in "".join(said(caplog))


@pytest.mark.parametrize("stamp", ["", "not a date", STAMP])
def test_a_last_scan_that_is_text_is_not_said(tmp_path, caplog, stamp):
    caplog.set_level(logging.DEBUG, logger=manage.log.name)

    manage.read_state(write(tmp_path / "s.json", json.dumps({**GOOD, "last_scan": stamp})))

    assert said(caplog) == []


def test_the_log_says_it_again_when_the_file_changes(tmp_path, caplog):
    caplog.set_level(logging.DEBUG, logger=manage.log.name)
    path = write(tmp_path / "s.json", with_last_scan("5"))
    manage.read_state(path)

    write(path, with_last_scan("6"))
    manage.read_state(path)

    assert len(said(caplog)) == 2


# ── an add's address ────────────────────────────────────────────────────────


@pytest.mark.parametrize("field", ["platform", "key"])
@pytest.mark.parametrize("bad", [5, ["x"], {"a": 1}, None, True, 1.5],
                         ids=["int", "list", "mapping", "null", "bool", "float"])
def test_an_add_whose_platform_or_key_is_not_text_loses_that_field_and_no_other(field, bad):
    """web._added_since puts (platform, key) in a set, for every add newer than the scan:
    a list in either is a TypeError on /manage and /manage/rows."""
    (kept,) = manage.adds({"added": [{**ADD, field: bad}]})

    assert kept == {name: value for name, value in ADD.items() if name != field}
    hash((kept.get("platform"), kept.get("key")))


def test_an_add_with_a_text_address_or_none_is_kept_as_it_is():
    bare = {"title": "Hard Quiz", "at": ADD["at"]}

    assert manage.adds({"added": [ADD, bare, "x", 5, None]}) == [ADD, bare]


# ── what a cached answer may hold ───────────────────────────────────────────

AS_READ = {"tvdb_id": 9001, "tvdb_title": "Deadly Science", "year": 2019, "network": "CS",
           "season": 2, "looked_up": "Deadly Science", "why": ""}
READ_ANSWER = {**ANSWER, "tvdb_id": None, "tvdb_title": None, "year": None, "network": None,
               "looked_up": "Deadly Science", "why": manage.READING_OFF, "season_read": 2,
               "as_read": AS_READ}


def cached(answer):
    return manage._cached({"iview:x": answer}, "iview:x")


def test_an_answer_a_scan_wrote_is_read():
    assert cached(ANSWER) == ANSWER
    assert cached(READ_ANSWER) == READ_ANSWER


def test_an_answer_resolve_one_writes_is_read():
    """The check is against what a scan writes and not against a picture of it."""
    class Sonarr:
        def lookup(self, term):
            return [{"tvdbId": 5, "title": "Hard Quiz", "year": 2016, "network": "ABC",
                     "seasons": [{"seasonNumber": 1}]}]

    for read_seasons, title in ((False, "Hard Quiz"), (True, "Hard Quiz (Season 1)")):
        row = {"platform": "curiositystream", "key": "7", "title": title, "title_exact": True}
        answer = manage._kept(manage.resolve_one(Sonarr(), row, read_seasons=read_seasons))
        assert cached(answer) == answer
    miss = manage._kept(manage.resolve_one(types.SimpleNamespace(lookup=lambda term: []),
                                           {"platform": "iview", "key": "x", "title": "X",
                                            "title_exact": True}))
    assert cached(miss) == miss


def test_a_null_or_absent_field_is_read():
    assert cached({**ANSWER, "year": None, "network": None, "why": None}) == \
        {**ANSWER, "year": None, "network": None, "why": None}
    assert cached({"kind": "feature"}) == {"kind": "feature"}
    assert cached({}) == {}


def test_a_field_a_scan_never_writes_does_not_make_an_answer_unreadable():
    answer = {**ANSWER, "written_by_a_later_build": ["x", {"y": 1}]}

    assert cached(answer) == answer


NOT_TEXT = [5, True, 1.5, float("nan"), ["x"], {"a": 1}, "x" * 2001]


@pytest.mark.parametrize("field", ["kind", "title", "tvdb_title", "network", "looked_up", "why", "at"])
@pytest.mark.parametrize("bad", NOT_TEXT, ids=["int", "bool", "float", "nan", "list", "mapping",
                                               "text past the cap"])
def test_an_answer_with_a_field_that_is_not_text_is_not_read(field, bad):
    assert cached({**ANSWER, field: bad}) is None


def test_text_of_2000_characters_is_read():
    assert cached({**ANSWER, "why": "x" * 2000}) == {**ANSWER, "why": "x" * 2000}


NOT_WHOLE = ["5", True, False, 1.5, float("nan"), float("inf"), [1], {"a": 1}, 10 ** 9 + 1, 10 ** 30]


@pytest.mark.parametrize("field, least", [("tvdb_id", 1), ("year", 0), ("season", 1),
                                          ("season_read", 1)])
def test_an_answer_with_a_number_that_is_not_one_it_can_be_is_not_read(field, least):
    for bad in NOT_WHOLE + [least - 1, -5]:
        assert cached({**ANSWER, field: bad}) is None, (field, bad)
    assert cached({**ANSWER, field: least}) == {**ANSWER, field: least}
    assert cached({**ANSWER, field: 10 ** 9}) == {**ANSWER, field: 10 ** 9}


@pytest.mark.parametrize("field", ["tvdb_id", "tvdb_title", "year", "network", "season",
                                   "looked_up", "why"])
def test_the_same_holds_for_the_answer_read_off_a_title(field):
    for bad in (["x"], {"a": 1}, True, float("nan")):
        assert cached({**READ_ANSWER, "as_read": {**AS_READ, field: bad}}) is None, (field, bad)


def test_an_as_read_that_is_not_a_mapping_is_not_read():
    for bad in ("x", 5, [1], True):
        assert cached({**READ_ANSWER, "as_read": bad}) is None


# _answer copies an as_read into the row, so a field in one that _kept never puts there is a
# field of the row that a hand edit chose. Fields a row has (or would have, on the page), and
# fields no row has, in the shapes that go wrong: a list is an unhashable dict key (`platform`,
# `key`) and a null is a row nobody can address, a script address is drawn as a link, and a
# `for_tvdb_id` that agrees with the lookup defeats the check that a source is for the series
# its name matched (sourceable).
ROW_FIELDS = ["platform", "key", "url", "for_tvdb_id", "for_title", "title", "real_title",
              "title_exact", "kind", "missing", "cutoff_unmet", "at", "season_read",
              "as_read", "nothing_a_scan_writes"]
ROW_VALUES = [["x"], {"a": 1}, None, "javascript:alert(1)", 2]


@pytest.mark.parametrize("field", ROW_FIELDS)
def test_an_as_read_with_a_field_a_scan_never_writes_is_not_read(field):
    """Not read and not half read: the answer is asked about again, which costs a lookup, and
    the entry that replaces it is what a scan writes."""
    for value in ROW_VALUES:
        assert cached({**READ_ANSWER, "as_read": {**AS_READ, field: value}}) is None, value


def test_an_as_read_is_read_for_every_field_kept_writes_into_it():
    assert set(AS_READ) == set(manage._NOT_BELIEVED)
    assert cached(READ_ANSWER) == READ_ANSWER
    assert cached({**READ_ANSWER, "as_read": {}}) == {**READ_ANSWER, "as_read": {}}
    assert cached({**READ_ANSWER, "as_read": {"tvdb_id": 9001}}) == \
        {**READ_ANSWER, "as_read": {"tvdb_id": 9001}}


@pytest.mark.parametrize("field", ROW_FIELDS)
def test_an_answer_gives_its_row_the_fields_kept_writes_from_an_as_read_and_no_others(field):
    """Where the entry got past _cached, which is not the only way in: what _answer copies is
    decided here too."""
    for value in ROW_VALUES:
        entry = {**READ_ANSWER, "as_read": {**AS_READ, field: value}}
        assert manage._answer(entry, True) == manage._answer(READ_ANSWER, True), value
    assert set(manage._answer(READ_ANSWER, True)) == set(manage.RESOLVED_FIELDS)


def test_an_as_read_that_lacks_a_field_leaves_the_answers_own():
    """A field it does not have is not taken from it, so the answer's own stands (a hand edit
    can leave one out, and reads as a field that is not there always has)."""
    entry = {**READ_ANSWER, "as_read": {"tvdb_id": 9001}}

    got = manage._answer(entry, True)

    assert got["tvdb_id"] == 9001
    assert got["why"] == manage.READING_OFF and got["kind"] == "series"
    assert manage._answer(entry, False)["tvdb_id"] is None


# ── a scan over a file json.loads could not parse ───────────────────────────


def test_a_scan_over_a_file_json_could_not_parse_still_has_its_history_to_go_on(
        tmp_path, monkeypatch):
    """A scan over a state that reads as {} is a first scan: it reports no arrivals at all
    and asks about every show again. A file with one value in it json.loads cannot take
    does not read as {}."""
    monkeypatch.setitem(catalogues.CATALOGUES, "iview", catalogue_of(
        show("hard-quiz", "Hard Quiz", exact=True), show("gruen", "Gruen", exact=True),
        show("the-new-one", "The New One", exact=True)))
    cfg = cfg_for(tmp_path)
    text = text_with(junk=deep("list"), configured=digits_past_the_limit())
    write(cfg.manage.state_file, text)

    report = manage.scan(cfg, _Sonarr())

    assert report["first_ever"] is False and report["first_seen"] == []
    assert [row["key"] for row in report["arrivals"]] == ["the-new-one"]
    assert report["added"] == [ADD]
    assert report["resolved"]["iview:hard-quiz"] == ANSWER


def test_a_null_in_any_field_of_an_answer_is_read_as_it_stands():
    """A field with nothing in it is a field a reader .get()s and finds nothing in, which is
    what every reader of one (_stale, _answer, _unread_season) already does with a field that
    is not there, so it is not a reason to ask about the show again."""
    for field in (*manage._ANSWER_TEXT, *manage._ANSWER_WHOLE):
        assert cached({**READ_ANSWER, field: None}) == {**READ_ANSWER, field: None}, field
    for field in AS_READ:
        answer = {**READ_ANSWER, "as_read": {**AS_READ, field: None}}
        assert cached(answer) == answer, field


# ── writing what was read ───────────────────────────────────────────────────


def nest(kind: str, depth: int):
    """Built here, not parsed: json.dumps gives up at a depth of its own."""
    node = "bottom"
    for _ in range(depth):
        node = [node] if kind == "list" else {"a": node}
    return node


def test_a_state_is_written_as_json_dumps_writes_it(tmp_path):
    path = tmp_path / "s.json"

    manage.write_state(path, GOOD)

    assert path.read_text(encoding="utf-8") == json.dumps(GOOD)


@pytest.mark.parametrize("kind", ["list", "dict"])
def test_a_value_json_dumps_cannot_write_is_cut_and_the_rest_of_the_state_is_written(
        tmp_path, kind):
    """json.loads takes a value nested deeper than json.dumps writes (3.14: mappings to about
    14,000 levels and 9,000 back), so a stored scan can be read whole and then be one that
    nothing can save: attempting() raises before the scan runs, every cycle, and the Add
    button is a 500. What is written is what _shallow would have read of the same value."""
    path = tmp_path / "s.json"

    manage.write_state(path, {**GOOD, "junk": nest(kind, DEEP)})

    written = json.loads(path.read_text(encoding="utf-8"))
    assert {name: written[name] for name in GOOD} == GOOD
    assert levels(written["junk"]) == (LIMIT - 1, None)


def test_a_state_read_from_a_file_that_json_dumps_cannot_write_back_is_written_and_read_again(
        tmp_path):
    path = tmp_path / "s.json"
    state = {**GOOD, "junk": nest("dict", DEEP), "also": {"junk": nest("list", DEEP)}}

    manage.write_state(path, state)

    again = manage.read_state(path)
    assert {name: again[name] for name in GOOD} == GOOD
    assert levels(again["also"]["junk"]) == (LIMIT - 2, None)


def test_the_cut_is_at_the_limit_and_no_earlier():
    """The first level past _MAX_NEST is null, the way _shallow cuts a value in the text, and
    a value that is not past it is left as it is."""
    whole = {**GOOD, "junk": nest("list", LIMIT - 1)}

    assert manage._trimmed(whole) == whole
    assert levels(manage._trimmed({"junk": nest("list", LIMIT)})["junk"]) == (LIMIT - 1, None)
    assert levels(manage._trimmed({"junk": nest("list", LIMIT - 1)})["junk"]) == \
        (LIMIT - 1, "bottom")
