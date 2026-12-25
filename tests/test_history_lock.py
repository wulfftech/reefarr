"""Two writers of the download history at once (statefile.held).

The fetch loop and a one-shot `reefarr run` beside it both add to the file
(history.py says when). Each holds an flock beside it around its read and its
write, so the later waits for the earlier instead of writing over its event.
There is no flock on Windows, which runs these tests but never the containers,
so they run where the containers do.
"""

from __future__ import annotations

import os
import threading
import time

import pytest

from test_history_store import NOW, _event
from reefarr import history, statefile

pytestmark = pytest.mark.skipif(statefile.fcntl is None, reason="no flock on this platform")


def _lock_file(path):
    return path.with_name(path.name + ".lock")


def _held_by_another(path) -> int:
    """The lock taken on a descriptor of the test's own, as another writer would."""
    import fcntl
    fd = os.open(_lock_file(path), os.O_RDONLY | os.O_CREAT)
    fcntl.flock(fd, fcntl.LOCK_EX)
    return fd


def _writer(path) -> threading.Thread:
    writer = threading.Thread(target=history.record, args=(path,), kwargs={**_event(), "now": NOW},
                              daemon=True)
    writer.start()
    return writer


def test_a_write_waits_for_the_writer_holding_the_lock(tmp_path):
    path = tmp_path / ".history.json"
    fd = _held_by_another(path)
    try:
        writer = _writer(path)
        writer.join(0.3)
        assert writer.is_alive() and not path.exists(), "it waited for the lock"
    finally:
        os.close(fd)
    writer.join(5)

    assert len(history.load(path)["events"]) == 1


def test_a_lock_held_too_long_is_gone_past(tmp_path, monkeypatch):
    """A holder stopped in the middle costs a writer HOLD_WAIT, not the loop."""
    monkeypatch.setattr(statefile, "HOLD_WAIT", 0.2)
    path = tmp_path / ".history.json"
    fd = _held_by_another(path)
    try:
        started = time.monotonic()
        writer = _writer(path)
        writer.join(3)
        assert not writer.is_alive() and time.monotonic() - started < 3
    finally:
        os.close(fd)
    writer.join(5)

    assert len(history.load(path)["events"]) == 1


def _add(path, first: int, count: int) -> None:
    for number in range(first, first + count):
        history.record(path, **_event(number=number), now=NOW)


def test_writers_in_three_processes_lose_nothing(tmp_path):
    import multiprocessing
    path = tmp_path / ".history.json"
    ctx = multiprocessing.get_context("fork")
    writers = [ctx.Process(target=_add, args=(path, n * 1000, 40)) for n in range(3)]
    for w in writers:
        w.start()
    for w in writers:
        w.join(60)

    assert [w.exitcode for w in writers] == [0, 0, 0]
    assert len(history.load(path)["events"]) == 120


def test_a_link_under_the_lock_name_is_not_followed(tmp_path):
    path = tmp_path / ".history.json"
    elsewhere = tmp_path / "elsewhere"
    _lock_file(path).symlink_to(elsewhere)

    history.record(path, **_event(), now=NOW)

    assert not elsewhere.exists()
    assert len(history.load(path)["events"]) == 1, "written without the lock rather than not at all"


@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="no FIFOs here")
def test_a_fifo_under_the_lock_name_doesnt_hang_the_write(tmp_path):
    path = tmp_path / ".history.json"
    os.mkfifo(_lock_file(path))
    writer = _writer(path)
    writer.join(5)

    assert not writer.is_alive()
    assert len(history.load(path)["events"]) == 1
