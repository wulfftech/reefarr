"""Who adds to the download history, and with what: a download the Run made
(Runner._fulfil), one a manual grab made without the queue (Runner.grab_manual),
and one the queue made (Pump._end).

Each test drives the real code path with the fakes its own test file already
uses, and reads the file back through history.load, which is what the page does.
"""

from __future__ import annotations

import pytest

import test_manualgrab as manual
import test_staging as inline
from test_pump import child_says, clock, make_offer, open_pump, qcfg, spawn, stem_for  # noqa: F401
from reefarr import downloads, history


def _events(cfg) -> list[dict]:
    return history.load(history.path_for(cfg))["events"]


# ── a download the Run made ──────────────────────────────────────────────────


def test_an_inline_grab_sonarr_took_is_imported(tmp_path, monkeypatch):
    runner = inline._runner(tmp_path, monkeypatch, [])
    spec, ep, plan, stem = inline._episode_and_plan(runner)
    runner.sonarr = inline._Sonarr(runner.cfg.staging_dir, takes_on=(1,))

    result = runner._fulfil(spec, "A Show", ep, plan)

    assert result.status == "grabbed"
    (event,) = _events(runner.cfg)
    assert (event["tvdb_id"], event["series_title"], event["season"], event["number"]) == \
        (1, "A Show", ep.season, ep.number)
    assert (event["outcome"], event["source"], event["origin"]) == ("imported", "youtube", "cycle")
    assert event["detail"] == result.detail


def test_an_inline_grab_sonarr_wont_take_is_unimported(tmp_path, monkeypatch):
    runner = inline._runner(tmp_path, monkeypatch, [])
    spec, ep, plan, stem = inline._episode_and_plan(runner)
    runner.sonarr = inline._Sonarr(runner.cfg.staging_dir, takes_on=(),
                                   rejections=["Not an upgrade for existing episode file(s)"])

    runner._fulfil(spec, "A Show", ep, plan)

    assert [e["outcome"] for e in _events(runner.cfg)] == ["unimported"]


def test_an_inline_download_that_fails_is_failed(tmp_path, monkeypatch):
    import reefarr.runner as runner_mod
    runner = inline._runner(tmp_path, monkeypatch, [])
    monkeypatch.setattr(runner_mod, "download", lambda *a, **k: None)
    spec, ep, plan, stem = inline._episode_and_plan(runner)

    result = runner._fulfil(spec, "A Show", ep, plan)

    assert result.status == "failed"
    assert [e["outcome"] for e in _events(runner.cfg)] == ["failed"]


def test_run_now_is_said_as_the_origin(tmp_path, monkeypatch):
    runner = inline._runner(tmp_path, monkeypatch, [])
    spec, ep, plan, stem = inline._episode_and_plan(runner)
    runner.sonarr = inline._Sonarr(runner.cfg.staging_dir, takes_on=(1,))
    runner._origin = "run-now"

    runner._fulfil(spec, "A Show", ep, plan)

    assert [e["origin"] for e in _events(runner.cfg)] == ["run-now"]


def test_a_dry_run_records_nothing(tmp_path, monkeypatch):
    runner = inline._runner(tmp_path, monkeypatch, [])
    runner.dry_run = True
    spec, ep, plan, stem = inline._episode_and_plan(runner)

    assert runner._fulfil(spec, "A Show", ep, plan).status == "dry-run"
    assert not history.path_for(runner.cfg).exists()


def test_a_history_that_cant_be_written_costs_the_grab_nothing(tmp_path, monkeypatch):
    runner = inline._runner(tmp_path, monkeypatch, [])
    spec, ep, plan, stem = inline._episode_and_plan(runner)
    runner.sonarr = inline._Sonarr(runner.cfg.staging_dir, takes_on=(1,))
    history.path_for(runner.cfg).mkdir(parents=True)

    assert runner._fulfil(spec, "A Show", ep, plan).status == "grabbed"


# ── a manual grab without the queue ──────────────────────────────────────────


def test_a_manual_grab_is_recorded_as_manual(tmp_path, monkeypatch):
    runner, fetched, imported = manual._runner(tmp_path, monkeypatch)

    assert runner.grab_manual(manual._payload())["state"] == "grabbed"

    (event,) = _events(runner.cfg)
    assert (event["tvdb_id"], event["series_title"], event["season"], event["number"]) == \
        (81339, "Mr Men", 2, 6)
    assert (event["episode_title"], event["outcome"], event["origin"], event["source"]) == \
        ("Mr Dizzy", "imported", "manual", "youtube")


def test_a_manual_grab_that_fails_to_download_is_failed(tmp_path, monkeypatch):
    runner, fetched, imported = manual._runner(tmp_path, monkeypatch, downloads=False)

    assert runner.grab_manual(manual._payload())["state"] == "failed"
    assert [e["outcome"] for e in _events(runner.cfg)] == ["failed"]


# ── a download the queue made ────────────────────────────────────────────────


@pytest.mark.parametrize("says, rc, outcome", [
    (("imported", "done"), 0, "imported"),
    (("stuck", "Sonarr won't take it"), 0, "unimported"),
    (("failed", "HTTP Error 403"), 20, "failed"),
])
def test_a_queued_download_is_recorded_when_the_pump_reaps_it(tmp_path, clock, spawn, says, rc, outcome):  # noqa: F811
    cfg = qcfg(tmp_path)
    pump = open_pump(cfg, clock, spawn)
    pump.offer(cfg, make_offer(5, origin="run-now"))
    pump.tick(cfg)
    child_says(pump, spawn.procs[0], "finished", final_name=stem_for(5) + ".mkv", outcome=says)
    spawn.procs[0].exit(rc)
    pump.tick(cfg)

    (event,) = _events(cfg)
    assert (event["tvdb_id"], event["series_title"], event["season"], event["number"]) == \
        (81189, "Mr. Men", 2, 5)
    assert (event["episode_title"], event["outcome"], event["origin"], event["source"]) == \
        ("Mr. Number 5", outcome, "run-now", "youtube")
    assert event["at"] == clock.wall().isoformat(timespec="seconds")


def test_a_cancel_is_not_a_download_ending(tmp_path, clock, spawn):  # noqa: F811
    cfg = qcfg(tmp_path)
    pump = open_pump(cfg, clock, spawn)
    entry = pump.offer(cfg, make_offer(5)).entry
    assert downloads.ask(pump.asks_file, "cancel", entry.id, now=clock.wall())
    pump.tick(cfg)

    assert pump.snap.recent[-1].state == "cancelled"
    assert _events(cfg) == []
