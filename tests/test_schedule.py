"""Schedule: when the fetch loop last ran and when it goes again.

Two things make this different from progress.py, and both are what these tests
are about. There's no staleness gate — a next_run left sitting in the past is
the point, because it's the only way the web UI can tell the loop isn't running
at all. And more than one process writes here, so every write has to merge:
a `reefarr run` typed by hand must not erase the daemon's next_run, which it
knows nothing about.
"""

from __future__ import annotations

import datetime as dt
import json

from reefarr import schedule as schedule_mod
from reefarr.schedule import Schedule


def _read(path):
    return json.loads(path.read_text(encoding="utf-8"))


# ── what it writes ───────────────────────────────────────────────────────────


def test_nothing_written_yet_reads_as_none(tmp_path):
    assert schedule_mod.read(tmp_path / "schedule.json") is None


def test_starting_says_a_cycle_is_running(tmp_path):
    path = tmp_path / "schedule.json"
    Schedule(path).starting()

    snap = _read(path)
    assert snap["state"] == "running"
    assert snap["started"]


def test_a_requested_run_names_the_series_it_covers(tmp_path):
    """The whole-config cycle and a one-series run both say "running" — the
    scope is the only thing that tells the page which it's looking at."""
    path = tmp_path / "schedule.json"
    Schedule(path).starting(scope="Planet America")

    assert _read(path)["scope"] == "Planet America"


def test_sleeping_puts_the_next_run_that_many_seconds_out(tmp_path):
    path = tmp_path / "schedule.json"
    Schedule(path, interval=3600).sleeping(3600)

    snap = _read(path)
    assert snap["state"] == "sleeping"
    assert snap["interval"] == 3600
    gap = dt.datetime.fromisoformat(snap["next_run"]) - dt.datetime.fromisoformat(snap["last_run"])
    assert gap == dt.timedelta(seconds=3600)


def test_a_finished_run_clears_the_scope_it_was_narrowed_to(tmp_path):
    path = tmp_path / "schedule.json"
    sched = Schedule(path)
    sched.starting(scope="Planet America")
    sched.sleeping(60)

    assert _read(path)["scope"] == ""


# ── merging, because two processes write here ────────────────────────────────


def test_a_run_with_no_schedule_of_its_own_leaves_the_daemons_next_run_alone(tmp_path):
    """`reefarr run` in a shell, while the container's loop is sleeping. It
    has no --interval and no idea when the daemon goes next, so saying "no next
    run" would be a claim it can't make."""
    path = tmp_path / "schedule.json"
    Schedule(path, interval=3600).sleeping(3600)
    daemon_next = _read(path)["next_run"]

    one_shot = Schedule(path)  # no interval
    one_shot.starting()
    one_shot.sleeping()

    snap = _read(path)
    assert snap["next_run"] == daemon_next
    assert snap["interval"] == 3600  # not erased either
    assert snap["last_run"]  # but it did record that it ran


def test_the_interval_is_only_written_by_something_that_knows_it(tmp_path):
    path = tmp_path / "schedule.json"
    Schedule(path).sleeping()

    assert "interval" not in _read(path)


# ── reading it back ──────────────────────────────────────────────────────────


def test_read_round_trips_what_schedule_wrote(tmp_path):
    path = tmp_path / "schedule.json"
    Schedule(path, interval=900).sleeping(900)

    snap = schedule_mod.read(path)
    assert snap["state"] == "sleeping"
    assert snap["interval"] == 900


def test_read_degrades_to_none_rather_than_raising(tmp_path):
    bad = tmp_path / "bad.json"
    bad.write_text("{not json", encoding="utf-8")
    assert schedule_mod.read(bad) is None

    notdict = tmp_path / "list.json"
    notdict.write_text("[1,2,3]", encoding="utf-8")
    assert schedule_mod.read(notdict) is None


def test_a_corrupt_file_is_started_from_scratch_not_inherited(tmp_path):
    path = tmp_path / "schedule.json"
    path.write_text("{half a wri", encoding="utf-8")

    Schedule(path).sleeping(60)

    assert _read(path)["state"] == "sleeping"


def test_an_unwritable_path_does_not_take_the_run_down_with_it(tmp_path):
    """A schedule nobody can write is a cosmetic problem in a web UI. It is not
    a reason to stop grabbing episodes."""
    sched = Schedule(tmp_path / "schedule.json")
    sched.path = tmp_path  # a directory: every write will fail
    sched.starting()  # no exception
    sched.sleeping(60)
