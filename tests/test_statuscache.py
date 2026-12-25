"""StatusStore: what happened last time each series was run."""

from __future__ import annotations

import json
import types

from reefarr.statuscache import StatusStore


def _result(status="grabbed", season=1, number=1, episode_title="ep", detail="", strategy="air-date", release="",
            requeued=False):
    return types.SimpleNamespace(
        season=season, number=number, episode_title=episode_title,
        status=status, strategy=strategy, detail=detail, release=release, requeued=requeued,
    )


def test_missing_file_degrades_to_empty_store(tmp_path):
    store = StatusStore(tmp_path / "nope.json")
    assert store.get(1) is None


def test_corrupt_file_degrades_to_empty_store(tmp_path):
    path = tmp_path / "status.json"
    path.write_text("{not json at all", encoding="utf-8")
    store = StatusStore(path)
    assert store.get(1) is None
    # a degraded store still has to be usable, not just non-crashing
    store.record(1, [_result()])
    store.save()
    assert json.loads(path.read_text(encoding="utf-8"))


def test_non_dict_json_degrades_to_empty_store(tmp_path):
    path = tmp_path / "status.json"
    path.write_text("[1, 2, 3]", encoding="utf-8")
    store = StatusStore(path)
    assert store.get(1) is None


def test_record_then_get_round_trips_results(tmp_path):
    store = StatusStore(tmp_path / "status.json")
    store.record(1, [_result(status="grabbed", season=2, number=3, episode_title="Ep 3", detail="ok")])

    state = store.get(1)
    assert state is not None
    assert state["skip_reason"] is None
    assert "last_run" in state
    assert state["results"] == [{
        "season": 2, "number": 3, "episode_title": "Ep 3",
        "status": "grabbed", "strategy": "air-date", "detail": "ok", "release": "",
        "since": state["last_run"],
    }]


def test_record_with_skip_reason_and_no_results(tmp_path):
    store = StatusStore(tmp_path / "status.json")
    store.record(1, [], skip_reason="unmonitored in sonarr")

    state = store.get(1)
    assert state["skip_reason"] == "unmonitored in sonarr"
    assert state["results"] == []


def test_record_overwrites_the_previous_run_for_that_series(tmp_path):
    store = StatusStore(tmp_path / "status.json")
    store.record(1, [_result(status="failed")])
    store.record(1, [_result(status="grabbed")])

    state = store.get(1)
    assert len(state["results"]) == 1
    assert state["results"][0]["status"] == "grabbed"


def test_other_series_are_untouched_by_a_record_call(tmp_path):
    store = StatusStore(tmp_path / "status.json")
    store.record(1, [_result(status="grabbed")])
    store.record(2, [_result(status="failed")])

    assert store.get(1)["results"][0]["status"] == "grabbed"
    assert store.get(2)["results"][0]["status"] == "failed"


def test_save_then_load_round_trips(tmp_path):
    path = tmp_path / "status.json"
    store = StatusStore(path)
    store.record(1, [_result(status="grabbed")])
    store.save()

    reloaded = StatusStore(path)
    assert reloaded.get(1)["results"][0]["status"] == "grabbed"


def test_save_writes_exactly_one_file(tmp_path):
    path = tmp_path / "status.json"
    store = StatusStore(path)
    store.record(1, [_result()])
    store.save()

    assert list(tmp_path.iterdir()) == [path]  # no leftover .tmp file after a clean save
