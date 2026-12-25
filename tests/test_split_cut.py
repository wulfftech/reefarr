"""Cutting a file into its pieces by stream copy, and checking every piece before Sonarr sees it.

Where an input-side seek lands depends on the file (ffmpeg 8.0.1): an mkv
with B-frames needs 0.2 s past the keyframe or it lands a keyframe early, an mkv with a keyframe on
every frame lands that much past it, an mpeg-ts lands on the next keyframe from 0.2 s on, and an mp4
lands on it whatever. So each later piece's seek is found by trying, with a one-frame cut that keeps
the input's timestamps, and the first that lands on the keyframe is used. The fakes below land the
way each of those did; the real clips at the end are those files, cut for real.
"""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest

from reefarr.config import SplitRule
from reefarr.split import cut, measure, rules

SRC = "/tv/Hey Arnold!/05x18-19 - Beaned + Old Iron Man.mkv"
STREAMS = [["video", "hevc"], ["audio", "ac3"]]
K = 710.009


def _proposal(kind="clean", black=(708.575, 710.176), start=K):
    return rules.Proposal(116547, [rules.Cut(1, 709.375, start, kind, 0.0,
                                             list(black) if black else None)],
                          None, [[0.0, 709.375], [start, 1418.417]])


# how each kind of file landed a seek to K + d
def _past(target):
    # the command carries the target to the millisecond
    return round(target - K, 3)


def bframes(target):
    return K if _past(target) >= 0.2 else K - 1.0


def every_frame(target):
    return K + round(_past(target) / 0.04) * 0.04 if _past(target) > 0.03 else K


def mpeg_ts(target):
    return K if _past(target) <= 0.1 else K + 1.0


class FakeRun:
    """ffmpeg's one-frame probes land by `land(target)`; its cuts write nothing and exit 1 for the
    piece named in `fail`. ffprobe answers each piece's length from `lengths`, its first packet's
    flags from `flags` and its streams as `streams`."""

    def __init__(self, lengths, land=lambda target: K, flags="K__", streams=STREAMS, fail=None,
                 start_time=0.0):
        self.lengths, self.land, self.flags = lengths, land, flags
        self.streams, self.fail, self.start_time = streams, fail, start_time
        self.commands, self.targets = [], []

    def __call__(self, command, timeout):
        self.commands.append(command)
        name = Path(command[-1]).name
        if command[0] == "ffmpeg":
            if "-copyts" in command:
                self.targets.append(float(command[command.index("-ss") + 1]))
                return subprocess.CompletedProcess(command, 0, "", "")
            return subprocess.CompletedProcess(command, 1 if name == self.fail else 0, "", "")
        if "-show_format" in command:
            out = {"format": {"duration": str(self.lengths[name])},
                   "streams": [{"codec_type": t, "codec_name": c} for t, c in self.streams]}
            return subprocess.CompletedProcess(command, 0, json.dumps(out), "")
        if name == ".landing.mkv":
            pts = self.land(self.targets[-1]) + self.start_time
            return subprocess.CompletedProcess(command, 0, f"{pts:.6f},K__\n", "")
        return subprocess.CompletedProcess(command, 0, f"0.000000,{self.flags}\n", "")


# ── where a seek lands ───────────────────────────────────────────────────────


@pytest.mark.parametrize("land, target", [
    (bframes, K + 0.2), (every_frame, K + 0.01), (mpeg_ts, K + 0.01), (lambda t: K, K + 0.01)])
def test_the_first_seek_that_lands_on_the_keyframe_is_used(tmp_path, land, target):
    got = cut.seek_for(SRC, K, (708.525, 710.226), 0.0, tmp_path, FakeRun({}, land))
    assert got == (pytest.approx(target), pytest.approx(K))


def test_a_seek_a_keyframe_early_but_in_the_black_is_kept_in_reserve(tmp_path):
    """Lands 0.9 s early (still in the black) until it jumps 1 s past: the black it is."""
    land = lambda t: K - 0.9 if _past(t) < 0.3 else K + 1.0  # noqa: E731
    target, landed = cut.seek_for(SRC, K, (708.525, 710.226), 0.0, tmp_path, FakeRun({}, land))
    assert landed == pytest.approx(K - 0.9) and target == pytest.approx(K + 0.2)


def test_a_seek_a_frame_late_in_the_black_is_taken(tmp_path):
    land = lambda t: K + 0.04  # noqa: E731
    assert cut.seek_for(SRC, K, (708.525, 710.226), 0.0, tmp_path, FakeRun({}, land))[1] == \
        pytest.approx(K + 0.04)


@pytest.mark.parametrize("land", [
    lambda t: K + 1.0,                                # past the black at once
    lambda t: K - 3.0 if _past(t) < 0.3 else K + 1.0,  # before the black, then past it
    lambda t: K - 3.0,                                # never reaches it
])
def test_no_seek_landing_where_the_piece_may_start_stops_the_file(tmp_path, land):
    with pytest.raises(cut.CutError, match="no seek lands on the keyframe at 710.01 s"):
        cut.seek_for(SRC, K, (708.525, 710.226), 0.0, tmp_path, FakeRun({}, land))


def test_once_a_seek_lands_past_the_window_no_larger_one_is_tried(tmp_path):
    run = FakeRun({}, lambda t: K + 1.0)
    with pytest.raises(cut.CutError):
        cut.seek_for(SRC, K, (708.525, 710.226), 0.0, tmp_path, run)
    assert run.targets == [pytest.approx(K + 0.01)]


def test_a_landing_is_read_on_the_files_own_time(tmp_path):
    """An mpeg-ts starts at 1.4 s: the probe's timestamps are the input's, start and all."""
    run = FakeRun({}, start_time=1.429)
    assert cut.landing(SRC, K + 0.01, 1.429, tmp_path, run) == pytest.approx(K)
    probe = next(c for c in run.commands if "-copyts" in c)
    assert probe[probe.index("-ss") + 1] == "710.019" and "0:V:0" in probe
    assert ["-frames:v", "1"] == probe[probe.index("-frames:v"):probe.index("-frames:v") + 2]
    assert not (tmp_path / ".landing.mkv").exists()


def test_a_probe_that_writes_nothing_is_no_landing(tmp_path):
    def run(command, timeout):
        return subprocess.CompletedProcess(command, 1 if command[0] == "ffmpeg" else 0, "", "")
    assert cut.landing(SRC, K, 0.0, tmp_path, run) is None
    with pytest.raises(cut.CutError):
        cut.seek_for(SRC, K, (708.525, 710.226), 0.0, tmp_path, run)


@pytest.mark.parametrize("kind, black, start, window", [
    ("clean", (708.575, 710.176), K, (708.525, 710.226)),
    ("lead", (712.0, 713.0), K, (709.959, 713.05)),
    ("stretch", (712.0, 713.0), K, (709.959, 713.05)),
    ("clean", None, 675.3, (675.25, 675.35)),          # fixed: no black, a frame either side
])
def test_where_a_piece_may_start(kind, black, start, window):
    assert cut.window_of(_proposal(kind, black, start).cuts[0]) == pytest.approx(window)


# ── the commands ─────────────────────────────────────────────────────────────


def test_a_piece_is_cut_from_its_seek_for_its_length(tmp_path):
    first = cut.command(SRC, tmp_path / "piece1.mkv", None, 709.375, ".mkv")
    later = cut.command(SRC, tmp_path / "piece2.mkv", 710.209, None, ".mkv")
    middle = cut.command(SRC, tmp_path / "piece2.avi", 702.2, 698.0, ".avi")
    assert "-ss" not in first and first[first.index("-t") + 1] == "709.375"
    assert later[later.index("-ss") + 1] == "710.209" and "-t" not in later
    assert later.index("-ss") < later.index("-i"), "input-side: output-side starts a keyframe late"
    assert middle[middle.index("-t") + 1] == "698.000"
    for c in (first, later, middle):
        assert c[c.index("-i") + 2:c.index("-i") + 12] == [
            "-map", "0", "-dn", "-ignore_unknown", "-c", "copy", "-map_chapters", "-1",
            "-metadata", "title="]
        assert "-use_editlist" not in c


@pytest.mark.parametrize("ext", [".mp4", ".m4v", ".mov"])
def test_an_mp4_is_written_without_an_edit_list(tmp_path, ext):
    """With one, the muxer hides the frames from the keyframe to the seek: the next episode's start."""
    c = cut.command(SRC, tmp_path / f"piece2{ext}", 710.209, None, ext)
    assert c[c.index("-use_editlist") + 1] == "0"


@pytest.mark.parametrize("path, ext", [("/a/b.MKV", ".mkv"), ("/a/b.ts", ".ts"), ("/a/..", ""),
                                       ("/a/b", ""), ("/a/b.mkv /x", ""), ("/a/b.toolongext", "")])
def test_only_an_extension_goes_into_a_name(path, ext):
    assert cut.safe_ext(path) == ext


# ── cutting and checking ─────────────────────────────────────────────────────


def test_both_pieces_cut_and_checked(tmp_path):
    run = FakeRun({"piece1.mkv": 709.375, "piece2.mkv": 708.408}, bframes)
    pieces = cut.cut(SRC, _proposal(), {"streams": STREAMS, "start_time": 0.0}, tmp_path, run)
    assert [(p.path.name, p.start, p.end, p.length) for p in pieces] == [
        ("piece1.mkv", 0.0, 709.375, 709.375), ("piece2.mkv", K, 1418.417, 708.408)]
    piece2 = [c for c in run.commands if c[0] == "ffmpeg" and "-copyts" not in c][1]
    assert piece2[piece2.index("-ss") + 1] == "710.209"


def test_a_piece_that_opens_earlier_in_the_black_is_held_to_where_it_landed(tmp_path):
    land = lambda t: K - 0.9 if _past(t) < 0.3 else K + 1.0  # noqa: E731
    run = FakeRun({"piece1.mkv": 709.375, "piece2.mkv": 709.308}, land)
    pieces = cut.cut(SRC, _proposal(), {"streams": STREAMS, "start_time": 0.0}, tmp_path, run)
    assert pieces[1].start == pytest.approx(K - 0.9)


@pytest.mark.parametrize("lengths, flags, streams, fail, said", [
    ({"piece1.mkv": 708.0, "piece2.mkv": 708.408}, "K__", STREAMS, None,
     "piece1.mkv is 708.0 s long, not 709.4 s"),
    ({"piece1.mkv": 709.375, "piece2.mkv": 707.4}, "K__", STREAMS, None,
     "piece2.mkv is 707.4 s long, not 708.4 s"),
    ({"piece1.mkv": 709.375, "piece2.mkv": 708.408}, "___", STREAMS, None,
     "piece1.mkv doesn't start on a keyframe"),
    ({"piece1.mkv": 709.375, "piece2.mkv": 708.408}, "K__", [["video", "hevc"]], None,
     "piece1.mkv hasn't the original's streams"),
    ({"piece1.mkv": 709.375, "piece2.mkv": 708.408}, "K__", STREAMS, "piece2.mkv",
     "ffmpeg couldn't cut piece 2"),
])
def test_a_piece_that_didnt_come_out_as_planned_stops_the_file(tmp_path, lengths, flags, streams,
                                                               fail, said):
    run = FakeRun(lengths, flags=flags, streams=streams, fail=fail)
    with pytest.raises(cut.CutError, match=said):
        cut.cut(SRC, _proposal(), {"streams": STREAMS, "start_time": 0.0}, tmp_path, run)


def test_a_file_with_no_extension_isnt_cut(tmp_path):
    with pytest.raises(cut.CutError, match="no extension"):
        cut.cut("/tv/x/..", _proposal(), {"streams": STREAMS, "start_time": 0.0}, tmp_path,
                FakeRun({}))


@pytest.mark.parametrize("raises, said", [(subprocess.TimeoutExpired(["ffmpeg"], 1), "ffmpeg took too long"),
                                          (FileNotFoundError(), r"ffmpeg couldn't run \(FileNotFoundError\)")])
def test_ffmpeg_that_doesnt_answer_is_an_error(tmp_path, raises, said):
    def run(command, timeout):
        raise raises
    with pytest.raises(cut.CutError, match=said):
        cut.cut(SRC, _proposal(), {"streams": STREAMS, "start_time": 0.0}, tmp_path, run)


# ── the held copy ────────────────────────────────────────────────────────────


def test_the_original_is_held_under_a_name_of_its_own(tmp_path):
    src = tmp_path / "lib" / "05x18-19 - Beaned + Old Iron Man.mkv"
    src.parent.mkdir()
    src.write_bytes(b"x" * 1000)
    held = cut.hold(str(src), tmp_path / "hold")
    assert held == tmp_path / "hold" / "original.mkv" and held.read_bytes() == b"x" * 1000


def test_an_original_that_cant_be_copied_is_an_error(tmp_path):
    with pytest.raises(cut.CutError, match=r"couldn't be copied to staging \(FileNotFoundError\)"):
        cut.hold(str(tmp_path / "missing.mkv"), tmp_path / "hold")


# ── for real ─────────────────────────────────────────────────────────────────

REAL = pytest.mark.skipif(not (shutil.which("ffmpeg") and shutil.which("ffprobe")),
                          reason="needs ffmpeg and ffprobe")

# (extension, video encoder and its options, audio encoder): each landed a seek differently
CONTAINERS = [
    (".mkv", ["libx264", "-g", "25", "-keyint_min", "25", "-sc_threshold", "0", "-bf", "3"], "aac"),
    (".mkv", ["libx264", "-g", "1"], "aac"),
    (".mp4", ["libx264", "-g", "25", "-keyint_min", "25", "-sc_threshold", "0", "-bf", "3"], "aac"),
    (".avi", ["mpeg4", "-g", "25"], "libmp3lame"),
    (".ts", ["mpeg2video", "-g", "25"], "mp2"),
]


def _clip(tmp_path, ext, video, aenc, subtitles=False):
    """30 s of test card and tone, 2 s of black and silence at 14 s."""
    path = tmp_path / f"clip{ext}"
    command = ["ffmpeg", "-nostdin", "-v", "error", "-y",
               "-f", "lavfi", "-i", "testsrc2=size=160x120:rate=25:duration=14",
               "-f", "lavfi", "-i", "color=black:size=160x120:rate=25:duration=2",
               "-f", "lavfi", "-i", "testsrc2=size=160x120:rate=25:duration=14",
               "-f", "lavfi", "-i", "sine=frequency=440:duration=14:sample_rate=44100",
               "-f", "lavfi", "-i", "anullsrc=r=44100:cl=mono:d=2",
               "-f", "lavfi", "-i", "sine=frequency=440:duration=14:sample_rate=44100"]
    if subtitles:
        srt = tmp_path / "subs.srt"
        srt.write_text("1\n00:00:01,000 --> 00:00:03,000\nOne\n\n2\n00:00:20,000 --> 00:00:22,000\nTwo\n",
                       encoding="utf-8")
        command += ["-i", str(srt)]
    command += ["-filter_complex", "[0:v][3:a][1:v][4:a][2:v][5:a]concat=n=3:v=1:a=1[v][a]",
                "-map", "[v]", "-map", "[a]"] + (["-map", "6:s", "-c:s", "srt"] if subtitles else [])
    command += ["-c:v", *video, "-c:a", aenc, "-ac", "1"]
    subprocess.run(command + [str(path)], check=True, capture_output=True, timeout=120)
    return path


@REAL
@pytest.mark.parametrize("ext, video, aenc", CONTAINERS)
def test_a_real_clip_cuts_into_two_pieces_the_second_on_its_keyframe(tmp_path, ext, video, aenc):
    subtitles = ext == ".mkv" and "-bf" in video
    src = _clip(tmp_path, ext, video, aenc, subtitles)
    m = measure.measure(str(src), 2)
    proposal = rules.propose(1, m, 2, SplitRule(), 2)
    assert proposal.proposed, proposal.reason
    (c,) = proposal.cuts
    assert 13.9 < c.black[0] < 14.1 and c.kind == "clean"

    pieces = cut.cut(str(src), proposal, m, tmp_path / "pieces")

    assert [p.path.suffix for p in pieces] == [ext, ext]
    # the seek found lands on the planned keyframe itself, in every one of them
    assert pieces[1].start == pytest.approx(c.start, abs=cut.ON_KEY)
    assert pieces[0].length == pytest.approx(c.end, abs=cut.LENGTH_WITHIN)
    assert pieces[1].length == pytest.approx(m["duration"] - c.start, abs=cut.LENGTH_WITHIN)
    assert pieces[0].streams == pieces[1].streams == m["streams"]
    if subtitles:
        assert ["subtitle", "subrip"] in m["streams"]
    assert not (tmp_path / "pieces" / ".landing.mkv").exists()


def test_a_frame_early_is_not_on_the_keyframe(tmp_path):
    """One frame early is in the black, but a larger seek may still land on the keyframe itself."""
    land = lambda t: K if _past(t) >= 0.2 else K - 0.04  # noqa: E731
    assert cut.seek_for(SRC, K, (708.525, 710.226), 0.0, tmp_path, FakeRun({}, land)) == (
        pytest.approx(K + 0.2), pytest.approx(K))


def test_a_middle_piece_runs_from_its_seek_to_its_end(tmp_path):
    proposal = rules.Proposal(9, [rules.Cut(1, 700.0, 702.0, "clean", 0.0, [699.5, 702.5]),
                                  rules.Cut(2, 1400.0, 1401.0, "clean", 0.0, [1399.5, 1401.5])],
                              None, [[0.0, 700.0], [702.0, 1400.0], [1401.0, 2100.0]])
    land = lambda t: 702.0 if t < 1000 else 1401.0  # noqa: E731
    run = FakeRun({"piece1.mkv": 700.0, "piece2.mkv": 698.0, "piece3.mkv": 699.0}, land)
    cut.cut(SRC, proposal, {"streams": STREAMS, "start_time": 0.0}, tmp_path, run)
    cuts = [c for c in run.commands if c[0] == "ffmpeg" and "-copyts" not in c]
    middle = cuts[1]
    assert middle[middle.index("-ss") + 1] == "702.010" and middle[middle.index("-t") + 1] == "697.990"
    assert "-t" not in cuts[2]


def test_a_held_copy_short_of_the_original_is_refused(tmp_path, monkeypatch):
    src = tmp_path / "x.mkv"
    src.write_bytes(b"x" * 1000)
    monkeypatch.setattr(cut.shutil, "copy2", lambda a, b: Path(b).write_bytes(b"x" * 10))
    with pytest.raises(cut.CutError, match="isn't the original's size"):
        cut.hold(str(src), tmp_path / "hold")
