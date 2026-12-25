"""Opening a state file cannot hang a reader.

Every state file sits where the web container can write, and eleven readers open
one with the same call: on every page view, on the 3-second poll each open tab
makes, and in Runner.__init__. A FIFO under the name blocks a plain open until
somebody writes to it, which is a worker thread a page view (or the loop's start)
does not get back. The download queue's reader refuses that (test_downloads.py);
these are the other readers.

A symlink to a regular file is still read, which every reader does and a
Docker secret mounted under a state file's name relies on. What is refused
is what is not a regular file once it is open. A file is read whole, whatever its
size: how much of one is too much is a policy, and nobody has set one.
"""

from __future__ import annotations

import json
import os
import stat
import threading

import pytest

from helpers import candidate, queued_grabs
from test_web import _result
from reefarr import credentials, cutoffcache, manualgrab, notify, progress, runrequest, schedule, staging
from reefarr.cataloguecache import CatalogueCache
from reefarr.probecache import ProbeCache
from reefarr.statuscache import StatusStore

MiB = 1024 * 1024

VIDEO = "https://www.youtube.com/watch?v=x14GvmeM1hk"


# ── one valid file of each kind, made by its own writer, and whether its reader found it ──


def _progress(path):
    p = progress.Progress(path, min_interval=0)
    p.start_run(budget=5)
    p.start_series("Some Show")


def _schedule(path):
    schedule.Schedule(path, interval=3600).starting(scope="Some Show")


def _requests(path):
    runrequest.request(path, 1, "Some Show")


def _manual(path):
    manualgrab.queue(path, {"url": VIDEO, "tvdb_id": 81339, "season": 2, "episode": 6})


def _cutoff(path):
    cutoffcache.write(path, {7: 2})


def _status(path):
    store = StatusStore(path)
    store.record(1, [_result("grabbed", 1, 1, "Pilot")])
    store.save()


def _probe(path):
    cache = ProbeCache(path)
    cache.record_failure("youtube:a")
    cache.save()


def _catalogue(path):
    cache = CatalogueCache(path)
    cache.store("1:youtube", [candidate(source="youtube", ident="v1", title="Title", duration=1800)])
    cache.save()


def _ledger(path):
    ledger = staging.Ledger(path)
    ledger.record("a.mkv", "youtube:v1")
    ledger.save(path.parent / "no-staging-dir")


def _notified(path):
    told = notify.Notified(path)
    told.mark("a.mkv", {"series": "Some Show", "episode": "S01E01", "tvdb_id": 1}, 5)
    told.save(None)


def _credentials(path):
    credentials.save(path, "curiositystream", "dummy", "dummy")


# name -> (writes a valid file, whether the reader found what was in it)
READERS = {
    "progress": (_progress, lambda p: progress.read(p) is not None),
    "schedule": (_schedule, lambda p: schedule.read(p) is not None),
    "run requests": (_requests, lambda p: bool(runrequest.pending(p))),
    "manual grabs": (_manual, lambda p: bool(queued_grabs(p))),
    "cutoff": (_cutoff, lambda p: bool(cutoffcache.read(p).get("counts"))),
    "status cache": (_status, lambda p: bool(StatusStore(p)._data)),
    "probe cache": (_probe, lambda p: bool(ProbeCache(p)._data)),
    "catalogue cache": (_catalogue, lambda p: bool(CatalogueCache(p)._data)),
    "staging ledger": (_ledger, lambda p: bool(staging.Ledger(p)._data)),
    "notified": (_notified, lambda p: bool(notify.Notified(p)._data)),
    "credentials": (_credentials, lambda p: bool(credentials._read(p))),
}
_ids = list(READERS)


def _made(tmp_path, name):
    write, found = READERS[name]
    path = tmp_path / "state.json"
    write(path)
    assert found(path), f"{name}: the file its own writer made is not read"
    return path, found


def _padded(path, total: int) -> None:
    """The file with whitespace in front of the document, `total` bytes altogether.
    It is a JSON document's own padding, so what it adds is the size and nothing
    else, and a reader that stops short of the end has lost the document."""
    body = path.read_bytes()
    path.write_bytes(b" " * (total - len(body)) + body)


def _within(fn, seconds: float = 5):
    """fn's result, or a failure when it is still blocked after `seconds`: a test
    that has regressed fails and does not hang the suite."""
    out: dict = {}
    worker = threading.Thread(target=lambda: out.setdefault("value", fn()), daemon=True)
    worker.start()
    worker.join(seconds)
    assert not worker.is_alive(), "blocked on a file that is not a regular one"
    return out["value"]


# ── not a regular file ───────────────────────────────────────────────────────


@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="POSIX only: no FIFOs here")
@pytest.mark.parametrize("name", _ids)
def test_a_fifo_under_the_name_is_no_file_and_blocks_nothing(tmp_path, name):
    _, found = READERS[name]
    path = tmp_path / "state.json"
    os.mkfifo(path)

    assert _within(lambda: found(path)) is False


@pytest.mark.parametrize("kind", [stat.S_IFIFO, stat.S_IFCHR, stat.S_IFDIR], ids=["fifo", "device", "directory"])
@pytest.mark.parametrize("name", _ids)
def test_what_is_open_and_is_not_a_regular_file_is_not_read(tmp_path, monkeypatch, name, kind):
    """fstat's word on what was opened, so it holds on a box that cannot make a
    FIFO. The file itself is a valid one, so only the check refuses it."""
    path, found = _made(tmp_path, name)
    real = os.fstat

    def lying(fd):
        st = real(fd)
        return os.stat_result((kind | 0o644, *tuple(st)[1:]))

    monkeypatch.setattr(os, "fstat", lying)

    assert found(path) is False


@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="POSIX only: no FIFOs here")
def test_a_symlink_to_a_fifo_is_as_harmless_as_the_fifo(tmp_path):
    fifo = tmp_path / "pipe"
    os.mkfifo(fifo)
    link = tmp_path / "progress.json"
    os.symlink(fifo, link)

    assert _within(lambda: progress.read(link)) is None


@pytest.mark.skipif(not hasattr(os, "symlink"), reason="no symlinks here")
def test_a_symlink_to_a_regular_file_is_still_read(tmp_path):
    real = tmp_path / "secret.json"
    progress.Progress(real, min_interval=0).start_series("Some Show")
    link = tmp_path / "progress.json"
    try:
        os.symlink(real, link)
    except OSError:
        pytest.skip("this box cannot make symlinks")

    assert progress.read(link)["series"] == "Some Show"


# ── a big file ───────────────────────────────────────────────────────────────


@pytest.mark.parametrize("name", _ids)
def test_a_file_is_read_whole_however_big_it_is(tmp_path, name):
    """A well-formed file is read whole. Nine mebibytes is past every
    size a reader was ever held to, and the document is the last thing in it, so a
    reader that stopped at a limit, or refused past one, has nothing to read."""
    path, found = _made(tmp_path, name)

    _padded(path, 9 * MiB)

    assert found(path) is True
