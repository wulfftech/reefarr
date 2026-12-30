"""What a smart cut refuses before an approval, how it says so, and what it logs
(reefarr/split/smart.py, rules.py, daemon.py, smartavi.py). No ffmpeg."""

from __future__ import annotations

import pytest

from reefarr.split import rules, smart

from test_split_daemon import box  # noqa: F401
from test_split_smart import TOP_WING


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
