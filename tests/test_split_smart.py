"""What a smart cut can match, and how its parts join: the pure half (reefarr/split/smart.py).

A smart cut re-encodes a piece from the cut to the next keyframe with the encoder set up from the
original's own video stream, and refuses what it can't match safely rather than guessing:
interlaced video, HDR, a profile the encoder can't make, MPEG-4 with B-frames, a codec in a
container the piece can't be joined in. The parameter sets are put right in the raw stream: an
H.264 re-encode gets an SPS id of its own and the original's in front of it, an HEVC one an
end-of-sequence NAL after it, an MPEG-2 one a sequence end code.
"""

from __future__ import annotations

from fractions import Fraction

import pytest

from reefarr.split import smart

MKV, MP4, TS, AVI = "matroska,webm", "mov,mp4,m4a,3gp,3g2,mj2", "mpegts", "avi"

# Top Wing's video, as ffprobe described a WEBRip-720p file: H.264 High, 23.976 fps, progressive
TOP_WING = {"codec_name": "h264", "profile": "High", "pix_fmt": "yuv420p",
            "sample_aspect_ratio": "1:1", "r_frame_rate": "24000/1001",
            "avg_frame_rate": "24000/1001", "field_order": "progressive", "time_base": "1/1000",
            "codec_tag_string": "[0][0][0][0]", "color_range": "tv", "color_space": "bt709",
            "color_transfer": "bt709", "color_primaries": "bt709", "level": 31, "width": 1280,
            "height": 720, "has_b_frames": 2}


def _video(**changes):
    return smart.video_of({**TOP_WING, **changes})


# ── what is kept ─────────────────────────────────────────────────────────────


def test_the_video_stream_is_kept_under_its_own_names():
    assert _video() == {"codec": "h264", "profile": "High", "pix_fmt": "yuv420p", "sar": "1:1",
                        "fps": "24000/1001", "avg_fps": "24000/1001", "field_order": "progressive",
                        "time_base": "1/1000", "tag": "[0][0][0][0]", "color_range": "tv",
                        "color_space": "bt709", "color_transfer": "bt709",
                        "color_primaries": "bt709", "level": 31, "width": 1280, "height": 720,
                        "b_frames": 2}


@pytest.mark.parametrize("changes, key", [
    ({"profile": "unknown"}, "profile"), ({"field_order": "N/A"}, "field_order"),
    ({"pix_fmt": "x" * 65}, "pix_fmt"), ({"codec_name": "h264\n"}, "codec"),
    ({"level": -99}, "level"), ({"width": True}, "width"), ({"height": 2.5}, "height"),
    ({"has_b_frames": "2"}, "b_frames")])
def test_a_value_ffprobe_didnt_give_is_none(changes, key):
    assert _video(**changes)[key] is None


def test_the_cache_reads_back_what_it_kept_and_nothing_else():
    kept = _video()
    assert smart.read_video(kept) == kept
    assert smart.read_video({**kept, "width": "1280", "codec": ["h264"], "extra": 1}) == {
        **kept, "width": None, "codec": None}
    assert smart.read_video("h264") is None and smart.read_video(None) is None


@pytest.mark.parametrize("text, got", [("24000/1001", Fraction(24000, 1001)), ("25/1", 25),
                                       ("2997:125", Fraction(2997, 125)), ("0/0", None),
                                       ("1/0", None), ("301/1", None), ("25", None), (25, None)])
def test_a_rate_is_the_fraction_it_says(text, got):
    assert smart.rate(text) == got


# ── what is refused ──────────────────────────────────────────────────────────


@pytest.mark.parametrize("video, fmt", [
    (_video(), MKV), (_video(), MP4), (_video(), TS),
    (_video(profile="Main"), MKV), (_video(profile="Constrained Baseline"), MKV),
    (_video(profile="High 10", pix_fmt="yuv420p10le"), MKV),
    (_video(codec_name="hevc", profile="Main", level=93), MKV),
    (_video(codec_name="hevc", profile="Main 10", pix_fmt="yuv420p10le", level=120), MP4),
    (_video(codec_name="mpeg2video", profile="Main", level=8), TS),
    (_video(codec_name="mpeg4", profile="Advanced Simple Profile", level=5, has_b_frames=0,
            field_order=None), AVI),
    (_video(codec_name="mpeg4", profile="Simple Profile", level=None, has_b_frames=0), MKV),
    (_video(codec_name="hevc", profile="Main", level=93, codec_tag_string="hev1"), MP4),
    (_video(codec_name="hevc", profile="Main", level=93, codec_tag_string="hvc1"), MKV),
    (_video(codec_name="mpeg2video", profile="Main", level=8), "mpeg"),
    (_video(codec_name="mpeg2video", profile="Main", level=8, field_order="tt"), TS),
    (_video(codec_name="mpeg2video", profile="Main", level=8, field_order="bt"), MKV),
    (_video(codec_name="mpeg4", profile="Advanced Simple Profile", has_b_frames=1), AVI),
])
def test_what_a_smart_cut_matches(video, fmt):
    assert smart.refusal(video, fmt) is None


@pytest.mark.parametrize("video, fmt, said", [
    (_video(codec_name="vc1"), MKV, "vc1 video"),
    (_video(codec_name=None), MKV, "this video"),
    (_video(), AVI, "H.264 in AVI"),
    (_video(codec_name="mpeg4", profile="Simple Profile", has_b_frames=0), TS, "MPEG-4 in MPEG-TS"),
    (_video(codec_name="mpeg2video", profile="Main", level=8), MP4, "MPEG-2 in MP4"),
    (_video(), "flv", "H.264 in this container"),
    (_video(codec_name="hevc", profile="Main", level=93, codec_tag_string="hvc1"), MP4,
     "HEVC in an MP4 tagged hvc1"),
    (_video(), "mpeg", "H.264 in MPEG-PS"),
    (_video(field_order="bb"), MKV, "interlaced H.264"),
    (_video(codec_name="hevc", profile="Main 10", pix_fmt="yuv420p10le", level=150,
            color_transfer="smpte2084"), MKV, "HDR HEVC"),
    (_video(profile="High 4:4:4 Predictive", pix_fmt="yuv444p"), MKV,
     "H.264 High 4:4:4 Predictive"),
    (_video(profile="Baseline"), MKV, "H.264 Baseline"),
    (_video(profile=None), MKV, "H.264 of no known profile"),
    (_video(pix_fmt="yuv420p10le"), MKV, "H.264 High in yuv420p10le"),
    (_video(codec_name="mpeg2video", profile="4:2:2", pix_fmt="yuv422p", level=5), TS,
     "MPEG-2 4:2:2"),
    (_video(level=None), MKV, "H.264 of no known level"),
    (_video(codec_name="mpeg4", profile="Advanced Simple Profile", has_b_frames=1), MKV,
     "MPEG-4 with B-frames"),
    (_video(codec_name="mpeg4", profile="Advanced Simple Profile", has_b_frames=None), AVI,
     "MPEG-4 with B-frames"),
    (_video(width=None), MKV, "H.264 of no known size"),
    (_video(r_frame_rate="0/0"), MKV, "H.264 with no frame rate"),
    (None, MKV, "a video stream it has no description of"),
])
def test_what_it_refuses_is_said_as_what_it_is(video, fmt, said):
    assert smart.refusal(video, fmt) == said


# ── the encoder ──────────────────────────────────────────────────────────────


def _after(args, option):
    return args[args.index(option) + 1]


def test_h264_is_matched_profile_level_and_all_with_an_sps_id_of_its_own():
    args = smart.encoder(_video(), 59, ps_id=1)
    assert args[:2] == ["-c:v", "libx264"]
    assert _after(args, "-profile:v") == "high" and _after(args, "-level:v") == "3.1"
    params = dict(p.split("=") for p in _after(args, "-x264-params").split(":"))
    assert params == {"bframes": "0", "keyint": "60", "min-keyint": "1", "scenecut": "0",
                      "open-gop": "0", "sps-id": "1", "repeat-headers": "1"}
    assert _after(args, "-pix_fmt") == "yuv420p" and _after(args, "-r") == "24000/1001"
    assert (_after(args, "-color_range"), _after(args, "-colorspace"), _after(args, "-color_trc"),
            _after(args, "-color_primaries")) == ("tv", "bt709", "bt709", "bt709")


@pytest.mark.parametrize("level, said", [(93, "3.1"), (120, "4"), (123, "4.1"), (150, "5")])
def test_hevc_is_told_its_level_as_x265_reads_it(level, said):
    args = smart.encoder(_video(codec_name="hevc", profile="Main", level=level), 60)
    assert args[:2] == ["-c:v", "libx265"] and _after(args, "-profile:v") == "main"
    params = dict(p.split("=") for p in _after(args, "-x265-params").split(":"))
    assert params["level-idc"] == said and params["bframes"] == "0"
    assert params["open-gop"] == "0" and params["repeat-headers"] == "1"


def test_ten_bit_is_told_its_profile():
    args = smart.encoder(_video(codec_name="hevc", profile="Main 10", pix_fmt="yuv420p10le",
                                level=120), 60)
    assert _after(args, "-profile:v") == "main10" and _after(args, "-pix_fmt") == "yuv420p10le"


@pytest.mark.parametrize("codec, profile, level, encoder, code", [
    ("mpeg2video", "Main", 8, "mpeg2video", "4"),
    ("mpeg4", "Advanced Simple Profile", 5, "mpeg4", "15"),
    ("mpeg4", "Simple Profile", None, "mpeg4", "0")])
def test_mpeg_2_and_4_are_told_their_profile_and_level_codes(codec, profile, level, encoder, code):
    args = smart.encoder(_video(codec_name=codec, profile=profile, level=level, has_b_frames=0,
                                r_frame_rate="2997/125", color_space=None, color_transfer=None,
                                color_primaries=None, color_range=None), 30)
    assert args[:2] == ["-c:v", encoder] and _after(args, "-profile:v") == code
    assert _after(args, "-bf") == "0" and _after(args, "-g") == "31"
    assert ("-level:v" in args) == (level is not None)
    assert _after(args, "-r") == "2997/125" and "-colorspace" not in args


def test_the_filters_trim_to_the_start_and_keep_the_sample_aspect_ratio():
    assert smart.filters(_video(sample_aspect_ratio="32:27"), 709.354) == \
        "trim=start=709.354000,setpts=PTS-STARTPTS,setsar=32/27"
    assert smart.filters(_video(sample_aspect_ratio="0:1"), 1.0) == \
        "trim=start=1.000000,setpts=PTS-STARTPTS"


@pytest.mark.parametrize("tag, ext, got", [
    ("hvc1", ".mp4", ["-tag:v", "hvc1"]), ("XVID", ".avi", ["-tag:v", "XVID"]),
    ("avc1", ".mkv", []), ("[27][0][0][0]", ".ts", []), ("[0][0][0][0]", ".mp4", [])])
def test_the_codec_tag_is_kept_where_a_player_reads_it(tag, ext, got):
    assert smart.tag(_video(codec_tag_string=tag), ext) == got


# ── the bitstreams ───────────────────────────────────────────────────────────

# an SPS (High, level 3.1, id 0), a PPS (id 0 of SPS 0), an IDR slice: Annex B, as h264_mp4toannexb
# writes the original's keyframe
SPS0 = bytes([0x67, 0x64, 0x00, 0x1F, 0xAC, 0xD9, 0x40])
PPS0 = bytes([0x68, 0xEB, 0xE3, 0xCB, 0x22, 0xC0])
IDR = bytes([0x65, 0x88, 0x84, 0x00, 0x33])
SLICE = bytes([0x41, 0x9A, 0x00])
# an SPS with id 1 (ue(1) = 010) and a PPS of id 1 on SPS 1
SPS1 = bytes([0x67, 0x64, 0x00, 0x1F, 0x5A, 0xD9, 0x40])
PPS1 = bytes([0x68, 0x4A, 0x3C, 0xB2, 0x2C])


def _annexb(*nals, long=True):
    return b"".join((b"\x00\x00\x00\x01" if long else b"\x00\x00\x01") + n for n in nals)


def test_nal_units_are_split_on_both_start_codes():
    data = _annexb(SPS0, PPS0, long=True) + _annexb(IDR, long=False)
    assert smart.units(data) == [SPS0, PPS0, IDR]


def test_the_ids_an_h264_stream_uses():
    assert smart.h264_ids(smart.units(_annexb(SPS0, PPS0, IDR))) == {0}
    assert smart.h264_ids(smart.units(_annexb(SPS1, PPS1))) == {1}
    # a PPS names its own id and its SPS's
    assert smart.h264_ids([PPS1]) == {1}
    assert smart.free_id({0}) == 1 and smart.free_id({0, 1, 2}) == 3
    # 0 is never taken: it is x264's own default, and a stream that uses none is no stream
    assert smart.free_id(set()) == 1
    assert smart.free_id(set(range(32))) is None


def test_an_emulation_prevention_byte_isnt_read_as_the_id():
    # 00 00 03 01: the 03 is there so the payload holds no start code, and is taken out first
    sps = bytes([0x67, 0x00, 0x00, 0x03, 0x01, 0x5A])
    assert smart.h264_ids([sps]) == {1}


@pytest.mark.parametrize("codec, data, said", [
    ("h264", _annexb(SPS0, PPS0, IDR), None),
    ("h264", _annexb(SLICE), "isn't an IDR picture (an open GOP)"),
    ("hevc", _annexb(bytes([0x40, 0x01]), bytes([0x2A, 0x01, 0xAF])), None),          # VPS, CRA
    ("hevc", _annexb(bytes([0x26, 0x01, 0xAF])), None),                              # IDR_W_RADL
    ("hevc", _annexb(bytes([0x02, 0x01, 0xD0])), "isn't an IRAP picture"),            # TRAIL_R
    ("hevc", b"", "isn't an IRAP picture"),
    ("mpeg2video", b"\x00\x00\x01\xb3...." + b"\x00\x00\x01\x00\x00\x0f\xff", None),  # I
    ("mpeg2video", b"\x00\x00\x01\x00\x00\x17\xff", "isn't an I picture"),            # P
    ("mpeg4", b"\x00\x00\x01\xb6\x10\x00", None),                                     # I-VOP
    ("mpeg4", b"\x00\x00\x01\xb6\x50\x00", "isn't an I-VOP"),                         # P-VOP
])
def test_whether_a_copy_can_start_on_a_keyframe(codec, data, said):
    assert smart.keyframe_problem(codec, data) == said


@pytest.mark.parametrize("codec, data, got", [
    ("mpeg2video", b"\x00\x00\x01\xb3\x14\x00" + b"\x00\x00\x01\x00\x00\x0f", True),
    ("mpeg2video", b"\x00\x00\x01\x00\x00\x0f", False),
    ("mpeg4", b"\x00\x00\x01\xb0\x01\x00\x00\x01\x20\x00\x00\x00\x01\xb6\x10", True),
    ("mpeg4", b"\x00\x00\x01\xb6\x10\x00", False),
    ("h264", b"", True)])
def test_whether_a_keyframe_carries_its_own_header(codec, data, got):
    assert smart.has_header(codec, data) is got


def test_an_h264_re_encode_goes_in_behind_the_originals_parameter_sets():
    key = _annexb(SPS0, PPS0, IDR)
    encoded = _annexb(SPS1, PPS1, IDR)
    assert smart.units(smart.head("h264", encoded, key)) == [SPS0, PPS0, SPS1, PPS1, IDR]


def test_an_hevc_re_encode_ends_its_coded_sequence_once():
    encoded = _annexb(bytes([0x26, 0x01, 0xAF]))
    ended = smart.head("hevc", encoded, b"")
    assert smart.hevc_type(smart.units(ended)[-1]) == 36
    assert smart.head("hevc", ended, b"") == ended


def test_an_mpeg_2_re_encode_ends_its_sequence_once_and_mpeg_4_is_left_alone():
    ended = smart.head("mpeg2video", b"\x00\x00\x01\x00\x00\x0f", b"")
    assert ended.endswith(b"\x00\x00\x01\xb7") and smart.head("mpeg2video", ended, b"") == ended
    assert smart.head("mpeg4", b"\x00\x00\x01\xb6\x10", b"x") == b"\x00\x00\x01\xb6\x10"


@pytest.mark.parametrize("codec, key, ext, got", [
    ("h264", _annexb(SPS0, PPS0, IDR), ".mkv", ["-bsf:v", "filter_units=remove_types=9"]),
    ("hevc", _annexb(bytes([0x26, 0x01, 0xAF])), ".mp4", ["-bsf:v", "filter_units=remove_types=35"]),
    ("h264", _annexb(bytes([0x09, 0xF0]), SPS0, PPS0, IDR), ".mkv", []),   # its own delimiters
    ("hevc", _annexb(bytes([0x46, 0x01, 0x50]), bytes([0x26, 0x01, 0xAF])), ".mkv", []),
    ("h264", _annexb(SPS0, PPS0, IDR), ".ts", []),                         # MPEG-TS puts them back
    ("mpeg2video", b"", ".mkv", [])])
def test_the_joins_delimiters_come_out_unless_the_original_has_them(codec, key, ext, got):
    assert smart.without_delimiters(codec, key, ext) == got
