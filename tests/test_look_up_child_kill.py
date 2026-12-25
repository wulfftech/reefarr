"""How a look-up's child is ended, and how long it is told to live.

The kill is the one thing that stands between a host that never stops sending
and the web process's memory, so what it sends and what it swallows is pinned
here: a child that ignores SIGTERM is still gone, and a child that is gone
already (or that a signal can't reach) is not an error and not a log line.
"""

from __future__ import annotations

import json
import logging
import os
import signal
import subprocess
import sys

import pytest

from reefarr import manualgrab

VIDEO = "https://www.youtube.com/watch?v=x14GvmeM1hk"


class _Proc:
    """The part of a Popen that _kill touches."""

    pid = 4242

    def __init__(self, error: Exception | None = None):
        self.error, self.killed = error, 0

    def kill(self):
        self.killed += 1
        if self.error:
            raise self.error


@pytest.fixture
def group_signals(monkeypatch):
    """os.killpg, faked to record (pid, signal), so it runs where there are no
    process groups and where a real one would end somebody. SIGKILL is swapped
    for a marker so "sent SIGKILL" means the constant _kill named."""
    sent: list = []
    marker = object()
    monkeypatch.setattr(manualgrab.os, "killpg", lambda pid, sig: sent.append((pid, sig)), raising=False)
    monkeypatch.setattr(manualgrab.signal, "SIGKILL", marker, raising=False)
    return sent, marker


def test_a_child_is_ended_by_its_own_pid_with_sigkill_and_nothing_gentler(group_signals):
    sent, marker = group_signals
    proc = _Proc()

    manualgrab._kill(proc)

    assert sent == [(proc.pid, marker)]
    assert proc.killed == 0, "the group was the kill; the child alone is for where there are none"


def test_where_there_are_no_process_groups_the_child_alone_is_killed(monkeypatch):
    monkeypatch.delattr(manualgrab.os, "killpg", raising=False)
    proc = _Proc()

    manualgrab._kill(proc)

    assert proc.killed == 1


@pytest.mark.parametrize("error", [ProcessLookupError(3, "no such process"), PermissionError(1, "not permitted")],
                         ids=["gone", "not-ours-to-signal"])
@pytest.mark.parametrize("by", ["group", "child"])
def test_a_child_that_is_gone_or_cannot_be_signalled_is_not_an_error_or_a_log_line(
        monkeypatch, caplog, error, by):
    """Both mean there is nothing left to kill. The log's debug line is for what
    else a kill can fail with, and a look-up that ends normally must not fill it."""
    proc = _Proc(error if by == "child" else None)
    if by == "group":
        def refuse(pid, sig):
            raise error
        monkeypatch.setattr(manualgrab.os, "killpg", refuse, raising=False)
        monkeypatch.setattr(manualgrab.signal, "SIGKILL", 9, raising=False)
    else:
        monkeypatch.delattr(manualgrab.os, "killpg", raising=False)

    with caplog.at_level(logging.DEBUG, logger=manualgrab.log.name):
        manualgrab._kill(proc)

    assert caplog.records == []


@pytest.mark.parametrize("by", ["group", "child"])
def test_any_other_failure_to_kill_is_logged_at_debug_and_does_not_raise(monkeypatch, caplog, by):
    error = OSError(5, "input/output error")
    proc = _Proc(error if by == "child" else None)
    if by == "group":
        def refuse(pid, sig):
            raise error
        monkeypatch.setattr(manualgrab.os, "killpg", refuse, raising=False)
        monkeypatch.setattr(manualgrab.signal, "SIGKILL", 9, raising=False)
    else:
        monkeypatch.delattr(manualgrab.os, "killpg", raising=False)

    with caplog.at_level(logging.DEBUG, logger=manualgrab.log.name):
        manualgrab._kill(proc)

    assert [(r.levelno, r.getMessage()) for r in caplog.records] == [
        (logging.DEBUG, "grab look-up: couldn't kill a probe child")]


@pytest.mark.skipif(not hasattr(os, "killpg"), reason="process groups are POSIX")
def test_a_child_that_ignores_sigterm_is_still_gone_after_the_kill():
    """SIGTERM is a request; what a hung extractor gets is SIGKILL."""
    script = ("import signal, sys, time\n"
              "signal.signal(signal.SIGTERM, signal.SIG_IGN)\n"
              "sys.stdout.write('ready\\n'); sys.stdout.flush()\n"
              "time.sleep(60)\n")
    proc = subprocess.Popen([sys.executable, "-c", script], stdout=subprocess.PIPE,
                            start_new_session=True, close_fds=True)
    try:
        assert proc.stdout.readline() == b"ready\n", "precondition: SIGTERM is ignored by now"

        manualgrab._kill(proc)

        assert proc.wait(timeout=10) == -signal.SIGKILL
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait()
        proc.stdout.close()


# ── how long the child is told to live ───────────────────────────────────────

# a child that answers with the request it was given, as the reason
ECHO = ("import json, sys\n"
        "req = json.loads(sys.stdin.buffer.read())\n"
        "sys.stdout.write(json.dumps({'info': None, 'stored': {}, 'reason': json.dumps(req)}))\n")


def test_the_child_is_told_to_outlive_the_budget_by_ten_seconds(monkeypatch):
    """Its alarm is the backstop for a parent that has gone, so it must not go
    off before the parent's own kill at the budget: that would be a look-up that
    ended itself and reported a crash."""
    monkeypatch.setattr(manualgrab, "_child_argv", lambda: [sys.executable, "-c", ECHO])

    _info, _stored, reason = manualgrab.probe_within(VIDEO, timeout=3, budget=20)

    assert json.loads(reason) == {"url": VIDEO, "timeout": 3, "lifetime": 30}
