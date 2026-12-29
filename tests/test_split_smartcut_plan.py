"""A smart cut's plan and its checks, with ffmpeg and ffprobe faked (reefarr/split/smartcut.py).

From the original's packets around the cut: the piece starts on the first frame at the cut, the
copy on the first keyframe after it, and the frames between are re-encoded; they have to be
evenly spaced, the keyframe at most smart.MAX_SECONDS on. The keyframe's decode delay sets the
re-encode's decode times back, so they keep rising across the join, and frames after the keyframe
that show before it (an open GOP) are dropped from the copy. The re-encode is decoded from a
second before the last keyframe ahead of the cut, which an MPEG-TS seek lands on.

Every piece is then held to the original: its video's codec, profile, level, pixel format, size,
aspect, frame rate, field order and time base, its frames evenly spaced across the join with a
keyframe on it, its audio starting with its video, and every re-encoded frame the original's.
"""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest

from reefarr.split import cut, smart, smartcut
from test_split_smart import TOP_WING

STEP = 0.04
VIDEO = smart.video_of({**TOP_WING, "r_frame_rate": "25/1", "avg_frame_rate": "25/1"})


def _frames(lo, hi, keys, delay=0.08):
    """(shows, decoded, keyframe) for every frame from lo to hi at 25 fps, in the order they show."""
    n = round((hi - lo) / STEP)
    out = []
    for i in range(n):
        t = round(lo + i * STEP, 3)
        out.append((t, round(t - delay, 3), any(abs(t - k) < 0.001 for k in keys)))
    return out


# ── the plan ─────────────────────────────────────────────────────────────────


def test_the_piece_starts_on_the_first_frame_at_the_cut_and_copies_from_the_next_keyframe():
    found = _frames(20.0, 30.0, [20.0, 28.0])
    p = smartcut.plan(found, 25.52, STEP)
    assert (p.start, p.key, p.frames) == (25.52, 28.0, 62)
    assert p.delay == pytest.approx(0.08) and p.leading == 0
    # a second before the last keyframe ahead of the start, which decoding has to begin from
    assert p.seek == 19.0


def test_a_cut_between_frames_starts_on_the_nearer():
    assert smartcut.plan(_frames(20.0, 30.0, [20.0, 28.0]), 25.535, STEP).start == 25.52
    p = smartcut.plan(_frames(20.0, 30.0, [20.0, 28.0]), 25.545, STEP)
    assert p.start == 25.56 and p.frames == 61


def test_the_frames_an_open_gop_shows_before_its_keyframe_are_counted():
    # in file order: the keyframe, then the two B-frames that show before it, then on
    found = _frames(20.0, 27.92, [20.0]) + [(28.0, 27.92, True), (27.92, 27.96, False),
                                            (27.96, 28.0, False), (28.04, 28.04, False)]
    p = smartcut.plan(found, 25.52, STEP)
    assert (p.key, p.frames, p.leading) == (28.0, 62, 2) and p.delay == pytest.approx(0.08)


def test_no_keyframe_before_the_start_seeks_as_far_back_as_a_re_encode_goes():
    p = smartcut.plan(_frames(24.0, 30.0, [28.0]), 25.52, STEP)
    assert p.seek == round(25.52 - smart.MAX_SECONDS - 1.0, 3)


@pytest.mark.parametrize("found, said", [
    (_frames(25.6, 30.0, [28.0]), "the frames at the cut at 0:26 couldn't be read"),
    (_frames(20.0, 30.0, [20.0]), "no keyframe after the cut at 0:26"),
    (_frames(20.0, 45.0, [20.0, 40.6]), "the next keyframe is 15.1 s after the cut"),
    ([f for f in _frames(20.0, 30.0, [20.0, 28.0]) if f[0] != 26.0],
     "the frames from 0:26 to the keyframe at 28.00 s aren't evenly spaced"),
    (_frames(20.0, 30.0, [20.0, 28.0]) + [(26.0, 25.9, False)],
     "the frames from 0:26 to the keyframe at 28.00 s aren't evenly spaced"),
])
def test_frames_that_cant_be_re_encoded_as_they_stand_stop_the_file(found, said):
    with pytest.raises(cut.CutError, match=said):
        smartcut.plan(found, 25.52, STEP)


# ── the copy, the join ───────────────────────────────────────────────────────


def _plan(leading=0):
    return smartcut.Plan(25.52, 28.0, 62, STEP, 0.08, leading, 19.0)


def test_the_copy_drops_what_shows_before_its_keyframe_without_a_comma():
    """Its times are counted from the seek, 28.2 s: the keyframe is at -0.2 s on them."""
    got = smartcut.tail_filters("hevc", _plan(leading=2), 28.2, b"")
    assert got == ["-bsf:v", "noise=drop=floor((pts*tb-(-0.220000))/1000000)"]
    assert "," not in got[1]


@pytest.mark.parametrize("codec, key, got", [
    ("mpeg4", b"\x00\x00\x01\xb6\x10", ["-bsf:v", "dump_extra=freq=keyframe"]),
    ("mpeg4", b"\x00\x00\x01\x20\x08\x00\x00\x01\xb6\x10", []),
    ("h264", b"", [])])
def test_the_copy_carries_the_originals_header_where_the_codec_needs_it(codec, key, got):
    assert smartcut.tail_filters(codec, _plan(), 28.2, key) == got


def test_both_filters_are_one_chain():
    got = smartcut.tail_filters("mpeg2video", _plan(leading=1), 28.2, b"\x00\x00\x01\x00\x00\x0f")
    assert got[1].split(",")[1] == "dump_extra=freq=keyframe" and got[1].startswith("noise=")


@pytest.mark.parametrize("first, ok", [
    ([(1.4, 1.32, True), (1.52, 1.36, False), (1.44, 1.40, False)], True),
    ([(1.4, 1.32, True), (1.32, 1.36, False)], False),     # a frame showing before the keyframe
    ([(1.4, 1.32, False)], False),                         # not a keyframe
    ([], False)])
def test_the_copy_opens_on_its_keyframe(first, ok):
    if ok:
        smartcut._copied_from_its_keyframe(first, _plan())
    else:
        with pytest.raises(cut.CutError, match="doesn't start on it"):
            smartcut._copied_from_its_keyframe(first, _plan())


def test_the_piece_takes_its_video_from_the_join_and_the_rest_from_the_original(tmp_path):
    cmd = smartcut.final_command("/TV/a.mkv", tmp_path / "join.ffconcat", tmp_path / "piece2.mkv",
                                 25.52, 680.0, ".mkv", VIDEO)
    assert cmd[:4] == ["-f", "concat", "-i", str(tmp_path / "join.ffconcat")]
    assert cmd[4:8] == ["-ss", "25.520000", "-i", "/TV/a.mkv"]
    assert cmd[cmd.index("-map"):cmd.index("-map") + 6] == ["-map", "0:v:0", "-map", "1",
                                                            "-map", "-1:V"]
    # the sound from the piece's first frame on, nothing before it
    assert cmd[cmd.index("-copypriorss") + 1] == "0" and cmd[cmd.index("-c") + 1] == "copy"
    assert cmd[cmd.index("-map_chapters") + 1] == "-1" and "title=" in cmd
    assert cmd[cmd.index("-field_order:v") + 1] == "progressive"
    assert cmd[-3:] == ["-t", "680.000", str(tmp_path / "piece2.mkv")]
    assert "-tag:v" not in cmd and "-video_track_timescale" not in cmd


def test_an_mp4_piece_keeps_the_originals_tag_and_timescale_and_the_last_runs_to_the_end(tmp_path):
    video = {**VIDEO, "tag": "hvc1", "time_base": "1/12800", "field_order": None}
    cmd = smartcut.final_command("/TV/a.mp4", tmp_path / "j", tmp_path / "piece2.mp4", 25.52,
                                 None, ".mp4", video)
    assert cmd[cmd.index("-tag:v") + 1] == "hvc1"
    assert cmd[cmd.index("-video_track_timescale") + 1] == "12800"
    assert "-t" not in cmd and "-field_order:v" not in cmd
    # its edit list is kept: there is nothing before the first frame for it to hide
    assert "-use_editlist" not in cmd


# ── the checks ───────────────────────────────────────────────────────────────


class FakeProbe:
    """ffprobe on the finished piece: its video as `video`, its streams' starts, its packets."""

    def __init__(self, video=None, starts=(0.0, 0.016), packets=None, psnr=None, decoded=None,
                 decode_said=""):
        self.video = {**TOP_WING, "r_frame_rate": "25/1", "avg_frame_rate": "25/1",
                      **(video or {})}
        self.starts = starts
        self.packets = packets if packets is not None else _frames(0.0, 4.0, [0.0, 2.48])
        self.psnr = psnr
        # what a decode of the piece gives: its frames in the order they show, unless said
        self.decoded = decoded if decoded is not None else sorted(p for p, _, _ in self.packets)
        self.decode_said = decode_said
        self.commands = []

    def __call__(self, command, timeout):
        self.commands.append(command)
        if command[0] == "ffmpeg":
            return subprocess.CompletedProcess(command, 0, self.psnr or "", "")
        if "-select_streams" in command and "V:0" in command and "-print_format" in command:
            return subprocess.CompletedProcess(command, 0, json.dumps({"streams": [self.video]}), "")
        if "stream=codec_type,start_time" in command:
            v, a = self.starts
            streams = [{"codec_type": "video", "start_time": str(v)}]
            if a is not None:
                streams.append({"codec_type": "audio", "start_time": str(a)})
            return subprocess.CompletedProcess(command, 0, json.dumps({"streams": streams}), "")
        if "frame=best_effort_timestamp_time" in command:
            return subprocess.CompletedProcess(
                command, 0, "".join(f"{t:.6f}\n" for t in self.decoded), self.decode_said)
        lines = "".join(f"{p:.6f},{d:.6f},{'K_' if k else '__'}\n" for p, d, k in self.packets)
        return subprocess.CompletedProcess(command, 0, lines, "")


PIECE = Path("piece2.mkv")


def test_a_piece_as_planned_passes():
    smartcut.check(PIECE, VIDEO, _plan(), FakeProbe())


@pytest.mark.parametrize("change, key", [
    ({"codec_name": "hevc"}, "codec"), ({"profile": "Main"}, "profile"), ({"level": 30}, "level"),
    ({"pix_fmt": "yuvj420p"}, "pix_fmt"), ({"width": 1278}, "width"), ({"height": 718}, "height"),
    ({"sample_aspect_ratio": "4:3"}, "sar"), ({"r_frame_rate": "50/1"}, "fps"),
    ({"field_order": "unknown"}, "field_order"), ({"time_base": "1/90000"}, "time_base")])
def test_a_piece_whose_video_isnt_the_originals_stops_the_file(change, key):
    with pytest.raises(cut.CutError, match=f"piece2.mkv's video isn't the original's: its {key} is"):
        smartcut.check(PIECE, VIDEO, _plan(), FakeProbe(video=change))


@pytest.mark.parametrize("starts, ok", [((0.0, 0.1), True), ((0.08, 0.0), True),
                                        ((0.0, 0.11), False), ((0.2, 0.0), False),
                                        ((0.0, None), True)])
def test_a_piece_whose_audio_doesnt_start_with_its_video_stops_the_file(starts, ok):
    run = FakeProbe(starts=starts)
    if ok:
        smartcut.check(PIECE, VIDEO, _plan(), run)
    else:
        with pytest.raises(cut.CutError, match="audio starts"):
            smartcut.check(PIECE, VIDEO, _plan(), run)


def test_a_piece_with_a_frame_missing_or_doubled_at_the_join_stops_the_file():
    missing = [f for f in _frames(0.0, 4.0, [0.0, 2.48]) if f[0] != 2.44]
    with pytest.raises(cut.CutError, match="aren't evenly spaced across the join"):
        smartcut.check(PIECE, VIDEO, _plan(), FakeProbe(packets=missing))
    doubled = _frames(0.0, 4.0, [0.0, 2.48]) + [(2.48, 2.4, False)]
    with pytest.raises(cut.CutError, match="aren't evenly spaced across the join"):
        smartcut.check(PIECE, VIDEO, _plan(), FakeProbe(packets=doubled))


def test_a_piece_with_no_keyframe_where_the_copy_starts_stops_the_file():
    with pytest.raises(cut.CutError, match="no keyframe where the copy starts"):
        smartcut.check(PIECE, VIDEO, _plan(), FakeProbe(packets=_frames(0.0, 4.0, [0.0, 2.52])))


def test_a_piece_that_decodes_out_of_order_or_with_errors_stops_the_file():
    """The packets in order and the frames not: an HEVC copy decoded with the re-encode's
    parameter sets comes out in the order it is decoded (2.64 before 2.56)."""
    shown = sorted(p for p, _, _ in _frames(0.0, 4.0, [0.0, 2.48]))
    swapped = shown[:63] + [2.64, 2.56] + shown[65:]
    for run in (FakeProbe(decoded=swapped), FakeProbe(decode_said="[hevc] Could not find ref"),
                FakeProbe(decoded=[t for t in shown if abs(t - 2.48) > 0.01])):
        with pytest.raises(cut.CutError, match="doesn't decode in order across the join"):
            smartcut.check(PIECE, VIDEO, _plan(), run)


def test_the_join_is_read_through_and_a_second_past():
    run = FakeProbe()
    smartcut.check(PIECE, VIDEO, _plan(), run)
    (read,) = [c for c in run.commands if "packet=pts_time,dts_time,flags" in c]
    assert read[read.index("-read_intervals") + 1] == "%3.480"
    (decode,) = [c for c in run.commands if "frame=best_effort_timestamp_time" in c]
    assert decode[decode.index("-read_intervals") + 1] == "%3.480"


def _psnr(values):
    return "".join(f"n:{i} mse_avg:0.1 psnr_avg:{v} psnr_y:{v}\n" for i, v in enumerate(values, 1))


@pytest.mark.parametrize("values, said", [
    (["inf"] * 30 + ["41.20"] * 32 + ["12.0"], None),     # the 63rd line is past the frames asked
    (["inf"] * 30 + ["41.20"] * 31 + ["24.9"], r"isn't the original's frames \(25 dB\)"),
    (["inf"] * 61, "couldn't compare"),
])
def test_every_re_encoded_frame_has_to_be_the_originals(values, said):
    run = FakeProbe(psnr=_psnr(values))
    if said is None:
        smartcut._looks_like(run, Path("head.ts"), ["-i", "/TV/a.mkv"], 25.52, _plan())
    else:
        with pytest.raises(cut.CutError, match=said):
            smartcut._looks_like(run, Path("head.ts"), ["-i", "/TV/a.mkv"], 25.52, _plan())


@pytest.mark.parametrize("times, woven", [((25.52, 25.56), [False, True]),
                                          ((25.48, 25.52, 25.56, 25.60), [False, True])])
def test_the_frames_to_be_re_encoded_are_picked_by_their_time(times, woven):
    """A read from a time starts at the keyframe before it: what is before the piece's first
    frame or at the keyframe isn't one of them."""
    def run(command, timeout):
        got = [{"best_effort_timestamp_time": f"{t:.6f}", "interlaced_frame": int(t == 25.56),
                "top_field_first": 0} for t in times]
        return subprocess.CompletedProcess(command, 0, json.dumps({"frames": got}), "")
    p = smartcut.Plan(25.52, 25.60, 2, 0.04, 0.0, 0, 19.0)
    assert [i for i, _ in smartcut.stretch_frames("/TV/a.avi", p, 0.0, run)] == woven
