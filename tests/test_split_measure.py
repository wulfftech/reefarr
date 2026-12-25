"""Where the episodes in a file meet, measured once and kept raw.

Each join of a file is looked for in a window around its share of the file, and everything
ffmpeg and ffprobe find there (every black, every silence, every keyframe) is kept on the file's
own time, so a rule is a pure function of it and changing one never reads the file again. The
cache keeps a measurement per Sonarr file id with the size it had, and a bad entry is one more
measurement, never a crash. ffmpeg and ffprobe are faked here except in the last test, which
makes a clip with a known black, silence and keyframes and measures it for real.
"""

from __future__ import annotations

import datetime as dt
import json
import shutil
import subprocess

import pytest

from reefarr.split import measure, smart

NOW = dt.datetime(2026, 11, 6, 11, 0, tzinfo=dt.timezone.utc)
PATH = "/tv/Hey Arnold!/05x18-19 - Beaned + Old Iron Man.mkv"

PROBE = {"format": {"duration": "1418.417000", "start_time": "0.000000", "format_name": "matroska,webm"},
         "streams": [{"index": 0, "codec_type": "video", "codec_name": "hevc"},
                     {"index": 1, "codec_type": "audio", "codec_name": "ac3"},
                     {"index": 2, "codec_type": "video", "codec_name": "mjpeg",
                      "disposition": {"attached_pic": 1}}],
         "chapters": []}
# blackdetect and silencedetect count from the seek; ffprobe's packets from the stream's start
# (LEAD_IN before the window at 538.998)
FFMPEG_ERR = ("[blackdetect @ 0x1] black_start:199.577 black_end:201.178 black_duration:1.601\n"
              "[silencedetect @ 0x2] silence_start: 199.227\n"
              "[silencedetect @ 0x2] silence_end: 201.104 | silence_duration: 1.877\n"
              "[silencedetect @ 0x2] silence_start: 369.9\n")
PACKETS = "700.233000,700.100000,K__\n703.836000,703.700000,K__\n704.000000,703.900000,___\n" \
          "N/A,708.608000,K__\n710.009000,709.900000,K__\n"


class FakeRun:
    def __init__(self, probe=PROBE, probe_exit=0, ffmpeg_exit=0, raises=None):
        self.probe, self.probe_exit, self.ffmpeg_exit, self.raises = probe, probe_exit, ffmpeg_exit, raises
        self.commands = []

    def __call__(self, command, timeout):
        self.commands.append(command)
        if self.raises is not None:
            raise self.raises
        if command[0] == "ffprobe" and "-show_format" in command:
            out = self.probe if isinstance(self.probe, str) else json.dumps(self.probe)
            return subprocess.CompletedProcess(command, self.probe_exit, out, "")
        if command[0] == "ffprobe":
            return subprocess.CompletedProcess(command, 0, PACKETS, "")
        return subprocess.CompletedProcess(command, self.ffmpeg_exit, "", FFMPEG_ERR)


# ── the windows ──────────────────────────────────────────────────────────────


def test_a_two_episode_files_window_is_the_smaller_share():
    (w,) = measure.windows(1418.417, 2)
    # 12% of the file is 170.2 s and 35% of an episode 248.2 s
    assert w == {"k": 1, "expect": 709.208, "lo": 538.998, "hi": 879.419}


@pytest.mark.parametrize("episodes", range(2, 21))
def test_no_two_windows_meet(episodes):
    got = measure.windows(1351.0, episodes)
    assert [w["k"] for w in got] == list(range(1, episodes))
    for a, b in zip(got, got[1:]):
        assert a["hi"] < b["lo"]
    assert got[0]["lo"] >= 0 and got[-1]["hi"] <= 1351.0


# ── what ffmpeg and ffprobe say, read ────────────────────────────────────────


def test_blacks_and_silences_move_onto_the_files_time():
    assert measure.parse_black(FFMPEG_ERR, 509.0) == [[708.577, 710.178]]
    # the second silence is still open when the window ends at 509 + 370.4
    assert measure.parse_silence(FFMPEG_ERR, 509.0, 370.4) == [[708.227, 710.104],
                                                              [878.9, 879.4]]


def test_a_silence_before_the_seek_starts_at_it():
    assert measure.parse_silence("silence_start: -0.4\nsilence_end: 2.0 |", 100.0, 50.0) == [
        [100.0, 102.0]]


def test_an_mpeg_ts_line_has_an_empty_field_after_its_flags():
    """What ffprobe writes for a .ts file's packets: read from the end, it has no keyframes."""
    lines = "13.440000,13.400000,K__,\n13.480000,13.440000,___,\n14.440000,14.400000,K__,\n"
    assert measure.parse_keys(lines, 1.429) == [12.011, 13.011]


def test_keyframes_alone_and_a_missing_pts_is_its_dts():
    assert measure.parse_keys(PACKETS, 0.0) == [700.233, 703.836, 708.608, 710.009]
    assert measure.parse_keys("12.5,12.4,K_\n", 1.4) == [11.1]
    assert measure.parse_keys("garbage\n,,\nN/A,N/A,K__\n", 0.0) == []


# ── probe ────────────────────────────────────────────────────────────────────


def test_the_probe_keeps_the_streams_a_piece_must_come_out_with():
    got = measure.probe(PATH, FakeRun())
    assert got == {"duration": 1418.417, "start_time": 0.0, "format": "matroska,webm",
                   "vindex": 0, "vcodec": "hevc", "audio": 1,
                   "streams": [["video", "hevc"], ["audio", "ac3"]], "chapters": [],
                   # the video stream as a smart cut matches it (smart.py), the cover picture not
                   "video": smart.video_of(PROBE["streams"][0])}


def test_chapters_are_on_the_files_time():
    probe = {**PROBE, "format": {**PROBE["format"], "start_time": "1.400000"},
             "chapters": [{"start_time": "1.400000"}, {"start_time": "711.4"}, "x", {"start_time": "x"}]}
    assert measure.probe(PATH, FakeRun(probe=probe))["chapters"] == [0.0, 710.0]


@pytest.mark.parametrize("probe, exit_code, said", [
    ("", 1, "ffprobe can't read the file"),            # Rugrats 5x03-04's damaged header
    ({"format": {"duration": "N/A"}, "streams": []}, 0, "no length"),
    ({"format": {"duration": "0"}}, 0, "no length"),
    ({**PROBE, "streams": [PROBE["streams"][1], PROBE["streams"][2]]}, 0, "no video stream"),
    ("[1, 2]", 0, "no length"),
    ({"format": "x", "streams": "x", "chapters": "x"}, 0, "no length"),
    ({**PROBE, "streams": [{"index": "0", "codec_type": "video"}]}, 0, "no video stream"),
    ({**PROBE, "streams": [{"index": 0, "codec_type": "video", "disposition": "x"}]}, 0, None),
])
def test_a_file_it_cant_use_is_said_in_a_few_words(probe, exit_code, said):
    if said is None:
        assert measure.probe(PATH, FakeRun(probe=probe, probe_exit=exit_code))["vindex"] == 0
        return
    with pytest.raises(measure.MeasureError, match=said):
        measure.probe(PATH, FakeRun(probe=probe, probe_exit=exit_code))


@pytest.mark.parametrize("raises, said", [
    (subprocess.TimeoutExpired(["ffprobe"], 120), "ffprobe took too long"),
    (FileNotFoundError(2, "No such file"), r"ffprobe couldn't run \(FileNotFoundError\)"),
])
def test_ffprobe_that_doesnt_answer_is_an_error_not_a_crash(raises, said):
    with pytest.raises(measure.MeasureError, match=said):
        measure.probe(PATH, FakeRun(raises=raises))


# ── a window, and the whole file ─────────────────────────────────────────────


def test_a_file_measured_whole():
    run = FakeRun()
    got = measure.measure(PATH, 2, run)
    assert "vindex" not in got and got["duration"] == 1418.417
    (b,) = got["boundaries"]
    assert (b["k"], b["expect"], b["lo"], b["hi"]) == (1, 709.208, 538.998, 879.419)
    # what a real run measured for this file
    assert b["black"] == [[708.575, 710.176]]
    assert b["keys"] == [700.233, 703.836, 708.608, 710.009]
    ffmpeg = next(c for c in run.commands if c[0] == "ffmpeg")
    # one pass for both filters, decoding only the window and the lead in to it
    assert ffmpeg[ffmpeg.index("-ss") + 1] == "508.998" and ffmpeg[ffmpeg.index("-t") + 1] == "370.421"
    assert measure.BLACK_FILTER in ffmpeg and measure.SILENCE_FILTER in ffmpeg
    packets = [c for c in run.commands if c[0] == "ffprobe" and "-read_intervals" in c][0]
    assert packets[packets.index("-read_intervals") + 1] == "538.998%+340.421"


def test_a_file_that_starts_late_reads_its_packets_on_the_streams_time():
    """ffprobe's read_intervals count from the stream's own start (an mpeg-ts often begins at
    1.4 s), and the keyframes it lists are moved back onto the file's time."""
    probe = {**PROBE, "format": {**PROBE["format"], "start_time": "1.400000"}}
    run = FakeRun(probe=probe)
    (b,) = measure.measure(PATH, 2, run)["boundaries"]
    packets = [c for c in run.commands if c[0] == "ffprobe" and "-read_intervals" in c][0]
    assert packets[packets.index("-read_intervals") + 1] == "540.398%+340.421"
    assert b["keys"] == [698.833, 702.436, 707.208, 708.609]


def test_a_file_with_no_audio_is_measured_for_black_alone():
    probe = {**PROBE, "streams": [PROBE["streams"][0]]}
    run = FakeRun(probe=probe)
    measure.measure(PATH, 2, run)
    ffmpeg = next(c for c in run.commands if c[0] == "ffmpeg")
    assert measure.SILENCE_FILTER not in ffmpeg and "0:a:0" not in ffmpeg


def test_ffmpeg_failing_on_a_window_is_an_error():
    with pytest.raises(measure.MeasureError, match="couldn't read the file around the join"):
        measure.measure(PATH, 2, FakeRun(ffmpeg_exit=1))


def test_measured_keeps_an_error_as_the_cache_does():
    got = measure.measured(PATH, 2, 300024172, NOW, FakeRun(probe="", probe_exit=1))
    assert got == {"size": 300024172, "measured": NOW.isoformat(),
                   "error": "ffprobe can't read the file"}


# ── the cache ────────────────────────────────────────────────────────────────


def _good():
    return measure.measured(PATH, 2, 253835508, NOW, FakeRun())


def test_the_cache_is_named_from_the_splitters_file(tmp_path):
    assert measure.cache_path(tmp_path / ".split.json") == tmp_path / ".split-measure.json"


def test_a_cache_reads_back_as_written(tmp_path):
    path = tmp_path / ".split-measure.json"
    bad = measure.measured(PATH, 2, 300024172, NOW, FakeRun(probe="", probe_exit=1))
    measure.write_cache(path, {116547: _good(), 125896: bad})
    assert measure.read_cache(path) == {116547: _good(), 125896: bad}


@pytest.mark.parametrize("edit", [
    lambda e: e.update(size="253835508"), lambda e: e.update(size=0),
    lambda e: e.update(measured="2026-11-06T11:00:00"),     # no zone: no time this program wrote
    lambda e: e.update(duration=None), lambda e: e.update(duration=0),
    lambda e: e.update(streams=[["video"]]), lambda e: e.update(streams="x"),
    lambda e: e.update(boundaries=[]), lambda e: e["boundaries"][0].update(k=2),
    lambda e: e["boundaries"][0].update(expect=1000.0),     # outside its own window
    lambda e: e["boundaries"][0].update(black=[[710.0, 708.0]]),
    lambda e: e["boundaries"][0].update(keys=[1.0, "2"]),
    lambda e: e["boundaries"][0].update(silence=[[1.0, 2.0, 3.0]]),
    lambda e: e.update(chapters=[-1.0]),
    lambda e: e.update(error=""),
])
def test_an_entry_with_anything_wrong_is_dropped_and_its_neighbour_kept(tmp_path, edit):
    path = tmp_path / ".split-measure.json"
    entry, other = _good(), _good()
    edit(entry)
    path.write_text(json.dumps({"116547": entry, "116548": other}), encoding="utf-8")
    before = path.read_bytes()
    assert measure.read_cache(path) == {116548: other}
    assert path.read_bytes() == before, "a reader never rewrites what it can't use"


@pytest.mark.parametrize("key", ["0116547", " 116547", "abc", "-1", "1.5"])
def test_a_key_that_isnt_a_file_id_is_dropped(tmp_path, key):
    path = tmp_path / ".split-measure.json"
    path.write_text(json.dumps({key: _good()}), encoding="utf-8")
    assert measure.read_cache(path) == {}


@pytest.mark.parametrize("text", ["", "[]", "null", "{", "\x00"])
def test_a_cache_that_isnt_one_is_empty(tmp_path, text):
    path = tmp_path / ".split-measure.json"
    path.write_text(text, encoding="utf-8")
    assert measure.read_cache(path) == {}
    assert measure.read_cache(tmp_path / "missing.json") == {}


def test_what_is_measured_again():
    good, bad = _good(), {"size": 9, "measured": NOW.isoformat(), "error": "no length"}
    assert measure.wanted(None, 253835508, NOW)
    assert not measure.wanted(good, 253835508, NOW)
    assert measure.wanted(good, 253835509, NOW), "a different size is a different file"
    assert measure.wanted(good, None, NOW), "with no size there's nothing to tell it by"
    assert not measure.wanted(bad, 9, NOW + dt.timedelta(days=6, hours=23))
    assert measure.wanted(bad, 9, NOW + dt.timedelta(days=7))


# ── for real ─────────────────────────────────────────────────────────────────


@pytest.mark.skipif(not (shutil.which("ffmpeg") and shutil.which("ffprobe")),
                    reason="needs ffmpeg and ffprobe")
@pytest.mark.parametrize("ext, venc, aenc", [(".mkv", "libx264", "aac"), (".mp4", "libx264", "aac"),
                                             (".avi", "mpeg4", "libmp3lame"),
                                             (".ts", "mpeg2video", "mp2")])
def test_a_real_clip_is_measured_where_its_black_and_silence_are(tmp_path, ext, venc, aenc):
    """30 s of test card and tone with 2 s of black and silence at 14-16 s, and a keyframe every
    2 s: the join is the black, it overlaps the silence, and keyframes sit at 14 and 16 s, in
    each container the library has. An mpeg-ts starts at 1.4 s and its packet lines end in an
    empty field."""
    path = tmp_path / f"clip{ext}"
    subprocess.run(
        ["ffmpeg", "-nostdin", "-v", "error", "-y",
         "-f", "lavfi", "-i", "testsrc2=size=160x120:rate=25:duration=14",
         "-f", "lavfi", "-i", "color=black:size=160x120:rate=25:duration=2",
         "-f", "lavfi", "-i", "testsrc2=size=160x120:rate=25:duration=14",
         "-f", "lavfi", "-i", "sine=frequency=440:duration=14",
         "-f", "lavfi", "-i", "anullsrc=r=44100:cl=mono:d=2",
         "-f", "lavfi", "-i", "sine=frequency=440:duration=14",
         "-filter_complex", "[0:v][3:a][1:v][4:a][2:v][5:a]concat=n=3:v=1:a=1[v][a]",
         "-map", "[v]", "-map", "[a]", "-c:v", venc, "-g", "50", "-c:a", aenc, "-ac", "1",
         *(["-keyint_min", "50", "-sc_threshold", "0"] if venc == "libx264" else []), str(path)],
        check=True, capture_output=True, timeout=120)

    got = measure.measure(str(path), 2)

    (b,) = got["boundaries"]
    assert abs(got["duration"] - 30) < 0.2
    ((black_start, black_end),) = b["black"]
    assert abs(black_start - 14) < 0.1 and abs(black_end - 16) < 0.1
    assert any(s <= 14.3 and e >= 15.7 for s, e in b["silence"])
    # within a frame: the mkv muxer starts the video 23 ms in, behind the AAC encoder's delay,
    # so the keyframes land at 14.023 and 16.023 on the file's own time
    assert any(abs(k - 14) < 0.05 for k in b["keys"]) and any(abs(k - 16) < 0.05 for k in b["keys"])
    assert got["streams"] == [["video", {"libx264": "h264"}.get(venc, venc)],
                              ["audio", {"libmp3lame": "mp3"}.get(aenc, aenc)]]
