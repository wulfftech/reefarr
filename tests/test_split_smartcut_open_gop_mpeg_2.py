"""An MPEG-2 open GOP's leading B-frames are dropped from the copy by counting from the copy's own
first packet, the keyframe, whatever times ffmpeg puts on the copy."""

from __future__ import annotations

from reefarr.split import smartcut


def test_an_mpeg_2_copys_leading_frames_are_counted_from_its_own_first():
    """Not from the seek: ffmpeg 6.1 leaves an MPEG-TS original's start time on the copy's times."""
    p = smartcut.Plan(25.52, 28.0, 62, 0.04, 0.08, 1, 19.0)
    assert smartcut.tail_filters("mpeg2video", p, 28.2, b"\x00\x00\x01\xb3") == \
        ["-bsf:v", "noise=drop=floor(((pts-startpts)*tb+0.020000)/1000000)"]
