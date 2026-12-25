"""One emoji title, or one Hangul syllable, does not make every read of the scan walk the text.

json.dumps writes an astral character as a \\ud83d\\ude00 pair and a Hangul syllable
(U+D000 to U+D7FF, no surrogate at all) as \\ud55c, so a file a scan wrote has a `\\ud` in it
as soon as one title does. What is looked for is a surrogate half, and a pair is taken out
before the text goes to the regex that has to try every position; it took 9 ms to 40 ms on a
1.3 MB file, on every /manage, /manage/rows and /discover request. The answer is pinned in
every shape the text can take, and the time is pinned against a file with no emoji in it.
"""
from __future__ import annotations

import json
import time

import pytest

from reefarr import manage

FFFD = "\N{REPLACEMENT CHARACTER}"


@pytest.fixture
def no_walk(monkeypatch):
    """The regex that tries every position, made to fail the test that reaches it."""
    class Refused:
        def finditer(self, text):
            raise AssertionError("the whole text went to the lookbehind regex")

    monkeypatch.setattr(manage, "_SURROGATE_ESCAPE", Refused())


@pytest.mark.parametrize("text", [
    "a\\ud83d\\ude00b",                 # an emoji
    "\\uD83D\\uDE00",                   # the same in capitals
    "\\ud83d\\ude00\\ud83d\\ude01",     # two, back to back
    "\\ud800\\udc00",                   # the first pair
    "\\ud9ff\\udcff",                   # a high half that starts d9
    "\\udaff\\udd00",                   # one that starts da
    "\\udbff\\udfff",                   # the last pair
    "\\uDAFF\\uDFFF",                   # in capitals, the high half starting DA
    "\\uDBFF\\uDC00",                   # and DB
    "\\ud55c\\uae00",                   # Hangul: d5 is no surrogate
    "\\ud7ff",                          # the last code point before the surrogates
    "\\ud000",                          # the first of the Hangul range
    "plain",
    "",
], ids=["emoji", "capitals", "two pairs", "first pair", "d9 high", "da high", "last pair",
        "capitals da", "capitals db", "hangul", "before the surrogates", "first hangul",
        "no escape", "empty"])
def test_a_file_with_only_pairs_and_hangul_is_not_sent_to_the_regex_that_walks(no_walk, text):
    assert manage._has_lone_surrogate_escape('{"title": "%s"}' % text) is False


@pytest.mark.parametrize("text, lone", [
    ("a\\ud800b", True),                              # a high half
    ("a\\udc00b", True),                              # a low half
    ("a\\uD800b", True),                              # in capitals
    ("a\\uDC00b", True),
    ("\\ud83d", True),                                # a high half that is all there is
    ("\\ude00\\ud83d", True),                         # a low, then a high: no pair
    ("\\ud83d\\ud83d", True),                         # a high, then a high
    ("\\ud83d\\ude00\\ud83d", True),                  # a pair, then a lone high
    ("\\ud83d\\ude00\\ude00", True),                  # a pair, then a lone low
    ("\\ud83d\\ud83d\\ude00", True),                  # a lone high, then a pair
    ("\\ud83d\\\\ude00", True),                       # a high, a literal backslash, ude00
    ("\\ud83d \\ude00", True),                        # a high and a low with a space between
    ("\\ud55c\\ud83d", True),                         # Hangul beside a lone high
    ("\\ud83d\\ude00\\ud55c\\udc00", True),           # an emoji, Hangul, and a lone low
    ("\\ude00\\ude00", True),                         # a low, then a low: the first is no high half
    ("\\udc00\\udfff", True),                         # the ends of the low range, back to back
    ("\\udc00\\udc00", True),
    ("\\uDE00\\uDE00", True),                         # in capitals
    ("\\ud83d\\ude00\\udc00\\ude00", True),           # a pair, then two lows
    ("\\udbff\\udc00", False),                        # the last high half and the first low: a pair
    ("\\ud800\\udfff", False),                        # the first high half and the last low: a pair
    ("\\\\ud800", False),                             # an escaped backslash, then the letters
    ("\\\\ud83d\\ude00", True),                       # the same, then a lone low: not a pair
    ("\\\\\\ud83d\\ude00", False),                    # an escaped backslash, then a real pair
    ("\\\\\\\\ud83d\\ude00", True),                   # two of them, then the letters and a lone low
    ("\\\\\\\\\\ud83d\\ude00", False),                # two, then a real pair
    ("\\\\ud83d\\\\ude00", False),                    # both are letters
], ids=["high", "low", "high capitals", "low capitals", "high alone", "low then high", "two highs",
        "pair then high", "pair then low", "high then pair", "high then literal backslash",
        "high space low", "hangul then high", "emoji hangul low", "low then low",
        "low range ends", "low then low c", "low then low capitals", "pair then two lows",
        "last high first low", "first high last low", "escaped backslash",
        "escaped backslash then a pair-shaped lone low", "escaped backslash then a pair",
        "two escaped backslashes then letters", "two escaped backslashes then a pair",
        "letters all through"])
def test_the_answer_for_every_shape_a_half_can_take_in_the_text(text, lone):
    assert manage._has_lone_surrogate_escape('{"title": "%s"}' % text) is lone


def test_a_pair_split_across_two_strings_is_two_lone_halves():
    # the high half ends one string and the low half starts the next: a quote sits between them
    assert manage._has_lone_surrogate_escape('["a\\ud83d", "\\ude00b"]') is True


def test_a_pair_split_across_a_key_and_its_value_is_two_lone_halves():
    assert manage._has_lone_surrogate_escape('{"a\\ud83d": "\\ude00"}') is True


def test_a_lone_half_far_from_the_only_emoji_is_still_found():
    text = '{"a": "\\ud83d\\ude00", "b": ["x", "y"], "c": "\\udc00"}'

    assert manage._has_lone_surrogate_escape(text) is True


@pytest.mark.parametrize("title, expected", [
    ("a\\ud83d\\ude00b", "a\U0001F600b"),
    ("\\ud55c\\uae00", "한글"),
    ("a\\ud800b", f"a{FFFD}b"),
    ("a\\udc00b", f"a{FFFD}b"),
    ("\\\\ud83d\\ude00", f"\\ud83d{FFFD}"),
], ids=["emoji", "hangul", "high", "low", "escaped backslash then a lone low"])
def test_read_state_reads_each_of_them_as_it_should(tmp_path, title, expected):
    path = tmp_path / "s.json"
    path.write_text('{"known": {"k": {"title": "%s"}}}' % title, encoding="utf-8")

    assert manage.read_state(path)["known"]["k"]["title"] == expected


ROWS = 3000


def _scan_text(title):
    rows = {f"k{i}": {"key": f"k{i}", "platform": "youtube", "tvdb_id": i,
                      "title": f"Show number {i} " + "x" * 200} for i in range(ROWS)}
    if title:
        rows["k5"]["title"] = title
    return json.dumps({"last_scan": "2026-09-01", "known": rows})  # ensure_ascii, as write_state does


def _best_read(path):
    best = float("inf")
    for _ in range(7):
        began = time.perf_counter()
        manage.read_state(path)
        best = min(best, time.perf_counter() - began)
    return best


@pytest.mark.parametrize("title", ["Show \U0001F600", "한글"], ids=["emoji", "hangul"])
def test_one_emoji_or_hangul_title_does_not_double_the_cost_of_a_read(tmp_path, title):
    plain, marked = tmp_path / "plain.json", tmp_path / "marked.json"
    plain.write_text(_scan_text(None), encoding="utf-8")
    text = _scan_text(title)
    assert "\\ud" in text  # the escape the prefilter takes out before the regex
    marked.write_text(text, encoding="utf-8")
    assert len(text) > 500_000  # big enough that the regex, not the noise, is what is timed

    # a read with the whole text walked by the lookbehind regex took 3 to 5 times a plain one
    assert _best_read(marked) < 2 * _best_read(plain)
