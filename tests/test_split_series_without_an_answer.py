"""A series Sonarr gives no answer about keeps its files and its approvals.

After a restart nothing has been found yet, so one timeout on the first look used to read as a series
with no file on two episodes left: its files and approvals went, with nothing said. An empty
library did it to every series.
"""

from __future__ import annotations

import pytest

import reefarr.config as config_mod
from reefarr.split import daemon, flow, state
from test_split_daemon import NOW, _approve, _until_idle, box  # noqa: F401
from test_split_measure import FakeRun


@pytest.fixture
def restarted(box):  # noqa: F811
    """Hey Arnold!'s two files approved and the container then started again, a flow wired in."""
    d, _, sonarr, clock, slept, _ = box
    _until_idle(d)
    _approve(d, 295)
    again = daemon.Daemon(d.config_path, config_mod.Config.load(d.config_path), clock=clock,
                          sleep=slept.append, sonarr_for=lambda c: sonarr, run=FakeRun(),
                          flow=flow.Flow(clock=clock, sleep=slept.append))
    split = []
    again.flow.split = lambda daemon, sonarr, sid, f: split.append(f["file_id"]) or True
    return again, sonarr, clock, split


def _timing_out(sonarr, monkeypatch, *series):
    rows = sonarr.episode_rows

    def answer(sid):
        if sid in series:
            raise TimeoutError
        return rows(sid)

    monkeypatch.setattr(sonarr, "episode_rows", answer)


def _kept(d):
    got = state.read(d.cfg.split_file)["series"][295]
    return sorted(got["approved_files"]), len(got["files"]), got["state"]


def test_one_timeout_on_the_first_look_keeps_the_approval(restarted, monkeypatch):
    d, sonarr, clock, split = restarted
    with monkeypatch.context() as m:
        _timing_out(sonarr, m, 295)
        d.step()
    assert _kept(d) == ([116547, 116548], 2, "approved")
    assert split == [], "nothing is split on files Sonarr hasn't confirmed it still has"
    clock.now += daemon.FIND_EVERY
    d.step()
    assert split == [116547]


@pytest.mark.parametrize("library", [[], None, {}])
def test_an_empty_library_wipes_nothing(restarted, monkeypatch, library):
    d, sonarr, _, split = restarted
    monkeypatch.setattr(sonarr, "all_series", lambda: library)
    d.step()
    assert _kept(d) == ([116547, 116548], 2, "approved") and split == []
    assert len(state.read(d.cfg.split_file)["series"][300]["files"]) == 3


def test_an_empty_library_later_on_keeps_what_was_found(box, monkeypatch):  # noqa: F811
    d, _, sonarr, clock, *_ = box
    _until_idle(d)
    before = state.read(d.cfg.split_file)["series"]
    monkeypatch.setattr(sonarr, "all_series", lambda: [])
    clock.now += daemon.FIND_EVERY
    d.step()
    assert state.read(d.cfg.split_file)["series"] == before and set(d.found) == {295, 300}


def test_a_series_that_has_gone_is_done_while_another_doesnt_answer(restarted, monkeypatch):
    d, sonarr, _, _ = restarted
    del sonarr.series[300]
    _timing_out(sonarr, monkeypatch, 295)
    d.step()
    assert state.read(d.cfg.split_file)["series"][300]["state"] == "done"
    assert _kept(d)[1] == 2


def test_a_whole_series_approval_waits_for_an_answer_too(restarted, monkeypatch):
    d, sonarr, _, _ = restarted
    _timing_out(sonarr, monkeypatch, 295)
    digest = state.read(d.cfg.split_file)["series"][295]["digest"]
    state.ask(state.asks_path(d.cfg.split_file), "withdraw", "295", NOW)
    d.step()
    state.ask(state.asks_path(d.cfg.split_file), "approve", f"295:{digest}", NOW)
    d.step()
    assert _kept(d)[0] == [] and "nothing was approved" in d.store.data["log"][0]["line"]
