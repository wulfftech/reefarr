"""An ask the page said was queued stays queued: one past the limit is refused and lets none go."""

from __future__ import annotations

import pytest

from reefarr.verify import daemon, state
from reefarr.verify import verdict as v
from test_settings_sonarr import settings_client  # noqa: F401
from test_verify_page import NOW, _asks, _text
from test_verify_reimport import _log, rbox  # noqa: F401
from test_verify_unsub import _setup as _unsub_setup
from test_verify_unsub_page import _post, _setup
from test_web import web_client  # noqa: F401


def _fill(verify_file, kind, n):
    keys = {"check": lambda i: f"{i}", "unsub": lambda i: f"5:{i}", "reimport": lambda i: f"5:{i}:{i}"}
    path = state.asks_path(verify_file)
    assert state.ask_many(path, kind, [keys[kind](i) for i in range(1, n + 1)], NOW)
    return _asks(verify_file)[kind]


@pytest.mark.parametrize("kind, limit, data, where", [
    ("reimport", state.MAX_REIMPORT_ASKS, {"move": ["1406"]}, "reimport"),
    ("unsub", state.MAX_ASKS, {"unsub": ["1419"]}, "subtitles"),
    ("check", state.MAX_ASKS, {}, "check")])
def test_a_press_past_the_limit_is_refused_and_said(settings_client, tmp_path, kind, limit, data, where):  # noqa: F811
    client, verify_file = _setup(settings_client, tmp_path)
    waiting = _fill(verify_file, kind, limit)
    got = client.post(f"/verify/77/{where}", data=data)
    assert got.headers["Location"].endswith("done=full")
    assert _asks(verify_file)[kind] == waiting
    page = _text(client.get(got.headers["Location"]))
    assert 'class="note"' in page and page != _text(client.get("/verify/77"))


def test_an_ask_already_waiting_is_not_one_more(tmp_path):
    path = tmp_path / ".verify-asks.json"
    keys = [str(n) for n in range(1, state.MAX_ASKS + 1)]
    assert state.ask_many(path, "check", keys, NOW) and state.ask(path, "check", "1", NOW)
    assert sorted(state.pending_asks(path)["check"], key=int) == keys


def test_removals_that_do_not_all_fit_are_none_of_them_asked_for(settings_client, tmp_path):  # noqa: F811
    client, verify_file = _setup(settings_client, tmp_path)
    path = state.results_path(verify_file, 77)
    got = state.read_results(path)
    for e in got["seasons"][3]["episodes"]:
        e.update(verdict=v.SUBTITLES_ARE, other="3x01", other_id=501)
    state.write_results(path, got)
    waiting = _fill(verify_file, "unsub", state.MAX_ASKS - 1)
    assert "done=full" in _post(client, "1419", "1423").headers["Location"]
    assert _asks(verify_file)["unsub"] == waiting


def test_the_picker_says_so_too(settings_client, tmp_path):  # noqa: F811
    client, verify_file = _setup(settings_client, tmp_path)
    _fill(verify_file, "check", state.MAX_ASKS)
    got = client.post("/verify/check", data={"series_id": "77"})
    assert got.headers["Location"].endswith("done=full")
    assert 'class="note"' in _text(client.get(got.headers["Location"]))


def test_a_removal_the_container_has_no_room_for_is_said(rbox):  # noqa: F811
    box = _unsub_setup(rbox)
    box.d.unsubs = [(5, n) for n in range(1, daemon.UNSUBS_KEPT + 1)]
    before = _log(box)
    assert state.ask(state.asks_path(box.d.cfg.verify_file), "unsub", "77:903", NOW)
    box.d.take(state.take_asks(state.asks_path(box.d.cfg.verify_file)))
    assert len(box.d.unsubs) == daemon.UNSUBS_KEPT and len(_log(box)) == len(before) + 1
