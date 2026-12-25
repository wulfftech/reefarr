"""read_state walks the file only when something in it is a lone surrogate.

The walk rebuilds every container in the scan, and json.dumps writes an astral
character (an emoji in a title) as a valid \\ud83d\\ude00 pair, which is one
character and needs nothing done to it. Only a lone half is searched for, so a
file with an emoji in it costs a page nothing; a check for any surrogate escape
would walk it on every page and every POST that reads the scan. That is pinned,
and so is the other direction: a lone half the check missed is a
UnicodeEncodeError out of Flask, a 500, so every shape a lone half can take in
the text is here.
"""
from __future__ import annotations

import pytest

from reefarr import manage

FFFD = "\N{REPLACEMENT CHARACTER}"


@pytest.fixture
def walks(monkeypatch):
    """The number of times read_state walked the file it was given."""
    seen = []
    real = manage._no_lone_surrogates

    def spy(value):
        seen.append(1)
        return real(value)

    monkeypatch.setattr(manage, "_no_lone_surrogates", spy)
    return seen


def read(tmp_path, text):
    path = tmp_path / "s.json"
    path.write_text(text, encoding="utf-8")
    return manage.read_state(path)


@pytest.mark.parametrize("title", [
    "a\\ud83d\\ude00b",                     # one emoji, as json.dumps writes it
    "\\ud83d\\ude00\\ud83d\\ude01",         # two pairs, back to back
    "\\uD83D\\uDE00",                       # the same in capitals
    "\\ud800\\udc00",                       # the first pair there is
    "\\udbff\\udfff",                       # the last pair there is
    "\\uDBFF\\uDFFF",                       # the last pair, in capitals
    "\\uDAFF\\uDC00",                       # a high half from da, in capitals
    "plain",
    "\\\\ud800",                            # an escaped backslash, then the letters ud800
], ids=["emoji", "two pairs", "capitals", "first pair", "last pair", "last pair capitals",
        "da pair capitals", "no escape", "escaped backslash then ud800"])
def test_a_file_with_no_lone_half_in_it_is_not_walked(tmp_path, walks, title):
    read(tmp_path, '{"absent": [{"title": "%s"}]}' % title)

    # "escaped backslash then ud800" is text that only looks like an escape
    assert walks == []


@pytest.mark.parametrize("title, expected", [
    ("a\\ud800b", f"a{FFFD}b"),                                 # a high half
    ("a\\udc00b", f"a{FFFD}b"),                                 # a low half
    ("a\\uD800b", f"a{FFFD}b"),                                 # a high half, in capitals
    ("a\\uDC00b", f"a{FFFD}b"),                                 # a low half, in capitals
    ("\\udc00\\ud800", f"{FFFD}{FFFD}"),                        # a low, then a high: no pair
    ("\\ud800\\ud800", f"{FFFD}{FFFD}"),                        # a high, then a high
    ("\\udc00\\udc00", f"{FFFD}{FFFD}"),                        # a low, then a low
    ("\\ud83d\\ude00\\ud83d", "\U0001F600" + FFFD),             # a pair, then a lone high
    ("\\ud83d\\ude00\\ude00", "\U0001F600" + FFFD),             # a pair, then a lone low
    ("\\ud83d\\ud83d\\ude00", FFFD + "\U0001F600"),             # a lone high, then a pair
    ("\\ud83d\\\\ude00", "�\\ude00"),                      # a high half, a literal backslash
    ("\\\\ud800\\udc00", "\\ud800" + FFFD),                     # a literal that looks like a high, then a lone low
    ("\\\\\\ud800", "\\" + FFFD),                               # a literal backslash, then a lone high
    ("\\ud800 \\udc00", f"{FFFD} {FFFD}"),                      # a high and a low with a space between
], ids=["high", "low", "high capitals", "low capitals", "low then high", "two highs", "two lows", "pair then high", "pair then low",
        "high then pair", "high then literal backslash", "literal ud800 then lone low",
        "literal backslash then high", "high space low"])
def test_every_shape_of_a_lone_half_is_walked_and_replaced(tmp_path, walks, title, expected):
    state = read(tmp_path, '{"absent": [{"title": "%s"}]}' % title)

    assert state["absent"][0]["title"] == expected
    assert walks == [1]


def test_a_lone_half_in_a_key_is_walked_too(tmp_path, walks):
    state = read(tmp_path, '{"counts": {"a\\ud800": 1}}')

    assert list(state["counts"]) == [f"a{FFFD}"]
    assert walks == [1]


def test_a_pair_beside_a_lone_half_far_apart_in_the_file(tmp_path, walks):
    state = read(tmp_path, '{"a": "\\ud83d\\ude00", "b": ["x", "y"], "c": "\\udc00"}')

    assert state["a"] == "\U0001F600"
    assert state["c"] == FFFD
    assert walks == [1]
