"""A file with no speech, or whose transcript has no word of any description: 0 for every episode.
Its own episode's 0 beat the others' z where their descriptions usually score, so silence "matched",
and beside another episode's subtitles it offered to delete them."""

from __future__ import annotations

from types import SimpleNamespace

from reefarr.verify import verdict as v
from test_verify_daemon import _ask, _episodes, _until_idle, box  # noqa: F401

FILES = {1: [1], 2: [2], 3: [3]}
SILENT = {1: 0.0, 2: 0.0, 3: 0.0}
# every file's dialogue has words of 2's and 3's descriptions, and only its own has 1's
SAID = {2: {1: 0.0, 2: 0.6, 3: 0.2}, 3: {1: 0.0, 2: 0.2, 3: 0.6}}


def test_a_silent_file_is_neither_a_match_nor_a_mismatch():
    got = v.judge_season(FILES, {}, {}, {**SAID, 1: SILENT})[1]
    assert got["audio"] is None
    assert got["overall"] == {"verdict": v.CANT_TELL, "other": None, "basis": []}


def test_silence_does_not_say_the_subtitles_are_wrong():
    files = {f: [f] for f in range(1, 9)}
    subtitles = {f: {e: 0.5 if e == f else 0.0 if e == 1 else 0.1 for e in files} for f in files}
    subtitles[1] = {**dict.fromkeys(files, 0.1), 1: 0.0, 2: 0.5}
    got = v.judge_season(files, {}, subtitles, {1: dict.fromkeys(files, 0.0)})[1]
    assert got["subtitles"]["verdict"] == v.LOOKS_LIKE
    assert got["overall"]["verdict"] == v.CANT_TELL


def test_subtitles_with_no_words_of_any_description_are_no_match_either():
    got = v.judge_season(FILES, {}, {**SAID, 1: SILENT}, {})[1]
    assert got["subtitles"] is None and got["overall"]["verdict"] == v.CANT_TELL


def test_it_does_not_count_towards_the_seasons_baseline():
    assert v.dialogue_centres(FILES, {}, {**SAID, 1: SILENT}) == {}
    # a silent subtitle file doesn't stand in for the transcript
    heard = {**SAID, 1: {1: 0.5, 2: 0.5, 3: 0.5}}
    assert v.dialogue_centres(FILES, {1: SILENT}, heard) == v.dialogue_centres(FILES, {}, heard) != {}


def test_one_silent_file_leaves_a_small_seasons_others_their_verdicts():
    files = {f: [f] for f in range(1, 6)}
    audio = {f: {e: 0.5 if e == f else 0.1 for e in files} for f in files}
    audio[5] = dict.fromkeys(files, 0.0)
    got = v.judge_season(files, {}, {}, audio)
    assert [got[e]["overall"]["verdict"] for e in files] == [v.MATCHES] * 4 + [v.CANT_TELL]
    del audio[5]
    assert v.dialogue_centres(files, {}, audio) == {}, "one not listened to yet still counts"


def test_a_check_of_a_file_whisper_hears_a_stock_phrase_in_cant_tell(box):  # noqa: F811
    box.sonarr.no_still = {2}
    heard = box.service.post

    def post(url, audio, timeout):
        got = heard(url, audio, timeout)
        if audio.read_text(encoding="utf-8") == "2":
            return SimpleNamespace(status_code=200, content=b"x",
                                   json=lambda: {"text": "Thank you.", "language": "en"})
        return got
    box.d.post = post
    _ask(box, "77:1")
    _until_idle(box.d)
    row = _episodes(box)["1x02"]
    assert (row["verdict"], row["audio"]) == (v.CANT_TELL, None)
