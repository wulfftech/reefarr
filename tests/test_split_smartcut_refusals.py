"""What a smart cut refuses before an approval, how it says so, and what it logs
(reefarr/split/smart.py, rules.py, daemon.py, smartavi.py). No ffmpeg."""

from __future__ import annotations

import pytest

from reefarr.split import cut, rules, smart, smartavi

from test_split_daemon import box  # noqa: F401
from test_split_smart import TOP_WING
from test_split_smart_daemon import _old, _ready


def _avi(streams, start_time=0.0):
    video = smart.video_of({**TOP_WING, "codec_name": "mpeg4", "has_b_frames": 1,
                            "profile": "Advanced Simple Profile", "r_frame_rate": "25/1",
                            "pix_fmt": "yuv420p", "field_order": "progressive"})
    return {"format": "avi", "video": video, "start_time": start_time,
            "streams": [["video", "mpeg4"], *(["audio", c] for c in streams)]}


@pytest.mark.parametrize("measurement, said", [
    (_avi(["mp3", "ac3", "mp2", "pcm_s16le"]), None),
    (_avi(["mp3", "aac"]), "aac audio in an AVI"),
    (_avi(["wmav2"]), "wmav2 audio in an AVI"),
    (_avi(["mp3"], 0.5), "an AVI that doesn't start at 0"),
])
def test_what_an_avis_measurement_says_is_refused_before_an_approval(measurement, said):
    from reefarr.config import SplitRule
    assert smart.refusal_of(measurement) == said
    got = rules.propose(1, {**_old(), **measurement}, 2, SplitRule(), 2, smart_cut=True)
    assert got.proposed is (said is None)
    if said:
        assert got.reason.endswith(f"a smart cut can't match {said}")


def test_files_refused_for_one_thing_share_one_line_of_the_log(box):  # noqa: F811
    d, raw, *_ = box
    vc1 = smart.video_of({**TOP_WING, "codec_name": "vc1"})
    ids = (116547, 116548, 195801, 195802)
    cache = {i: _old(1350.0 if i > 190000 else 1418.0, video=vc1) for i in ids}
    d.store.say("an older line")
    _ready(d, raw, True, {116547: cache[116547]})
    for i in ids[1:]:
        d.cache[i] = cache[i]
        d.propose_all()
    d.propose_all()
    lines = [e["line"] for e in d.store.data["log"]]
    said = [line for line in lines if "a smart cut" in line]
    assert said == ["4 files left out: a smart cut can't match vc1 video"]
    assert "an older line" in lines


def test_an_avi_under_another_name_is_told_what_name_it_needs(tmp_path):
    with pytest.raises(cut.CutError, match="unless the file's name ends in .avi"):
        smartavi.piece("x.divx", None, 0.0, True, {}, 0.0, tmp_path / "p.divx", ".divx", None)


def test_an_avi_that_doesnt_start_at_0_is_refused_at_the_cut_too(tmp_path):
    with pytest.raises(cut.CutError, match="an AVI that doesn't start at 0"):
        smartavi.piece("x.avi", None, 0.0, True, {}, 0.5, tmp_path / "p.avi", ".avi", None)


def _decoded(times, key_at):
    return [(t, "I" if i == key_at else "P", False) for i, t in enumerate(times)]


def test_frames_of_an_avi_unevenly_spaced_before_its_keyframe_are_refused():
    times = [1.0, 1.04, 1.12, 1.16]
    with pytest.raises(cut.CutError, match="aren't evenly spaced"):
        smartavi.plan(_decoded(times, 3), [(1.12, 4000, True)], 1.0, 0.04)


@pytest.mark.parametrize("leading", [smartavi.MOST_LEADING, smartavi.MOST_LEADING + 1])
def test_only_so_many_b_frames_may_show_before_an_avis_keyframe(leading):
    times = [1.0 + 0.04 * i for i in range(20)]
    # the keyframe shows at the 10th frame on, its chunk `leading` + 1 frames earlier
    chunk = times[10] - (leading + 1) * 0.04
    args = (_decoded(times, 10), [(chunk, 4000, True)], 1.0, 0.04)
    if leading <= smartavi.MOST_LEADING:
        assert smartavi.plan(*args).leading == leading
    else:
        with pytest.raises(cut.CutError, match="couldn't be found in the file"):
            smartavi.plan(*args)
