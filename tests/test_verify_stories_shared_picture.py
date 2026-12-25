"""A double on its right two episodes, and a still that is in every file of the season (a shot of the
opening titles). The two stills, one in each half, read as the file's two stories: both rows became
"looks like", and the page ticked a reimport that would have recycled the other episode's file."""

from __future__ import annotations

import pytest

from reefarr.verify import stories
from reefarr.verify import verdict as v
from reefarr.verify.daemon import Season

SPREAD = {e: 0.2 for e in range(1, 13)}


def _season(files, raw, times, seconds=None):
    s = object.__new__(Season)
    s.episodes = {n: {"number": n, "runtime": 11, "ident": f"2x{n:02d}"} for n in range(1, 13)}
    s.files = {fid: {"episodes": eps, "seconds": seconds if seconds and fid == 56 else 660.0 * len(eps)} for fid, eps in files.items()}
    s.subtitles_raw, s.audio_raw = {}, {}
    s.stills_raw, s.times, s.halves = raw, times, {}
    judged = v.judge_season(files, raw, {}, {})
    stories.settle(judged, files, s.pairs(), {e: e for e in s.episodes})
    return s.pairs(), {e: (r["overall"]["verdict"], r["overall"]["other"]) for e, r in judged.items()}


def _files():
    files = {n: [n] for n in range(1, 13) if n not in (5, 6)}
    files[56] = [5, 6]
    raw = {fid: {**SPREAD, **{e: 0.97 for e in eps}} for fid, eps in files.items()}
    return files, raw


def test_a_still_every_file_shows_is_not_one_of_a_files_two_stories():
    files, raw = _files()
    for row in raw.values():
        row[2] = 0.95
    raw[56][6] = 0.5  # its second story's still isn't found
    pairs, got = _season(files, raw, {56: {5: 200.0, 2: 900.0, 6: 1000.0}})
    assert pairs == {}
    assert got[5] == (v.MATCHES, None) and got[6][0] != v.LOOKS_LIKE


def test_one_other_file_showing_it_is_enough():
    files, raw = _files()
    raw[56].update({2: 0.95, 6: 0.5})
    pairs, got = _season(files, raw, {56: {5: 200.0, 2: 900.0}})
    assert pairs == {} and got[5] == (v.MATCHES, None)


def test_a_still_no_other_file_shows_still_names_a_story():
    files, raw = _files()
    files[56] = [5]
    pairs, got = _season(files, raw, {56: {5: 200.0, 6: 900.0}}, seconds=1320.0)
    assert pairs == {56: {"episodes": [5, 6], "basis": ["still"]}} and got[5] == (v.MATCHES, None)


def test_an_own_still_counts_though_another_file_shows_it():
    files, raw = _files()
    raw[9][5] = 0.97
    pairs, _ = _season(files, raw, {56: {5: 200.0, 6: 900.0}})
    assert pairs == {56: {"episodes": [5, 6], "basis": ["still"]}}


@pytest.mark.parametrize("still, kept", [(v.MATCHES, True), (v.CANT_TELL, False), (v.LOOKS_LIKE, False)])
def test_a_pair_without_an_episode_whose_own_still_matches_changes_nothing(still, kept):
    judged = {e: {"file": 1, "holds": [], "still": {"verdict": still if e == 6 else v.CANT_TELL},
                  "overall": {"verdict": v.MATCHES, "other": None, "basis": ["still"]}} for e in (5, 6)}
    stories.settle(judged, {1: [5, 6]}, {1: {"episodes": [4, 5], "basis": ["audio"]}},
                   {e: e for e in range(1, 13)})
    assert ("stories" not in judged[6]) is kept
    assert (judged[6]["overall"]["verdict"] == v.MATCHES) is kept
