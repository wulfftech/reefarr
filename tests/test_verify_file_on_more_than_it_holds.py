"""A file Sonarr has on more episodes than it can hold: The Loud House had a half-hour on 19. Said by
its length, with the splitter's own too-short rule (split/find.py)."""

from __future__ import annotations

import pytest

import test_verify_daemon as td
from reefarr.split import find
from reefarr.verify import state
from reefarr.web import verifypage
from test_verify_daemon import box  # noqa: F401


def _found(*files):
    """Candidates of (length, episodes it is on), file ids 1 on."""
    n, out = 0, []
    for fid, (length, on) in enumerate(files, 1):
        out.append(find.Candidate(fid, 77, "", 1, [find.Episode(n + k, 1, n + k) for k in range(on)], length))
        n += on
    return out


def _singles(*lengths):
    return [{"id": 100 + n, "mediaInfo": {"runTime": f"{s // 60}:{s % 60:02d}"}} for n, s in enumerate(lengths)]


@pytest.mark.parametrize("length, on, minutes, singles, own, got", [
    (1350, 19, 10, [675] * 3, None, 2),      # a half-hour of two stories
    (1350, 4, 10, [675] * 3, None, 2),
    (1350, 3, 10, [675] * 3, None, None),    # 450 s an episode is 0.67 of 675
    (1350, 2, 10, [675] * 3, None, None),
    (300, 2, 11, [], None, 1),               # too short for one, which it is still said to hold
    (1320, 2, 22, [], None, 1),
    (1320, 2, 22, [1320] * 9, 660, None),    # a real double in a series of half-hours: its own say so
    (1320, 5, 22, [1320] * 9, 660, 2),
    (1320, 3, None, [], None, None),         # nothing to hold it to
    (None, 19, 10, [675], None, None),
])
def test_how_many_a_short_file_has_the_length_of(length, on, minutes, singles, own, got):
    out = find.overlinked(minutes, _singles(*singles), _found((length, on)), {1: own} if own else {})
    assert out == ({} if got is None else {1: got})


def test_short_files_do_not_make_each_other_look_longer():
    """Three doubles, and three half-hours on nine that bring the candidates' median to 405 s, by which
    each would have the length of three."""
    found = _found(*[(1320, 2)] * 3, *[(1350, 9)] * 3)
    assert find.references(None, [], found) == [405.0]
    assert find.overlinked(None, [], found, {}) == {4: 2, 5: 2, 6: 2}


def test_with_only_the_candidates_to_go_by_the_median_stands():
    """Two doubles are too few for a median of their own."""
    found = _found((1320, 2), (1320, 2), (1350, 9))
    assert find.overlinked(None, [], found, {}) == {3: 2}


def test_the_median_the_short_files_made_is_not_one_to_count_by():
    """Two doubles and two half-hours on nine have a median of 405 s, by which each of the two would
    have the length of three. The files on one episode say two."""
    found = _found((1320, 2), (1320, 2), (1350, 9), (1350, 9))
    assert find.overlinked(None, _singles(660), found, {}) == {3: 2, 4: 2}


def _series(box, on: dict, runs: dict, minutes=10):  # noqa: F811
    """Episodes 1 to 8 of season 1 run `minutes` each; `on` is {episode: the file it is on} and
    `runs` {file: its length}, 10:30 for the rest."""
    rows, files = box.sonarr.episode_rows, box.sonarr.episode_files
    box.sonarr.episode_rows = lambda sid, images=False: [
        {**r, "runtime": minutes, **({"episodeFileId": on[r["episodeNumber"]]}
                                     if r["seasonNumber"] == 1 and r["episodeNumber"] in on else {})}
        for r in rows(sid, images)]
    box.sonarr.episode_files = lambda sid: [
        {**f, "mediaInfo": {"runTime": runs.get(f["id"], "10:30")}} for f in files(sid)]


def _checked(box):  # noqa: F811
    td._ask(box, "77:1")
    td._until_idle(box.d)
    return td._episodes(box)


def test_a_check_says_how_many_on_each_of_its_rows(box):  # noqa: F811
    _series(box, {n: 903 for n in range(3, 9)}, {903: "21:00"})
    got = _checked(box)
    assert {i: e["overlinked"] for i, e in got.items()} == {
        "1x01": None, "1x02": None, **{f"1x0{n}": {"on": 6, "fits": 2} for n in range(3, 9)}}


def test_a_double_of_the_right_length_has_room_for_both(box):  # noqa: F811
    _series(box, {4: 903}, {903: "21:00"})
    assert all(e["overlinked"] is None for e in _checked(box).values())


def test_doubles_of_a_show_tvdb_times_by_the_half_hour_are_not_short(box):  # noqa: F811
    """Arthur: TVDB says 30 minutes and its stories run 11. Its other files say so too."""
    _series(box, {4: 903}, {903: "21:00"}, minutes=30)
    assert all(e["overlinked"] is None for e in _checked(box).values())


def _page(box, show):  # noqa: F811
    vp = verifypage.series_page(box.d.cfg, 77, td.NOW, show)
    return {tuple(g["idents"]): g for s in vp["seasons"] for g in s["rows"]}


def test_the_page_lists_it_with_what_is_to_fix(box):  # noqa: F811
    _series(box, {n: 903 for n in range(3, 9)}, {903: "21:00"})
    _checked(box)
    listed = _page(box, "problems")
    on = tuple(f"1x0{n}" for n in range(3, 9))
    assert listed[on]["overlinked"] == {"on": 6, "fits": 2} and listed[on]["problem"]
    every = _page(box, "all")
    assert every[("1x01",)]["overlinked"] is None and not every[("1x01",)]["problem"]


def _timed(box, minutes: dict):  # noqa: F811
    """TVDB's run time of some of the episodes, {number: minutes or None}."""
    rows = box.sonarr.episode_rows
    box.sonarr.episode_rows = lambda sid, images=False: [
        {**r, "runtime": minutes.get(r["episodeNumber"], r["runtime"])} for r in rows(sid, images)]


def test_with_tvdbs_run_times_alone_to_go_by(box):  # noqa: F811
    """None for the file's own episodes, no other file on several, and no length of any other."""
    _series(box, {n: 901 for n in range(1, 7)}, {901: "21:00", **dict.fromkeys(range(902, 909), "")})
    _timed(box, dict.fromkeys(range(1, 7)))
    got = _checked(box)
    assert {i: e["overlinked"] for i, e in got.items()} == {
        "1x07": None, "1x08": None, **{f"1x0{n}": {"on": 6, "fits": 2} for n in range(1, 7)}}


@pytest.mark.parametrize("second", [11, None])
def test_a_double_of_short_episodes_in_a_series_of_half_hours_is_right(box, second):  # noqa: F811
    _series(box, {4: 903}, {n: "22:00" for n in range(901, 909)}, minutes=22)
    _timed(box, {3: 11, 4: second})
    assert all(e["overlinked"] is None for e in _checked(box).values())


@pytest.mark.parametrize("on, fits, kept", [(4, 2, True), (2, 1, True), (2, 2, False), (2, 3, False),
                                            (4, 0, False), (None, 2, False), (4, None, False)])
def test_a_row_is_read_only_where_it_fits_fewer(box, on, fits, kept):  # noqa: F811
    _checked(box)
    path = state.results_path(box.d.cfg.verify_file, 77)
    got = state.read_results(path)
    for e in got["seasons"][1]["episodes"]:
        e["overlinked"] = {"on": on, "fits": fits}
    state.write_results(path, got)
    want = {"on": on, "fits": fits} if kept else None
    assert all(e["overlinked"] == want for e in state.read_results(path)["seasons"][1]["episodes"])


def test_an_episode_of_another_season_counts_too(box):  # noqa: F811
    """On four of season 1 and one of season 2, which this check doesn't look at."""
    _series(box, {n: 903 for n in range(3, 7)}, {903: "21:00"})
    rows = box.sonarr.episode_rows
    box.sonarr.episode_rows = lambda sid, images=False: rows(sid, images) + [
        {"id": 700, "seasonNumber": 2, "episodeNumber": 1, "title": "Two", "overview": "", "images": [],
         "episodeFileId": 903, "runtime": 10}]
    assert _checked(box)["1x03"]["overlinked"] == {"on": 5, "fits": 2}


def test_the_file_counts_once_among_the_series_problems(box):  # noqa: F811
    _series(box, {n: 903 for n in range(3, 9)}, {903: "21:00"})
    _checked(box)
    entry = state.read(box.d.cfg.verify_file)["series"][77]
    assert entry["overlinked"] == 1
    wrong = entry["counts"]["looks like"] + entry["counts"]["subtitles are"]
    assert verifypage.problems(box.d.cfg) == wrong + 1


def test_a_result_from_before_it_was_kept_reads_as_none(box):  # noqa: F811
    _checked(box)
    path = state.results_path(box.d.cfg.verify_file, 77)
    got = state.read_results(path)
    for e in got["seasons"][1]["episodes"]:
        del e["overlinked"]
    state.write_results(path, got)
    assert all(e["overlinked"] is None for e in state.read_results(path)["seasons"][1]["episodes"])
