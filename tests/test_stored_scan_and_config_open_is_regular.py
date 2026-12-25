"""Opening .manage.json or config.yml cannot hang a reader.

test_state_file_open_is_regular.py has the other readers. These two are the stored
scan, read every cycle by the fetch loop (cmd_run, cmd_scan) and by every /manage,
/manage/rows and /discover page, and config.yml, read by the first load of
everything. A FIFO put under either name would block a plain open (Path.read_text)
until somebody writes to it, which is the loop that stops downloading, or a worker
thread a page view never gets back.

A symlink to a regular file is read (a Docker secret mounted under a state file's
name).
"""

from __future__ import annotations

import os
import stat
import threading

import pytest

from reefarr import config as config_mod
from reefarr import manage
from reefarr.config import Config

CONFIG = "sonarr:\n  url: http://sonarr.invalid\nseries: []\n"
SCAN = '{"last_scan": "2026-09-29T10:00:00+00:00", "known": {"iview": ["a-show"]}}'


@pytest.fixture(autouse=True)
def _config_parses(monkeypatch):
    """The suite stubs PyYAML (conftest), so Config.load is handed whatever the stub says
    of the text it read: here, a document when the text is the config's and nothing when it
    is not. What the file holds decides whether the load gets as far as a parse."""
    monkeypatch.setenv("SONARR_API_KEY", "key")
    monkeypatch.setattr(config_mod.yaml, "safe_load", lambda text, *a, **k: {
        "sonarr": {"url": "http://sonarr.invalid"}} if "sonarr" in text else None)


def _within(fn, seconds: float = 5):
    """fn's result (or the exception it raised), or a failure when it is still
    blocked after `seconds`: a test that has regressed fails and does not hang
    the suite."""
    out: dict = {}

    def run():
        try:
            out["value"] = fn()
        except BaseException as exc:  # noqa: B036 — SystemExit is what Config.load refuses with
            out["value"] = exc

    worker = threading.Thread(target=run, daemon=True)
    worker.start()
    worker.join(seconds)
    assert not worker.is_alive(), "blocked on a file that is not a regular one"
    return out["value"]


def _scan(tmp_path):
    path = tmp_path / ".manage.json"
    path.write_text(SCAN, encoding="utf-8")
    return path


def _config(tmp_path):
    path = tmp_path / "config.yml"
    path.write_text(CONFIG, encoding="utf-8")
    return path


def _lying(monkeypatch, kind):
    """fstat says the file that was opened is `kind`, so the check holds on a box
    that cannot make a FIFO. The file itself is a valid one: only the check refuses it."""
    real = os.fstat

    def lying(fd):
        st = real(fd)
        return os.stat_result((kind | 0o644, *tuple(st)[1:]))

    monkeypatch.setattr(os, "fstat", lying)


# ── not a regular file ───────────────────────────────────────────────────────


@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="POSIX only: no FIFOs here")
def test_a_fifo_under_the_stored_scans_name_is_no_scan_and_blocks_nothing(tmp_path):
    path = tmp_path / ".manage.json"
    os.mkfifo(path)

    assert _within(lambda: manage.read_state(path)) == {}


@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="POSIX only: no FIFOs here")
def test_a_fifo_under_config_ymls_name_is_refused_and_blocks_nothing(tmp_path):
    path = tmp_path / "config.yml"
    os.mkfifo(path)

    refused = _within(lambda: Config.load(path))

    assert isinstance(refused, OSError) and refused.strerror == "not a regular file"


@pytest.mark.parametrize("kind", [stat.S_IFIFO, stat.S_IFCHR, stat.S_IFDIR], ids=["fifo", "device", "directory"])
def test_a_stored_scan_that_is_open_and_is_not_a_regular_file_is_no_scan(tmp_path, monkeypatch, kind):
    path = _scan(tmp_path)
    assert manage.read_state(path) != {}, "precondition: the file is a good one"
    _lying(monkeypatch, kind)

    assert manage.read_state(path) == {}


@pytest.mark.parametrize("kind", [stat.S_IFIFO, stat.S_IFCHR, stat.S_IFDIR], ids=["fifo", "device", "directory"])
def test_a_config_that_is_open_and_is_not_a_regular_file_is_refused(tmp_path, monkeypatch, kind):
    path = _config(tmp_path)
    Config.load(path)  # precondition: the file is a good one
    _lying(monkeypatch, kind)

    with pytest.raises(OSError, match="not a regular file"):
        Config.load(path)


# ── still read ───────────────────────────────────────────────────────────────


@pytest.mark.skipif(not hasattr(os, "symlink"), reason="no symlinks here")
def test_a_symlinked_stored_scan_and_config_are_still_read(tmp_path):
    try:
        os.symlink(_scan(tmp_path), tmp_path / "linked-scan.json")
        os.symlink(_config(tmp_path), tmp_path / "linked-config.yml")
    except OSError:
        pytest.skip("no permission to make a symlink here")

    assert manage.read_state(tmp_path / "linked-scan.json")["known"] == {"iview": ["a-show"]}
    assert Config.load(tmp_path / "linked-config.yml").sonarr_url == "http://sonarr.invalid"


def test_the_newlines_of_a_file_read_as_they_did_through_read_text(tmp_path):
    """A raw CR LF typed into a string of the stored scan is one line feed, which is what
    read_text gave it and what the operator's file is read as."""
    path = tmp_path / ".manage.json"
    path.write_bytes(b'{"last_scan":\r\n "2026-09-29T10:00:00+00:00", "known": {"iview": ["a\r\nb\rc"]}}')

    assert manage.read_state(path)["known"] == {"iview": ["a\nb\nc"]}


def test_a_file_that_is_not_utf8_is_still_no_scan_and_still_a_decode_error(tmp_path):
    scan = tmp_path / ".manage.json"
    scan.write_bytes(b'{"known": "\xff"}')
    config = tmp_path / "config.yml"
    config.write_bytes(b"sonarr:\n  url: \xff\n")

    assert manage.read_state(scan) == {}
    with pytest.raises(UnicodeDecodeError):
        Config.load(config)


def test_a_missing_config_is_still_a_file_not_found(tmp_path):
    with pytest.raises(FileNotFoundError):
        Config.load(tmp_path / "config.yml")
