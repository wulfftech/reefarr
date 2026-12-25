"""From scores to verdicts (reefarr/verify/verdict.py): normalised per season, each kind's
verdict, when speech-to-text is wanted, and the overall verdict from all three kinds."""

from __future__ import annotations

import pytest

from reefarr.verify import verdict as v

MATCH = {"verdict": v.MATCHES, "other": None, "own": 9.0, "best": 1.0, "sure": True}
WEAK = {"verdict": v.MATCHES, "other": None, "own": 4.0, "best": 2.0, "sure": False}
UNSURE = {"verdict": v.CANT_TELL, "other": None, "own": 1.0, "best": 1.5, "sure": False}


def looks(x):
    return {"verdict": v.LOOKS_LIKE, "other": x, "own": 0.0, "best": 9.0, "sure": False}


# ── normalised ───────────────────────────────────────────────────────────────


def test_a_still_every_file_scores_well_on_stands_out_on_none():
    """Episode 9's still is the opening titles: 0.9 on every file. Episode 1's is a frame of
    file a. Raw, 9 beats 1 on file a; normalised, 1 stands out there and 9 nowhere."""
    matrix = {"a": {1: 0.80, 9: 0.90}, "b": {1: 0.30, 9: 0.91}, "c": {1: 0.32, 9: 0.89},
              "d": {1: 0.28, 9: 0.90}}
    z = v.normalise(matrix, v.STILL_FLOOR)
    assert z["a"][1] > 10 and abs(z["a"][9]) <= 1


def test_the_spread_is_floored():
    matrix = {"a": {1: 0.10}, "b": {1: 0.0}, "c": {1: 0.0}}
    assert v.normalise(matrix, 0.02)["a"][1] == pytest.approx(5.0)


def test_a_file_is_scored_against_centres_it_isnt_part_of():
    # episode 1: median 0.2, spread 0.1; episode 2: no spread, floored at 0.05
    centre = v.centres({"a": {1: 0.1, 2: 0.2}, "b": {1: 0.3, 2: 0.2}}, 0.05)
    assert v.zs({1: 0.4, 2: 0.2, 3: 0.9}, centre) == {1: pytest.approx(2.0), 2: 0.0}


# ── each kind's verdict ──────────────────────────────────────────────────────


def test_matches_when_its_own_beats_every_other_by_the_margin():
    got = v.judge({1: 5.0, 2: 3.9, 3: 0.0}, 1)
    assert (got["verdict"], got["other"], got["sure"]) == (v.MATCHES, None, False)
    assert v.judge({1: 9.0, 2: 3.9}, 1)["sure"] is True


def test_looks_like_only_when_the_other_is_strong_and_beats_its_own():
    assert v.judge({1: 0.0, 2: 9.0}, 1)["verdict"] == v.LOOKS_LIKE
    assert v.judge({1: 0.0, 2: 9.0}, 1)["other"] == 2
    assert v.judge({1: 0.0, 2: 7.9}, 1)["verdict"] == v.CANT_TELL
    assert v.judge({1: 0.0, 2: 4.0}, 1, strong=v.DIALOGUE_STRONG)["verdict"] == v.LOOKS_LIKE
    assert v.judge({1: 8.5, 2: 9.0}, 1)["verdict"] == v.CANT_TELL


def test_a_files_other_episodes_are_neither_own_nor_rival():
    """A two-story file: its dialogue matches both halves' (identical) descriptions."""
    z = {17: 8.2, 18: 8.2, 3: 2.0}
    assert v.judge(z, 17, also={18}, strong=v.DIALOGUE_STRONG)["verdict"] == v.MATCHES
    assert v.judge(z, 17, strong=v.DIALOGUE_STRONG)["verdict"] == v.CANT_TELL


@pytest.mark.parametrize("z", [None, {}, {2: 9.0}, {1: 5.0}])
def test_with_no_score_of_its_own_or_no_rival_it_cant_tell(z):
    got = v.judge(z, 1)
    assert got["verdict"] == v.CANT_TELL and got["other"] is None and got["sure"] is False


# ── a still that accuses: a real match, and this file's alone ───────────────


def _season(**overrides):
    """Twelve single-episode files, each showing its own still at 0.95 and every other still at
    about 0.30, give or take a little so each still's spread is real. `overrides` is
    {"f<file>_<episode>": raw score}."""
    raw = {}
    for f in range(1, 13):
        raw[f] = {e: (0.95 if e == f else 0.30 + 0.01 * ((f * 7 + e * 3) % 5)) for e in range(1, 13)}
    for key, value in overrides.items():
        f, e = (int(x) for x in key[1:].split("_"))
        raw[f][e] = value
    return raw


def _files(raw, **claims):
    files = {f: [f] for f in raw}
    files.update({int(k[1:]): list(v_) for k, v_ in claims.items()})
    return files


def test_a_still_found_on_another_file_while_its_own_file_shows_it_too_is_a_shared_picture():
    """The Loud House 2x44's still scores 0.999 on its own file; 2x19's file at a z of 9.7 for it
    was no reason to call 2x19 2x44. A still matching its own file as well, on a file that shows
    its own still too, is a shot the two share and proves nothing here."""
    raw = _season(f1_1=0.65, f1_2=0.95)
    got = v.judge_season(_files(raw), raw, {}, {})[1]["still"]
    assert got["verdict"] == v.CANT_TELL
    assert got["shared"] is True
    assert got["best_raw"] == pytest.approx(0.95) and got["home_raw"] == pytest.approx(0.95)


def test_a_file_that_shows_none_of_its_own_and_all_of_anothers_is_a_copy_of_it():
    """Two files of one video: the other's still on both, this one's own on neither. It is the
    other episode again, not a shared shot."""
    raw = _season(f1_1=0.30, f1_2=0.95)
    got = v.judge_season(_files(raw), raw, {}, {})[1]["still"]
    assert (got["verdict"], got["other"], got["shared"]) == (v.LOOKS_LIKE, 2, False)


def test_a_still_found_here_and_not_on_its_own_file_accuses():
    raw = _season(f1_1=0.40, f1_2=0.95, f2_2=0.30)
    got = v.judge_season(_files(raw), raw, {}, {})[1]["still"]
    assert (got["verdict"], got["other"], got["shared"]) == (v.LOOKS_LIKE, 2, False)
    assert got["own_raw"] == pytest.approx(0.40)
    assert got["best_raw"] == pytest.approx(0.95) and got["home_raw"] == pytest.approx(0.30)


def test_an_episode_with_no_file_can_be_accused_by_its_still():
    raw = _season(f1_1=0.40, f1_2=0.95)
    files = _files(raw)
    del files[2]
    raw = {f: row for f, row in raw.items() if f != 2}
    got = v.judge_season(files, raw, {}, {})[1]["still"]
    assert (got["verdict"], got["other"], got["home_raw"]) == (v.LOOKS_LIKE, 2, None)


def test_a_still_that_stands_out_but_correlates_poorly_does_not_accuse():
    """A still whose scores barely vary across the season turns a poor correlation into a big
    z: it is not a match, and says nothing."""
    raw = _season(f1_1=0.40, f2_2=0.30)
    for f in raw:
        raw[f][2] = 0.30
    raw[1][2] = v.ACCUSE_RAW - 0.05
    got = v.judge_season(_files(raw), raw, {}, {})[1]["still"]
    assert got["best"] >= v.STILL_STRONG, "it stands out by its z"
    assert got["verdict"] == v.CANT_TELL
    raw[1][2] = v.ACCUSE_RAW + 0.05
    assert v.judge_season(_files(raw), raw, {}, {})[1]["still"]["verdict"] == v.LOOKS_LIKE


def test_a_two_story_file_gets_an_accuser_for_each_story_in_episode_order():
    """The Loud House 6x14 + 6x15's file shows 6x11's still at 0.96 and 6x12's at 0.93: 6x14 is
    6x11 and 6x15 is 6x12, not both 6x11."""
    raw = _season(f3_3=0.30, f3_4=0.30, f3_1=0.93, f3_2=0.96, f1_1=0.30, f2_2=0.30)
    files = _files(raw, f3=[3, 4])
    del files[4]
    raw = {f: row for f, row in raw.items() if f != 4}
    got = v.judge_season(files, raw, {}, {})
    assert (got[3]["still"]["verdict"], got[3]["still"]["other"]) == (v.LOOKS_LIKE, 1)
    assert (got[4]["still"]["verdict"], got[4]["still"]["other"]) == (v.LOOKS_LIKE, 2)


def test_a_two_story_file_with_one_accuser_gives_it_to_its_first_story():
    raw = _season(f3_3=0.30, f3_4=0.30, f3_2=0.96, f2_2=0.30)
    files = _files(raw, f3=[3, 4])
    del files[4]
    raw = {f: row for f, row in raw.items() if f != 4}
    got = v.judge_season(files, raw, {}, {})
    assert (got[3]["still"]["verdict"], got[3]["still"]["other"]) == (v.LOOKS_LIKE, 2)
    assert got[4]["still"]["verdict"] == v.CANT_TELL


def test_a_still_all_but_identical_to_the_file_and_far_above_the_rest_matches_in_a_tiny_season():
    """Season 10 of The Loud House had four files: 10x12's still at 0.996 on its file, 0.32 the
    best other, and its z said can't tell."""
    raw = {1: {1: 0.996, 2: 0.30, 3: 0.32}, 2: {1: 0.99, 2: 0.95, 3: 0.31}, 3: {1: 0.99, 2: 0.30, 3: 0.97}}
    got = v.judge_season({1: [1], 2: [2], 3: [3]}, raw, {}, {})[1]["still"]
    assert (got["verdict"], got["sure"]) == (v.MATCHES, True)
    raw[1][3] = 0.996 - v.OWN_RAW_GAP + 0.01
    assert v.judge_season({1: [1], 2: [2], 3: [3]}, raw, {}, {})[1]["still"]["verdict"] != v.MATCHES


def _dialogue(files, scores):
    """Audio scores for {file: {episode: cosine}}: twelve files, each its own episode's
    description at 0.5 and the rest at about 0.1, then `scores` laid over them."""
    raw = {f: {e: (0.5 if e == f else 0.1 + 0.005 * ((f * 7 + e * 3) % 5)) for e in range(1, 13)}
           for f in files}
    for f, row in scores.items():
        raw[f].update(row)
    return raw


def _boating(home=0.995, here=0.766, own=0.566, **audio):
    """SpongeBob 6x16 (1) and 6x17 (2): 6x17's still, a title card, at `here` on 6x16's file and
    `home` on its own, and the audio 6x16's own unless `audio` says otherwise."""
    raw = _season(f1_1=own, f1_2=here, f2_2=home)
    files = _files(raw)
    return v.judge_season(files, raw, {}, _dialogue(files, audio.get("scores", {})))[1]


def test_a_still_that_is_its_own_files_picture_does_not_overrule_audio_that_is_sure():
    got = _boating()
    assert (got["still"]["verdict"], got["still"]["other"]) == (v.CANT_TELL, None)
    assert got["still"]["best_raw"] == pytest.approx(0.766), "the scores stay for the page"
    assert got["audio"]["sure"] is True
    assert got["overall"] == {"verdict": v.MATCHES, "other": None, "basis": ["audio"]}


def test_that_still_accuses_where_the_audio_is_not_sure_of_the_files_own():
    # matches by the margin alone, then finds nothing
    for mine, verdict in ((0.17, v.MATCHES), (0.11, v.CANT_TELL)):
        got = _boating(scores={1: {1: mine}})
        assert (got["audio"]["verdict"], got["audio"]["sure"]) == (verdict, False)
        assert (got["still"]["verdict"], got["still"]["other"]) == (v.LOOKS_LIKE, 2)


def test_that_still_accuses_with_the_audio_where_both_name_the_other_episode():
    got = _boating(scores={1: {1: 0.1, 2: 0.9}})
    assert got["overall"] == {"verdict": v.LOOKS_LIKE, "other": 2, "basis": ["still", "audio"]}


@pytest.mark.parametrize("home, here", [
    (v.OWN_RAW - 0.01, 0.766),  # its own file doesn't show it as it is either
    (0.30, 0.766),              # its own file doesn't show it at all
    (0.995, v.OWN_RAW),         # this file shows it as it is: a copy, or a shot they share
])
def test_a_still_that_may_be_this_files_picture_still_disagrees_with_the_audio(home, here):
    got = _boating(home=home, here=here)
    assert (got["still"]["verdict"], got["still"]["other"]) == (v.LOOKS_LIKE, 2)
    assert got["audio"]["sure"] is True
    assert got["overall"]["verdict"] == v.CANT_TELL


def test_a_still_whose_episode_has_no_file_still_disagrees_with_the_audio():
    raw = _season(f1_1=0.566, f1_2=0.766)
    del raw[2]
    files = _files(raw)
    got = v.judge_season(files, raw, {}, _dialogue(files, {}))[1]
    assert got["still"]["home_raw"] is None and got["still"]["verdict"] == v.LOOKS_LIKE
    assert got["overall"]["verdict"] == v.CANT_TELL


def test_audio_that_names_one_episode_from_two_files_names_none():
    """The Loud House 5x07's description read like seven files' audio: an episode is one file's."""
    files = {f: [f] for f in range(1, 13)}
    audio = _dialogue(files, {1: {1: 0.1, 9: 0.9}, 2: {2: 0.1, 9: 0.9}})
    got = v.judge_season(files, {}, {}, audio)
    for e in (1, 2):
        assert got[e]["audio"]["verdict"] == v.CANT_TELL
        assert got[e]["audio"].get("crowded") is True
        assert got[e]["overall"]["verdict"] == v.CANT_TELL
    audio = _dialogue(files, {1: {1: 0.1, 9: 0.9}})
    audio[9][9] = 0.1
    got = v.judge_season(files, {}, {}, audio)
    assert (got[1]["audio"]["verdict"], got[1]["audio"]["other"]) == (v.LOOKS_LIKE, 9)


def test_audio_does_not_name_an_episode_whose_own_file_sounds_as_much_like_it():
    files = {f: [f] for f in range(1, 13)}
    audio = _dialogue(files, {1: {1: 0.6, 9: 0.9}, 9: {9: 0.9}})
    got = v.judge_season(files, {}, {}, audio)
    assert got[1]["audio"]["verdict"] == v.CANT_TELL
    # with none of its own episode in it, the file is that other episode's again
    audio[1][1] = 0.1
    assert v.judge_season(files, {}, {}, audio)[1]["audio"]["verdict"] == v.LOOKS_LIKE
    audio[1][1] = 0.6
    audio[9][9] = 0.1
    assert v.judge_season(files, {}, {}, audio)[1]["audio"]["verdict"] == v.LOOKS_LIKE


def test_audio_that_finds_its_own_episode_names_another_only_against_that_ones_own_file():
    """SpongeBob 1x01's audio is Help Wanted's and says "spatula" over and over, the rare word of
    1x39 Neptune's Spatula's title, whose file has no transcript to set it against."""
    files = {f: [f] for f in range(1, 13)}
    audio = _dialogue(files, {1: {1: 0.6, 9: 0.9}})
    del audio[9]
    got = v.judge_season(files, {}, {}, audio)
    assert got[1]["audio"]["verdict"] == v.CANT_TELL
    assert got[1]["audio"]["own"] >= v.DIALOGUE_STRONG
    # with none of its own episode in it, the file is that other episode's
    audio[1][1] = 0.1
    assert v.judge_season(files, {}, {}, audio)[1]["audio"]["other"] == 9
    # an episode with no file at all has no own file to sound less like it either
    files = {f: [f] for f in range(1, 12)}
    audio = _dialogue(files, {1: {1: 0.6, 12: 0.9}})
    assert v.judge_season(files, {}, {}, audio)[1]["audio"]["verdict"] == v.CANT_TELL
    audio[1][1] = 0.1
    assert v.judge_season(files, {}, {}, audio)[1]["audio"]["other"] == 12


def test_a_two_story_files_audio_gives_each_story_its_own_accuser():
    files = {f: [f] for f in range(1, 13)}
    del files[4]
    files[3] = [3, 4]
    audio = _dialogue(files, {3: {3: 0.1, 4: 0.1, 1: 0.9, 2: 0.85}, 1: {1: 0.1}, 2: {2: 0.1}})
    got = v.judge_season(files, {}, {}, audio)
    assert (got[3]["audio"]["other"], got[4]["audio"]["other"]) == (1, 2)


def test_dialogue_verdicts_carry_no_still_scores():
    assert "own_raw" not in v.judge({1: 0.0, 2: 9.0}, 1, strong=v.DIALOGUE_STRONG)


def test_ties_go_to_the_lower_episode():
    assert v.judge({1: 0.0, 7: 9.0, 3: 9.0}, 1)["other"] == 3


# ── speech-to-text, and the overall verdict ──────────────────────────────────


@pytest.mark.parametrize("still, wanted", [(MATCH, False), (WEAK, True), (UNSURE, True),
                                           (looks(2), True)])
def test_speech_is_wanted_unless_the_still_is_sure(still, wanted):
    assert v.wants_speech(still) is wanted


@pytest.mark.parametrize("still, subs, audio, verdict, other, basis", [
    (MATCH, None, None, v.MATCHES, None, ["still"]),
    (UNSURE, MATCH, None, v.MATCHES, None, ["subtitles"]),
    (UNSURE, MATCH, MATCH, v.MATCHES, None, ["audio"]),
    (WEAK, MATCH, MATCH, v.MATCHES, None, ["still", "audio"]),
    (looks(4), None, None, v.LOOKS_LIKE, 4, ["still"]),
    (UNSURE, MATCH, looks(4), v.LOOKS_LIKE, 4, ["audio"]),
    (looks(4), MATCH, looks(4), v.LOOKS_LIKE, 4, ["still", "audio"]),
    # Seinfeld 3x20: the still is sure, the subtitles are the next episode's
    (MATCH, looks(21), None, v.SUBTITLES_ARE, 21, ["still"]),
    # Seinfeld 3x19: the still can't tell, the audio says it is The Limo
    (UNSURE, looks(20), MATCH, v.SUBTITLES_ARE, 20, ["audio"]),
    # a weak still and subtitles that point elsewhere: which is wrong is unknown
    (WEAK, looks(22), None, v.CANT_TELL, None, []),
    # the still says its own and the audio another: they disagree
    (WEAK, None, looks(5), v.CANT_TELL, None, []),
    (looks(4), None, looks(5), v.CANT_TELL, None, []),
    # a subtitle file never says what the video is on its own
    (UNSURE, looks(4), None, v.CANT_TELL, None, []),
    (UNSURE, looks(4), UNSURE, v.CANT_TELL, None, []),
    (UNSURE, None, None, v.CANT_TELL, None, []),
])
def test_combine(still, subs, audio, verdict, other, basis):
    assert v.combine(still, subs, audio) == {"verdict": verdict, "other": other, "basis": basis}


# ── a baseline for the dialogue ──────────────────────────────────────────────


@pytest.mark.parametrize("baseline, files, ok", [
    (8, 22, True), (7, 22, False), (3, 3, True), (2, 2, False), (4, 5, False), (5, 5, True),
])
def test_enough_dialogue_is_eight_files_or_every_file_of_a_smaller_season_and_never_two(
        baseline, files, ok):
    assert v.enough(baseline, files) is ok


def test_with_too_few_files_with_dialogue_every_dialogue_verdict_cant_tell():
    """Two files with subtitles in a season of eight: every z would be one or minus one."""
    files = {f: [f] for f in range(1, 9)}
    stills_raw = {f: {e: (0.9 if e == f else 0.1) for e in range(1, 9)} for f in files}
    subtitles = {1: {1: 0.5, 2: 0.0}, 2: {1: 0.0, 2: 0.5}}
    got = v.judge_season(files, stills_raw, subtitles, {})
    assert got[1]["subtitles"]["verdict"] == v.CANT_TELL
    assert got[1]["overall"] == {"verdict": v.MATCHES, "other": None, "basis": ["still"]}
