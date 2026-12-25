"""statefile: what every state-file reader shares, said once.

json.loads accepts more than any writer here ever wrote: NaN and the infinities,
a number of any width, a lone surrogate in a string. The matrix in hostile.py
puts each of them at every field of every file; what is pinned here is the
helper's own contract, so that the readers can lean on it and a change to it is
seen for what it changes.
"""

from __future__ import annotations

import json
import logging

import pytest

from reefarr import statefile


def _load(tmp_path, text: str | bytes):
    path = tmp_path / "state.json"
    path.write_bytes(text if isinstance(text, bytes) else text.encode("utf-8"))
    return statefile.load(path)


# ── load ─────────────────────────────────────────────────────────────────────


def test_a_document_is_read_as_json_reads_it(tmp_path):
    assert _load(tmp_path, '{"a": [1, 2.5, "x", null, true]}') == {"a": [1, 2.5, "x", None, True]}


@pytest.mark.parametrize("token", ["NaN", "Infinity", "-Infinity", "1e999", "-1e999"])
def test_a_token_that_is_not_a_finite_number_reads_as_null(tmp_path, token):
    """json.dumps writes the first three and a browser's JSON.parse refuses them,
    so one that reached /progress.json stopped every open tab's poll. A caller
    that formats or divides one raises OverflowError or ValueError."""
    assert _load(tmp_path, '{"a": %s, "b": 1}' % token) == {"a": None, "b": 1}


def test_an_int_is_kept_up_to_an_int64_and_no_further(tmp_path):
    """The widest number this program writes is an mtime in nanoseconds; timedelta,
    range and a float division raise past their own limits."""
    inside, outside = 2 ** 63 - 1, 2 ** 63
    assert _load(tmp_path, json.dumps({"in": inside, "out": outside, "low": -(2 ** 63) + 1})) == \
        {"in": inside, "out": None, "low": -(2 ** 63) + 1}


def test_an_int_of_thousands_of_digits_is_null_and_takes_nothing_with_it(tmp_path):
    """Past 4,300 digits Python's own int() refuses, which would have been a
    ValueError for the whole file and every good field in it."""
    assert _load(tmp_path, '{"a": %s, "b": "kept"}' % ("9" * 5000)) == {"a": None, "b": "kept"}


def test_a_lone_surrogate_is_replaced_in_a_value_and_in_a_key(tmp_path):
    """The first UTF-8 encode of a page raises on one, and json's \\ud800 escape
    carries it through json.loads."""
    doc = _load(tmp_path, '{"k\\ud800": ["a\\udc00b", {"deep": "\\ud800"}]}')
    assert doc == {"k�": ["a�b", {"deep": "�"}]}
    json.dumps(doc).encode("utf-8")


def test_a_valid_pair_is_one_character_and_is_left_alone(tmp_path):
    assert _load(tmp_path, '{"a": "\\ud83d\\ude00", "b": "😀"}') == {"a": "😀", "b": "😀"}


def test_a_surrogate_escape_that_is_only_text_is_left_alone(tmp_path):
    assert _load(tmp_path, '{"a": "\\\\ud800"}') == {"a": "\\ud800"}


def test_a_surrogate_in_a_document_nested_as_far_as_json_goes_is_replaced_without_recursing(tmp_path):
    """Nested to the depth json.loads gives up at, less a few: a walk that made a
    call per level would reach the recursion limit from inside a request."""
    depth = 800
    doc = _load(tmp_path, '{"a":' + "[" * depth + '"\\ud800"' + "]" * depth + "}")
    node = doc["a"]
    for _ in range(depth - 1):
        node = node[0]
    assert node == ["�"]


@pytest.mark.parametrize("raw", [
    b"", b"   ", b"{not json", b"\xff\xfe\x00\x80\x93", b"[" * 100_000, b'{"a":' * 5000, b"\x00" * 16,
    b"\xef\xbb\xbf{}",
], ids=["empty", "whitespace", "garbage", "not utf-8", "100000 deep", "deep object", "nul bytes", "bom"])
def test_anything_that_is_not_a_document_reads_as_none(tmp_path, raw):
    assert _load(tmp_path, raw) is None


def test_a_file_that_is_not_there_reads_as_none(tmp_path):
    assert statefile.load(tmp_path / "never-written.json") is None


def test_a_directory_where_the_file_goes_reads_as_none(tmp_path):
    assert statefile.load(tmp_path) is None


def test_reading_leaves_the_file_alone_and_says_nothing(tmp_path, caplog):
    """The loop polls some of these every few seconds, and a reader that rewrote
    or deleted what it could not use would be destroying the operator's evidence."""
    path = tmp_path / "state.json"
    path.write_bytes(b"[" * 100_000)
    before = path.read_bytes()
    with caplog.at_level(logging.DEBUG):
        assert statefile.load(path) is None
    assert path.read_bytes() == before
    assert not caplog.records


# ── one field at a time ──────────────────────────────────────────────────────


def test_text_is_a_string_cut_to_its_limit():
    assert statefile.text("abc") == "abc"
    assert statefile.text("abcdef", 3) == "abc"
    assert statefile.text("x" * 10_000) == "x" * 500
    assert statefile.text("") == ""


@pytest.mark.parametrize("value", [None, 5, 1.5, True, [], {}, b"x"])
def test_text_is_none_for_anything_that_is_not_a_string(value):
    assert statefile.text(value) is None


def test_whole_is_an_int_in_range():
    assert statefile.whole(5) == 5
    assert statefile.whole(0) == 0
    assert statefile.whole(-1) is None
    assert statefile.whole(-1, -5, 5) == -1
    assert statefile.whole(6, 0, 5) is None
    assert statefile.whole(5, 0, 5) == 5


@pytest.mark.parametrize("value", [True, False, 5.0, 1.5, "5", None, [5], float("nan"), float("inf")])
def test_whole_is_none_for_a_bool_a_float_or_anything_else(value):
    """A bool is an int to Python and a page would draw it as 1; 5.0 is not how
    a count is written, and nothing here writes a float where a count goes."""
    assert statefile.whole(value) is None


def test_number_is_an_int_or_a_float_in_range():
    assert statefile.number(5) == 5
    assert statefile.number(1.5) == 1.5
    assert statefile.number(-1) is None
    assert statefile.number(2 ** 40) == 2 ** 40  # a terabyte, or a terabyte a second
    assert statefile.number(2 ** 40 + 1) is None
    assert statefile.number(3, 5, 10) is None


@pytest.mark.parametrize("value", [True, "5", None, [1], float("nan"), float("inf"), float("-inf"), 10 ** 30])
def test_number_is_none_for_a_bool_a_word_or_a_number_no_caller_can_take(value):
    assert statefile.number(value) is None


@pytest.mark.parametrize("value", ["2026-09-29T12:00:00+00:00", "2026-09-29T12:00:00", "2026-09-29"])
def test_stamp_is_kept_as_written_when_it_parses(value):
    assert statefile.stamp(value) == value


@pytest.mark.parametrize("value", ["", "yesterday", "2026-13-45T00:00:00", 1758800000, None, True,
                                   "2026-09-29T12:00:00+00:00" + " " * 60, "\ud800",
                                   "2026-09-29T12:00:00." + "1" * 100_000],
                         ids=["empty", "word", "no such date", "a number", "none", "true", "padded",
                              "surrogate", "a fraction of a hundred thousand digits"])
def test_stamp_is_none_when_it_isnt_a_time(value):
    assert statefile.stamp(value) is None


@pytest.mark.parametrize("value", ["2026-09-29T12:00:00+00:00", "2026-09-29T12:00:00Z", "2026-09-29T12:00:00+10:00",
                                   "0001-01-01T00:00:00+05:00", "9999-12-31T23:59:59-23:00"])
def test_a_stamp_with_a_zone_is_kept_when_a_zone_is_wanted(value):
    assert statefile.stamp(value, aware=True) == value


@pytest.mark.parametrize("value", ["2026-09-29T12:00:00", "2026-09-29", "20260929T120000", "2026-W39-2",
                                   "0001-01-01T00:00:00", "9999-12-31T23:59:59"])
def test_a_stamp_with_no_zone_is_none_when_a_zone_is_wanted(value):
    """For the reader whose caller subtracts it from an aware now: a naive stamp
    is a TypeError there, and is out by however many hours the zone was."""
    assert statefile.stamp(value, aware=True) is None
    assert statefile.stamp(value) == value


def test_day_is_kept_as_written_when_it_parses():
    assert statefile.day("2026-09-29") == "2026-09-29"
    assert statefile.day("20260929") == "20260929"  # what date.fromisoformat takes, so what its readers take


@pytest.mark.parametrize("value", ["", "2026-02-30", "today", 20260929, None, "9" * 5000, "\ud800"],
                         ids=["empty", "no such date", "word", "a number", "none", "5000 digits", "surrogate"])
def test_day_is_none_when_it_isnt_a_date(value):
    assert statefile.day(value) is None


@pytest.mark.parametrize("key", ["1", "7", "443317", str(2 ** 31 - 1)])
def test_an_id_key_is_a_positive_int_written_the_way_str_writes_it(key):
    assert statefile.id_key(key)


@pytest.mark.parametrize("key", ["", "0", "-1", "007", " 7", "7 ", "1_0", "1.5", "١٢", "٣",
                                 "²", "Infinity", "NaN", str(2 ** 31), "9" * 5000, 7, None, "a"],
                         ids=["empty", "zero", "negative", "leading zeros", "space before", "space after",
                              "underscore", "float", "arabic-indic pair", "arabic-indic one", "superscript two",
                              "Infinity", "NaN", "past int32", "5000 digits", "an int", "none", "a letter"])
def test_an_id_key_is_nothing_else(key):
    """int() reads most of these as numbers, which is how one series is named
    under two keys; the 5,000-digit one is a ValueError if it is converted first,
    and so is a superscript two, which str.isdigit() calls a digit."""
    assert not statefile.id_key(key)


# ── parse(exact=True): for a reader that holds every field to a rule of its own ──


def test_an_exact_parse_keeps_a_wide_int_and_a_surrogate_as_they_were_written():
    """The download queue refuses a release name with a surrogate in it and clamps
    a percent of 10**400 to 100, both by rules of its own that a helper's
    replacement would have got in the way of."""
    doc = statefile.parse('{"n": %s, "s": "a\\ud800"}' % (10 ** 400), exact=True)

    assert doc["n"] == 10 ** 400 and doc["s"] == "a\ud800"


def test_an_exact_parse_still_reads_nan_and_a_number_past_pythons_own_limit_as_null():
    """Not for the sake of the number: a 5,000-digit int is a ValueError from
    int(), and json.loads then gives up on the whole file, so a queue with one
    such field in it would be an empty queue."""
    doc = statefile.parse('{"a": NaN, "b": -Infinity, "c": 1e999, "d": %s, "e": "kept"}' % ("9" * 5000), exact=True)

    assert doc == {"a": None, "b": None, "c": None, "d": None, "e": "kept"}


def test_the_default_parse_is_the_one_load_uses():
    assert statefile.parse('{"a": %s}' % (10 ** 30)) == {"a": None}
