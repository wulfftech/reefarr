"""The download history (reefarr/history.py): what it keeps, for how long, and
what it makes of a file that isn't what it wrote.

It is the only record of an episode landing once the next run stops wanting it,
so the page's "imported in the last 24 hours" is exactly as good as this file's
reading and pruning. The writers are pinned in test_history_writers.py.
"""

from __future__ import annotations

import datetime as dt
import json
import logging

import pytest

from reefarr import history

NOW = dt.datetime(2026, 11, 21, 6, 0, tzinfo=dt.timezone.utc)


def _event(**over) -> dict:
    return {"tvdb_id": 81189, "series_title": "Hey Arnold!", "season": 5, "number": 18,
            "episode_title": "Arnold's Halloween", "outcome": "imported", "source": "youtube",
            "origin": "cycle", "detail": "Hey.Arnold.S05E18.mkv -> sonarr", **over}


def test_an_event_reads_back_as_it_was_written(tmp_path):
    path = tmp_path / ".history.json"
    history.record(path, **_event(), now=NOW)

    held = history.load(path)

    assert held["started"] == "2026-11-21T06:00:00+00:00"
    assert held["events"] == [{**_event(), "at": "2026-11-21T06:00:00+00:00"}]


def test_the_start_is_the_first_write_and_stays_there(tmp_path):
    path = tmp_path / ".history.json"
    history.record(path, **_event(), now=NOW)
    history.record(path, **_event(number=19), now=NOW + dt.timedelta(hours=3))

    held = history.load(path)

    assert held["started"] == "2026-11-21T06:00:00+00:00"
    assert [e["number"] for e in held["events"]] == [18, 19]


def test_an_event_older_than_the_fortnight_goes_at_the_next_write(tmp_path):
    path = tmp_path / ".history.json"
    history.record(path, **_event(number=1), now=NOW - dt.timedelta(days=14, minutes=1))
    history.record(path, **_event(number=2), now=NOW - dt.timedelta(days=13))
    history.record(path, **_event(number=3), now=NOW)

    assert [e["number"] for e in history.load(path)["events"]] == [2, 3]


def test_past_the_cap_the_oldest_go(tmp_path, monkeypatch):
    monkeypatch.setattr(history, "MAX_EVENTS", 3)
    path = tmp_path / ".history.json"
    for n in range(1, 6):
        history.record(path, **_event(number=n), now=NOW + dt.timedelta(minutes=n))

    assert [e["number"] for e in history.load(path)["events"]] == [3, 4, 5]


def test_no_file_is_no_history_and_no_start(tmp_path):
    """Not zero imported: the page draws no start as nothing counted yet."""
    assert history.load(tmp_path / ".history.json") == {"started": None, "events": []}


@pytest.mark.parametrize("text", ["", "not json", "[]", "null", '{"events": "lots"}', "[[[[" * 5000])
def test_a_file_that_isnt_one_reads_as_none_and_is_left_alone(tmp_path, text):
    path = tmp_path / ".history.json"
    path.write_text(text, encoding="utf-8")

    assert history.load(path)["events"] == []
    assert path.read_text(encoding="utf-8") == text


@pytest.mark.parametrize("bad", [
    {"at": "2026-11-21T05:00:00"},              # no zone: the page subtracts it from an aware now
    {"at": "yesterday"},
    {"at": None},
    {"tvdb_id": 0}, {"tvdb_id": "81189"}, {"tvdb_id": True}, {"tvdb_id": 2 ** 40},
    {"season": -1}, {"season": 1.0}, {"number": None}, {"number": 10 ** 6},
    {"outcome": "grabbed"}, {"outcome": "no-match"}, {"outcome": None},
])
def test_one_bad_event_is_left_out_and_the_rest_are_kept(tmp_path, bad):
    path = tmp_path / ".history.json"
    good = {**_event(), "at": "2026-11-21T05:00:00+00:00"}
    path.write_text(json.dumps({"version": 1, "started": "2026-11-20T00:00:00+00:00",
                                "events": [good, {**good, **bad}, {**good, "number": 19}]}),
                    encoding="utf-8")

    events = history.load(path)["events"]

    assert [e["number"] for e in events] == [18, 19]


def test_the_texts_of_an_event_are_text_or_nothing(tmp_path):
    path = tmp_path / ".history.json"
    path.write_text(json.dumps({"events": [{
        "at": "2026-11-21T05:00:00+00:00", "tvdb_id": 1, "season": 1, "number": 2, "outcome": "failed",
        "series_title": 7, "episode_title": ["x"], "source": {"a": 1}, "origin": None,
        "detail": "y" * 5000}]}), encoding="utf-8")

    (event,) = history.load(path)["events"]

    assert (event["series_title"], event["episode_title"], event["source"], event["origin"]) == ("", "", "", "")
    assert len(event["detail"]) == history.DETAIL_CHARS


def test_a_detail_is_one_line_and_cut_when_written(tmp_path):
    path = tmp_path / ".history.json"
    history.record(path, **_event(detail="a\n  b\t" + "c" * 1000), now=NOW)

    detail = history.load(path)["events"][0]["detail"]

    assert detail.startswith("a b c") and detail.endswith("…")
    assert len(detail) == history.DETAIL_CHARS


def test_a_file_that_cant_be_read_starts_again_from_the_event(tmp_path):
    """And says so with its start, so the page counts from there and not from a
    start the events before it no longer back up."""
    path = tmp_path / ".history.json"
    path.write_text("{ torn", encoding="utf-8")

    history.record(path, **_event(), now=NOW)

    held = history.load(path)
    assert held["started"] == "2026-11-21T06:00:00+00:00"
    assert len(held["events"]) == 1


def test_an_outcome_that_isnt_one_is_the_callers_mistake(tmp_path):
    with pytest.raises(ValueError):
        history.record(tmp_path / ".history.json", **_event(outcome="grabbed"), now=NOW)
    assert not (tmp_path / ".history.json").exists()


def test_note_logs_a_write_that_fails_and_lets_it_go(tmp_path, caplog):
    path = tmp_path / ".history.json"
    path.mkdir()  # nothing can be replaced over a directory

    with caplog.at_level(logging.WARNING, logger="reefarr.history"):
        history.note(path, **_event(), now=NOW)

    assert "couldn't add to the download history" in caplog.text


def test_within_is_the_last_24_hours(tmp_path):
    path = tmp_path / ".history.json"
    for hours_ago, n in ((25, 1), (24, 2), (23, 3), (0, 4)):
        history.record(path, **_event(number=n), now=NOW - dt.timedelta(hours=hours_ago))

    held = history.load(path)

    assert [e["number"] for e in history.within(held, NOW)] == [3, 4]


def test_it_lives_beside_the_status_cache(tmp_path):
    cfg = type("Cfg", (), {"status_cache": tmp_path / "state" / ".status.json"})()
    assert history.path_for(cfg) == tmp_path / "state" / ".history.json"


# ── the loop's words ─────────────────────────────────────────────────────────


def test_the_loops_words_for_an_ending_are_the_historys():
    assert history.outcome_of("grabbed") == "imported"
    for word in history.NOT_LANDED:
        assert history.outcome_of(word) == word
    for word in ("cancelled", "queued", "downloading", "budget", "no-match", "dry-run", "imported", ""):
        assert history.outcome_of(word) is None, word

