"""The dialogue against TVDB's descriptions, and the subtitle file beside a video
(reefarr/verify/dialogue.py)."""

from __future__ import annotations

import os

import pytest

from reefarr.verify import dialogue

SEASON = {
    1: ("The Note", "Jerry asks his dentist friend to sign a note for a massage."),
    2: ("The Truth", "George breaks up with a woman by telling her the truth about her pretension."),
    3: ("The Pen", "Jerry accepts a astronaut pen from Jack, and Elaine takes a muscle relaxant."),
    4: ("The Dog", "Jerry looks after a dog for a man he met on a plane."),
    5: ("No overview", ""),
}


def test_words_drop_the_common_ones_and_the_short_ones():
    assert dialogue.words("Oh, I don't KNOW, Jerry; it's the pen's!") == ["don't", "jerry", "it's", "pen's"]


def test_each_description_scores_highest_against_its_own_dialogue():
    d = dialogue.Descriptions(SEASON)
    said = "I can't believe the dog. He left me with the dog! The dog won't stop barking."
    scores = d.scores(said)
    assert max(scores, key=scores.get) == 4
    assert set(scores) == {1, 2, 3, 4}
    assert 5 not in d


def test_a_word_every_description_has_counts_for_less_than_a_rare_one():
    d = dialogue.Descriptions(SEASON)
    assert d.idf["jerry"] < d.idf["astronaut"]


def test_found_lists_the_descriptions_words_the_dialogue_has_rarest_first():
    d = dialogue.Descriptions(SEASON)
    assert d.found("That astronaut pen, Jerry. A pen!", 3) == ["astronaut", "pen", "jerry"]
    assert d.found("nothing in common", 3) == []
    assert d.found("anything", 99) == []


def test_dialogue_with_no_words_scores_nothing():
    d = dialogue.Descriptions(SEASON)
    assert set(d.scores("").values()) == {0.0}


def test_subtitle_text_is_the_dialogue_alone():
    raw = ("1\r\n00:00:01,000 --> 00:00:02,000\r\n<i>Hello,</i> {\\an8}Newman.\r\n\r\n"
           "2\n00:00:03,000 --> 00:00:04,000\nHello, Jerry.\n")
    assert dialogue.subtitle_text(raw) == "Hello, Newman. Hello, Jerry."


@pytest.mark.parametrize("rest, english", [
    ("", True), ("en", True), ("eng", True), ("English", True), ("en.hi", True), ("en.sdh", True),
    ("en.forced", False), ("forced", False), ("fr", False), ("de.hi", False), ("en.fr", False),
])
def test_which_names_are_english_dialogue(rest, english):
    assert dialogue._english(rest) is english


def _touch(folder, *names):
    for name in names:
        (folder / name).write_bytes(b"1\n00:00:01,000 --> 00:00:02,000\nline\n")


def test_the_plain_english_file_beside_the_video_is_taken_first(tmp_path):
    video = tmp_path / "Seinfeld - 03x01 - The Note.mkv"
    video.write_bytes(b"")
    _touch(tmp_path, "Seinfeld - 03x01 - The Note.en.hi.srt", "Seinfeld - 03x01 - The Note.en.srt",
           "Seinfeld - 03x01 - The Note.fr.srt", "Seinfeld - 03x01 - The Note.en.forced.srt",
           "Seinfeld - 03x02 - The Truth.en.srt")
    assert dialogue.subtitles_beside(str(video)).name == "Seinfeld - 03x01 - The Note.en.srt"


def test_another_videos_subtitles_that_start_with_this_name_are_not_its(tmp_path):
    video = tmp_path / "Ep 1.mkv"
    video.write_bytes(b"")
    _touch(tmp_path, "Ep 10.en.srt", "Ep 1x.srt")
    assert dialogue.subtitles_beside(str(video)) is None


def test_no_subtitles_and_no_folder_are_none(tmp_path):
    assert dialogue.subtitles_beside(str(tmp_path / "gone" / "a.mkv")) is None


def test_subtitles_are_read_as_utf8_or_else_windows_1252(tmp_path):
    utf8 = tmp_path / "a.srt"
    utf8.write_bytes("﻿1\n00:00:01,000 --> 00:00:02,000\nCafé\n".encode("utf-8"))
    latin = tmp_path / "b.srt"
    latin.write_bytes("1\n00:00:01,000 --> 00:00:02,000\nCafé\n".encode("cp1252"))
    assert dialogue.read_subtitles(utf8) == "Café"
    assert dialogue.read_subtitles(latin) == "Café"


def test_a_subtitle_file_too_big_to_be_one_or_not_a_file_is_none(tmp_path, monkeypatch):
    monkeypatch.setattr(dialogue, "SUBTITLE_BYTES", 10)
    big = tmp_path / "big.srt"
    big.write_bytes(b"x" * 11)
    assert dialogue.read_subtitles(big) is None
    assert dialogue.read_subtitles(tmp_path) is None
    assert dialogue.read_subtitles(tmp_path / "missing.srt") is None


@pytest.mark.skipif(not hasattr(os, "symlink") or os.name == "nt", reason="POSIX symlinks")
def test_a_linked_subtitle_file_is_not_followed(tmp_path):
    target = tmp_path / "elsewhere.txt"
    target.write_text("secret", encoding="utf-8")
    link = tmp_path / "a.srt"
    link.symlink_to(target)
    assert dialogue.read_subtitles(link) is None


def test_a_file_of_cue_numbers_and_timings_alone_is_no_dialogue(tmp_path):
    empty = tmp_path / "a.srt"
    empty.write_bytes(b"1\n00:00:01,000 --> 00:00:02,000\n\n")
    assert dialogue.read_subtitles(empty) is None
