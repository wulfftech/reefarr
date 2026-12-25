"""Two nets under the whole suite, so a leak fails the test that made it.

Neither is a test; conftest pulls the fixtures in and every test runs under
them. test_hygiene_nets.py pins that they catch what they are for.

A memory guard that outlives its test. manualgrab.guard_memory starts a daemon
thread that lives for the process unless something ends it, and a test that
starts one and walks away leaves it ticking through every test after it. The
ticking is not the hazard: a thread sleeping on the global time module lands its
sleeps on whatever fake clock a later test has patched into that module, so the
exact assertions in test_cli and test_deep_state_files fail whenever the leaking
file runs first (a --lf, a -k, a reordered run), and only alphabetical order hides
it.

A write to the real /config. Every state file a Config names by default is under
/config, which is the operator's volume in a container and a directory at the
root of the drive (D:\\config) on a Windows checkout, shared by every checkout
and every parallel run. conftest moves the defaults into tmp_path, but a test
that calls monkeypatch.undo() takes that with it half way through, and a test
that names a path by hand never had it. So this watches what the process does
instead of what the fixtures set up: an audit hook records any write, create,
rename or delete under /config, and the test that did it fails. It is the
process's own writes only, so another checkout writing there at the same time
cannot fail this one, and a write is caught whichever path the code took to it.
A child process a test starts is out of its reach; those get their own config.
"""

from __future__ import annotations

import os
import sys
import threading

import pytest

GUARD_THREAD = "probe-memory-guard"  # the name manualgrab.guard_memory gives its thread

_VOLUME = os.path.normcase(os.sep + "config")  # no drive: Path("/config") takes the working directory's
_WRITING = os.O_WRONLY | os.O_RDWR | os.O_CREAT | os.O_APPEND | os.O_TRUNC
# audit event -> which of its arguments are paths the call changes
_CHANGES = {
    "os.mkdir": (0,), "os.remove": (0,), "os.rmdir": (0,), "os.truncate": (0,),
    "os.rename": (0, 1), "os.symlink": (1,), "os.link": (1,),
}

writes: list[tuple[str, str]] = []


def under_volume(path) -> bool:
    """Is this path /config or something inside it? Never raises: a hook that
    did would break whatever the process was doing at the time."""
    try:
        full = os.path.normcase(os.path.abspath(os.fsdecode(path)))
    except (TypeError, ValueError):
        return False  # an open file descriptor, or a path that is no path
    full = os.path.splitdrive(full)[1]
    return full == _VOLUME or full.startswith(_VOLUME + os.sep)


def _record(event: str, args: tuple) -> None:
    if event == "open":
        path, _mode, flags = args
        if isinstance(flags, int) and flags & _WRITING and under_volume(path):
            writes.append((event, os.fsdecode(path)))
        return
    for index in _CHANGES.get(event, ()):
        if index < len(args) and under_volume(args[index]):
            writes.append((event, os.fsdecode(args[index])))


def _hook(event: str, args: tuple) -> None:
    if event == "open" or event in _CHANGES:
        _record(event, args)


# an audit hook cannot be removed, so this is installed once per process and the
# fixture below reads the slice of `writes` that belongs to its test
sys.addaudithook(_hook)


@pytest.fixture(autouse=True)
def _nothing_reaches_the_real_config():
    mark = len(writes)
    yield
    hit = writes[mark:]
    assert not hit, (
        "this test wrote to the real /config (the operator's volume, or D:\\config "
        "on a Windows checkout); give it a path under tmp_path: "
        + ", ".join(f"{event} {path}" for event, path in hit[:5]))


_reported: set[int] = set()


def leaked_guards() -> list[threading.Thread]:
    """Memory-guard threads still running that no earlier test has been failed
    for, after a moment for one that has been told to stop (or that has just
    called die) to get out of its loop. A leak is reported once, against the
    test that made it: it goes on running, and blaming every test after it
    would bury the one that matters."""
    guards = [t for t in threading.enumerate() if t.name == GUARD_THREAD and t.ident not in _reported]
    for thread in guards:
        thread.join(1)
    alive = [t for t in guards if t.is_alive()]
    _reported.update(t.ident for t in alive)
    return alive


@pytest.fixture(autouse=True)
def _no_memory_guard_outlives_its_test():
    yield
    alive = leaked_guards()
    assert not alive, (
        f"{len(alive)} {GUARD_THREAD} thread(s) still running after the test: it started "
        "manualgrab.guard_memory without a stop event (the start_guard fixture in "
        "test_grab_look_timeout.py does the stopping and joining)")
