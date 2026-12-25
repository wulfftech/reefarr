"""A cached probe failure is aged by the day it was probed, so one dated ahead never ages.

lookup() serves a failure until `today - probed` reaches probe_retry_days, and for
a date ahead of today that is a negative number of days: the video is refused
and never asked about again, until the calendar catches up with the date on it.
A hand edit can put any year there, and so can a container whose clock was wrong
when it wrote the entry. Read as not cached, it is one re-probe, which is what
every other entry this reader cannot use costs.
"""

from __future__ import annotations

import datetime as dt
import json

import pytest

from reefarr.probecache import ProbeCache


def _day(offset: int) -> str:
    """The date `offset` days from today, which is asked when it is wanted so that
    a suite that runs across midnight is not off by one."""
    return (dt.date.today() + dt.timedelta(days=offset)).isoformat()


def _cache(tmp_path, probed: str) -> ProbeCache:
    path = tmp_path / "probe.json"
    path.write_text(json.dumps({"youtube:v": {"failed": True, "probed": probed, "reason": "This video is DRM protected"}}),
                    encoding="utf-8")
    return ProbeCache(path)


@pytest.mark.parametrize("probed", ["9999-12-31", "2999-01-01", "2200-06-01"])
def test_a_failure_dated_years_ahead_is_a_reprobe_and_not_a_refusal_for_ever(tmp_path, probed):
    assert _cache(tmp_path, probed).lookup("youtube:v", 7) is None


def test_a_failure_dated_two_days_ahead_is_a_reprobe(tmp_path):
    assert _cache(tmp_path, _day(2)).lookup("youtube:v", 7) is None


def test_a_failure_dated_tomorrow_is_still_served_since_a_time_zone_can_write_one(tmp_path):
    """The container's TZ moved between two runs: its date is a day ahead of what
    it now calls today. Nothing else than that writes a date after today."""
    assert _cache(tmp_path, _day(1)).lookup("youtube:v", 7)["failed"] is True


def test_a_failure_from_today_is_served_and_one_past_the_window_is_not(tmp_path):
    assert _cache(tmp_path, _day(0)).lookup("youtube:v", 7)["reason"] == "This video is DRM protected"
    assert _cache(tmp_path, _day(-7)).lookup("youtube:v", 7) is None
    assert _cache(tmp_path, _day(-6)).lookup("youtube:v", 7) is not None


def test_the_ones_beside_it_are_kept_and_the_next_save_writes_only_what_was_read(tmp_path):
    path = tmp_path / "probe.json"
    path.write_text(json.dumps({
        "youtube:ahead": {"failed": True, "probed": "9999-12-31"},
        "youtube:today": {"failed": True, "probed": _day(0)},
        "youtube:ok": {"air_date": "2026-08-17", "duration": 1800, "probed": "9999-12-31"},
    }), encoding="utf-8")
    cache = ProbeCache(path)

    assert cache.lookup("youtube:today", 7) is not None
    # a success is a fact about the video and is never aged, so its date is left as it is
    assert cache.lookup("youtube:ok", 7)["duration"] == 1800
    cache.save()
    assert sorted(json.loads(path.read_text(encoding="utf-8"))) == ["youtube:ok", "youtube:today"]
