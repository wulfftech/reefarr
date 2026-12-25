"""The two nets in tests/_hygiene.py catch what they are there for.

A net nobody has watched catch anything is a comment. These start the leak the
nets exist for (a memory guard left running, a write to /config) inside a
throwaway pytest run and check that the test which made it is the one that
fails, and that a test which cleaned up after itself is not.

The guard itself is pinned here too: guard_memory takes a stop event, the
event ends the watch, and the watch never sleeps on the global time module,
which is the property test_cli and test_deep_state_files rely on.
"""

from __future__ import annotations

import os
import re
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

import _hygiene
from reefarr import manualgrab

TESTS = Path(__file__).resolve().parent

# a path under /config that does not exist, so a test which writes to it is seen
# by the audit hook and then refused by the OS: nothing lands on the real volume
# even if the net under test is the thing that is broken
ABSENT = "/config/hygiene-probe-absent/state.json"


# ── guard_memory's stop event ────────────────────────────────────────────


def test_a_stop_event_ends_the_watch_without_die_being_called():
    died: list = []
    stop = threading.Event()
    thread = manualgrab.guard_memory(1000, interval=0.01, rss=lambda: 10,
                                     die=died.append, stop=stop)
    assert thread is not None and thread.is_alive()

    stop.set()
    thread.join(5)

    assert not thread.is_alive()
    assert died == []


def test_the_watch_never_sleeps_on_the_global_time_module(monkeypatch):
    """The clock other tests patch is the time module's own. A watch thread that
    sleeps there ticks a fake clock forward from under an exact assertion."""
    slept: list = []
    monkeypatch.setattr(time, "sleep", lambda seconds: slept.append(seconds))
    ticks = threading.Semaphore(0)

    def rss():
        ticks.release()
        return 10

    stop = threading.Event()
    thread = manualgrab.guard_memory(1000, interval=0.005, rss=rss, die=lambda code: None, stop=stop)
    try:
        for _ in range(4):
            assert ticks.acquire(timeout=5), "the watch stopped looking"
    finally:
        stop.set()
        thread.join(5)

    assert slept == []


def test_the_watch_waits_its_interval_between_looks():
    looks: list = []
    stop = threading.Event()
    thread = manualgrab.guard_memory(1000, interval=0.1, rss=lambda: looks.append(1) or 10,
                                     die=lambda code: None, stop=stop)
    stop.wait(0.35)  # nobody sets it yet, so this is just a sleep
    stop.set()
    thread.join(5)

    assert 2 <= len(looks) <= 6  # one to learn there is a /proc, then about one every 0.1s


def test_a_guard_that_is_told_to_stop_first_never_looks():
    """The loop checks the event before the size, so a guard stopped at once
    does not sample or die on the way out."""
    looked: list = []
    stop = threading.Event()
    stop.set()
    thread = manualgrab.guard_memory(1000, interval=0.01, rss=lambda: looked.append(1) or 5000,
                                     die=lambda code: looked.append("died"), stop=stop)
    assert thread is not None
    thread.join(5)

    assert looked == [1]  # the one sample guard_memory takes to learn there is a /proc


# ── the write net's eye for a path ───────────────────────────────────────


@pytest.mark.parametrize("path, expected", [
    ("/config", True),
    ("/config/.status.json", True),
    ("/config/.downloads.d/abc.json", True),
    (b"/config/.status.json", True),
    ("/config/../elsewhere/x", False),
    ("/configs/x", False),
    ("/elsewhere/config/x", False),
    (3, False),
    (None, False),
])
def test_under_volume(path, expected):
    assert _hygiene.under_volume(path) is expected


def test_a_relative_path_is_read_against_the_working_directory(monkeypatch, tmp_path):
    (tmp_path / "config").mkdir()
    monkeypatch.chdir(tmp_path)

    assert _hygiene.under_volume("config/x") is False  # tmp_path/config is not /config

    monkeypatch.chdir(os.path.abspath("/"))
    assert _hygiene.under_volume("config/x") is True


def test_the_audit_hook_sees_a_write_a_read_and_a_delete():
    """Against the hook as installed, not the classifier alone: the open below
    is refused by the OS (no such directory), which is what keeps this test
    from doing what it looks for."""
    mark = len(_hygiene.writes)
    try:
        with pytest.raises(OSError):
            open(ABSENT, "w")
        with pytest.raises(OSError):
            open(ABSENT, "rb")
        with pytest.raises(OSError):
            os.remove(ABSENT)
        seen = list(_hygiene.writes[mark:])
    finally:
        del _hygiene.writes[mark:]  # this test's own probes are not what the net is to report

    assert [event for event, _ in seen] == ["open", "os.remove"]


def _watched(operation):
    """What the hook recorded for one call that the OS is sure to refuse."""
    mark = len(_hygiene.writes)
    try:
        try:
            operation()
        except OSError:
            pass  # every case below is built so the OS says no; the hook has already looked
        return list(_hygiene.writes[mark:])
    finally:
        del _hygiene.writes[mark:]


# each call names ABSENT (no such directory under /config) or a source that does not
# exist, so it raises after the audit event and nothing lands on the real volume.
# os.mkdir of /config/.downloads.d and os.rename of a .tmp into /config are the two
# events the original leak produced; the rest are the other ways to change a name.
@pytest.mark.parametrize("event, call", [
    ("os.mkdir", lambda tmp: os.mkdir(ABSENT)),
    ("os.rmdir", lambda tmp: os.rmdir(ABSENT)),
    ("os.remove", lambda tmp: os.remove(ABSENT)),
    ("os.truncate", lambda tmp: os.truncate(ABSENT, 0)),
    ("os.rename", lambda tmp: os.rename(str(tmp / "no-such-source"), ABSENT)),  # the destination
    ("os.rename", lambda tmp: os.rename(ABSENT, str(tmp / "moved"))),  # the source
    ("os.symlink", lambda tmp: os.symlink(str(tmp / "target"), ABSENT)),
    ("os.link", lambda tmp: os.link(str(tmp / "no-such-source"), ABSENT)),
], ids=["mkdir", "rmdir", "remove", "truncate", "rename-onto", "rename-from", "symlink", "link"])
def test_the_audit_hook_sees_every_way_of_changing_a_name_under_the_volume(event, call, tmp_path):
    seen = _watched(lambda: call(tmp_path))

    assert [(e, os.path.normcase(p)) for e, p in seen] == [(event, os.path.normcase(ABSENT))]


def test_a_link_read_from_the_volume_is_not_a_change_to_it(tmp_path):
    """os.link's source is only read: /config as the thing linked from is fine."""
    assert _watched(lambda: os.link(ABSENT, str(tmp_path / "copy"))) == []


# ── the fixtures, in a run of their own ──────────────────────────────────

INNER_CONFTEST = """
from _hygiene import (  # noqa: F401
    _no_memory_guard_outlives_its_test,
    _nothing_reaches_the_real_config,
)
"""

INNER_TESTS = f"""
import threading


def test_clean(tmp_path):
    (tmp_path / "state.json").write_text("fine")
    stop = threading.Event()
    thread = threading.Thread(target=stop.wait, name="probe-memory-guard", daemon=True)
    thread.start()
    stop.set()
    thread.join()


def test_guard_still_winding_down():
    # stop.set() has just happened and the thread is still on its way out when the
    # test body returns: the grace join in leaked_guards is what lets it go
    threading.Thread(target=threading.Event().wait, args=(0.3,), name="probe-memory-guard", daemon=True).start()


def test_leaks_a_guard():
    threading.Thread(target=threading.Event().wait, name="probe-memory-guard", daemon=True).start()


def test_writes_to_the_real_config():
    try:
        open({ABSENT!r}, "w")
    except OSError:
        pass


def test_only_looks_at_the_real_config():
    try:
        open({ABSENT!r}, "rb")
    except OSError:
        pass
"""


@pytest.fixture(scope="module")
def inner_run(tmp_path_factory):
    sandbox = tmp_path_factory.mktemp("inner")
    (sandbox / "conftest.py").write_text(INNER_CONFTEST, encoding="utf-8")
    (sandbox / "test_inner.py").write_text(INNER_TESTS, encoding="utf-8")
    env = {**os.environ, "PYTHONPATH": str(TESTS), "PYTHONUTF8": "1"}
    done = subprocess.run(
        [sys.executable, "-m", "pytest", "-p", "no:cacheprovider", "-o", "addopts=", "-rA",
         "--rootdir", str(sandbox), "--no-header", str(sandbox)],
        cwd=sandbox, env=env, capture_output=True, text=True, timeout=120)
    outcomes = set(re.findall(r"^(PASSED|FAILED|ERROR) test_inner\.py::(\w+)", done.stdout, re.M))
    return done, outcomes


def test_a_test_that_leaks_a_guard_thread_is_the_one_that_errors(inner_run):
    done, outcomes = inner_run

    assert ("ERROR", "test_leaks_a_guard") in outcomes, done.stdout
    assert "probe-memory-guard thread(s) still running" in done.stdout


def test_a_test_that_stops_and_joins_its_guard_is_left_alone(inner_run):
    _, outcomes = inner_run

    assert ("PASSED", "test_clean") in outcomes
    assert ("ERROR", "test_clean") not in outcomes


def test_a_guard_that_exits_within_the_grace_is_not_reported(inner_run):
    done, outcomes = inner_run

    assert ("PASSED", "test_guard_still_winding_down") in outcomes, done.stdout
    assert ("ERROR", "test_guard_still_winding_down") not in outcomes
    # and the guard that never exits is still reported: the grace is a wait, not an amnesty
    assert ("ERROR", "test_leaks_a_guard") in outcomes, done.stdout


def test_a_test_that_writes_to_the_real_config_is_the_one_that_errors(inner_run):
    done, outcomes = inner_run

    assert ("ERROR", "test_writes_to_the_real_config") in outcomes, done.stdout
    assert "wrote to the real /config" in done.stdout
    assert "hygiene-probe-absent" in done.stdout


def test_a_test_that_only_reads_the_real_config_is_left_alone(inner_run):
    _, outcomes = inner_run

    assert ("PASSED", "test_only_looks_at_the_real_config") in outcomes
    assert ("ERROR", "test_only_looks_at_the_real_config") not in outcomes
