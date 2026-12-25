"""Which library files hold more than one episode, and which of them could.

The finder groups Sonarr's episodes by episodeFileId: a file with two or more is a candidate, and
its episodes go in season and number order, piece k to episode k. The fit check sets aside a
candidate too short for what it's mapped to, against all three of the series' references at once,
because each alone calls good files short (Arthur's TVDB runtime is a half-hour and its stories
are eleven minutes). Sonarr's answers are read like a state file: a value of the wrong shape is
no value and nothing raises.
"""

from __future__ import annotations

import pytest

from reefarr.split import find


def ep(eid, season, number, file_id, title="", monitored=True):
    return {"id": eid, "seasonNumber": season, "episodeNumber": number,
            "episodeFileId": file_id, "title": title, "monitored": monitored}


def file(fid, run="23:38", size=253835508, path=None):
    return {"id": fid, "path": path or f"/tv/Show/{fid}.mkv", "size": size,
            "mediaInfo": {"runTime": run}}


# ── candidates ───────────────────────────────────────────────────────────────


def test_a_file_on_two_episodes_is_one_candidate_in_episode_order():
    got = find.candidates(295, [ep(27663, 5, 19, 116547, "Old Iron Man"),
                                ep(27662, 5, 18, 116547, "Beaned"),
                                ep(27664, 5, 20, 116548)],
                          [file(116547), file(116548, "11:49")])
    (c,) = got
    assert (c.file_id, c.series_id, c.size, c.length) == (116547, 295, 253835508, 1418.0)
    assert [e.id for e in c.episodes] == [27662, 27663]
    assert [e.title for e in c.episodes] == ["Beaned", "Old Iron Man"]
    assert c.ident == "5x18-19"


def test_a_file_across_a_season_says_both():
    (c,) = find.candidates(1, [ep(2, 2, 1, 9), ep(1, 1, 26, 9)], [file(9)])
    assert c.ident == "1x26-2x01"


def test_candidates_come_in_the_order_of_their_first_episode():
    got = find.candidates(1, [ep(5, 2, 1, 20), ep(6, 2, 2, 20), ep(1, 1, 1, 10), ep(2, 1, 2, 10)],
                          [file(20), file(10)])
    assert [c.file_id for c in got] == [10, 20]


@pytest.mark.parametrize("bad", [
    {"episodeFileId": 0}, {"episodeFileId": None}, {"episodeFileId": "116547"},
    {"episodeFileId": True}, {"id": "27663"}, {"id": None}, {"seasonNumber": -1},
    {"seasonNumber": "5"}, {"episodeNumber": 2.5}, {"episodeNumber": False},
])
def test_an_episode_row_of_the_wrong_shape_is_no_episode(bad):
    """Two rows on one file, one of them broken: one episode is left, so no candidate."""
    rows = [ep(27662, 5, 18, 116547), {**ep(27663, 5, 19, 116547), **bad}]
    assert find.candidates(295, rows, [file(116547)]) == []


@pytest.mark.parametrize("episodes, files", [
    (None, None), ("text", {}), ([None, 3, "x", []], [None, 3, "x"]), ([], []),
    ([ep(1, 1, 1, 9), ep(2, 1, 2, 9)], [{"id": "9"}]),
])
def test_an_answer_of_the_wrong_shape_raises_nothing(episodes, files):
    assert find.candidates(1, episodes, files) == []


@pytest.mark.parametrize("fid", [True, 0, -3])
def test_a_file_id_that_isnt_one_never_makes_a_candidate(fid):
    """True is 1 to Python and 0 is no file to Sonarr: neither is a file, even when a file in
    the answer carries the same value."""
    rows = [ep(1, 1, 1, fid), ep(2, 1, 2, fid)]
    assert find.candidates(1, rows, [{"id": fid, "mediaInfo": {"runTime": "22:00"}}]) == []


def test_one_episode_twice_is_still_one_episode():
    """A duplicated row in Sonarr's answer must not make an ordinary file a split."""
    assert find.candidates(1, [ep(1, 1, 1, 9), ep(1, 1, 1, 9)], [file(9)]) == []


def test_a_file_that_isnt_in_the_answer_is_not_a_candidate():
    """Deleted between the two asks: there would be nothing to cut."""
    assert find.candidates(1, [ep(1, 1, 1, 9), ep(2, 1, 2, 9)], [file(8)]) == []


def test_a_file_with_no_length_is_still_a_candidate():
    (c,) = find.candidates(289, [ep(1, 5, 3, 125896), ep(2, 5, 4, 125896)],
                           [{"id": 125896, "path": "/tv/Rugrats/x.mkv", "size": 300024172,
                             "mediaInfo": {"runTime": ""}}])
    assert c.length is None


@pytest.mark.parametrize("path, size", [(None, None), (5, -1), ("", True), (["x"], "300")])
def test_a_path_or_size_of_the_wrong_shape_is_none(path, size):
    (c,) = find.candidates(1, [ep(1, 1, 1, 9), ep(2, 1, 2, 9)],
                           [{"id": 9, "path": path, "size": size}])
    assert (c.path, c.size, c.length) == ("" if not isinstance(path, str) else path, None, None)


# ── run_time ─────────────────────────────────────────────────────────────────


@pytest.mark.parametrize("value, seconds", [
    ("23:38", 1418.0), ("1:02:03", 3723.0), ("0:45:12.345", 2712.0), (" 11:49 ", 709.0),
    ("82:18", None), ("1:60:00", None), ("00:00", None), ("", None), ("abc", None),
    (None, None), (1418, None), ("12", None), ("1:2:3", None),
])
def test_sonarrs_run_time_reads_as_seconds_or_none(value, seconds):
    assert find.run_time(value) == seconds


# ── the fit check ────────────────────────────────────────────────────────────


def test_the_three_references():
    multi = find.candidates(1, [ep(i * 2 + 1, 1, i * 2 + 1, 100 + i) for i in range(3)]
                            + [ep(i * 2 + 2, 1, i * 2 + 2, 100 + i) for i in range(3)],
                            [file(100 + i, "22:00") for i in range(3)])
    files = [file(100 + i, "22:00") for i in range(3)] + [file(7, "26:00"), file(8, "30:00")]
    refs = find.references(30, files, multi)
    # TVDB's half-hour, the single files' median (26 and 30 minutes), the candidates' 11 minutes
    assert refs == [1800.0, 1680.0, 660.0]


def test_two_candidates_are_not_their_own_yardstick():
    multi = find.candidates(1, [ep(1, 1, 1, 9), ep(2, 1, 2, 9), ep(3, 1, 3, 8), ep(4, 1, 4, 8)],
                            [file(9), file(8)])
    assert find.references(None, [file(9), file(8)], multi) == []


@pytest.mark.parametrize("runtime", [None, 0, -30, True, "30", float("nan"), float("inf"), [30]])
def test_a_runtime_that_isnt_a_positive_number_is_no_reference(runtime):
    assert find.references(runtime, [], []) == []


def test_arthur_fits_against_all_three_though_two_alone_call_it_short():
    """A half-hour TVDB runtime and 26-minute one-story specials would each call an 11-minute
    story short; its own files' median per episode is the reference it fits."""
    refs = [1800.0, 1560.0, 690.0]
    assert find.fit(1380, 2, refs) == "fits"
    assert find.fit(1380, 2, refs[:2]) == "short"


@pytest.mark.parametrize("length, episodes, refs, verdict", [
    # The Loud House 1x15-18, a two-story half-hour on four episodes: TVDB's 11 minutes and its
    # own files' median per episode
    (1351, 4, [660.0, 675.0], "short"),
    (1351, 2, [660.0, 675.0], "fits"),
    # The Simpsons 18x21-22, one episode and its credits: TVDB's 22 minutes and its single files
    (1319, 2, [1320.0, 1300.0], "short"),
    # The Raggy Dolls 5x01-13, one six-minute episode on thirteen
    (363, 13, [600.0], "short"),
])
def test_mapping_problems_are_short_against_every_reference(length, episodes, refs, verdict):
    assert find.fit(length, episodes, refs) == verdict


def test_the_line_is_six_tenths_of_every_reference():
    assert find.fit(2 * 0.59 * 1000, 2, [1000.0, 1100.0]) == "short"
    assert find.fit(2 * 0.61 * 1000, 2, [1000.0, 1100.0]) == "fits"
    # under six tenths of one reference and over of the other is not short
    assert find.fit(2 * 0.62 * 1000, 2, [1000.0, 1100.0]) == "fits"


@pytest.mark.parametrize("length", [None, 0, -5])
def test_no_length_is_said_as_none(length):
    assert find.fit(length, 2, [1000.0]) == "no length"


def test_a_series_with_no_reference_fits():
    assert find.fit(100, 2, []) == "fits"
