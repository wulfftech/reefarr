"""Run requests: the one channel that points from the web UI back at the loop.

The web container cannot download anything and isn't meant to be able to, so
its "Run now" button can only leave a note. That makes two things worth pinning
down: the note survives being read by the other container exactly once, and
nothing in this file is trusted to be well-formed — it's written across a
container boundary and it's a plain JSON file somebody can edit.
"""

from __future__ import annotations

import json
import os

from reefarr import runrequest


def _write(path, data):
    path.write_text(json.dumps(data), encoding="utf-8")


# ── asking ───────────────────────────────────────────────────────────────────


def test_a_request_is_pending_until_something_takes_it(tmp_path):
    path = tmp_path / "requests.json"
    runrequest.request(path, 256949, "Planet America")

    pending = runrequest.pending(path)
    assert [r["tvdb_id"] for r in pending] == [256949]
    assert pending[0]["title"] == "Planet America"
    assert pending[0]["requested"]


def test_pressing_the_button_twice_queues_one_run(tmp_path):
    path = tmp_path / "requests.json"
    runrequest.request(path, 1, "Impatiently Clicked")
    runrequest.request(path, 1, "Impatiently Clicked")

    assert len(runrequest.pending(path)) == 1


def test_nothing_asked_for_is_an_empty_queue_not_an_error(tmp_path):
    assert runrequest.pending(tmp_path / "never-written.json") == []


# ── taking ───────────────────────────────────────────────────────────────────


def test_take_claims_everything_and_leaves_the_queue_empty(tmp_path):
    path = tmp_path / "requests.json"
    runrequest.request(path, 1, "One")
    runrequest.request(path, 2, "Two")

    claimed = runrequest.take(path)

    assert sorted(r["tvdb_id"] for r in claimed) == [1, 2]
    assert runrequest.pending(path) == []
    assert runrequest.take(path) == []  # and stays empty


def test_take_hands_them_over_oldest_first(tmp_path):
    path = tmp_path / "requests.json"
    _write(path, {
        "2": {"title": "Later", "requested": "2026-09-05T02:00:00+00:00"},
        "1": {"title": "Earlier", "requested": "2026-09-05T01:00:00+00:00"},
    })

    assert [r["title"] for r in runrequest.take(path)] == ["Earlier", "Later"]


def test_take_does_not_swallow_a_request_that_lands_while_it_is_claiming(tmp_path, monkeypatch):
    """Both containers read-modify-write this with no lock between them. take()
    re-reads before deleting and removes only the keys it actually claimed, so
    a press that lands in that gap is still there afterwards rather than tidied
    away unrun."""
    path = tmp_path / "requests.json"
    runrequest.request(path, 1, "First")

    real_load = runrequest._load
    raced: list = []

    def load_then_race(p):
        data = real_load(p)
        if not raced:
            raced.append(1)
            arriving = real_load(p)
            arriving["2"] = {"title": "Second", "requested": "2026-09-05T03:00:00+00:00"}
            runrequest._store(p, arriving)
        return data

    monkeypatch.setattr(runrequest, "_load", load_then_race)

    claimed = runrequest.take(path)

    assert [r["tvdb_id"] for r in claimed] == [1]
    assert [r["tvdb_id"] for r in runrequest.pending(path)] == [2]


# ── it is a file, and files are whatever anyone put in them ──────────────────


def test_a_corrupt_queue_reads_as_empty_rather_than_raising(tmp_path):
    path = tmp_path / "requests.json"
    path.write_text("{half a wri", encoding="utf-8")

    assert runrequest.pending(path) == []
    assert runrequest.take(path) == []


def test_a_queue_that_is_not_an_object_reads_as_empty(tmp_path):
    path = tmp_path / "requests.json"
    _write(path, [1, 2, 3])

    assert runrequest.pending(path) == []


def test_a_key_that_is_not_a_tvdb_id_is_skipped_not_fatal(tmp_path):
    path = tmp_path / "requests.json"
    _write(path, {
        "not-a-number": {"title": "Hand-edited nonsense", "requested": "2026-09-05T01:00:00+00:00"},
        "7": {"title": "Fine", "requested": "2026-09-05T02:00:00+00:00"},
    })

    assert [r["tvdb_id"] for r in runrequest.pending(path)] == [7]


def test_an_entry_with_nothing_useful_in_it_still_names_the_series(tmp_path):
    path = tmp_path / "requests.json"
    _write(path, {"7": None})

    assert runrequest.pending(path)[0]["title"] == "tvdb 7"


def test_an_unwritable_path_does_not_take_the_web_ui_down_with_it(tmp_path):
    runrequest.request(tmp_path, 1, "nowhere")  # tmp_path is a directory: no exception


def test_a_request_that_cant_be_cleared_is_left_where_it_is_not_handed_out(tmp_path, monkeypatch):
    """take() claimed a request and handed it over whether or not it had been
    cleared, so with /config full or read-only the same request came back from
    every take(). The loop asks after every series, and ran that one again after
    each run of it: a cycle that never ended, never saved and never notified.
    Between cycles it was a run every poll. Unrun is the lesser failure: it's
    still there, and runs once the file can be written."""
    path = tmp_path / "requests.json"
    runrequest.request(path, 1, "One")

    def full(src, dst):
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(os, "replace", full)

    assert runrequest.take(path) == []
    assert runrequest.take(path) == []
    assert [r["tvdb_id"] for r in runrequest.pending(path)] == [1]

    monkeypatch.undo()
    assert [r["tvdb_id"] for r in runrequest.take(path)] == [1]
    assert runrequest.pending(path) == []
