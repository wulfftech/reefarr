"""The reefarr-episodemgr supervisor (reefarr/episodemgr.py) and its health check.

The children are builtins (`time.sleep`, `sys.exit`) so they pickle under spawn as well as fork.
"""

from __future__ import annotations

import datetime as dt
import functools
import multiprocessing
import os
import signal
import sys
import threading
import time

import pytest

from reefarr import episodemgr, health
from reefarr.split import state as split_state
from reefarr.verify import state as verify_state

NOW = dt.datetime(2026, 12, 7, 12, 0, tzinfo=dt.timezone.utc)
FOREVER = functools.partial(time.sleep, 120)


def _alive() -> list:
    return [p for p in multiprocessing.active_children() if p.name in ("a", "b")]


def test_a_child_that_exits_ends_the_parent_non_zero_and_stops_the_other():
    started = time.monotonic()
    code = episodemgr.supervise([("a", functools.partial(sys.exit, 3)), ("b", FOREVER)],
                                grace=20, poll=0.05)
    assert code != 0
    assert _alive() == []
    # stopped by terminate, not by waiting out the grace period or the child's own sleep
    assert time.monotonic() - started < 15


def test_a_child_that_ends_quietly_counts_the_same():
    started = time.monotonic()
    code = episodemgr.supervise([("a", FOREVER), ("b", functools.partial(sys.exit, 0))],
                                grace=20, poll=0.05)
    assert code != 0
    assert _alive() == []
    assert time.monotonic() - started < 15


def test_stopping_reaches_both_children():
    stop = threading.Event()
    threading.Timer(1.0, stop.set).start()
    started = time.monotonic()
    code = episodemgr.supervise([("a", FOREVER), ("b", FOREVER)], grace=20, poll=0.05, stop=stop)
    assert code == 0
    assert _alive() == []
    assert time.monotonic() - started < 15


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX signals")
def test_sigterm_to_the_parent_reaches_both_children(monkeypatch):
    monkeypatch.setattr(episodemgr, "children", lambda _path: [("a", FOREVER), ("b", FOREVER)])
    before = signal.getsignal(signal.SIGTERM), signal.getsignal(signal.SIGINT)
    threading.Timer(1.0, os.kill, (os.getpid(), signal.SIGTERM)).start()
    started = time.monotonic()
    try:
        assert episodemgr.run("unused.yml") == 0
        assert time.monotonic() - started < 15
    finally:
        signal.signal(signal.SIGTERM, before[0])
        signal.signal(signal.SIGINT, before[1])
    assert _alive() == []


def test_the_children_are_the_split_and_verify_daemons():
    names = [name for name, _ in episodemgr.children("config.yml")]
    assert names == ["split", "verify"]


# ── the health check ─────────────────────────────────────────────────────────


@pytest.mark.parametrize("split_ago, verify_ago, healthy", [
    (60, 60, True),
    (None, 60, False),
    (60, None, False),
    (16 * 60, 60, False),         # past the splitter's 15 minutes
    (60, 46 * 60, False),         # past verification's 45
    (30 * 60, 30 * 60, False),    # fresh for verification, stale for the splitter
    (60, 30 * 60, True),          # stale by the splitter's rule but verification has its own
])
def test_healthy_only_while_both_files_are_fresh_within_their_own_windows(
        tmp_path, monkeypatch, split_ago, verify_ago, healthy):
    split_file, verify_file = tmp_path / ".split.json", tmp_path / ".verify.json"
    if split_ago is not None:
        split_state.Store(split_file, clock=lambda: NOW - dt.timedelta(seconds=split_ago)).state("off")
    if verify_ago is not None:
        verify_state.Store(verify_file, clock=lambda: NOW - dt.timedelta(seconds=verify_ago)).state("off")
    monkeypatch.setattr(health, "_SPLIT_FILE", split_file)
    monkeypatch.setattr(health, "_VERIFY_FILE", verify_file)
    got, _said = health.episodemgr(tmp_path / "no-config.yml", now=NOW)
    assert got is healthy


def test_the_health_command_knows_episodemgr(monkeypatch):
    monkeypatch.setattr(health, "episodemgr", lambda: (True, "fine"))
    assert health.main(["episodemgr"]) == 0
    monkeypatch.setattr(health, "episodemgr", lambda: (False, "stale"))
    assert health.main(["episodemgr"]) == 1
