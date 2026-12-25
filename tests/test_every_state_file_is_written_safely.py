"""Every state file is written through statefile.replace, and nothing planted beside
one is written through.

Nine writers opened a fixed "<name>.tmp" as it stood and os.replace()d it: the
catalogue, probe and cutoff caches, the fallback's store, the progress strip, the
schedule, the staging ledger, the stuck-file memory and the credentials file. A
symlink or hard link planted under that name made the loop write through it, into
any file it could write. statefile.replace makes a temp name of its own with
O_CREAT | O_EXCL | O_NOFOLLOW, so whatever is under a name is never written
through, and it takes its temp file with it when a write fails. The credentials
file keeps its 0600, given as the file is made.

Planting a link needs write access to /config, which gives away config.yml and the
credentials anyway, so this is defence in depth.
"""

from __future__ import annotations

import os
import stat
import sys
from pathlib import Path

import pytest

from reefarr import (cataloguecache, credentials, cutoffcache, fallback, notify, probecache,
                           progress, schedule, staging, statefile)


def _writers(tmp_path):
    """(name, the file it writes, a call that writes it)."""
    stage = tmp_path / "staging"
    stage.mkdir()
    return [
        ("catalogue cache", tmp_path / ".catalogue.json",
         lambda p: cataloguecache.CatalogueCache(p).save()),
        ("probe cache", tmp_path / ".probe-cache.json", lambda p: probecache.ProbeCache(p).save()),
        ("cutoff cache", tmp_path / ".cutoff.json", lambda p: cutoffcache.write(p, {1: 2})),
        ("fallback store", tmp_path / ".fallback.json", lambda p: fallback.Store(p).save()),
        ("progress strip", tmp_path / ".progress.json",
         lambda p: progress.Progress(p, min_interval=0)._write(force=True)),
        ("schedule", tmp_path / ".schedule.json", lambda p: schedule.Schedule(p)._merge(at="x")),
        ("staging ledger", tmp_path / ".staging.json", lambda p: staging.Ledger(p).save(stage)),
        ("stuck-file memory", tmp_path / ".notified.json", lambda p: notify.Notified(p).save(None)),
        ("credentials", tmp_path / ".credentials.json",
         lambda p: credentials.save(p, "curiositystream", "me", "pw")),
    ]


@pytest.mark.parametrize("index", range(9))
def test_each_state_file_is_written_through_statefile_replace(tmp_path, monkeypatch, index):
    name, path, write = _writers(tmp_path)[index]
    through = []
    real = statefile.replace

    def spy(target, data, *args, **kwargs):
        through.append(Path(target))
        return real(target, data, *args, **kwargs)
    monkeypatch.setattr(statefile, "replace", spy)

    write(path)

    assert through == [path], f"{name} wrote around statefile.replace"
    assert path.is_file()
    assert not [p for p in tmp_path.iterdir() if p.name.endswith(".tmp")], "a temp file was left"


@pytest.mark.skipif(sys.platform == "win32", reason="symlinks: POSIX, as the containers are")
def test_a_link_planted_under_the_temp_name_is_not_written_through(tmp_path, monkeypatch):
    victim = tmp_path / "victim"
    victim.write_bytes(b"untouched")
    planted = tmp_path / ".probe-cache.json.planted.tmp"
    planted.symlink_to(victim)
    monkeypatch.setattr(statefile, "temp_name", lambda path: planted)

    with pytest.raises(FileExistsError):
        statefile.replace(tmp_path / ".probe-cache.json", b"{}")

    assert victim.read_bytes() == b"untouched"
    assert planted.is_symlink(), "what was planted is left for somebody to look at, not removed"
    assert not (tmp_path / ".probe-cache.json").exists()


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX permission bits")
def test_the_credentials_file_is_made_0600(tmp_path):
    path = tmp_path / ".credentials.json"
    old = os.umask(0o022)
    try:
        credentials.save(path, "curiositystream", "me", "pw")
    finally:
        os.umask(old)

    assert stat.S_IMODE(path.stat().st_mode) == 0o600


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX permission bits")
def test_a_state_file_with_no_mode_given_is_the_usual_0666_less_the_umask(tmp_path):
    path = tmp_path / ".schedule.json"
    old = os.umask(0o022)
    try:
        statefile.replace(path, b"{}")
    finally:
        os.umask(old)

    assert stat.S_IMODE(path.stat().st_mode) == 0o644


def test_write_new_lives_in_statefile_and_downloads_uses_it():
    from reefarr import downloads
    assert not hasattr(downloads, "_write_new")
    assert callable(statefile.write_new)
