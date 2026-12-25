"""The subtitle files beside an original are held with it.

A double's are timed for the whole file, so its pieces have none, and a put back had none to give
back either. What Sonarr does with the held ones when the copy is imported again hasn't been tried on
a live one, so they are deleted only once it has taken them.
"""

from __future__ import annotations

import pytest

from reefarr.split import flow, state
from test_split_flow import NOW, _history, run  # noqa: F401

NAMES = ("05x18-19.en.srt", "05x18-19.srt", "05x18-19.eng.sdh.ASS")
NOT_ITS = ("05x18-19.nfo", "05x18-19-thumb.jpg", "05x20-21.en.srt", "05x18-190.srt")


@pytest.fixture
def stopped(run):  # noqa: F811
    d, sonarr, _, staging, _ = run
    beside = sonarr.root / "Hey Arnold!"
    for name in NAMES + NOT_ITS:
        (beside / name).write_text(name, encoding="utf-8")
    sonarr.lose = {27663}
    d.step()
    return d, sonarr, staging / ".split" / "116547"


def _put_back(d, sonarr):
    state.ask(state.asks_path(d.cfg.split_file), "put_back", "116547", NOW)
    d.act(state.take_asks(state.asks_path(d.cfg.split_file)), sonarr)


def test_the_originals_own_subtitles_are_held_and_the_video_is_still_the_copy(stopped):
    d, _, folder = stopped
    held = {p.name: p.read_text(encoding="utf-8") for p in (folder / "hold").iterdir()
            if p.name not in ("original.mkv", flow.ORIGINAL)}
    assert held == {"original.en.srt": NAMES[0], "original.srt": NAMES[1],
                    "original.eng.sdh.ASS": NAMES[2]}
    (row,) = state.read(d.cfg.split_file)["stopped"]
    assert row["held"].endswith("original.mkv"), "not original.en.srt, which sorts before it"


def test_a_put_back_imports_the_video_and_keeps_the_subtitles_sonarr_left(stopped):
    d, sonarr, folder = stopped
    _put_back(d, sonarr)
    assert sonarr.posted[-1]["files"][0]["path"].endswith("/hold/original.mkv")
    assert [h["result"] for h in _history(d)] == ["put back"]
    assert {p.name for p in flow.held_subtitles(folder)} == {
        "original.en.srt", "original.srt", "original.eng.sdh.ASS"}
    assert not (folder / "pieces").exists()
    assert any(str(folder / "hold") in line["line"] for line in state.read(d.cfg.split_file)["log"])


def test_a_put_back_whose_subtitles_sonarr_took_clears_staging(stopped, monkeypatch):
    d, sonarr, folder = stopped
    real = sonarr.wait_for_command

    def took(*a, **k):
        for p in flow.held_subtitles(folder):
            p.unlink()
        return real(*a, **k)

    monkeypatch.setattr(sonarr, "wait_for_command", took)
    _put_back(d, sonarr)
    assert not folder.exists()


def test_subtitles_that_cant_be_held_leave_the_file_unsplit(run, monkeypatch):  # noqa: F811
    d, sonarr, _, staging, _ = run
    (sonarr.root / "Hey Arnold!" / NAMES[0]).write_text("x", encoding="utf-8")
    real = flow.shutil.copy2

    def copy2(src, dst, **kw):
        if str(src).endswith(".srt"):
            raise OSError(5, "Input/output error")
        return real(src, dst, **kw)

    monkeypatch.setattr(flow.shutil, "copy2", copy2)
    d.step()
    (h,) = _history(d)
    assert h["result"] == "stopped" and h["why"].startswith("at the hold: ")
    assert not (staging / ".split" / "116547").exists()
