"""Remove Subtitles in the verify container (verify/subtitles.py, the daemon's turn): what it
removes through Bazarr, what it refuses, and the check it asks for after.

The results are written as a check leaves them, with one file whose subtitles are another
episode's; Sonarr is test_verify_reimport's fake, and Bazarr a recorder."""

from __future__ import annotations

import os

import pytest

import reefarr.config as config_mod
from reefarr.bazarr import BazarrError
from reefarr.verify import daemon, state
from reefarr.verify import verdict as v
from test_verify_daemon import NOW, FakeRun, FakeService, _fetch
from test_verify_reimport import rbox  # noqa: F401

# file 903 holds episode 3 (Sonarr's 503), with episode 5's subtitles beside it
FID, EID = 903, 503


class FakeBazarr:
    def __init__(self, fail=None):
        self.calls = []
        self.fail = fail

    def remove(self, series_id, episode_ids, name):
        self.calls.append((series_id, list(episode_ids), name))
        if self.fail:
            raise BazarrError(self.fail)
        return "blacklisted"


def _row(eid, ident, verdict, file_id, file, size, other=None):
    return {"episode_id": eid, "ident": ident, "title": f"Title {ident}", "verdict": verdict,
            "other": other, "other_id": 500 + int(other.split("x")[1]) if other else None,
            "file_id": file_id, "file": file, "size": size, "basis": ["still"],
            "subtitle_file": None}


def _setup(box, verdict=v.SUBTITLES_ARE, bz="fake", srt=True, rows=None):  # noqa: F811
    box.sonarr.maps = {n: n for n in range(1, 9)}
    box.sonarr.arm()
    if srt:
        (box.root / "Seinfeld" / "S01E03.en.srt").write_text("1\n00:00 --> 00:01\nhi\n", encoding="utf-8")
    box.bazarr = FakeBazarr() if bz == "fake" else bz
    service = FakeService()
    box.d = daemon.Daemon(box.path, config_mod.Config.load(box.path), clock=box.clock,
                          sleep=box.slept.append, sonarr_for=lambda c: box.sonarr, run=FakeRun(),
                          stt_run=service.cut, fetch=_fetch, post=service.post,
                          bazarr_for=lambda: box.bazarr)
    rows = rows or [_row(EID, "1x03", verdict, FID, "S01E03.mkv", 7,
                         other="1x05" if verdict in (v.SUBTITLES_ARE, v.LOOKS_LIKE) else None)]
    # what the check read, as it keeps it (dialogue.file_mark)
    beside = box.root / "Seinfeld" / "S01E03.en.srt"
    for r in rows:
        r["subtitle_file"] = {"name": beside.name, "size": os.stat(beside).st_size if srt else 5,
                              "mtime": os.stat(beside).st_mtime_ns if srt else 5}
    state.write_results(state.results_path(box.d.cfg.verify_file, 77), {"title": "Seinfeld", "seasons": {
        1: {"checked": NOW.isoformat(), "stt": "off", "same_video": False, "cards": "off",
            "roster": [], "episodes": rows}}})
    return box


def _unsub(box, fid=FID):
    assert state.ask(state.asks_path(box.d.cfg.verify_file), "unsub", f"77:{fid}", NOW)
    return box.d.step()


def _queue(box):
    return [(q["series_id"], q["season"]) for q in state.read(box.d.cfg.verify_file)["queue"]]


def test_a_files_subtitles_go_through_bazarr_and_its_season_is_checked_again(rbox):  # noqa: F811
    box = _setup(rbox)
    _unsub(box)
    assert box.bazarr.calls == [(77, [EID], "S01E03.en.srt")]
    assert _queue(box) == [(77, 1)]


def test_a_file_of_two_episodes_gives_bazarr_both(rbox):  # noqa: F811
    box = _setup(rbox, rows=[_row(EID, "1x03", v.SUBTITLES_ARE, FID, "S01E03.mkv", 7, other="1x05"),
                             _row(504, "1x04", v.MATCHES, FID, "S01E03.mkv", 7)])
    _unsub(box)
    assert box.bazarr.calls == [(77, [EID, 504], "S01E03.en.srt")]


@pytest.mark.parametrize("verdict", [v.MATCHES, v.LOOKS_LIKE, v.CANT_TELL])
def test_a_file_not_on_a_subtitle_mismatch_is_refused(rbox, verdict):  # noqa: F811
    box = _setup(rbox, verdict=verdict)
    _unsub(box)
    assert box.bazarr.calls == [] and _queue(box) == []


def test_a_file_the_results_do_not_have_is_refused(rbox):  # noqa: F811
    box = _setup(rbox)
    _unsub(box, fid=904)
    assert box.bazarr.calls == []


def test_a_file_that_changed_in_sonarr_since_the_check_is_refused(rbox):  # noqa: F811
    box = _setup(rbox)
    box.sonarr.info[FID]["size"] = 99
    _unsub(box)
    assert box.bazarr.calls == []


def test_a_file_sonarr_no_longer_has_is_refused(rbox):  # noqa: F811
    box = _setup(rbox)
    del box.sonarr.info[FID]
    _unsub(box)
    assert box.bazarr.calls == []


def test_no_subtitle_file_beside_the_video_is_refused(rbox):  # noqa: F811
    box = _setup(rbox, srt=False)
    _unsub(box)
    assert box.bazarr.calls == [] and _queue(box) == []


def test_without_bazarr_nothing_is_removed_and_the_page_is_told(rbox):  # noqa: F811
    box = _setup(rbox, bz=None)
    _unsub(box)
    assert _queue(box) == []
    assert state.read(box.d.cfg.verify_file)["bazarr"] is False


def test_with_bazarr_the_page_is_told_it_can_remove(rbox):  # noqa: F811
    box = _setup(rbox)
    box.d.step()
    assert state.read(box.d.cfg.verify_file)["bazarr"] is True


def test_a_removal_bazarr_refuses_asks_for_no_check(rbox):  # noqa: F811
    box = _setup(rbox, bz=FakeBazarr(fail="Bazarr refused the API key"))
    _unsub(box)
    assert box.bazarr.calls and _queue(box) == []


def test_a_removal_waits_while_a_check_of_its_series_is_in_hand(rbox):  # noqa: F811
    box = _setup(rbox)
    box.d.store.data["check"] = {"series_id": 77, "season": 1, "asked": NOW.isoformat(), "title": "Seinfeld"}
    assert state.ask(state.asks_path(box.d.cfg.verify_file), "unsub", f"77:{FID}", NOW)
    box.d.take(state.take_asks(state.asks_path(box.d.cfg.verify_file)))
    assert box.d._next_unsub() is None and box.bazarr.calls == []
    box.d.store.data["check"] = None
    assert box.d._next_unsub() == (77, FID)


def test_a_removal_asked_twice_is_made_once(rbox):  # noqa: F811
    box = _setup(rbox)
    for _ in range(2):
        assert state.ask(state.asks_path(box.d.cfg.verify_file), "unsub", f"77:{FID}", NOW)
        box.d.take(state.take_asks(state.asks_path(box.d.cfg.verify_file)))
    assert box.d.unsubs == [(77, FID)]
