"""A frame Tesseract failed on, or ffmpeg timed out cutting for a vision model, was kept as a frame
with no text: once either had a bad spell, the files checked in it had no title card for good."""

from __future__ import annotations

import subprocess
from types import SimpleNamespace

from reefarr.verify import ocr, state, vision
from reefarr.verify import verdict as v
from test_verify_cards_daemon import cardbox  # noqa: F401
from test_verify_cards_vision import CONF, Model
from test_verify_daemon import _ask, _episodes, _until_idle, box  # noqa: F401


def _broken(command, timeout, data=None):
    return SimpleNamespace(returncode=1, stdout=b"", stderr=b"")


def test_a_check_after_tesseracts_bad_spell_reads_the_cards_again(cardbox):  # noqa: F811
    good = cardbox.d.ocr_run
    cardbox.d.ocr_run = lambda command, timeout: (good if "--version" in command else _broken)(command, timeout)
    _ask(cardbox, "77:1/c")
    _until_idle(cardbox.d, limit=100)
    assert all(e["card"] is None for e in _episodes(cardbox).values())
    cardbox.d.ocr_run = good
    _ask(cardbox, "77:1/c")
    _until_idle(cardbox.d, limit=100)
    assert all(e["card"]["verdict"] == v.MATCHES for e in _episodes(cardbox).values())


def test_one_failed_way_up_marks_the_frame_and_keeps_what_the_other_read(monkeypatch, tmp_path):
    cut = [(1.0, "p", "n"), (2.0, "n", "p"), (3.0, "p", "p")]
    monkeypatch.setattr(ocr, "extract", lambda path, first, last, step, folder, run: cut)
    monkeypatch.setattr(ocr, "read", lambda picture, run: None if picture == "n" else [["Hi there", 90.0, 1, 1]])
    assert ocr.frames("/a.mkv", [1.0, 2.0, 3.0], 1.0) == [
        {"t": 1.0, "lines": [["Hi there", 90.0, 1, 1]], "failed": True},
        {"t": 2.0, "lines": [["Hi there", 90.0, 1, 1]], "failed": True},
        {"t": 3.0, "lines": [["Hi there", 90.0, 1, 1]]}]


def test_only_the_frames_that_were_read_are_kept(tmp_path):
    path = tmp_path / "c.json"
    good = {"t": 1.0, "lines": []}
    state.write_cards(path, "e", [good, {"t": 2.0, "lines": [], "failed": True}])
    assert state.read_cards(path, "e") == [good]


def test_a_cut_that_timed_out_is_marked_and_one_past_the_end_is_not(tmp_path):
    def run(command, timeout):
        at = command[command.index("-ss") + 1]
        if at == "2.000":
            raise subprocess.TimeoutExpired("ffmpeg", timeout)
        if at == "3.000":
            return SimpleNamespace(returncode=234)
        open(command[-1], "w").write("1:1.0:p")
        return SimpleNamespace(returncode=0)
    got = vision.frames("/a.mkv", [1.0, 2.0, 3.0], dict(CONF), run, Model(card=(9.0, 9.0)), lambda s: None)
    assert sorted(got, key=lambda f: f["t"]) == [
        {"t": 1.0, "lines": []}, {"t": 2.0, "lines": [], "failed": True}, {"t": 3.0, "lines": []}]
