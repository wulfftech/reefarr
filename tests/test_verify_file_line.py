"""The verify page's file line and its rival: under a file's name, how long the file runs beside
TVDB's run time for its episodes and the stories it holds besides them; beside a row that looks
like another episode, that one's run time; and in the evidence, which episode a kind's verdict
was weighed against. SpongeBob 1x01 read "z 4.2 against 10.4", with nothing to say 10.4 was
1x39's, nor that the file ran nine minutes against TVDB's ten.

The tests assert data (times, idents, where they sit), never the page's wording."""
from __future__ import annotations

import re

import pytest

from reefarr.verify import daemon as d
from reefarr.verify import state
from reefarr.verify import verdict as v
from reefarr.web import verifypage
import test_verify_daemon as td
from test_verify_daemon import box  # noqa: F401
from test_settings_sonarr import settings_client  # noqa: F401
from test_verify_page import _cell, _tip
from test_verify_page_files import _by_episode, _idents, _page, _row, _season, _setup
from test_web import web_client  # noqa: F401


def _kind(verdict, own, best, rival, other=None):
    return {"verdict": verdict, "other": other, "own": own, "best": best, "sure": False,
            "rival": rival}


def _roster(rows, **runtimes):
    return [{"episode_id": e["episode_id"], "ident": e["ident"], "title": e["title"],
             "runtime": runtimes.get(f"e{e['episode_id']}")} for e in rows]


# ── the verdict keeps its rival ──────────────────────────────────────────────


def test_a_verdict_names_the_best_rival_it_was_weighed_against_whatever_it_says():
    unsure = v.judge({1: 4.2, 39: 10.4, 21: 3.0}, 1, (), v.DIALOGUE_STRONG, home_z={})
    assert (unsure["verdict"], unsure["other"], unsure["rival"]) == (v.CANT_TELL, None, 39)
    sure = v.judge({1: 12.0, 39: 3.0, 21: 1.0}, 1, (), v.STILL_STRONG)
    assert (sure["verdict"], sure["rival"]) == (v.MATCHES, 39)
    accused = v.judge({1: 0.0, 39: 12.0, 21: 1.0}, 1, (), v.STILL_STRONG)
    assert (accused["verdict"], accused["other"], accused["rival"]) == (v.LOOKS_LIKE, 39, 39)


def test_a_verdict_with_no_rival_names_none():
    assert v.judge({1: 5.0}, 1, (), v.STILL_STRONG)["rival"] is None
    assert v.judge(None, 1, (), v.STILL_STRONG)["rival"] is None
    # a file's other episode is not a rival
    assert v.judge({1: 5.0, 2: 9.0}, 1, (2,), v.STILL_STRONG)["rival"] is None


# ── the results keep them ────────────────────────────────────────────────────


def test_the_results_keep_a_files_length_the_run_times_and_the_rival(tmp_path):
    verify_file = tmp_path / ".verify.json"
    row = _row(101, "1x01", 9001, seconds=543.0, runtime=10,
               audio=_kind(v.CANT_TELL, 4.2, 10.4, "1x39"))
    _season(verify_file, [row], roster=[{"episode_id": 101, "ident": "1x01", "title": "T",
                                         "runtime": 10}], number=1)
    got = state.read_results(state.results_path(verify_file, 77))["seasons"][1]
    (e,) = got["episodes"]
    assert (e["seconds"], e["runtime"], e["audio"]["rival"]) == (543.0, 10, "1x39")
    assert got["roster"][0]["runtime"] == 10


@pytest.mark.parametrize("seconds, runtime, rival", [
    (None, None, None), (-5, 0, "x"), ("543", "10", 39), (True, True, ""), (10 ** 9, 10 ** 5, "1x"),
])
def test_the_results_drop_a_length_a_run_time_or_a_rival_that_is_not_one(tmp_path, seconds, runtime, rival):
    verify_file = tmp_path / ".verify.json"
    row = _row(101, "1x01", 9001, seconds=seconds, runtime=runtime,
               audio=_kind(v.CANT_TELL, 4.2, 10.4, rival))
    _season(verify_file, [row], roster=[{"episode_id": 101, "ident": "1x01", "title": "T",
                                         "runtime": runtime}], number=1)
    got = state.read_results(state.results_path(verify_file, 77))["seasons"][1]
    (e,) = got["episodes"]
    assert (e["seconds"], e["runtime"], e["audio"]["rival"]) == (None, None, None)
    assert got["roster"][0]["runtime"] is None


# ── the page ─────────────────────────────────────────────────────────────────


def _one(verify_file, **more):
    rows = [_row(614, "6x14", 1014, **more), _row(611, "6x11", 1011)]
    _season(verify_file, rows)


def test_the_file_line_gives_its_length_and_tvdbs_run_time(settings_client, tmp_path):  # noqa: F811
    client, _, _ = _setup(settings_client, tmp_path,
                          lambda f: _one(f, seconds=1086.3, runtime=17))
    (row,) = _by_episode(_page(client), "6x14")
    episode = _cell(row, "Episode")
    assert "18:06" in episode and "17" in episode
    assert "18:06" not in _cell(row, "Resolved") and "17" not in _cell(row, "Resolved")


def test_a_result_written_before_lengths_were_kept_has_no_length(settings_client, tmp_path):  # noqa: F811
    client, _, _ = _setup(settings_client, tmp_path, _one)
    (row,) = _by_episode(_page(client), "6x14")
    (plain,) = _by_episode(_page(client), "6x11")
    # the two rows differ by nothing but their own names
    assert _cell(row, "Episode").replace("6x14", "6x11") == _cell(plain, "Episode")


@pytest.mark.parametrize("seconds, runtime, shown, hidden", [
    (543.0, None, ["9:03"], []),
    (None, 23, ["23"], ["None"]),
])
def test_a_file_line_gives_what_it_has(settings_client, tmp_path, seconds, runtime, shown, hidden):  # noqa: F811
    client, _, _ = _setup(settings_client, tmp_path,
                          lambda f: _one(f, seconds=seconds, runtime=runtime))
    (row,) = _by_episode(_page(client), "6x14")
    episode = _cell(row, "Episode")
    assert all(s in episode for s in shown) and not any(h in episode for h in hidden)


def test_a_file_of_two_stories_gives_their_run_times_together_once(settings_client, tmp_path):  # noqa: F811
    def build(f):
        _season(f, [_row(614, "6x14", 1000, seconds=1350.0, runtime=11,
                         holds=[{"episode_id": 611, "ident": "6x11", "title": "Title 6x11"}]),
                     _row(615, "6x15", 1000, seconds=1350.0, runtime=12,
                          holds=[{"episode_id": 611, "ident": "6x11", "title": "Title 6x11"},
                                 {"episode_id": 612, "ident": "6x12", "title": "Title 6x12"}]),
                     _row(611, "6x11", 1011), _row(612, "6x12", 1012)])
    client, _, _ = _setup(settings_client, tmp_path, build)
    page = _page(client)
    (first,) = _by_episode(page, "6x14")
    (second,) = _by_episode(page, "6x15")
    episode = _cell(first, "Episode")
    assert "22:30" in episode and "23" in episode
    # the stories it holds, each once, under the file's name on its first row
    assert _idents(episode).count("6x11") == 1 and _idents(episode).count("6x12") == 1
    assert "22:30" not in _cell(second, "Episode") and "6x11" not in _cell(second, "Episode")


def test_a_file_of_two_stories_one_without_a_run_time_gives_none(settings_client, tmp_path):  # noqa: F811
    def build(f):
        _season(f, [_row(614, "6x14", 1000, seconds=1350.0, runtime=11),
                     _row(615, "6x15", 1000, seconds=1350.0, runtime=None)])
    client, _, _ = _setup(settings_client, tmp_path, build)
    (first,) = _by_episode(_page(client), "6x14")
    episode = _cell(first, "Episode")
    assert "22:30" in episode and "11" not in episode.replace("6x14", "")


def test_a_row_that_looks_like_another_gives_that_ones_run_time(settings_client, tmp_path):  # noqa: F811
    def build(f):
        rows = [_row(101, "1x01", 9001, v.LOOKS_LIKE, "1x39", 139, runtime=10, seconds=543.0,
                     other_title="Title 1x39"),
                _row(139, "1x39", 9039, runtime=27)]
        _season(f, rows, roster=_roster(rows, e101=10, e139=27), number=6)
    client, _, _ = _setup(settings_client, tmp_path, build)
    (row,) = _by_episode(_page(client), "1x01")
    assert "27" in _cell(row, "Resolved") and "27" not in _cell(row, "Episode")


@pytest.mark.parametrize("verdict, other, other_id", [
    (v.MATCHES, None, None),
    # the subtitles are 1x39's, the video is its own: 1x39's run time says nothing of it
    (v.SUBTITLES_ARE, "1x39", 139),
])
def test_a_row_whose_video_is_its_own_gives_no_other_run_time(settings_client, tmp_path,  # noqa: F811
                                                              verdict, other, other_id):
    def build(f):
        rows = [_row(101, "1x01", 9001, verdict, other, other_id, runtime=10),
                _row(139, "1x39", 9039, runtime=27)]
        _season(f, rows, roster=_roster(rows, e101=10, e139=27), number=6)
    client, _, _ = _setup(settings_client, tmp_path, build)
    (row,) = _by_episode(_page(client), "1x01")
    assert "27" not in _cell(row, "Resolved")


def test_the_audio_hover_names_the_episode_a_score_was_weighed_against(settings_client, tmp_path):  # noqa: F811
    client, _, _ = _setup(settings_client, tmp_path, lambda f: _one(
        f, audio=_kind(v.CANT_TELL, 1.0, 10.4, "6x11")))
    (row,) = _by_episode(_page(client), "6x14")
    own, best = _tip(_cell(row, "Audio"))
    assert re.findall(r"\d+x\d+", own) == ["6x14"] and re.findall(r"\d+x\d+", best) == ["6x11"]
    assert own.split(": ")[1] != best.split(": ")[1], "a z of 1 and one of 10.4 read differently"


def test_an_audio_hover_written_before_the_rival_was_kept_names_none(settings_client, tmp_path):  # noqa: F811
    client, _, _ = _setup(settings_client, tmp_path, lambda f: _one(
        f, audio=_kind(v.CANT_TELL, 4.2, 10.4, None)))
    (row,) = _by_episode(_page(client), "6x14")
    tip = _tip(_cell(row, "Audio"))
    assert len(tip) == 2 and "6x11" not in " ".join(tip)


@pytest.mark.parametrize("strong", [v.DIALOGUE_STRONG, v.STILL_STRONG])
def test_a_z_reads_as_strong_at_its_kinds_threshold_weak_from_half_and_none_below(strong):
    said = [verifypage.strength(z, strong) for z in (strong, strong * 3, strong / 2, strong / 2 - 0.01, 0.0, -2.0)]
    assert said[0] == said[1] and said[2] != said[0] and said[3] == said[4] == said[5] != said[2]


def test_each_kind_reads_its_z_against_its_own_threshold():
    """4.2 is a strong dialogue match and a weak still one."""
    k = {"verdict": v.CANT_TELL, "other": None, "own": 4.2, "best": 0.0, "rival": "6x11"}
    e = {"ident": "6x14", "basis": [], "verdict": v.CANT_TELL, "stories": [], "audio": k,
         "still": {**k, "own_raw": None, "best_raw": None, "home_raw": None, "shared": False}}
    audio, still = verifypage.cell(e, "audio", ""), verifypage.cell(e, "still", "")
    assert audio["tip"].split("\n")[0] != still["tip"].split("\n")[0]
    assert audio["tip"].split("\n")[1] == still["tip"].split("\n")[1]


def _lines(k, ident="1x01"):
    return [f"{label}: {value}" for label, value in verifypage._raw({"ident": ident}, k)["lines"]]


def test_a_stills_closest_other_line_names_its_episode_with_its_score():
    k = {"verdict": v.CANT_TELL, "other": None, "own_raw": 0.4, "best_raw": 0.71, "home_raw": 0.63,
         "shared": False, "rival": "1x39"}
    own, best = _lines(k)
    assert "1x01" in own and "40" in own
    assert "1x39" in best and "71" in best and "1x01" not in best
    # the rival's still on its own file is said only for the one the file looks like
    assert len(_lines(k)) == 2
    assert not any("1x39" in line for line in _lines({**k, "rival": None}))
    assert any("71" in line for line in _lines({**k, "rival": None}))


def test_the_closest_other_is_said_differently_where_it_beats_the_files_own():
    k = {"verdict": v.CANT_TELL, "other": None, "home_raw": None, "shared": False, "rival": "1x39"}
    label = lambda own, best: verifypage._raw({"ident": "1x01"},  # noqa: E731
                                              {**k, "own_raw": own, "best_raw": best})["lines"][1][0]
    assert label(0.4, 0.71) != label(0.96, 0.71)
    assert label(0.96, 0.71) == label(0.71, 0.71) == label(0.8, 0.5)
    assert label(0.4, 0.71) == label(0.1, 0.9)


# ── the daemon writes them ───────────────────────────────────────────────────


def test_the_daemon_writes_the_length_the_run_times_and_the_rivals(box):  # noqa: F811
    rows, files = box.sonarr.episode_rows, box.sonarr.episode_files
    box.sonarr.episode_rows = lambda sid, images=False: [
        {**r, "runtime": 10 + r["episodeNumber"]} for r in rows(sid, images)]
    box.sonarr.episode_files = lambda sid: [
        {**f, "mediaInfo": {"runTime": "22:30" if f["id"] == 903 else "11:00"}} for f in files(sid)]
    td._ask(box, "77:1")
    td._until_idle(box.d)
    eps = td._episodes(box)
    assert (eps["1x03"]["seconds"], eps["1x03"]["runtime"]) == (1350.0, 13)
    assert (eps["1x05"]["seconds"], eps["1x05"]["runtime"]) == (660.0, 15)
    got = state.read_results(state.results_path(box.d.cfg.verify_file, 77))["seasons"][1]
    assert {o["ident"]: o["runtime"] for o in got["roster"]}["1x04"] == 14
    stills = [e["still"] for e in eps.values() if e["still"] is not None]
    assert stills and all(s["rival"] in eps and s["rival"] != i
                          for i, s in ((e["ident"], e["still"]) for e in eps.values()
                                       if e["still"] is not None))


def test_the_hover_names_whose_score_is_whose(settings_client, tmp_path):  # noqa: F811
    """SpongeBob 1x01's "z 4.2 against 1x39 at 10.4" read as if 4.2 were 1x39's: each score
    goes with its own episode, the one the file looks like where it does."""
    client, _, _ = _setup(settings_client, tmp_path, lambda f: _one(
        f, audio=_kind(v.LOOKS_LIKE, 0.0, 10.4, "6x12", other="6x11")))
    (row,) = _by_episode(_page(client), "6x14")
    own, best = _tip(_cell(row, "Audio"))
    assert re.findall(r"\d+x\d+", own) == ["6x14"] and re.findall(r"\d+x\d+", best) == ["6x11"]
    assert own.split(": ")[1] == verifypage.strength(0.0, v.DIALOGUE_STRONG)
    assert best.split(": ")[1] == verifypage.strength(10.4, v.DIALOGUE_STRONG)


# ── a minute or two either side ─────────────────────────────────────────────


@pytest.mark.parametrize("seconds, runtimes, extra", [
    (16 * 60, [10], 0),          # six minutes long, a story of ten: credits and a recap, no story
    (18 * 60, [10], 1),          # SpongeBob 1x17, 18:06 against 10: a second story
    (12 * 60, [10], 0),
    (14 * 60, [11], 0),
])
def test_a_file_a_minute_or_two_long_holds_no_more_stories(seconds, runtimes, extra):
    assert d.extra_stories(seconds, runtimes) == extra


@pytest.mark.parametrize("seconds, runtime, marked", [
    (543.0, 10, False),          # SpongeBob 1x01: 9:03 against 10 minutes
    (720.0, 10, False),          # two minutes over, at the edge
    (480.0, 10, False),
    (721.0, 10, True),
    (1086.0, 10, True),          # 1x17
    (300.0, 10, True),
])
def test_the_file_line_is_marked_only_past_a_minute_or_two(settings_client, tmp_path,  # noqa: F811
                                                           seconds, runtime, marked):
    client, _, _ = _setup(settings_client, tmp_path,
                          lambda f: _one(f, seconds=seconds, runtime=runtime))
    (row,) = _by_episode(_page(client), "6x14")
    episode = _cell(row, "Episode")
    (line,) = [m for m in __import__("re").findall(r'<span class="([^"]*)">[^<]*\d+:\d\d', episode)]
    assert ("warn-text" in line.split()) is marked
