"""Restore Original deletes the held copy only once Sonarr has the file back.

Sonarr answers `completed` for a ManualImport that imported nothing, saying so only in `result`,
and gives an episode with no file an `episodeFileId` of 0. Neither is the original back on its
episodes, and by then the held copy can be the only one left.
"""

from __future__ import annotations

import pytest

from reefarr.split import state
from test_split_flow import NOW, _history, run  # noqa: F401

EPISODES = (27662, 27663)


@pytest.fixture
def stopped(run):  # noqa: F811
    """Hey Arnold! 5x18-19 part way: 5x18 imported, 5x19 with no file, the original held."""
    d, sonarr, _, staging, _ = run
    sonarr.lose = {27663}
    d.step()
    assert state.read(d.cfg.split_file)["stopped"]
    return d, sonarr, staging / ".split" / "116547"


def _put_back(d, sonarr, monkeypatch, result, on, size=10, status="completed"):
    """Presses Restore Original, and has Sonarr answer the import with `result` and then list the
    episodes on the files `on`, each of `size`."""
    rows, one = sonarr.episode_rows, sonarr.episode_file

    def answer(command_id, timeout, poll=2.0, **kw):
        monkeypatch.setattr(sonarr, "episode_rows", lambda sid: [
            {**r, "episodeFileId": on.get(r["id"], r["episodeFileId"])} for r in rows(sid)])
        monkeypatch.setattr(sonarr, "episode_file", lambda fid: {**one(fid), "size": size})
        return {"status": status, "result": result, "message": ""}

    monkeypatch.setattr(sonarr, "wait_for_command", answer)
    state.ask(state.asks_path(d.cfg.split_file), "put_back", "116547", NOW)
    d.act(state.take_asks(state.asks_path(d.cfg.split_file)), sonarr)


@pytest.mark.parametrize("result, on, size", [
    ("unsuccessful", {27663: 0}, 10),               # completed, and imported nothing
    ("unsuccessful", {27662: 300, 27663: 300}, 10),
    (None, {27662: 300, 27663: 300}, 10),
    ("successful", {27663: 0}, 10),                 # an episode still with no file
    ("successful", {27662: 300, 27663: 0}, 10),
    ("successful", {27662: 300, 27663: None}, 10),
    ("successful", {27662: 300, 27663: True}, 10),
    ("successful", {27662: 300, 27663: 301}, 10),   # a file each: not the original
    ("successful", {27662: 197561, 27663: 197561}, 10),  # the piece that was there already
    ("successful", {27662: 300, 27663: 300}, 9),    # one new file, and not the held copy's size
    ("successful", {27662: 300, 27663: 300}, None),
])
def test_a_put_back_that_isnt_proved_keeps_the_held_copy(stopped, monkeypatch, result, on, size):
    d, sonarr, folder = stopped
    _put_back(d, sonarr, monkeypatch, result, on, size)
    assert (folder / "hold" / "original.mkv").read_bytes() == b"x" * 10
    (row,) = state.read(d.cfg.split_file)["stopped"]
    assert row["file_id"] == 116547, "still offered: nothing has put it back"
    assert "put back" not in [h["result"] for h in _history(d)]


def test_no_file_for_any_episode_is_not_one_new_file(run, monkeypatch):  # noqa: F811
    """0 for every episode is one value none of them had before, both having had a piece."""
    d, sonarr, _, staging, _ = run
    monkeypatch.setattr("reefarr.split.flow.LENGTH_WITHIN", -1)   # both pieces land, and are off
    d.step()
    assert set(sonarr.moved) == set(EPISODES)
    _put_back(d, sonarr, monkeypatch, "successful", dict.fromkeys(EPISODES, 0))
    assert (staging / ".split" / "116547" / "hold" / "original.mkv").exists()
    assert state.read(d.cfg.split_file)["stopped"]


def test_a_put_back_onto_one_new_file_of_its_size_is_done(stopped, monkeypatch):
    d, sonarr, folder = stopped
    _put_back(d, sonarr, monkeypatch, "successful", dict.fromkeys(EPISODES, 300))
    assert not folder.exists() and state.read(d.cfg.split_file)["stopped"] == []
    assert [h["result"] for h in _history(d)] == ["put back"]
