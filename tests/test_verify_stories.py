"""A file of two stories, whatever episode Sonarr has it on (verify/stories.py).

SpongeBob's "3x02 - Doing Time" is 24 minutes of 3x21 and 3x22. Set whole against 3x02 it had
nothing of its own, so it came out as "looks like 3x03", and no page said it was two episodes. The
z values here are the measured shape of such files, rounded."""
from __future__ import annotations

import re

import pytest

import test_verify_daemon as td
from reefarr.verify import state, stories
from reefarr.verify import verdict as v
from reefarr.web import verifypage
from test_settings_sonarr import settings_client  # noqa: F401
from test_verify_daemon import box  # noqa: F401
from test_verify_page import _cell
from test_verify_page_files import _by_episode, _page, _row, _season, _setup
from test_verify_reimport import ONE_WAY, _checked, _idents, _reimport, _skipped, rbox  # noqa: F401
from test_web import web_client  # noqa: F401

NUMBERS = {n: n for n in range(1, 37)}
LONG = 1400.0


def _pair(first, second, stills=None, seconds=LONG):
    z = None if first is None else [{**dict.fromkeys(NUMBERS, 0.0), **half} for half in (first, second)]
    return stories.pair(NUMBERS, seconds, z, stills or {})


def _eps(got):
    return got and got["episodes"]


# ── what names a pair ────────────────────────────────────────────────────────


def test_halves_that_are_two_episodes_in_a_row_are_those_two():
    got = _pair({21: 7.5, 3: 4.6}, {3: 4.9, 23: 4.7, 22: 3.3})
    assert got == {"episodes": [21, 22], "basis": ["audio"]}


@pytest.mark.parametrize("first, second", [
    ({1: 6.3, 3: 4.8}, {32: 4.2, 5: 2.6}),             # a special that is no episode of the season
    ({34: 12.6, 21: 4.3}, {34: 4.4, 6: 3.6}),          # one story all through
    ({22: 15.9}, {22: 6.8, 21: 3.0, 23: 5.0}),         # its own all through, a neighbour behind it
    ({21: 5.0}, {22: 3.5}),                            # too little together
    ({21: 9.0}, {22: 2.9}),                            # one half says nothing
    ({21: 7.0}, {22: 4.0, 9: 6.1}),                    # another is well ahead of it on its half
    ({21: 7.0, 9: 9.1}, {22: 4.0}),
    ({22: 8.0}, {21: 8.0}),                            # the wrong way round, on dialogue alone
    ({21: 8.0}, {23: 8.0}),                            # not next to each other
])
def test_halves_that_are_not_surely_two_in_a_row_name_nothing(first, second):
    assert _pair(first, second) is None


@pytest.mark.parametrize("second", [{22: 4.2, 9: 6.1}, {22: 3.1}])
def test_a_second_half_just_inside_the_numbers_still_counts(second):
    assert _eps(_pair({21: 7.0}, second)) == [21, 22]


def test_two_stills_one_in_each_half_are_the_pair_in_the_order_they_run():
    got = _pair(None, None, {36: (0.95, 232.0), 35: (0.97, 1276.0)})
    assert got == {"episodes": [36, 35], "basis": ["still"]}


@pytest.mark.parametrize("stills", [
    {36: (0.95, 232.0), 35: (0.97, 400.0)},   # both in one half: a picture two stories share
    {36: (0.95, 232.0), 35: (0.89, 1276.0)},  # not its own picture
    {36: (0.95, 232.0), 35: (0.97, None)},
    {36: (0.95, 232.0), 99: (0.97, 1276.0)},  # not an episode of the season
    {36: (0.95, 232.0), 35: (0.97, 1276.0), 12: (0.93, 1300.0)},
])
def test_stills_that_are_not_one_in_each_half_name_nothing_alone(stills):
    assert _pair(None, None, stills) is None


def test_a_still_fixes_one_story_and_the_dialogue_names_its_neighbour():
    # 3x06's file: its still is in the second half, whose dialogue says nothing of it
    got = _pair({5: 5.5, 6: 5.1}, {1: 5.2, 5: 1.6, 6: 0.4}, {6: (0.93, 842.0)})
    assert got == {"episodes": [5, 6], "basis": ["still", "audio"]}
    # 3x05's: another outscores 3x02 on the half its still is in
    assert _eps(_pair({1: 23.0, 20: 11.8}, {25: 8.9, 2: 5.5}, {2: (0.94, 1321.0)})) == [1, 2]
    # and its neighbour is ahead of it on the half its own still is in
    assert _eps(_pair({2: 3.0, 1: 2.0}, {2: 7.0}, {1: (0.94, 200.0)})) == [1, 2]
    assert _eps(_pair({1: 7.0}, {1: 3.0, 2: 2.0}, {2: (0.94, 1000.0)})) == [1, 2]


@pytest.mark.parametrize("first, second, still", [
    ({19: 9.2}, {5: 3.8, 19: 3.3, 20: 2.8}, {19: (0.96, 359.0)}),    # one long story (2x19)
    ({17: 21.0}, {17: 16.1, 24: 9.0}, {17: (0.97, 344.0)}),          # a story and credits (1x17)
    ({17: 21.0}, {17: 1.0, 18: 4.5, 24: 9.0}, {17: (0.97, 344.0)}),  # the neighbour isn't the best
    ({17: 21.0}, {17: 1.0, 24: 9.0}, {17: (0.97, 344.0)}),           # the best isn't a neighbour
    ({17: 21.0}, {17: 1.0, 16: 3.9}, {17: (0.97, 344.0)}),           # the best, and a weak one
    ({25: 15.0}, {26: 19.0}, {8: (0.95, 300.0)}),                    # a pair without the still's
])
def test_a_still_alone_does_not_make_two_stories(first, second, still):
    assert _pair(first, second, still) is None


def test_a_file_of_no_known_length_has_no_halves():
    assert _pair({21: 9.0}, {22: 9.0}, seconds=None) is None


def test_the_halves_of_a_transcript_are_all_of_it():
    assert stories.halves("a b c d e") == ["a b", "c d e"] and stories.halves("") == ["", ""]


# ── what a pair makes of a file's rows ───────────────────────────────────────


def _settled(own, pair, verdict=v.CANT_TELL, other=None, basis=()):
    judged = {e: {"file": 1, "holds": [30], "still": {"verdict": v.CANT_TELL}, "overall": {"verdict": verdict, "other": other,
                                                        "basis": list(basis)}} for e in own}
    stories.settle(judged, {1: own}, {1: {"episodes": pair, "basis": ["audio"]}}, NUMBERS)
    return {e: (r["overall"]["verdict"], r["overall"]["other"], r["holds"]) for e, r in judged.items()}, judged


def test_a_file_on_neither_of_its_stories_looks_like_the_first_and_names_both():
    got, judged = _settled([2], [22, 21])
    assert got == {2: (v.LOOKS_LIKE, 21, [])} and judged[2]["stories"] == [22, 21]
    assert judged[2]["overall"]["basis"] == ["audio"]


def test_a_file_on_one_of_its_stories_matches_and_holds_the_other():
    assert _settled([6], [5, 6])[0] == {6: (v.MATCHES, None, [5])}


def test_a_file_on_both_its_stories_matches_and_holds_nothing_more():
    assert _settled([21, 22], [21, 22], v.LOOKS_LIKE, 30)[0] == {
        21: (v.MATCHES, None, []), 22: (v.MATCHES, None, [])}


def test_a_file_linked_one_along_goes_back_whole():
    assert _settled([32, 33], [31, 32])[0] == {32: (v.LOOKS_LIKE, 31, []), 33: (v.LOOKS_LIKE, 32, [])}
    assert _settled([31, 33], [31, 32])[0] == {31: (v.MATCHES, None, []), 33: (v.LOOKS_LIKE, 32, [])}


@pytest.mark.parametrize("verdict, other", [(v.MATCHES, None), (v.SUBTITLES_ARE, 9)])
def test_a_verdict_that_already_says_the_video_is_its_own_keeps_what_it_rests_on(verdict, other):
    got, judged = _settled([21, 22], [21, 22], verdict, other, ["still"])
    assert got[21][:2] == (verdict, other) and judged[21]["overall"]["basis"] == ["still"]


# ── the daemon ───────────────────────────────────────────────────────────────


def _long(box, *numbers, runs="22:30"):  # noqa: F811
    """Files of `numbers` run `runs` where every episode is 10 minutes."""
    rows, files = box.sonarr.episode_rows, box.sonarr.episode_files
    box.sonarr.episode_rows = lambda sid, images=False: [{**r, "runtime": 10} for r in rows(sid, images)]
    box.sonarr.episode_files = lambda sid: [
        {**f, "mediaInfo": {"runTime": runs if f["id"] - 900 in numbers else "10:30"}}
        for f in files(sid)]


def _says(box, file_number, text):  # noqa: F811
    heard, asked = box.service.post, []

    def post(url, audio, timeout):
        got = heard(url, audio, timeout)
        asked.append(audio.read_text(encoding="utf-8"))
        if asked[-1] == str(file_number):
            got.json = lambda: {"text": text, "language": "en"}
        return got

    box.d.post = post
    return asked


def _check(box):  # noqa: F811
    td._ask(box, "77:1")
    td._until_idle(box.d)
    return td._episodes(box)


TWO = f"{td._dialogue(5)} " * 4 + f"{td._dialogue(6)} " * 4


@pytest.mark.parametrize("runs, named", [("22:30", ["1x05", "1x06"]), ("10:30", [])])
def test_a_double_filed_under_another_episode_names_both_its_stories(box, runs, named):  # noqa: F811
    box.sonarr.no_still = set(range(1, 9))
    _long(box, 3, runs=runs)
    _says(box, 3, TWO)
    row = _check(box)["1x03"]
    assert [s["ident"] for s in row["stories"]] == named
    if named:
        assert (row["verdict"], row["other"], row["basis"]) == (v.LOOKS_LIKE, "1x05", ["audio"])


@pytest.mark.parametrize("runs, named", [("21:00", True), ("10:30", False)])
def test_a_file_on_two_episodes_is_judged_by_its_halves_only_when_it_is_long_enough(box, runs, named):  # noqa: F811
    box.sonarr.no_still = set(range(1, 9))
    rows = box.sonarr.episode_rows
    box.sonarr.episode_rows = lambda sid, images=False: [
        {**r, "episodeFileId": 903} if r["episodeNumber"] == 4 else r for r in rows(sid, images)]
    _long(box, 3, runs=runs)
    _says(box, 3, TWO)
    eps = _check(box)
    assert bool(eps["1x03"]["stories"]) is named
    if named:
        assert [(eps[i]["verdict"], eps[i]["other"]) for i in ("1x03", "1x04")] == [
            (v.LOOKS_LIKE, "1x05"), (v.LOOKS_LIKE, "1x06")]


@pytest.mark.parametrize("kept", [False, True])
def test_a_long_file_is_listened_to_though_its_still_is_sure(box, monkeypatch, kept):  # noqa: F811
    """3x06's file: once its still was found the audio was no longer asked for, and the story in
    its other half was never found. What is heard is not set against the still."""
    monkeypatch.setattr(v, "BASELINE", 5)  # enough without the long file
    box.sonarr.no_still = {1, 2}  # something else in the season wants speech, so there is a baseline
    _long(box, 7)
    told = f"{td._dialogue(7)} " * 4 + f"{td._dialogue(8)} " * 4
    if kept:
        state.write_transcript(state.transcript_path(box.d.cfg.verify_file, 907, 1007), told)
    asked = _says(box, 7, told)
    eps = _check(box)
    row = eps["1x07"]
    assert row["verdict"] == v.MATCHES and [h["ident"] for h in row["holds"]] == ["1x08"]
    assert row["audio"] is None and sorted(asked) == ["1", "2", "3", "4", "5"] + ([] if kept else ["7"])


def test_a_season_with_no_other_speech_is_not_transcribed_for_one_long_file(box):  # noqa: F811
    _long(box, 3)
    asked = _says(box, 3, TWO)
    assert _check(box)["1x03"]["verdict"] == v.MATCHES and asked == []


def test_the_stories_survive_a_read_only_as_two_different_episodes(tmp_path):
    one, two = ({"episode_id": n, "ident": f"1x0{n}", "title": ""} for n in (5, 6))
    assert [s["ident"] for s in state._stories([one, two])] == ["1x05", "1x06"]
    assert state._stories([one]) == [] == state._stories([one, one]) == state._stories("x")


# ── the page ─────────────────────────────────────────────────────────────────


def _double(client_args, tmp_path, *more, **fields):
    both = [{"episode_id": 622, "ident": "6x22", "title": "Seahorse", "runtime": 11},
            {"episode_id": 621, "ident": "6x21", "title": "Club", "runtime": 12}]
    row = _row(602, "6x02", 1002, v.LOOKS_LIKE, "6x21", 621, **{"stories": both, **fields})
    rows = [row, _row(621, "6x21", 1021), _row(622, "6x22", 1022), *more]
    roster = [{"episode_id": r["episode_id"], "ident": r["ident"], "title": r["title"],
               "runtime": {621: 12, 622: 11}.get(r["episode_id"], 10)} for r in rows]
    return _setup(client_args, tmp_path, lambda f: _season(f, rows, roster=roster))


def _chosen(cell):
    return [(name, re.findall(r'value="(\d*)" selected', body))
            for name, body in re.findall(r'<select name="([^"]+)".*?>(.*?)</select>', cell, re.S)]


def test_a_double_has_a_target_for_each_story_in_episode_order(settings_client, tmp_path):  # noqa: F811
    client, _, _ = _double(settings_client, tmp_path)
    (row,) = _by_episode(_page(client), "6x02")
    cell = _cell(row, "Resolved")
    assert _chosen(cell) == [("target-1002-602", ["621"]), ("target-1002-602-2", ["622"])]
    assert "23" in cell, "both stories' run times together"
    assert cell.count('value=""') == 1, "only the second can be left out"


def test_a_file_of_one_story_has_one_target(settings_client, tmp_path):  # noqa: F811
    client, _, _ = _double(settings_client, tmp_path, stories=[])
    (row,) = _by_episode(_page(client), "6x02")
    assert _chosen(_cell(row, "Resolved")) == [("target-1002-602", ["621"])]


@pytest.mark.parametrize("form, targets", [
    ({}, [621, 622]),
    ({"target-1002-602": "622", "target-1002-602-2": "621"}, [621, 622]),
    ({"target-1002-602": "621", "target-1002-602-2": ""}, [621]),
    ({"target-1002-602": ""}, None),
    ({"target-1002-602-2": "621"}, None),
    ({"target-1002-602-2": "999"}, None),
    ({"target-1002-602-2": "x"}, None),
])
def test_a_double_is_sent_to_both_or_to_one(settings_client, tmp_path, form, targets):  # noqa: F811
    client, verify_file, cfg_path = _double(settings_client, tmp_path)
    got = client.post("/verify/77/reimport", data={"move": "1002", **form})
    asks = state.take_asks(state.asks_path(_verify_file(verify_file, cfg_path)))["reimport"]
    assert got.status_code == 303
    assert [state.parse_reimport(k)[1] for k, _ in asks] == ([[(1002, targets)]] if targets else [])


def _verify_file(*paths):
    return next(p for p in paths if str(p).endswith(".verify.json"))


def test_a_second_target_is_not_taken_for_a_file_of_one_story(settings_client, tmp_path):  # noqa: F811
    client, verify_file, cfg_path = _double(settings_client, tmp_path, stories=[])
    client.post("/verify/77/reimport", data={"move": "1002", "target-1002-602-2": "622"})
    ((key, _),) = state.take_asks(state.asks_path(_verify_file(verify_file, cfg_path)))["reimport"]
    assert state.parse_reimport(key)[1] == [(1002, [621])]


def test_resolved_is_nothing_where_it_cannot_be_told():
    row = {"verdict": v.CANT_TELL, "ident": "6x02", "title": "T", "episode_id": 602,
           "other_id": None, "stories": []}
    assert verifypage.resolved(row, {}, {}) == []


# ── the reimport ─────────────────────────────────────────────────────────────


def _with_stories(rbox, *numbers):  # noqa: F811
    path = state.results_path(rbox.d.cfg.verify_file, 77)
    got = state.read_results(path)
    row = next(e for e in got["seasons"][1]["episodes"] if e["ident"] == "1x04")
    row["stories"] = [{"episode_id": 500 + n, "ident": f"1x0{n}", "title": ""} for n in numbers]
    state.write_results(path, got)


def test_a_double_on_one_episode_is_imported_onto_both_its_stories(rbox):  # noqa: F811
    _checked(rbox, ONE_WAY)
    _with_stories(rbox, 2, 3)
    _reimport(rbox, (903, [502, 503]))
    (item,) = rbox.sonarr.posted[0]["files"]
    assert item["episodeIds"] == [502, 503] and item["releaseType"] == "multiEpisode"
    assert rbox.sonarr.on[2] == rbox.sonarr.on[3] >= 2000 and 4 not in rbox.sonarr.on
    assert not {"1x02", "1x03", "1x04"} & set(_idents(rbox))


def test_two_targets_are_refused_for_a_file_not_found_to_hold_two(rbox):  # noqa: F811
    _checked(rbox, ONE_WAY)
    _reimport(rbox, (903, [502, 503]))
    _skipped(rbox, "check")


def test_three_targets_are_refused_for_a_double(rbox):  # noqa: F811
    _checked(rbox, ONE_WAY)
    _with_stories(rbox, 2, 3)
    _reimport(rbox, (903, [502, 503, 505]))
    _skipped(rbox, "check")
