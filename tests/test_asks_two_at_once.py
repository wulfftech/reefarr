"""Two presses at once are two threads of the web UI, and each reads the asks, adds its own and
writes them back. Both have to be there after, or one was said to be queued and is gone."""

from __future__ import annotations

import threading

import pytest

from reefarr import downloads, manualgrab, runrequest
from reefarr.split import state as split_state
from reefarr.verify import state as verify_state

MODULES = [(verify_state, "check"), (split_state, "propose")]


def _at_once(monkeypatch, module, first, second, reads=1, reader="_load_asks"):
    """Runs `second` while `first` is between the last of its `reads` and its write, as far as it
    will go."""
    read, held, go = getattr(module, reader), threading.Event(), threading.Event()
    left = [reads]
    one = threading.Thread(target=first)

    def load(path):
        got = read(path)
        if threading.current_thread() is one:
            left[0] -= 1
            if left[0]:
                return got
            held.set()
            go.wait(10)
        return got
    monkeypatch.setattr(module, reader, load)
    two = threading.Thread(target=second)
    one.start()
    assert held.wait(10)
    two.start()
    # it either waits for the first or gets past it; both end once the first goes on
    two.join(0.3)
    go.set()
    one.join(10)
    two.join(10)
    assert not one.is_alive() and not two.is_alive()
    monkeypatch.setattr(module, reader, read)


GRAB = {"tvdb_id": 77, "season": 1, "url": "https://example.test/v"}
FIRST = {
    "download asks": (downloads, "_load_asks", lambda p: downloads.ask(p, "cancel", "a" * 16)),
    "a series": (runrequest, "_load", lambda p: runrequest.request(p, 77, "A", (1, 1))),
    "several series": (runrequest, "_load", lambda p: runrequest.request_many(p, [(77, "A")])),
    "every series": (runrequest, "_load", runrequest.request_every),
    "a pasted video": (manualgrab, "_load", lambda p: manualgrab.queue(p, {**GRAB, "episode": 1})),
    "a grab's outcome": (manualgrab, "_load", lambda p: manualgrab.record(p, {"ok": True})),
}
SECOND = {
    downloads: lambda p: downloads.ask(p, "cancel", "b" * 16),
    runrequest: lambda p: runrequest.request(p, 78, "B"),
    manualgrab: lambda p: manualgrab.queue(p, {**GRAB, "episode": 2}),
}


def _held(module, path):
    """How many things the file has in it."""
    if module is downloads:
        return len(downloads.pending_asks(path).cancel)
    if module is runrequest:
        return len(runrequest.pending(path)) + (runrequest.every_asked(path) is not None)
    return len(manualgrab.pending_keyed(path)) + len(manualgrab.outcomes(path))


@pytest.mark.parametrize("what", FIRST)
def test_neither_of_two_presses_is_lost(tmp_path, monkeypatch, what):
    path = tmp_path / "asked.json"
    module, reader, first = FIRST[what]
    _at_once(monkeypatch, module, lambda: first(path), lambda: SECOND[module](path), reader=reader)
    assert _held(module, path) == 2


TAKEN = {
    "download asks": (downloads, "_load_asks", 2, lambda p: downloads.take_asks(p)),
    "the series": (runrequest, "_load", 2, lambda p: runrequest.take(p)),
    "the pasted videos": (manualgrab, "_load", 2, lambda p: manualgrab.take(p)),
    "a pasted video dropped": (manualgrab, "_load", 1, lambda p: manualgrab.forget(p, "77:1:1")),
}


@pytest.mark.parametrize("what", TAKEN)
def test_a_press_while_the_others_are_taken_is_kept(tmp_path, monkeypatch, what):
    path = tmp_path / "asked.json"
    module, reader, reads, taking = TAKEN[what]
    first = next(f for m, _, f in FIRST.values() if m is module and f is not FIRST["a grab's outcome"][2])
    first(path)
    _at_once(monkeypatch, module, lambda: taking(path), lambda: SECOND[module](path), reads, reader)
    assert _held(module, path) == 1


def test_a_series_asked_for_while_every_series_is_taken_is_kept(tmp_path, monkeypatch):
    path = tmp_path / "asked.json"
    runrequest.request_every(path)
    _at_once(monkeypatch, runrequest, lambda: runrequest.take_every(path),
             lambda: runrequest.request(path, 78, "B"), 2, "_load")
    assert [r["tvdb_id"] for r in runrequest.pending(path)] == [78]


@pytest.mark.parametrize("module, kind", MODULES)
def test_both_asks_are_kept(tmp_path, monkeypatch, module, kind):
    path = tmp_path / ".asks.json"
    _at_once(monkeypatch, module, lambda: module.ask(path, kind, "77"), lambda: module.ask(path, kind, "78"))
    assert sorted(module.pending_asks(path)[kind]) == ["77", "78"]


@pytest.mark.parametrize("module, kind", MODULES)
def test_an_ask_made_while_they_are_taken_is_taken_or_kept(tmp_path, monkeypatch, module, kind):
    path = tmp_path / ".asks.json"
    assert module.ask(path, kind, "77")
    taken = []
    _at_once(monkeypatch, module, lambda: taken.append(module.take_asks(path)),
             lambda: module.ask(path, kind, "78"), reads=2)
    assert module.pending_asks(path)[kind] == ["78"]
