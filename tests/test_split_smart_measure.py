"""The measurement keeps the video stream's description for smart cuts, and reads one without it.

The description comes from the ffprobe run the measurement already makes, so it costs nothing.
A measurement made before smart cuts has none and is good for everything else; the cache reads
it as it is. A description that isn't a block drops its entry (a cache: one more measurement),
and a value in one of the wrong shape is no value.
"""

from __future__ import annotations

import datetime as dt

from reefarr.split import measure, smart
from test_hostile_split_measure import RICH
from test_split_measure import PATH, FakeRun

NOW = dt.datetime(2026, 11, 6, 11, 0, tzinfo=dt.timezone.utc)


def _cached(tmp_path, entry):
    path = tmp_path / ".split-measure.json"
    measure.write_cache(path, {116547: entry})
    return measure.read_cache(path)


def test_a_measurement_keeps_the_video_and_reads_it_back(tmp_path):
    entry = measure.measured(PATH, 2, 253835508, NOW, FakeRun(probe=RICH))
    assert entry["video"]["profile"] == "Main" and entry["video"]["level"] == 90
    assert entry["video"]["fps"] == "30000/1001" and entry["video"]["b_frames"] == 2
    assert _cached(tmp_path, entry)[116547] == entry


def test_one_from_before_smart_cuts_is_read_as_it_is(tmp_path):
    entry = measure.measured(PATH, 2, 253835508, NOW, FakeRun(probe=RICH))
    del entry["video"]
    got = _cached(tmp_path, entry)
    assert got[116547] == entry and "video" not in got[116547]


def test_a_description_that_isnt_one_drops_the_entry_and_a_bad_value_is_none(tmp_path):
    entry = measure.measured(PATH, 2, 253835508, NOW, FakeRun(probe=RICH))
    assert _cached(tmp_path, {**entry, "video": "hevc"}) == {}
    got = _cached(tmp_path, {**entry, "video": {**entry["video"], "level": "90", "codec": 7}})
    assert got[116547]["video"] == {**entry["video"], "level": None, "codec": None}
    assert smart.refusal(got[116547]["video"], "matroska,webm") == "this video"
