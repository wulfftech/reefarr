"""Remove Subtitles takes the subtitle file the check read and no other: one put in its place since
may be the right one, and Bazarr's blacklist would keep it away for good."""

from __future__ import annotations

import os

from reefarr.verify import state
from reefarr.verify import verdict as v
from test_settings_sonarr import settings_client  # noqa: F401
from test_verify_daemon import _ask, _episodes, _subtitles, _until_idle, box  # noqa: F401
from test_verify_reimport import rbox  # noqa: F401
from test_verify_unsub import EID, FID, _queue, _setup, _unsub
from test_verify_unsub_page import _boxes, _post
from test_verify_unsub_page import _setup as _page_setup
from test_verify_page import _asks, _text
from test_web import web_client  # noqa: F401


def _srt(box):  # noqa: F811
    return box.root / "Seinfeld" / "S01E03.en.srt"


def _kept(box):  # noqa: F811
    got = state.read_results(state.results_path(box.d.cfg.verify_file, 77))
    return got["seasons"][1]["episodes"][0]["subtitle_file"]


def test_a_check_keeps_which_subtitle_file_it_read(box):  # noqa: F811
    _subtitles(box, 3, 5)
    _ask(box, "77:1")
    _until_idle(box.d)
    st = os.stat(_srt(box))
    assert _episodes(box)["1x03"]["subtitle_file"] == {
        "name": "S01E03.en.srt", "size": st.st_size, "mtime": st.st_mtime_ns}
    assert _episodes(box)["1x04"]["subtitle_file"] is None


def test_a_subtitle_file_of_another_size_than_the_one_checked_is_left(rbox):  # noqa: F811
    box = _setup(rbox)
    st = os.stat(_srt(box))
    _srt(box).write_text("1\n00:00 --> 00:01\nthe right words\n", encoding="utf-8")
    os.utime(_srt(box), ns=(st.st_mtime_ns, st.st_mtime_ns))
    _unsub(box)
    assert box.bazarr.calls == [] and _queue(box) == []


def test_a_subtitle_file_written_since_the_check_is_left_whatever_its_size(rbox):  # noqa: F811
    box = _setup(rbox)
    later = os.stat(_srt(box)).st_mtime_ns + 60 * 10 ** 9
    os.utime(_srt(box), ns=(later, later))
    _unsub(box)
    assert box.bazarr.calls == []


def test_a_subtitle_file_of_another_name_than_the_one_checked_is_left(rbox):  # noqa: F811
    box = _setup(rbox)
    st = os.stat(_srt(box))
    _srt(box).rename(_srt(box).with_name("S01E03.en.sdh.srt"))
    assert os.stat(_srt(box).with_name("S01E03.en.sdh.srt")).st_mtime_ns == st.st_mtime_ns
    _unsub(box)
    assert box.bazarr.calls == []


def test_a_second_removal_before_the_season_is_checked_again_removes_nothing(rbox):  # noqa: F811
    """Bazarr puts the next subtitles beside the video, which nobody has checked."""
    box = _setup(rbox)
    _unsub(box)
    assert len(box.bazarr.calls) == 1 and _kept(box) is None
    # with the file as it was, so it is the row that stops it
    assert state.ask(state.asks_path(box.d.cfg.verify_file), "unsub", f"77:{FID}")
    box.d.store.data["queue"] = []
    box.d.step()
    assert len(box.bazarr.calls) == 1


def test_a_removal_that_failed_keeps_the_row_as_it_was(rbox):  # noqa: F811
    from test_verify_unsub import FakeBazarr
    box = _setup(rbox, bz=FakeBazarr(fail="Bazarr refused the API key"))
    _unsub(box)
    assert box.bazarr.calls == [(77, [EID], "S01E03.en.srt")] and _kept(box) is not None


def test_a_row_with_no_subtitle_file_to_remove_has_no_box_and_its_ask_is_refused(settings_client, tmp_path):  # noqa: F811
    client, verify_file = _page_setup(settings_client, tmp_path)
    path = state.results_path(verify_file, 77)
    got = state.read_results(path)
    for e in got["seasons"][3]["episodes"]:
        if e["verdict"] == v.SUBTITLES_ARE:
            e["subtitle_file"] = None
    state.write_results(path, got)
    assert _boxes(_text(client.get("/verify/77")), "unsub") == []
    assert "done=invalid" in _post(client, "1419").headers["Location"]
    assert _asks(verify_file)["unsub"] == []
