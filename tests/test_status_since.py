"""A status row's `since`: when its episode first had its status, run after run.

The loop meets the same rejection every hour. The tracked-series page says how
long it has stood, which is what tells a refusal somebody has to look at from
one the next upload clears, and this is where that time is kept.
"""

from __future__ import annotations

import json

from test_web import _result
from reefarr.statuscache import StatusStore

LONG_AGO = "2026-11-01T00:00:00+00:00"


def _row(store, tvdb_id=1, number=1) -> dict:
    return next(r for r in store.get(tvdb_id)["results"] if r["number"] == number)


def test_a_new_row_starts_at_its_run(tmp_path):
    store = StatusStore(tmp_path / ".status.json")
    store.record(1, [_result("rejected", 1, 1)])

    assert _row(store)["since"] == store.get(1)["last_run"]


def test_the_same_status_next_run_keeps_its_start(tmp_path):
    store = StatusStore(tmp_path / ".status.json")
    store.record(1, [_result("rejected", 1, 1), _result("no-match", 1, 2)])
    for row in store.get(1)["results"]:
        row["since"] = LONG_AGO

    store.record(1, [_result("rejected", 1, 1), _result("no-match", 1, 2)])

    assert _row(store, number=1)["since"] == LONG_AGO
    assert _row(store, number=2)["since"] == LONG_AGO


def test_a_new_status_starts_again(tmp_path):
    store = StatusStore(tmp_path / ".status.json")
    store.record(1, [_result("no-match", 1, 1)])
    _row(store)["since"] = LONG_AGO

    store.record(1, [_result("rejected", 1, 1)])

    assert _row(store)["since"] == store.get(1)["last_run"]


def test_a_row_that_went_away_starts_again_when_it_comes_back(tmp_path):
    store = StatusStore(tmp_path / ".status.json")
    store.record(1, [_result("rejected", 1, 1)])
    _row(store)["since"] = LONG_AGO
    store.record(1, [])

    store.record(1, [_result("rejected", 1, 1)])

    assert _row(store)["since"] == store.get(1)["last_run"]


def test_another_series_with_the_same_episode_is_another_row(tmp_path):
    store = StatusStore(tmp_path / ".status.json")
    store.record(1, [_result("rejected", 1, 1)])
    _row(store, 1)["since"] = LONG_AGO

    store.record(2, [_result("rejected", 1, 1)])

    assert _row(store, 2)["since"] == store.get(2)["last_run"]


def test_a_row_from_before_since_was_kept_dates_from_its_last_run(tmp_path):
    path = tmp_path / ".status.json"
    path.write_text(json.dumps({"1": {"last_run": LONG_AGO, "skip_reason": None, "results": [
        {"season": 1, "number": 1, "episode_title": "x", "status": "rejected"}]}}), encoding="utf-8")
    store = StatusStore(path)
    assert "since" not in _row(store)

    store.record(1, [_result("rejected", 1, 1)])

    assert _row(store)["since"] == LONG_AGO


def test_a_since_that_isnt_a_time_is_no_since(tmp_path):
    path = tmp_path / ".status.json"
    path.write_text(json.dumps({"1": {"last_run": LONG_AGO, "skip_reason": None, "results": [
        {"season": 1, "number": 1, "episode_title": "x", "status": "rejected", "since": "a while"}]}}),
        encoding="utf-8")

    store = StatusStore(path)

    assert "since" not in _row(store)
    store.record(1, [_result("rejected", 1, 1)])
    assert _row(store)["since"] == LONG_AGO


def test_fetch_now_keeps_the_start_of_what_it_didnt_ask_about(tmp_path):
    store = StatusStore(tmp_path / ".status.json")
    store.record(1, [_result("rejected", 1, 1), _result("rejected", 1, 2)])
    for row in store.get(1)["results"]:
        row["since"] = LONG_AGO

    store.merge(1, [_result("rejected", 1, 2)], [(1, 2)])

    assert _row(store, number=1)["since"] == LONG_AGO
    assert _row(store, number=2)["since"] == LONG_AGO


def test_it_is_saved_and_read_back(tmp_path):
    path = tmp_path / ".status.json"
    store = StatusStore(path)
    store.record(1, [_result("rejected", 1, 1)])
    store.save()

    assert _row(StatusStore(path))["since"] == _row(store)["since"]
