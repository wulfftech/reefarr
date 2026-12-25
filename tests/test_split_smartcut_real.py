"""Smart cuts for real: synthetic clips per codec, measured, proposed and cut with ffmpeg.

Each clip is a minute of test card and tone with a second of black and silence at 25 s, and
keyframes at 20, 22.9 and 28 s: none in the black and none within 2 s before it, so today's
splitter leaves the file out, and a smart cut re-encodes piece 2 from the middle of the black to
28 s and copies it from there. Two short markers, a black frame and a gap in the tone at the same
moment, sit at 26.8 s (in the re-encode) and 30.2 s (in the copy): where each comes out in the
piece, picture against sound, is the A/V offset.

Every piece 2 is held to: the original's video parameters; a keyframe first, one where the copy
starts, and the original's after it; exactly the original's frames from its start, evenly spaced;
the copied frames byte for byte the original's; its length; both markers in step and where they
belong; and a decode with no errors. The clips that can't be matched are refused with their
reason. These need ffmpeg with libx264 and libx265, and
without them they skip and say which is missing.
"""

from __future__ import annotations

import json
import re
import shutil
import subprocess
from functools import lru_cache

import pytest

from reefarr.config import SplitRule
from reefarr.split import cut, measure, rules, smart, smartcut


@lru_cache(maxsize=1)
def _encoders() -> str:
    if not (shutil.which("ffmpeg") and shutil.which("ffprobe")):
        return ""
    done = subprocess.run(["ffmpeg", "-hide_banner", "-encoders"], capture_output=True,
                          text=True, timeout=60)
    return done.stdout


def _needs(*encoders):
    have = _encoders()
    missing = [e for e in encoders if not re.search(rf"\s{re.escape(e)}\s", have)]
    if not have:
        pytest.skip("needs ffmpeg and ffprobe on PATH")
    if missing:
        pytest.skip(f"needs ffmpeg built with {', '.join(missing)}")


MARKS = "between(t,25,26)+between(t,26.8,26.92)+between(t,30.2,30.32)"
KEYS = "0,10,20,22.9,28,35,45,55"


def _clip(tmp_path, name, ext, venc, aenc, rate="25", sar=None):
    path = tmp_path / f"{name}{ext}"
    video = (f"testsrc2=size=320x240:rate={rate}:duration=60,"
             f"drawbox=c=black:t=fill:enable='{MARKS}'" + (f",setsar={sar}" if sar else ""))
    audio = f"sine=frequency=440:sample_rate=48000:duration=60,volume=volume=0:enable='{MARKS}'"
    subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-y", "-f", "lavfi", "-i", video,
                    "-f", "lavfi", "-i", audio, "-map", "0:v", "-map", "1:a", *venc,
                    "-force_key_frames", KEYS, "-c:a", aenc, "-ac", "1", str(path)],
                   check=True, capture_output=True, timeout=600)
    return path


def _probe(path, *args):
    return subprocess.run(["ffprobe", "-v", "error", *args, str(path)], capture_output=True,
                          text=True, timeout=300).stdout


def _packets(path):
    """(shows, keyframe, size) of every video packet, on the file's own time, in the order they
    show."""
    start = float(json.loads(_probe(path, "-print_format", "json", "-show_format"))["format"]
                  .get("start_time") or 0)
    out = []
    got = json.loads(_probe(path, "-select_streams", "V:0", "-show_entries",
                            "packet=pts_time,dts_time,flags,size", "-print_format", "json"))
    for p in got.get("packets") or []:
        shows = float(p.get("pts_time", p.get("dts_time")))
        out.append((round(shows - start, 4), "K" in p.get("flags", ""), int(p["size"])))
    return sorted(out)


def _marks(path):
    """When each black and each silence starts, on the file's own time: ffmpeg counts its filters'
    times from the file's start already."""
    done = subprocess.run(["ffmpeg", "-nostdin", "-hide_banner", "-i", str(path),
                           "-vf", "blackdetect=d=0.08:pix_th=0.10",
                           "-af", "silencedetect=noise=-45dB:d=0.08", "-f", "null", "-"],
                          capture_output=True, text=True, timeout=600)
    blacks = [float(x) for x in re.findall(r"black_start:\s*([\d.]+)", done.stderr)]
    silences = [float(x) for x in re.findall(r"silence_start:\s*(-?[\d.]+)", done.stderr)]
    return blacks, silences


def _near(values, at, within=0.1):
    got = [v for v in values if abs(v - at) <= within]
    assert got, f"nothing near {at} in {values}"
    return got[0]


# (name, extension, video encoder and options, audio encoder, frame rate, sample aspect)
CODECS = [
    ("h264-mkv", ".mkv", ["-c:v", "libx264", "-g", "1000", "-bf", "3", "-x264-params", "scenecut=0"],
     "aac", "25", None, ("libx264",)),
    ("h264-mkv-ntsc", ".mkv", ["-c:v", "libx264", "-g", "1000", "-bf", "3", "-x264-params",
                               "scenecut=0"], "aac", "24000/1001", "8/9", ("libx264",)),
    ("h264-mp4", ".mp4", ["-c:v", "libx264", "-g", "1000", "-bf", "3", "-x264-params", "scenecut=0"],
     "aac", "25", None, ("libx264",)),
    ("hevc-mkv", ".mkv", ["-c:v", "libx265", "-x265-params",
                          "keyint=1000:scenecut=0:open-gop=1:log-level=error"],
     "aac", "25", None, ("libx265",)),
    ("hevc-mp4", ".mp4", ["-c:v", "libx265", "-tag:v", "hev1", "-x265-params",
                          "keyint=1000:scenecut=0:open-gop=1:log-level=error"],
     "aac", "25", None, ("libx265",)),
    ("mpeg2-ts", ".ts", ["-c:v", "mpeg2video", "-g", "1000", "-bf", "2",
                         "-sc_threshold", "1000000000"], "mp2", "25", None, ("mpeg2video",)),
    ("mpeg4-avi", ".avi", ["-c:v", "mpeg4", "-g", "1000", "-bf", "0", "-vtag", "XVID",
                           "-sc_threshold", "1000000000"], "libmp3lame", "25", None,
     ("mpeg4", "libmp3lame")),
]


@pytest.mark.parametrize("name, ext, venc, aenc, rate, sar, needs", CODECS,
                         ids=[c[0] for c in CODECS])
def test_a_clip_with_no_keyframe_at_its_black_is_cut_smart(tmp_path, name, ext, venc, aenc, rate,
                                                          sar, needs):
    _needs(*needs)
    src = _clip(tmp_path, name, ext, venc, aenc, rate, sar)
    m = measure.measure(str(src), 2)
    assert rules.propose(1, m, 2, SplitRule(), 2).reason == \
        "no keyframe within 2 s of the black at 0:25"
    proposal = rules.propose(1, m, 2, SplitRule(), 2, smart_cut=True)
    assert proposal.proposed, proposal.reason
    (c,) = proposal.cuts
    assert c.kind == "smart" and c.opens == pytest.approx(28.0 - c.start, abs=0.06)

    first, second = cut.cut(str(src), proposal, m, tmp_path / "pieces")
    step = float(1 / smart.rate(m["video"]["fps"]))

    # piece 1 is today's stream copy, ending in the middle of the black
    assert first.start == 0.0 and first.length == pytest.approx(c.end, abs=cut.LENGTH_WITHIN)

    # piece 2: the original's video, as ffprobe reads it, and the original's tag where a player
    # reads one
    video = smartcut.describe(second.path, cut._run)
    assert {k: video[k] for k in smartcut.MATCHED} == {k: m["video"][k] for k in smartcut.MATCHED}
    if ext in (".mp4", ".avi"):
        assert video["tag"] == m["video"]["tag"]
    assert second.streams == m["streams"]

    # exactly the original's frames from its start, evenly spaced, a keyframe first, one where
    # the copy starts and the original's after it
    original = [p for p in _packets(src) if p[0] >= second.start - step / 2]
    got = _packets(second.path)
    assert len(got) == len(original)
    shown = [p[0] for p in got]
    assert all(abs((b - a) - step) <= step / 4 for a, b in zip(shown, shown[1:]))
    keys = [p[0] for p in got if p[1]]
    assert keys[0] == pytest.approx(shown[0], abs=0.001)
    # the original's keyframes from the copy's on, where its frame grid put them (at 23.976 fps,
    # "35 s" is 35.035)
    key = c.start + c.opens
    copied_keys = [t - second.start for t, k, _ in original if k and t >= key - step / 2]
    assert len(copied_keys) == 4
    for want in copied_keys:
        assert any(abs(k - shown[0] - want) <= step for k in keys), (want, keys)
    # what is copied is the original's, frame for frame (keyframes may carry headers in front)
    join = shown[0] + copied_keys[0]
    tail = [p[2] for p in got if p[0] >= join - step / 2 and not p[1]]
    original_tail = [p[2] for p in original if p[0] >= key - step / 2 and not p[1]]
    assert tail == original_tail

    # its length: from the first frame to the original's end
    assert second.length == pytest.approx(m["duration"] - second.start, abs=cut.LENGTH_WITHIN)

    # the markers: in step, picture against sound, as in the original, and where they belong
    src_black, src_quiet = _marks(src)
    got_black, got_quiet = _marks(second.path)
    for at in (26.8, 30.2):
        offset = _near(src_quiet, at) - _near(src_black, at)
        black = _near(got_black, at - second.start)
        assert black == pytest.approx(_near(src_black, at) - second.start, abs=step + 0.002)
        assert _near(got_quiet, at - second.start) - black == pytest.approx(offset, abs=0.03), at

    # and it decodes from end to end with nothing to say
    decoded = subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-i", str(second.path),
                              "-f", "null", "-"], capture_output=True, text=True, timeout=600)
    assert decoded.returncode == 0 and decoded.stderr == ""
    assert not (tmp_path / "pieces" / "smart").exists()

    # the join as smart.py says it is made, in the piece's own bitstream
    codec = m["video"]["codec"]
    stream = _raw(tmp_path, second.path, codec, until=copied_keys[0] + 1.0)
    if codec == "h264":
        # both parameter sets in front of the first picture: the original's id 0 and the re-encode's
        assert smart.h264_ids(smart.units(_raw(tmp_path, second.path, codec, frames=1))) == {0, 1}
    elif codec == "hevc":
        assert 36 in [smart.hevc_type(u) for u in smart.units(stream)], "an end of sequence"
    elif codec == "mpeg2video":
        assert smart.MPEG2_SEQ_END in stream


def _raw(tmp_path, path, codec, until=None, frames=None):
    """The piece's video as its raw stream, with whatever parameter sets its header holds put in
    front of its keyframes: up to `until` seconds, or `frames` frames."""
    out = tmp_path / f"raw.{codec}"
    limit = ["-t", f"{until:.3f}"] if until is not None else ["-frames:v", str(frames)]
    subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-y", "-i", str(path), "-map", "0:V:0",
                    "-c", "copy", *limit, "-f", smart.RAW[codec], str(out)], check=True,
                   capture_output=True, timeout=300)
    return out.read_bytes()


def _smart_clip(tmp_path, name="h264-mkv"):
    (name, ext, venc, aenc, rate, sar, needs), = [c for c in CODECS if c[0] == name]
    _needs(*needs)
    src = _clip(tmp_path, name, ext, venc, aenc, rate, sar)
    m = measure.measure(str(src), 2)
    return src, m, rules.propose(1, m, 2, SplitRule(), 2, smart_cut=True)


def test_a_re_encode_that_isnt_the_frames_it_stands_for_stops_the_file(tmp_path, monkeypatch):
    """The encoder told twice the frame rate doubles every frame: the re-encode is the original's
    first half-stretch shown at half speed, and every moving frame of it is another picture."""
    src, m, proposal = _smart_clip(tmp_path)
    encoder = smart.encoder

    def doubled(video, frames, ps_id=0):
        args = encoder(video, frames, ps_id)
        args[args.index("-r") + 1] = "50/1"
        return args
    monkeypatch.setattr(smartcut.smart, "encoder", doubled)
    with pytest.raises(cut.CutError, match="the re-encode isn't the original's frames"):
        cut.cut(str(src), proposal, m, tmp_path / "pieces")


def test_an_open_gops_leading_frames_left_in_the_copy_stop_the_file(tmp_path, monkeypatch):
    src, m, proposal = _smart_clip(tmp_path, "hevc-mkv")
    monkeypatch.setattr(smartcut, "tail_filters", lambda *a: [])
    with pytest.raises(cut.CutError, match="doesn't start on it"):
        cut.cut(str(src), proposal, m, tmp_path / "pieces")


def test_an_hvc1_mp4_past_the_refusal_is_stopped_by_its_decode(tmp_path, monkeypatch):
    """What the refusal is for: the packets of the piece are in order, and its frames come out
    in the order they were decoded, because the copy was decoded with the re-encode's SPS."""
    _needs("libx265")
    src = _clip(tmp_path, "hevc-hvc1", ".mp4",
                ["-c:v", "libx265", "-tag:v", "hvc1", "-x265-params",
                 "keyint=1000:scenecut=0:open-gop=1:log-level=error"], "aac")
    m = measure.measure(str(src), 2)
    refusal = smart.refusal
    monkeypatch.setattr(smart, "refusal", lambda video, fmt: refusal({**video, "tag": "hev1"}, fmt))
    proposal = rules.propose(1, m, 2, SplitRule(), 2, smart_cut=True)
    assert proposal.proposed, proposal.reason
    with pytest.raises(cut.CutError, match="doesn't decode in order across the join"):
        cut.cut(str(src), proposal, m, tmp_path / "pieces")


REFUSED = [
    ("mpeg4-b-frames", ".avi", ["-c:v", "mpeg4", "-g", "1000", "-bf", "2", "-vtag", "XVID",
                                "-sc_threshold", "1000000000"], "libmp3lame",
     "MPEG-4 with B-frames", ("mpeg4", "libmp3lame")),
    ("mpeg2-interlaced", ".ts", ["-c:v", "mpeg2video", "-g", "1000", "-flags", "+ildct+ilme",
                                 "-top", "1", "-sc_threshold", "1000000000"], "mp2",
     "interlaced MPEG-2", ("mpeg2video",)),
    ("hevc-mp4-hvc1", ".mp4", ["-c:v", "libx265", "-tag:v", "hvc1", "-x265-params",
                               "keyint=1000:scenecut=0:open-gop=1:log-level=error"], "aac",
     "HEVC in an MP4 tagged hvc1", ("libx265",)),
    ("h264-444", ".mkv", ["-c:v", "libx264", "-pix_fmt", "yuv444p", "-g", "1000", "-x264-params",
                          "scenecut=0"], "aac", "H.264 High 4:4:4 Predictive", ("libx264",)),
]


@pytest.mark.parametrize("name, ext, venc, aenc, said, needs", REFUSED, ids=[r[0] for r in REFUSED])
def test_a_clip_that_cant_be_matched_is_left_out_saying_why(tmp_path, name, ext, venc, aenc, said,
                                                           needs):
    _needs(*needs)
    m = measure.measure(str(_clip(tmp_path, name, ext, venc, aenc)), 2)
    assert rules.propose(1, m, 2, SplitRule(), 2, smart_cut=True).reason == (
        f"no keyframe within 2 s of the black at 0:25, and a smart cut can't match {said}")


def test_an_open_gop_h264_keyframe_stops_the_file_at_the_cut(tmp_path):
    """x264's open GOP makes its keyframes recovery points, not IDRs: the copy can't start on one
    with a new SPS, so the file stops at the cut and nothing is handed on."""
    _needs("libx264")
    src = _clip(tmp_path, "h264-open", ".mkv", ["-c:v", "libx264", "-g", "1000", "-bf", "3",
                                                "-x264-params", "scenecut=0:open-gop=1"], "aac")
    m = measure.measure(str(src), 2)
    proposal = rules.propose(1, m, 2, SplitRule(), 2, smart_cut=True)
    assert proposal.proposed, proposal.reason
    with pytest.raises(cut.CutError, match=r"the keyframe at 28\.0\d s isn't an IDR picture"):
        cut.cut(str(src), proposal, m, tmp_path / "pieces")
    assert not (tmp_path / "pieces" / "smart").exists()


def test_interlaced_mpeg_4_is_never_cut_smart(tmp_path):
    """MPEG-4 often says nothing of its fields in the stream ffprobe describes: its decoded frames
    do, and the cut asks them before it re-encodes anything."""
    _needs("mpeg4", "libmp3lame")
    src = _clip(tmp_path, "mpeg4-interlaced", ".avi",
                ["-c:v", "mpeg4", "-g", "1000", "-bf", "0", "-flags", "+ildct+ilme", "-vtag", "XVID",
                 "-sc_threshold", "1000000000"], "libmp3lame")
    m = measure.measure(str(src), 2)
    proposal = rules.propose(1, m, 2, SplitRule(), 2, smart_cut=True)
    if not proposal.proposed:
        assert proposal.reason.endswith("a smart cut can't match interlaced MPEG-4")
        return
    with pytest.raises(cut.CutError, match="a smart cut can't match interlaced MPEG-4"):
        cut.cut(str(src), proposal, m, tmp_path / "pieces")


def test_the_cut_holds_the_file_to_what_it_is_now_not_what_was_measured(tmp_path):
    """A measurement that says High where the file is High 4:4:4 (a hand edit, a file replaced
    at the same size): the cut describes the file again and refuses it."""
    _needs("libx264")
    src = _clip(tmp_path, "h264-444-told-high", ".mkv",
                ["-c:v", "libx264", "-pix_fmt", "yuv444p", "-g", "1000", "-x264-params",
                 "scenecut=0"], "aac")
    m = measure.measure(str(src), 2)
    m["video"] = {**m["video"], "profile": "High", "pix_fmt": "yuv420p"}
    proposal = rules.propose(1, m, 2, SplitRule(), 2, smart_cut=True)
    assert proposal.proposed, proposal.reason
    with pytest.raises(cut.CutError, match="a smart cut can't match H.264 High 4:4:4 Predictive"):
        cut.cut(str(src), proposal, m, tmp_path / "pieces")
