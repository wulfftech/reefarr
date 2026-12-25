"""A config.yml write waits for one in another process.

configwriter's lock was one process's. The fetch loop's scan appends to
config.yml through the same calls (manage.auto_source, on in production), from
another container on the same mount, so a web save and an append could each load
the file, and the later rename won, losing the other's edit with no message. Each call now also holds an flock on
the directory config.yml is in, which both containers mount.

The flock here is taken on a descriptor of the test's own, which to flock is
another holder exactly as another process is.
"""

from __future__ import annotations

import os
import sys
import threading

import pytest

from reefarr import configwriter

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="flock: POSIX, as the containers are")

fcntl = pytest.importorskip("fcntl")

CONFIG = "validate_playability: false\nseries: []\n"


@pytest.fixture
def config(tmp_path):
    path = tmp_path / "config.yml"
    path.write_text(CONFIG, encoding="utf-8")
    return path


def _save(path):
    configwriter.update_settings(path, None, {"validate_playability": True},
                                 {"validate_playability": False})


def test_a_write_waits_while_another_holder_has_the_lock(config):
    fd = os.open(configwriter._lock_dir(config), os.O_RDONLY)
    fcntl.flock(fd, fcntl.LOCK_EX)
    done = threading.Event()
    writer = threading.Thread(target=lambda: (_save(config), done.set()), daemon=True)
    try:
        writer.start()
        assert not done.wait(0.5), "the write went ahead while another process held the lock"
        assert "validate_playability: false" in config.read_text(encoding="utf-8")
    finally:
        os.close(fd)    # releases the flock
    assert done.wait(10), "the write never went ahead once the lock was free"
    assert "validate_playability: true" in config.read_text(encoding="utf-8")


def test_the_lock_is_free_again_after_a_write(config):
    _save(config)

    fd = os.open(configwriter._lock_dir(config), os.O_RDONLY)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)   # raises if still held
    finally:
        os.close(fd)


def test_a_nested_locked_call_does_not_wait_for_itself(config):
    """No entry point calls another today, which is what the RLock is for when one
    does: a second flock on a second descriptor in one process would wait for the
    first, so only the outermost call takes it."""
    finished = threading.Event()
    outer = configwriter._locked(lambda path: _save(path))
    threading.Thread(target=lambda: (outer(config), finished.set()), daemon=True).start()
    assert finished.wait(10), "a locked call inside another waited on its own lock"
    assert "validate_playability: true" in config.read_text(encoding="utf-8")


def test_the_lock_is_the_directory_and_adds_no_file_to_it(config):
    _save(config)

    assert configwriter._lock_dir(config) == config.parent.absolute()
    assert sorted(p.name for p in config.parent.iterdir()) == ["config.yml"]
