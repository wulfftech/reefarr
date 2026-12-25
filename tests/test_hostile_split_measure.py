"""The splitter's measurement cache in the hostile-state-file matrix (hostile.py).

.split-measure.json is written by the splitter's process alone and read back by it, every cycle,
to decide which files to measure and what each rule proposes. It is a cache: an entry with
anything wrong in it is dropped whole and measured again, and every other entry is kept as it
was. Nothing a hand edit puts in it may make the reader raise or hand on a value of the wrong
kind.
"""

from __future__ import annotations

import datetime as dt

from hostile import Family, assert_holds, run_matrix
from reefarr.split import measure, smart
from test_split_measure import PATH, PROBE, FakeRun

NOW = dt.datetime(2026, 11, 6, 11, 0, tzinfo=dt.timezone.utc)
COUNTS = ("level", "width", "height", "b_frames")


# the trial file's video as ffprobe describes it, so the cached description has words and numbers
RICH = {**PROBE, "streams": [{**PROBE["streams"][0], "profile": "Main", "pix_fmt": "yuv420p",
                              "r_frame_rate": "30000/1001", "field_order": "progressive",
                              "level": 90, "width": 720, "height": 480, "has_b_frames": 2},
                             *PROBE["streams"][1:]]}


def _write(path):
    good = measure.measured(PATH, 2, 253835508, NOW, FakeRun(probe=RICH))
    other = measure.measured(PATH, 2, 129078682, NOW, FakeRun())
    bad = measure.measured(PATH, 2, 300024172, NOW, FakeRun(probe="", probe_exit=1))
    measure.write_cache(path, {116547: good, 116548: other, 125896: bad})


def _contract(got):
    assert isinstance(got, dict)
    for file_id, entry in got.items():
        assert type(file_id) is int and file_id > 0
        assert type(entry["size"]) is int and entry["size"] > 0
        assert dt.datetime.fromisoformat(entry["measured"]).utcoffset() is not None
        if "error" in entry:
            assert isinstance(entry["error"], str) and entry["error"]
            continue
        assert type(entry["duration"]) is float and entry["duration"] > 0
        assert all(type(x) is float for x in [entry["start_time"], *entry["chapters"]])
        assert isinstance(entry["format"], str) and isinstance(entry["vcodec"], str)
        assert type(entry["audio"]) is int
        assert all(len(s) == 2 and all(isinstance(x, str) for x in s) for s in entry["streams"])
        assert [b["k"] for b in entry["boundaries"]] == list(range(1, len(entry["boundaries"]) + 1))
        for b in entry["boundaries"]:
            assert b["lo"] <= b["expect"] <= b["hi"]
            for start, end in b["black"] + b["silence"]:
                assert type(start) is float and type(end) is float and start <= end
            assert all(type(k) is float for k in b["keys"])
        # a smart cut's description of the video: every key, each of its own kind or None
        if "video" in entry:
            assert set(entry["video"]) == set(smart.video_of({}))
            for key, value in entry["video"].items():
                assert value is None or type(value) is (int if key in COUNTS else str)


def _use(got):
    """What the process does with the cache each cycle: decide what to measure again."""
    for entry in got.values():
        measure.wanted(entry, entry["size"], NOW)
        measure.wanted(entry, entry["size"] + 1, NOW + dt.timedelta(days=8))


def test_the_measurement_cache_survives_the_matrix(tmp_path):
    path = tmp_path / "state" / ".split-measure.json"
    path.parent.mkdir()
    fam = Family(
        name="split-measure", path=path,
        write=lambda: _write(path),
        read=measure.read_cache,
        check=_contract,
        use=_use,
        parts=lambda got: {str(k): v for k, v in got.items()},
        # the top level is keyed by Sonarr file id
        keyed=lambda parent: parent == (),
        # the second measurement is the first's shape, there to be left alone
        deep=lambda p: not (p and p[0] == "116548" and len(p) > 1),
    )
    result = run_matrix(fam)
    assert_holds(result)
    assert sorted(measure.read_cache(path)) == [116547, 116548, 125896]
    assert result.variants > 300, result
