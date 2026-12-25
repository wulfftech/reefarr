"""Resume and Restore Original wait for an import Sonarr is still doing.

A file stops when its import is still going after half an hour. Its episodes all have a file then, the
original, so Resume used to clear staging with the held copy in it, and the import went on to
replace the original with whatever it managed. The held copy goes only once no import is left.
"""

from __future__ import annotations

import pytest

from reefarr.split import flow, state
from test_split_flow import NOW, _imports, run  # noqa: F401


@pytest.fixture
def slow(run, monkeypatch):  # noqa: F811
    """5x18-19 stopped with its import still going, both episodes on the original."""
    monkeypatch.setattr(flow, "IMPORT_TIMEOUT", 2 * flow.POLL)
    d, sonarr, _, staging, _ = run
    sonarr.status = ["started"]
    d.step()
    (row,) = state.read(d.cfg.split_file)["stopped"]
    assert row["step"] == "import"
    return d, sonarr, staging / ".split" / "116547" / "hold" / "original.mkv"


def _press(d, sonarr, kind):
    state.ask(state.asks_path(d.cfg.split_file), kind, "116547", NOW)
    d.act(state.take_asks(state.asks_path(d.cfg.split_file)), sonarr)


def _going(status="started", name="ManualImport"):
    return [{"id": 7, "name": "RssSync", "status": "completed"}, {"id": 1, "name": name, "status": status}]


@pytest.mark.parametrize("kind", ["carry_on", "put_back"])
@pytest.mark.parametrize("listed", [
    _going("started"), _going("queued"), _going("Queued", "manualImport"), _going(None), None, {}, [None],
    OSError("no answer"),
])
def test_the_held_copy_stays_while_an_import_may_be_running(slow, monkeypatch, kind, listed):
    d, sonarr, held = slow
    before = state.read(d.cfg.split_file)["log"]

    def commands():
        if isinstance(listed, Exception):
            raise listed
        return listed

    monkeypatch.setattr(sonarr, "commands", commands)
    _press(d, sonarr, kind)
    assert held.read_bytes() == b"x" * 10
    got = state.read(d.cfg.split_file)
    assert [r["file_id"] for r in got["stopped"]] == [116547] and len(_imports(sonarr)) == 1
    assert got["log"] != before, "a press that did nothing says so"


@pytest.mark.parametrize("status", flow.ENDED)
def test_once_it_has_ended_the_file_can_be_carried_on_after(slow, monkeypatch, status):
    d, sonarr, held = slow
    monkeypatch.setattr(sonarr, "commands", lambda: _going(status))
    _press(d, sonarr, "carry_on")
    assert not held.exists() and state.read(d.cfg.split_file)["stopped"] == []


def test_another_kind_of_command_is_not_waited_for(slow, monkeypatch):
    d, sonarr, _ = slow
    monkeypatch.setattr(sonarr, "commands", lambda: _going(name="RefreshSeries"))
    _press(d, sonarr, "put_back")
    assert len(_imports(sonarr)) == 2, "the held copy's own import"


def test_the_import_is_looked_for_before_the_episodes(slow, monkeypatch):
    """The other way round, one ending between the two looks would pass on episodes read during it."""
    d, sonarr, _ = slow
    order = []
    rows = sonarr.episode_rows
    monkeypatch.setattr(sonarr, "commands", lambda: order.append("commands") or [])
    monkeypatch.setattr(sonarr, "episode_rows", lambda sid: order.append("rows") or rows(sid))
    _press(d, sonarr, "carry_on")
    assert order[:2] == ["commands", "rows"]


def test_commands_asks_sonarr_for_the_whole_list(monkeypatch):
    from reefarr.sonarr import Sonarr
    client = Sonarr("http://sonarr:8989", "key")
    monkeypatch.setattr(client, "_get", lambda path, **params: (path, params))
    assert client.commands() == ("command", {})
