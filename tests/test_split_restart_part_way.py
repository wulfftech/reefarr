"""The splitter's container going while a file is in flight, at each step of it.

Before the import is sent Sonarr was never asked to change anything, so the file ends as any other
failure before the import does. From then on it is stopped, and its row has to be one the page's two
answers work on: a row with no episodes can be neither put back nor carried on after, and the
series waits for good.
"""

from __future__ import annotations

import json

import pytest

import reefarr.config as config_mod
from reefarr.split import daemon, flow, state
from test_split_flow import NOW, _history, _imports, run  # noqa: F401
from test_split_measure import FakeRun


class Killed(BaseException):
    """The process going: nothing in it catches this, and nothing after it runs."""


def _killed_at(d, sonarr, monkeypatch, step):
    """The daemon as it is after a restart, the last one having gone as `step` began."""
    real = state.Store.step

    def stepped(self, name, now, detail=""):
        got = real(self, name, now, detail)
        if name == step and now == "now":
            raise Killed
        return got

    with monkeypatch.context() as m:
        m.setattr(state.Store, "step", stepped)
        with pytest.raises(Killed):
            d.step()
    assert state.read(d.cfg.split_file)["flight"] is not None
    again = daemon.Daemon(d.config_path, config_mod.Config.load(d.config_path), clock=d.clock,
                          sleep=d.sleep, sonarr_for=lambda c: sonarr, run=FakeRun(),
                          flow=flow.Flow(clock=d.clock, sleep=d.sleep))
    return again


@pytest.mark.parametrize("step", ["check", "hold", "cut", "name", "preview"])
def test_before_the_import_the_file_is_left_out_and_the_series_goes_on(run, monkeypatch, step):  # noqa: F811
    d, sonarr, _, staging, _ = run
    again = _killed_at(d, sonarr, monkeypatch, step)
    again.step()
    first = _history(again)[-1]
    assert (first["file_id"], first["result"]) == (116547, "stopped")
    assert first["why"].startswith(f"at the {step}: the container restarted")
    got = state.read(again.cfg.split_file)
    assert got["stopped"] == [] and got["flight"] is None
    assert not (staging / ".split" / "116547").exists()
    # and the same turn went on to the series' next file
    assert [h["file_id"] for h in _history(again)] == [116548, 116547]
    assert [f["episodeIds"] for p in _imports(sonarr) for f in p["files"]] == [[27664], [27665]]


@pytest.mark.parametrize("step", ["import", "confirm"])
def test_from_the_import_on_the_file_is_stopped_and_can_be_put_back(run, monkeypatch, step):  # noqa: F811
    d, sonarr, _, staging, _ = run
    sonarr.lose = {27663}
    if step == "confirm":
        sonarr.lose = {27662, 27663}
    again = _killed_at(d, sonarr, monkeypatch, step)
    (row,) = again.store.data["stopped"]
    assert (row["step"], row["episode_ids"]) == (step, [27662, 27663])
    assert (staging / ".split" / "116547" / "hold" / "original.mkv").exists()
    if step == "import":
        # killed as the post was made: Sonarr did take it, and got as far as the first piece
        sonarr.unlinked, sonarr.moved = {27662, 27663}, {27662: 197561}
    again.step()
    assert state.read(again.cfg.split_file)["stopped"][0]["held"].endswith("original.mkv")
    state.ask(state.asks_path(again.cfg.split_file), "put_back", "116547", NOW)
    again.step()
    assert "put back" in [h["result"] for h in _history(again) if h["file_id"] == 116547]
    assert state.read(again.cfg.split_file)["stopped"] == []


def test_a_restart_during_the_import_can_be_carried_on_after(run, monkeypatch):  # noqa: F811
    d, sonarr, *_ = run
    again = _killed_at(d, sonarr, monkeypatch, "confirm")
    state.ask(state.asks_path(again.cfg.split_file), "carry_on", "116547", NOW)
    again.step()
    assert state.read(again.cfg.split_file)["stopped"] == []


def test_an_import_that_cant_be_written_down_isnt_sent(run, monkeypatch):  # noqa: F811
    """The state file is all a restart has to tell a file whose import went from one whose hasn't."""
    d, sonarr, _, staging, _ = run
    real = state.statefile.replace

    def full(path, body, **kw):
        flight = json.loads(body).get("flight") or {"steps": []}
        if any(s["name"] == "import" and s["state"] == "now" for s in flight["steps"]):
            raise OSError(28, "No space left on device")
        return real(path, body, **kw)

    monkeypatch.setattr(state.statefile, "replace", full)
    d.step()
    assert _imports(sonarr) == []
    (h,) = _history(d)
    assert (h["result"], h["file_id"]) == ("stopped", 116547) and h["why"].startswith("at the import: ")


@pytest.mark.parametrize("steps", [[], None, [{"name": "check", "state": "now"}],
                                   [{"name": "import", "state": "??"}]])
def test_a_flight_that_doesnt_say_is_taken_for_one_whose_import_went(tmp_path, steps):
    """Clearing staging is the one of the two that can't be taken back."""
    path = tmp_path / ".split.json"
    path.write_text(json.dumps({"flight": {
        "series_id": 295, "file_id": 116547, "ident": "5x18-19", "started": NOW.isoformat(),
        "episode_ids": [27662, 27663], "steps": steps}}), encoding="utf-8")
    store = state.Store(path, clock=lambda: NOW)
    assert store.cut_short is None and store.data["flight"] is None
    assert store.data["stopped"][0]["episode_ids"] == [27662, 27663]


def test_a_flight_of_a_series_no_longer_listed_is_only_cleared(run, monkeypatch):  # noqa: F811
    d, sonarr, _, staging, _ = run
    folder = staging / ".split" / "9"
    (folder / "pieces").mkdir(parents=True)
    d.store.cut_short = {"series_id": 777, "file_id": 9, "ident": "1x01-02", "started": NOW.isoformat(),
                         "steps": [{"name": "cut", "state": "now", "detail": ""}], "episode_ids": [1, 2]}
    d.step()
    assert not folder.exists() and d.store.cut_short is None
