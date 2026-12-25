"""A file two processes write is written through a temp file of each write's own.

The web container and the loop (or the fallback, or two of the web's request
threads) write these on their own clocks. Through one fixed `<name>.tmp`, a write
that lands between another's write and its rename takes the name: the first
write's rename then finds nothing to rename and fails, or puts the second's
half-written file in place. Each test here makes exactly that happen, by running a
whole second write inside the first one's os.replace, and asks whether the first
write still landed.
"""

from __future__ import annotations

import json
import os

import pytest

from reefarr import downloads, fallback, manage, manualgrab, runrequest, statefile


@pytest.fixture
def between(monkeypatch):
    """between(write): run `write` once, inside the next os.replace, before it renames."""
    real = os.replace

    def arm(write):
        armed = [write]

        def replace(src, dst, *args, **kwargs):
            if armed:
                armed.pop()()
            return real(src, dst, *args, **kwargs)

        monkeypatch.setattr(os, "replace", replace)

    return arm


def _left_over(directory) -> list[str]:
    return sorted(p.name for p in directory.iterdir() if p.name.endswith(".tmp"))


def test_run_now_for_a_series_lands_when_the_loop_writes_in_the_middle(tmp_path, between):
    path = tmp_path / ".requests.json"
    between(lambda: runrequest.request(path, 2, "the other press"))

    runrequest.request(path, 1, "this press")

    assert [r["tvdb_id"] for r in runrequest.pending(path)] == [1]
    assert _left_over(tmp_path) == []


def test_the_fallbacks_run_now_lands_when_another_tab_presses_it_in_the_middle(
        tmp_path, between):
    state = tmp_path / ".fallback.json"
    between(lambda: fallback.ask(state))

    assert fallback.ask(state) is True
    assert fallback.asked(state) is not None
    assert _left_over(tmp_path) == []


def test_the_fallbacks_run_now_lands_when_the_fallback_clears_it_in_the_middle(
        tmp_path, between):
    state = tmp_path / ".fallback.json"
    fallback.ask(state)
    between(lambda: fallback.take(state))

    assert fallback.ask(state) is True
    assert fallback.asked(state) is not None
    assert _left_over(tmp_path) == []


def test_a_run_now_the_fallback_cant_clear_leaves_nothing_behind(tmp_path, monkeypatch):
    """With /config full, take() claims nothing (fallback.take says why) and tries
    again every few seconds: each try's temp file goes with it."""
    state = tmp_path / ".fallback.json"
    fallback.ask(state)

    def full(src, dst, *args, **kwargs):
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(os, "replace", full)

    assert fallback.take(state) is False
    assert fallback.take(state) is False
    assert _left_over(tmp_path) == []


def test_the_fallback_claims_a_run_now_when_the_page_writes_in_the_middle(tmp_path, between):
    state = tmp_path / ".fallback.json"
    fallback.ask(state)
    between(lambda: fallback.ask(state))

    assert fallback.take(state) is True
    assert _left_over(tmp_path) == []


def test_the_stored_scan_lands_when_an_add_writes_in_the_middle(tmp_path, between):
    path = tmp_path / ".manage.json"
    between(lambda: manage.write_state(path, {"written_by": "the add"}))

    manage.write_state(path, {"written_by": "the scan"})

    assert json.loads(path.read_text(encoding="utf-8"))["written_by"] == "the scan"
    assert _left_over(tmp_path) == []


def test_a_manual_grab_lands_when_the_loop_writes_in_the_middle(tmp_path, between):
    path = tmp_path / ".manual.json"
    between(lambda: manualgrab._store(path, {"queue": {}, "outcomes": []}))

    assert manualgrab._store(path, {"queue": {}, "outcomes": [{"by": "this one"}]}) is True
    assert json.loads(path.read_text(encoding="utf-8"))["outcomes"] == [{"by": "this one"}]
    assert _left_over(tmp_path) == []


def test_a_cancel_lands_when_the_loop_takes_the_inbox_in_the_middle(tmp_path, between):
    asks = downloads.asks_file_for(tmp_path / ".downloads.json")
    between(lambda: downloads.ask(asks, "cancel", "fedcba9876543210"))

    assert downloads.ask(asks, "cancel", "0123456789abcdef") is True
    assert "0123456789abcdef" in downloads.pending_asks(asks).cancel
    assert _left_over(tmp_path) == []


# ── statefile.replace itself ─────────────────────────────────────────────────


def test_each_write_has_a_name_of_its_own_beside_the_file(tmp_path):
    target = tmp_path / ".requests.json"

    first, second = statefile.temp_name(target), statefile.temp_name(target)

    assert first != second
    for name in (first, second):
        assert name.parent == tmp_path
        assert name.name.startswith(".requests.json.") and name.name.endswith(".tmp")


def test_a_write_that_fails_takes_its_temp_file_with_it(tmp_path, monkeypatch):
    """A name that is never reused is never overwritten either: with /config
    full, each press of a button would leave one behind for good."""
    target = tmp_path / ".requests.json"

    def refuse(src, dst, *args, **kwargs):
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(os, "replace", refuse)

    with pytest.raises(OSError):
        statefile.replace(target, b"{}")
    assert list(tmp_path.iterdir()) == []


def test_nothing_already_under_the_name_is_written_through(tmp_path, monkeypatch):
    """O_EXCL: the name is new or the write fails, and what was there is left."""
    planted = tmp_path / "planted.tmp"
    planted.write_bytes(b"somebody else's")
    monkeypatch.setattr(statefile, "temp_name", lambda path: planted)

    with pytest.raises(FileExistsError):
        statefile.replace(tmp_path / ".requests.json", b"{}")
    assert planted.read_bytes() == b"somebody else's"
    assert not (tmp_path / ".requests.json").exists()


def test_the_bytes_are_written_as_given(tmp_path):
    target = tmp_path / ".requests.json"

    statefile.replace(target, b'{"a": 1}\n')

    assert target.read_bytes() == b'{"a": 1}\n'
    assert list(tmp_path.iterdir()) == [target]
