"""A file that holds a story Sonarr doesn't link it to (reefarr/verify/verdict.py's note).

The Loud House's S01E36E35-Lincoln.Loud-Girl.Guru+Come.Sale.Away is 22.5 minutes, linked to 1x36
alone: its second half is 1x35, whose still and dialogue then outscored 1x36's own, and the file
was called 1x35's. A file that runs a story past its episodes' run times holds one more: while its
own episode's evidence is there, the strongest rival is a story it holds, not an accuser. Without
its own evidence the rival still accuses, as before (a copy of another episode is that episode).

Nothing here pins page wording: the page tests ask which episode a row names and which pictures
it pairs.
"""

from __future__ import annotations

import pytest

from reefarr.verify import daemon as d
from reefarr.verify import dialogue, state
from reefarr.verify import verdict as v
import test_verify_daemon as td
from test_verify_daemon import box  # noqa: F401
from test_settings_sonarr import settings_client  # noqa: F401
from test_verify_page import _cell
from test_verify_page_files import _by_episode, _page, _row, _season, _setup
from test_verify_page_method_and_pairs import _pairs
from test_web import web_client  # noqa: F401

# 1x36's file (36) against eight others; 35 is the story it also holds
FILES = {f: [f] for f in range(30, 39)}


def _stills(own_on_36: float) -> dict:
    """Each file's own still at 0.99, the rest at 0.3; file 36 shows 35's still at 0.998 and its
    own at `own_on_36`. 35's still is as good on its own file: a picture the two share."""
    raw = {f: {e: (0.99 if e == f else 0.3 + 0.01 * ((f * 7 + e) % 5)) for e in FILES}
           for f in FILES}
    raw[36][35] = 0.998
    raw[35][35] = 0.998
    raw[36][36] = own_on_36
    return raw


def _audio(own_on_36: float) -> dict:
    """Each file's own description scores 0.5 on its transcript, the rest about 0.05; file 36's
    transcript has all of 35's dialogue (0.6) and `own_on_36` of its own."""
    raw = {f: {e: (0.5 if e == f else 0.05 + 0.01 * ((f + e) % 4)) for e in FILES} for f in FILES}
    raw[36][35] = 0.6
    raw[36][36] = own_on_36
    return raw


# ── the verdict ──────────────────────────────────────────────────────────────


def test_a_file_a_story_longer_than_its_episode_holds_the_rival_and_matches():
    got = v.judge_season(FILES, _stills(0.94), {}, _audio(0.45), extra={36: 1})
    assert got[36]["overall"]["verdict"] == v.MATCHES
    assert got[36]["holds"] == [35]


def test_without_the_extra_length_the_same_scores_are_not_a_match():
    got = v.judge_season(FILES, _stills(0.94), {}, _audio(0.45))
    assert got[36]["overall"]["verdict"] != v.MATCHES
    assert got[36]["holds"] == []


def test_a_long_file_with_none_of_its_own_episode_is_still_the_other_episodes():
    """Its own still at 0.3 and its own dialogue at the season's usual: a copy of 35, not 36
    and 35."""
    got = v.judge_season(FILES, _stills(0.3), {}, _audio(0.06), extra={36: 1})
    assert (got[36]["overall"]["verdict"], got[36]["overall"]["other"]) == (v.LOOKS_LIKE, 35)
    assert got[36]["holds"] == []


def test_a_file_holds_no_more_stories_than_it_runs_past_its_episodes():
    """Two strong rivals, room for one: the stronger is held, the other still counts."""
    z = {36: 9.0, 35: 12.0, 37: 10.0, 30: 0.0}
    one = v.judge(z, 36, (), v.STILL_STRONG, extra=1)
    two = v.judge(z, 36, (), v.STILL_STRONG, extra=2)
    assert one["holds"] == [35] and one["verdict"] != v.MATCHES
    assert two["holds"] == [35, 37] and two["verdict"] == v.MATCHES


def test_a_kind_that_shows_none_of_its_own_episode_holds_nothing():
    """A still at 0.3 on its own file, or dialogue short of strong, is not this file's episode
    being there, and a rival it shows is an accuser, not a second story."""
    z = {36: 0.0, 35: 12.0, 30: 0.0}
    assert v.judge(z, 36, (), v.STILL_STRONG, {36: 0.3, 35: 0.99, 30: 0.3}, {}, extra=1)["holds"] == []
    assert v.judge(z, 36, (), v.STILL_STRONG, {36: 0.7, 35: 0.99, 30: 0.3}, {}, extra=1)["holds"] == [35]
    assert v.judge({**z, 36: v.DIALOGUE_STRONG - 1}, 36, (), v.DIALOGUE_STRONG, extra=1)["holds"] == []
    assert v.judge({**z, 36: v.DIALOGUE_STRONG}, 36, (), v.DIALOGUE_STRONG, extra=1)["holds"] == [35]


def test_a_weak_rival_is_not_held():
    z = {36: 9.0, 35: v.STILL_STRONG - 1, 30: 0.0}
    assert v.judge(z, 36, (), v.STILL_STRONG, extra=1)["holds"] == []


def test_the_still_alone_finds_the_story_a_file_holds():
    got = v.judge_season(FILES, _stills(0.94), {}, {}, extra={36: 1})
    assert got[36]["still"]["verdict"] == v.MATCHES and got[36]["holds"] == [35]


def test_dialogue_holds_only_a_story_that_leads_a_part_of_it():
    """35's description scores well on the whole of 36's dialogue both times; only where it leads a
    part is it a story of the file's. Its still is at 0.3: the dialogue alone has to say."""
    stills = _stills(0.97)
    stills[36][35] = 0.3
    led = v.judge_season(FILES, stills, {}, _audio(0.8), extra={36: 1}, leads={36: {35}})
    not_led = v.judge_season(FILES, stills, {}, _audio(0.8), extra={36: 1}, leads={36: {30}})
    unheard = v.judge_season(FILES, stills, {}, _audio(0.8), extra={36: 1}, leads={})
    assert [g[36]["holds"] for g in (led, not_led, unheard)] == [[35], [], []]
    assert all(g[36]["overall"]["verdict"] == v.MATCHES for g in (led, not_led, unheard))
    # what the still finds held needs nothing of the dialogue
    assert v.judge_season(FILES, _stills(0.94), {}, {}, extra={36: 1}, leads={})[36]["holds"] == [35]


def test_the_episodes_that_lead_a_part_of_the_dialogue():
    told = dialogue.Descriptions({1: ("Boots", "Boots squeak loudly."), 2: ("Prom", "Pearl dances at prom."),
                                  3: ("Snow", "Snowball fight outside.")})
    boots, prom = "boots squeak loudly " * 4, "pearl dances prom " * 4
    assert told.leads(boots + prom, [1], 2) == {2} and told.leads(prom + boots, [1], 2) == {2}
    # one mention among its own words leads nothing
    assert told.leads(boots + boots + "pearl", [1], 2) == set()
    # against every one of the file's episodes, not the first
    assert told.leads(boots + prom + "snowball", [1, 2], 2) == set()
    assert told.leads(boots + prom + "snowball", [1], 2) == {2, 3}
    # over the whole of it, two thirds its own, the other leads nothing
    assert told.leads(boots + boots + prom, [1], 1) == set() and told.leads(boots + boots + prom, [1], 3) == {2}
    assert told.leads("", [1], 2) == set()


def test_a_file_not_found_its_own_is_judged_as_if_it_held_nothing_more():
    """SpongeBob 3x05: its still holds 3x02's picture, which leaves the still unsure, and the
    audio, all 3x01's, would then call it 3x01's alone. With the still's 3x02 counted, the two
    disagree: the row reads as it would with no story held."""
    stills = _stills(0.62)
    stills[35][35] = 0.7          # 35's still is this file's more than its own file's: an accuser
    stills[36][34] = 0.93         # and 34's, a picture 34's file shows too, near its own
    audio = _audio(0.06)
    audio[36][35], audio[36][37] = 0.06, 0.6
    plain = v.judge_season(FILES, stills, {}, audio)
    wide = v.judge_season(FILES, stills, {}, audio, extra={36: 1})
    assert (plain[36]["still"]["verdict"], plain[36]["audio"]["other"]) == (v.LOOKS_LIKE, 37)
    assert plain[36]["overall"]["verdict"] == v.CANT_TELL
    assert wide[36] == plain[36] and wide[36]["holds"] == []


def test_holds_are_kept_only_for_an_episode_found_to_be_its_own():
    got = v.judge_season(FILES, _stills(0.3), {}, {}, extra={36: 1})
    assert got[36]["overall"]["verdict"] != v.MATCHES and got[36]["holds"] == []


# ── how many stories past its episodes ──────────────────────────────────────


@pytest.mark.parametrize("seconds, runtimes, extra", [
    (1350.67, [10], 1),          # The Loud House 1x36: 22.5 minutes linked to one 10-minute story
    (660, [10], 0),              # one story, a little long
    (1350, [10, 10], 0),         # two stories linked to both
    (1350, [22], 0),             # a 22-minute special
    (2700, [11], 3),
    (2640, [60], 0),             # Bondi Vet: an hour's slot is 44 minutes
    (1350, [10, None], 0),       # a run time missing: nothing is said
    (None, [10], 0),
    (1350, [], 0),
])
def test_extra_stories(seconds, runtimes, extra):
    assert d.extra_stories(seconds, runtimes) == extra


@pytest.mark.parametrize("media, seconds", [
    ({"runTime": "22:30"}, 1350.0),
    ({"runTime": "00:22:30.6700000"}, pytest.approx(1350.67)),
    ({"runTime": "1:02:03"}, 3723.0),
    ({"runTime": ""}, None), ({"runTime": "22:3x"}, None), ({"runTime": 1350}, None),
    ({}, None), (None, None), ({"runTime": "0:00"}, None),
])
def test_a_files_length_is_read_from_sonarrs_media_info(media, seconds):
    assert d._seconds(media) == seconds


# ── the page ─────────────────────────────────────────────────────────────────


def _holding(verify_file, pictures=("frame", "still", "xframe")):
    _season(verify_file, [
        _row(614, "6x14", 1014, pictures=list(pictures),
             holds=[{"episode_id": 611, "ident": "6x11", "title": "Title 6x11"}]),
        _row(611, "6x11", 1011, pictures=["frame", "still"])])


def test_a_row_names_the_story_its_file_also_holds_with_the_file(settings_client, tmp_path):  # noqa: F811
    # the story is the file's, not the episode it resolves to: it goes under the file's name
    client, _, verify_file = _setup(settings_client, tmp_path, _holding)
    (row,) = _by_episode(_page(client), "6x14")
    (plain,) = _by_episode(_page(client), "6x11")
    assert "6x11" in _cell(row, "Episode") and "6x14" not in _cell(plain, "Episode")
    assert "6x11" not in _cell(row, "Resolved")


def test_a_row_that_holds_a_story_pairs_the_frame_nearest_it_with_its_still(settings_client, tmp_path):  # noqa: F811
    client, _, _ = _setup(settings_client, tmp_path, _holding)
    (row,) = _by_episode(_page(client), "6x14")
    assert _pairs(row) == [[("frame", 614), ("still", 614)], [("xframe", 614), ("other", 611)]]


def test_the_held_storys_still_is_served(settings_client, tmp_path):  # noqa: F811
    client, _, verify_file = _setup(settings_client, tmp_path, _holding)
    folder = state.pictures_dir(verify_file)
    folder.mkdir(parents=True, exist_ok=True)
    (folder / state.picture_name(611, "still")).write_bytes(b"\xff\xd8\xff")
    assert client.get("/verify/77/picture/611/other").status_code == 200
    _season(verify_file, [_row(614, "6x14", 1014), _row(611, "6x11", 1011)])
    assert client.get("/verify/77/picture/611/other").status_code == 404


def test_a_series_whose_file_holds_a_story_is_one_to_look_at():
    from reefarr.web import verifypage
    base = {"verdict": v.MATCHES, "same_video": [], "holds": [], "overlinked": None}
    assert not verifypage.problem(base)
    assert verifypage.problem({**base, "holds": [{"episode_id": 1, "ident": "1x01", "title": ""}]})


# ── the daemon ───────────────────────────────────────────────────────────────


def test_the_daemon_reads_sonarrs_run_times_and_writes_the_story_a_file_holds(box, monkeypatch):  # noqa: F811
    """Sonarr's run times reach the verdict: file 3 (22.5 minutes, linked to a 10-minute 1x03)
    runs one story past it, the rest none; what the verdict holds is written to the results,
    with the file's frame nearest that story."""
    rows, files = box.sonarr.episode_rows, box.sonarr.episode_files
    box.sonarr.episode_rows = lambda sid, images=False: [{**r, "runtime": 10} for r in rows(sid, images)]
    box.sonarr.episode_files = lambda sid: [
        {**f, "mediaInfo": {"runTime": "22:30" if f["id"] == 903 else "11:00"}} for f in files(sid)]
    seen = {}
    real = v.judge_season

    def judge_season(files, *a, **k):
        seen.update(a[4] if len(a) > 4 else k.get("extra") or {})
        got = real(files, *a, **k)
        for r in got.values():
            if r["file"] == 903:
                r["holds"] = [504]
        return got

    monkeypatch.setattr(d.v, "judge_season", judge_season)
    td._ask(box, "77:1")
    td._until_idle(box.d)
    assert seen == {900 + n: (1 if n == 3 else 0) for n in range(1, 9)}
    eps = td._episodes(box)
    assert [h["ident"] for h in eps["1x03"]["holds"]] == ["1x04"]
    assert eps["1x04"]["holds"] == [] and "xframe" in eps["1x03"]["pictures"]


@pytest.mark.parametrize("told, holds", [
    (f"{td._dialogue(3)} " * 3 + f"{td._dialogue(4)} " * 3, ["1x04"]),
    # SpongeBob 1x17: the other's words here and there, under its own throughout
    (f"{td._dialogue(3)} {td._dialogue(3)} {td._dialogue(4)} {td._dialogue(3)} " * 4, []),
])
@pytest.mark.parametrize("kept", [False, True])
def test_a_long_files_dialogue_finds_a_story_held_only_where_it_takes_over(box, told, holds, kept):  # noqa: F811
    """File 3 has no still for its episode, so its audio is heard, now or from the kept transcript."""
    rows, files = box.sonarr.episode_rows, box.sonarr.episode_files
    box.sonarr.no_still = {3}
    box.sonarr.episode_rows = lambda sid, images=False: [{**r, "runtime": 10} for r in rows(sid, images)]
    box.sonarr.episode_files = lambda sid: [
        {**f, "mediaInfo": {"runTime": "22:30" if f["id"] == 903 else "11:00"}} for f in files(sid)]
    if kept:
        state.write_transcript(state.transcript_path(box.d.cfg.verify_file, 903, 1003), told)
    heard = box.service.post

    def post(url, audio, timeout):
        got = heard(url, audio, timeout)
        if audio.read_text(encoding="utf-8") == "3":
            got.json = lambda: {"text": told, "language": "en"}
        return got

    box.d.post = post
    td._ask(box, "77:1")
    td._until_idle(box.d)
    eps = td._episodes(box)
    assert eps["1x03"]["verdict"] == v.MATCHES
    assert [h["ident"] for h in eps["1x03"]["holds"]] == holds
