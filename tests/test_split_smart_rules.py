"""Smart cuts in the proposal: a file refused today for want of a keyframe at its black.

With split.smart_cut on, middle and two_cuts cut such a file anyway: piece k+1 starts in the
middle of the black, where piece k ends, and is re-encoded from there to the next keyframe, at
most smart.MAX_SECONDS on. Only where the file's video can be matched: a file whose video can't
is refused with the reason it can't, and a file measured before smart cuts (no description of its
video) waits to be measured again. Every other file is proposed exactly as it is with the switch
off, so no approval already given moves.
"""

from __future__ import annotations

import pytest

from reefarr.config import SplitRule
from reefarr.split import measure, rules, smart
from test_split_rules import ARTHUR, LOUD_HOUSE, box  # noqa: F401
from test_split_smart import TOP_WING

H264 = smart.video_of(TOP_WING)
HEVC = smart.video_of({**TOP_WING, "codec_name": "hevc", "profile": "Main", "level": 93})


def _with(m, video=HEVC):
    return {**m, "video": video}


def _one(blacks, keys, duration=1600.0, fmt="matroska,webm", video=H264):
    (w,) = measure.windows(duration, 2)
    m = {"duration": duration, "format": fmt,
         "boundaries": [{**w, "black": blacks, "keys": keys,
                         "silence": [[b[0] - 0.1, b[1] + 0.1] for b in blacks]}]}
    if video is not None:
        m["video"] = video
    return m


# ── the real files ───────────────────────────────────────────────────────────


def test_arthur_by_middle_is_cut_smart_to_its_next_keyframe(box):  # noqa: F811
    """Its keyframes are 10.43 s apart: none in or just before the black at 12:37, so piece 2
    opens in the middle of the black and is re-encoded to the next one."""
    m = _with(box[101])
    off = rules.propose(101, m, 2, SplitRule(), 2)
    assert off.reason == "no keyframe within 2 s of the black at 12:37" and not off.remeasure
    got = rules.propose(101, m, 2, SplitRule(), 2, smart_cut=True)
    assert got.proposed, got.reason
    (cut,) = got.cuts
    b = m["boundaries"][0]
    middle = round((cut.black[0] + cut.black[1]) / 2, 3)
    after = min(k for k in b["keys"] if k > middle)
    assert (cut.kind, cut.start, cut.end) == ("smart", middle, middle)
    assert cut.opens == pytest.approx(after - middle, abs=0.001) and 0 < cut.opens <= 10.43
    assert got.pieces == [[0.0, middle], [middle, m["duration"]]]


def test_a_file_cut_clean_is_the_same_with_smart_cuts_on(box):  # noqa: F811
    """The trial file, Arthur by its own rule, The Loud House: nothing that is proposed today
    moves, cut or digest, so no approval does."""
    for file_id, rule in ((107, SplitRule()), (101, ARTHUR), (108, LOUD_HOUSE),
                          (110, LOUD_HOUSE)):
        m = _with(box[file_id])
        before = rules.propose(file_id, m, 2, rule, 2)
        after = rules.propose(file_id, m, 2, rule, 2, smart_cut=True)
        assert after == before and rules.digest([after]) == rules.digest([before])


def test_fixed_has_no_black_to_start_a_piece_in(box):  # noqa: F811
    m = _with(box[109])
    assert rules.propose(109, m, 2, LOUD_HOUSE, 2, smart_cut=True).reason == \
        "no keyframe within 2 s of 11:15"


def test_a_file_measured_before_smart_cuts_is_measured_again(box):  # noqa: F811
    """Older measurements have no description of the video: it is asked for, once."""
    got = rules.propose(101, box[101], 2, SplitRule(), 2, smart_cut=True)
    assert got.reason == ("no keyframe within 2 s of the black at 12:37; "
                          "measuring it again for a smart cut")
    assert got.remeasure and not got.proposed
    # and only for the file that wants one: one cut clean has nothing to wait for
    assert not rules.propose(107, box[107], 2, SplitRule(), 2, smart_cut=True).remeasure
    assert not rules.propose(101, box[101], 2, SplitRule(), 2).remeasure


# ── what is refused ──────────────────────────────────────────────────────────


@pytest.mark.parametrize("video, fmt, said", [
    ({**H264, "field_order": "tt"}, "matroska,webm", "interlaced H.264"),
    ({**H264, "codec": "hevc", "profile": "Main", "field_order": "tt", "level": 93},
     "mpegts", "interlaced HEVC"),
    ({**H264, "profile": "High 4:2:2", "pix_fmt": "yuv422p"}, "matroska,webm", "H.264 High 4:2:2"),
    ({**H264, "codec": "mpeg4", "profile": "Advanced Simple Profile", "b_frames": 1},
     "matroska,webm", "MPEG-4 with B-frames"),
    (H264, "avi", "H.264 in AVI"),
])
def test_video_that_cant_be_matched_is_left_out_saying_why(video, fmt, said):
    m = _one([[795.0, 796.0]], [780.0, 800.0], fmt=fmt, video=video)
    got = rules.propose(1, m, 2, SplitRule(), 2, smart_cut=True)
    assert got.reason == f"no keyframe within 2 s of the black at 13:15, and a smart cut can't match {said}"
    assert not got.remeasure


@pytest.mark.parametrize("keys, said", [
    ([780.0, 795.5 + smart.MAX_SECONDS + 0.01],
     "no keyframe within 2 s of the black at 13:15, nor one within 15 s after it for a smart cut"),
    ([780.0], "no keyframe within 2 s of the black at 13:15, nor one within 15 s after it for a "
              "smart cut"),
])
def test_a_keyframe_too_far_after_the_black_is_none(keys, said):
    assert rules.propose(1, _one([[795.0, 796.0]], keys), 2, SplitRule(), 2,
                         smart_cut=True).reason == said


def test_the_next_keyframe_at_the_most_it_may_be():
    got = rules.propose(1, _one([[795.0, 796.0]], [780.0, 795.5 + smart.MAX_SECONDS]), 2,
                        SplitRule(), 2, smart_cut=True)
    assert got.proposed and got.cuts[0].opens == smart.MAX_SECONDS


def test_a_keyframe_inside_the_black_or_a_lead_is_still_a_stream_copy():
    m = _one([[795.0, 796.0]], [780.0, 795.8, 800.0])
    assert rules.propose(1, m, 2, SplitRule(), 2, smart_cut=True).cuts[0].kind == "clean"
    m = _one([[795.0, 796.0]], [780.0, 793.5, 800.0])
    assert rules.propose(1, m, 2, SplitRule(), 2, smart_cut=True).cuts[0].kind == "lead"


# ── two_cuts ─────────────────────────────────────────────────────────────────


@pytest.mark.parametrize("stretch, end", [("first", 811.5), ("dropped", 700.5)])
def test_two_cuts_starts_the_piece_in_its_second_moment(stretch, end):
    """No keyframe from the first moment's end to the second's: piece 2 opens in the second's
    black, and piece 1 ends where the rule ends it."""
    m = _one([[700.0, 701.0], [811.0, 812.0]], [690.0, 820.0])
    got = rules.propose(1, m, 2, SplitRule(rule="two_cuts", at=700.0, stretch=stretch), 2,
                        smart_cut=True)
    (cut,) = got.cuts
    assert (cut.kind, cut.start, cut.end, cut.opens) == ("smart", 811.5, end, 8.5)
    assert cut.stretch == [701.0, 811.0] and cut.black == [811.0, 812.0]


def test_two_cuts_with_the_stretch_on_the_second_starts_in_the_first_moment():
    m = _one([[700.0, 701.0], [811.0, 812.0]], [690.0, 705.0])
    got = rules.propose(1, m, 2, SplitRule(rule="two_cuts", at=700.0, stretch="second"), 2,
                        smart_cut=True)
    (cut,) = got.cuts
    assert (cut.kind, cut.start, cut.end, cut.opens) == ("smart", 700.5, 700.5, 4.5)


def test_a_join_of_three_that_waits_for_a_measurement_names_itself():
    windows = measure.windows(3000.0, 3)
    m = {"duration": 3000.0, "format": "matroska,webm", "boundaries": [
        {**w, "black": [[w["expect"] + 10, w["expect"] + 11]],
         "silence": [[w["expect"] + 9, w["expect"] + 12]], "keys": [w["expect"] + 20]}
        for w in windows]}
    got = rules.propose(7, m, 3, SplitRule(), 2, smart_cut=True)
    assert got.reason.startswith("join 1: ") and got.remeasure
    got = rules.propose(7, {**m, "video": H264}, 3, SplitRule(), 2, smart_cut=True)
    assert [c.kind for c in got.cuts] == ["smart", "smart"]
    assert [c.start for c in got.cuts] == [1010.5, 2010.5]
