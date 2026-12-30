"""A file on several episodes, one of which matches, and what is said of the others.

An accuser goes to the row whose part of the file it is in. Where its place isn't known and it falls to
the row that matches, it is not handed on to one that is left over. That was tried: "looks like"
preselects a reimport, and here it replaced the only right file of the episode it named."""

from __future__ import annotations

import pytest

from reefarr.verify import verdict as v
from test_verify_verdict import _dialogue, _season

NO, OWN = (v.CANT_TELL, None), (v.MATCHES, None)


def looks(n):
    return v.LOOKS_LIKE, n


def _stills(where=None, on=(3, 4), **scores):
    raw = {f: row for f, row in _season(**scores).items() if f == 3 or f not in on}
    files = {f: [f] for f in raw}
    files[3] = list(on)
    got = v.judge_season(files, raw, {}, {}, where={"still": {3: where}} if where else None)
    return [(got[e]["still"]["verdict"], got[e]["still"]["other"]) for e in on]


def _audio(rows, on=(3, 4), kind="audio", **more):
    files = {f: [f] for f in range(1, 13) if f == 3 or f not in on}
    files[3] = list(on)
    spoken = _dialogue(files, rows)
    got = v.judge_season(files, {}, *((spoken, {}) if kind == "subtitles" else ({}, spoken)), **more)
    return [(got[e][kind]["verdict"], got[e][kind]["other"]) for e in on]


RIGHT_THEN_2 = dict(f3_3=0.95, f3_4=0.30, f3_2=0.80, f2_2=0.30)


@pytest.mark.parametrize("share, said", [(0.2, NO), (0.49, NO), (0.5, looks(2)), (0.8, looks(2))])
def test_the_half_the_other_story_is_in_says_whose_it_is(share, said):
    """In 1x04's half, 1x04 looks like it. In 1x03's, which is there, it says nothing of 1x04."""
    assert _stills({2: share}, **RIGHT_THEN_2) == [OWN, said]


def test_the_other_way_round_too():
    scores = dict(f3_3=0.30, f3_4=0.95, f3_7=0.80, f7_7=0.30)
    assert _stills({7: 0.1}, **scores) == [looks(7), OWN]
    assert _stills({7: 0.9}, **scores) == [NO, OWN]


# ── its place not known: nothing is handed on ────────────────────────────────


def test_with_no_place_the_row_that_is_left_is_not_accused():
    assert _stills(**RIGHT_THEN_2) == [OWN, NO]


def test_nor_where_the_place_of_one_of_two_is_known():
    scores = dict(f3_3=0.99, f3_4=0.30, f3_1=0.85, f3_2=0.70, f1_1=0.30, f2_2=0.30)
    assert _stills({1: 0.1}, **scores) == [OWN, looks(2)], "in episode order, as with neither"


def test_a_file_that_runs_a_third_story_does_not_accuse_the_second():
    """1x03, 1x04 and 1x07 in one file on the first two, 1x04's description a weak one: the third is
    1x07's, not 1x04's."""
    rows = {3: {3: 0.9, 4: 0.12, 7: 0.7}, 7: {7: 0.1}}
    assert _audio(rows, extra={3: 1}, leads={3: {7}}) == [OWN, NO]


def test_a_file_of_one_story_on_two_does_not_accuse_the_other():
    assert _audio({3: {3: 0.9, 4: 0.1, 7: 0.7}, 7: {7: 0.1}}) == [OWN, NO]


def test_a_file_on_three_does_not_say_which_of_the_other_two_it_is():
    rows = {3: {3: 0.9, 4: 0.12, 5: 0.1, 7: 0.7}, 7: {7: 0.1}}
    assert _audio(rows, on=(3, 4, 5)) == [OWN, NO, NO]


def test_a_file_on_six_with_both_its_stories_right_accuses_none_of_the_rest():
    rows = {3: {3: 0.9, 4: 0.9, 10: 0.7}, 10: {10: 0.1}}
    assert _audio(rows, on=(3, 4, 5, 6, 7, 8)) == [OWN, OWN, NO, NO, NO, NO]


def test_subtitles_of_two_others_are_still_said_of_both():
    """Subtitles are judged with no word of the others' own files, so nothing is taken from them."""
    rows = {3: {3: 0.1, 4: 0.9, 7: 0.8, 1: 0.7}, 7: {7: 0.9}, 1: {1: 0.9}}
    assert _audio(rows, kind="subtitles")[0] == looks(1)
