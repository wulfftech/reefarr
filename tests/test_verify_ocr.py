"""Reading frames (reefarr/verify/ocr.py) and keeping what was read (verify/state.py): Tesseract's
output as lines, the runs ffmpeg is asked for, the failures, and a cache file that is wrong."""

from __future__ import annotations

import json
import subprocess
from types import SimpleNamespace

import pytest

from reefarr.verify import ocr, state

HEADER = "level\tpage_num\tblock_num\tpar_num\tline_num\tword_num\tleft\ttop\twidth\theight\tconf\ttext"


def row(block, line, word, text, conf=90, left=0, top=0, level=5):
    return f"{level}\t1\t{block}\t1\t{line}\t{word}\t{left}\t{top}\t9\t9\t{conf}\t{text}"


def test_the_words_of_a_line_are_one_line_with_the_mean_confidence():
    tsv = "\n".join([HEADER, row(1, 1, 1, "Play", 80, 10, 20), row(1, 1, 2, "With", 100, 60, 20),
                      row(2, 1, 1, "Us", 90, 5, 90)])
    assert ocr.lines_of(tsv) == [["Play With", 90.0, 10, 20], ["Us", 90.0, 5, 90]]


def test_a_word_with_no_confidence_or_no_text_or_not_a_word_is_left_out():
    tsv = "\n".join([HEADER, row(1, 1, 1, "x", -1), row(1, 1, 2, " "), row(1, 1, 3, "page", level=1),
                      "5\t1\t1\n", row(1, 1, 4, "kept")])
    assert [l[0] for l in ocr.lines_of(tsv)] == ["kept"]


def test_a_long_line_is_cut_and_a_non_number_is_skipped():
    tsv = "\n".join([HEADER, row(1, 1, 1, "x" * 500), "5\t1\t1\t1\t1\t1\tleft\ttop\t9\t9\tbad\tword"])
    (line,) = ocr.lines_of(tsv)
    assert len(line[0]) == ocr.MAX_LINE_CHARS


def test_seconds_that_run_on_are_one_run_and_a_gap_starts_another():
    assert ocr.runs([0, 1, 2, 3, 30, 31], 1.0) == [(0, 3), (30, 31)]
    assert ocr.runs([], 1.0) == []


def test_the_engine_is_named_with_its_version():
    run = lambda c, t: SimpleNamespace(returncode=0, stdout=b"tesseract 5.3.0\n leptonica-1.82", stderr=b"")  # noqa: E731
    assert ocr.engine(run) == "tesseract-5.3.0"


@pytest.mark.parametrize("fails", [FileNotFoundError, PermissionError, subprocess.TimeoutExpired("t", 1)])
def test_an_engine_that_cannot_run_is_an_ocr_error(fails):
    def run(command, timeout):
        raise fails if isinstance(fails, BaseException) else fails("x")

    with pytest.raises(ocr.OcrError):
        ocr.engine(run)


def test_an_engine_that_says_something_else_is_an_ocr_error():
    with pytest.raises(ocr.OcrError):
        ocr.engine(lambda c, t: SimpleNamespace(returncode=0, stdout=b"hello", stderr=b""))


def test_a_length_that_is_not_one_is_an_ocr_error():
    for out in (b"N/A", b"", b"-5", b"0"):
        with pytest.raises(ocr.OcrError):
            ocr.duration("/x.mkv", lambda c, t, out=out: SimpleNamespace(stdout=out, returncode=0))


def test_ffmpeg_failing_is_an_ocr_error_and_nothing_is_kept(tmp_path):
    with pytest.raises(ocr.OcrError):
        ocr.extract("/x.mkv", 0, 5, 1.0, tmp_path, lambda c, t: SimpleNamespace(returncode=1))


def test_a_picture_that_was_not_cut_is_not_returned(tmp_path):
    def run(command, timeout):
        (tmp_path / "p00001.jpg").write_text("x")
        (tmp_path / "n00001.jpg").write_text("x")
        return SimpleNamespace(returncode=0)

    got = ocr.extract("/x.mkv", 10, 12, 1.0, tmp_path, run)
    assert [g[0] for g in got] == [10]


def test_tesseract_timing_out_or_failing_on_one_picture_is_not_a_picture_with_no_text(tmp_path):
    def slow(command, timeout):
        raise subprocess.TimeoutExpired("t", 1)

    assert ocr.read(tmp_path / "a.jpg", slow) is None
    assert ocr.read(tmp_path / "a.jpg", lambda c, t: SimpleNamespace(returncode=1, stdout=b"")) is None


def test_tesseract_not_there_at_all_is_an_ocr_error(tmp_path):
    def gone(command, timeout):
        raise FileNotFoundError("tesseract")

    with pytest.raises(ocr.OcrError):
        ocr.read(tmp_path / "a.jpg", gone)


# ── what is kept ─────────────────────────────────────────────────────────────


def test_frames_are_kept_and_read_back_for_the_same_engine(tmp_path):
    path = tmp_path / "c.json"
    frames = [{"t": 16.0, "lines": [["Play With Us", 91.0, 10, 20]]}, {"t": 2.0, "lines": []}]
    state.write_cards(path, "tesseract-5.3.0", frames)
    got = state.read_cards(path, "tesseract-5.3.0")
    assert [f["t"] for f in got] == [2.0, 16.0], "by the second"
    assert got[1]["lines"] == [["Play With Us", 91.0, 10, 20]]
    assert state.read_cards(path, "tesseract-6.0") is None, "another engine read these"


@pytest.mark.parametrize("body", [b"", b"[]", b"not json", b'{"engine": "e"}',
                                  b'{"engine": "e", "frames": "x"}'])
def test_a_cards_file_that_is_wrong_is_no_frames(tmp_path, body):
    path = tmp_path / "c.json"
    path.write_bytes(body)
    assert state.read_cards(path, "e") is None


def test_a_frame_or_line_that_is_wrong_is_left_out_and_its_neighbours_kept(tmp_path):
    path = tmp_path / "c.json"
    path.write_text(json.dumps({"engine": "e", "frames": [
        "nope", {"t": "x", "lines": []}, {"t": 1, "lines": "x"}, {"t": -4, "lines": []},
        {"t": 5, "lines": [["ok", 50, 1, 2], ["short"], [3, 50, 1, 2], ["badconf", 500, 1, 2],
                           ["  ", 50, 1, 2], ["x" * 999, 50, 1, 2]]}]}))
    got = state.read_cards(path, "e")
    assert [f["t"] for f in got] == [5.0]
    assert [l[0] for l in got[0]["lines"]] == ["ok", "x" * state.CARD_CHARS]


def test_a_card_verdict_with_no_other_episode_is_not_read():
    got = state._card({"verdict": "looks like", "other": None, "own": 0.1, "best": 0.9, "text": "x", "at": 1})
    assert got is None
    kept = state._card({"verdict": "matches", "own": 0.9, "best": 0.1, "text": "x" * 999, "at": 7})
    assert kept["at"] == 7.0 and len(kept["text"]) <= state.CARD_CHARS


def test_the_card_basis_survives_the_episode_reader():
    row = {"episode_id": 5, "ident": "1x05", "verdict": "matches", "basis": ["still", "card", "x"]}
    assert state._episode(row)["basis"] == ["still", "card"]


def test_lines_of_low_confidence_are_dropped_and_a_frame_keeps_at_most_the_most_confident():
    rows = [HEADER, row(1, 1, 1, "weak", 10)]
    rows += [row(i + 2, 1, 1, f"w{i}", 40 + i) for i in range(ocr.MAX_LINES + 10)]
    got = ocr.lines_of("\n".join(rows))
    assert len(got) == ocr.MAX_LINES and all(line[1] >= ocr.MIN_CONFIDENCE for line in got)
    assert got[0][1] == max(line[1] for line in got), "the most confident first"


def test_a_second_with_no_picture_is_kept_as_a_frame_with_no_lines(tmp_path):
    def run(command, timeout):
        folder = command[-1].rsplit("n%05d.jpg", 1)[0]
        for name in ("p00001.jpg", "n00001.jpg"):
            open(folder + name, "w").write("x")
        return SimpleNamespace(returncode=0)

    read = lambda c, t: SimpleNamespace(returncode=0, stdout=(HEADER + "\n" + row(1, 1, 1, "Title")).encode())  # noqa: E731
    got = ocr.frames("/x.mkv", [10.0, 11.0], 1.0, run, read)
    assert [f["t"] for f in got] == [10.0, 11.0]
    assert got[0]["lines"] and got[1]["lines"] == []


def test_a_cards_file_too_big_to_keep_is_not_written_and_not_cut(tmp_path, monkeypatch):
    path = tmp_path / "c.json"
    monkeypatch.setattr(state, "CARDS_BYTES", 200)
    state.write_cards(path, "e", [{"t": float(i), "lines": [["x" * 50, 90.0, 1, 1]]} for i in range(20)])
    assert not path.exists()
