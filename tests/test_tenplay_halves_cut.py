"""A two-story half-hour cut at its middle ad break, and only where that can be told.

halves.middle_break is the rule: the break nearest the middle, within WINDOW of
it, with no other break within CLEAR of it. halves.keep_half makes the cut with
ffmpeg's segment muxer (a stream copy) and checks what came out, and wherever
anything is off it keeps the whole half-hour, which is what every episode got
before, and says why.

ffmpeg and ffprobe are faked here (FakeTools); test_tenplay_halves_ffmpeg.py
runs the real ones where they are installed.
"""

from __future__ import annotations

import os
import re
import subprocess
from pathlib import Path

import pytest
from test_tenplay_ad_breaks import COME_SALE_AWAY, SHORTER

from reefarr import halves
from reefarr.sources.base import AdBreaks

# ── the rule ─────────────────────────────────────────────────────────────


def test_both_measured_classes_are_cut_at_the_middle():
    assert halves.middle_break(AdBreaks((676.0, 1000.0), 1350.0)) == halves.Cut(
        676.0, "cut at its middle ad break, 11:16 of 22:30")
    assert halves.middle_break(AdBreaks((352.0, 648.0), 1296.0)).at == 648.0


@pytest.mark.parametrize("breaks, why", [
    (None, "its stream carried no playlist to find its ad breaks in"),
    (AdBreaks((), 0.0), "its stream carried no playlist to find its ad breaks in"),
    (AdBreaks((), 1350.0), "its stream has no ad break in it"),
    (AdBreaks((400.0, 1000.0), 1350.0),
     "no ad break is within 5% of its middle (the nearest is at 6:40 of 22:30)"),
    (AdBreaks((676.0, 800.0), 1350.0),
     "ad breaks at 11:16 and 13:20 of 22:30 are both near its middle, so which is between the stories "
     "can't be told"),
])
def test_where_it_cannot_be_told_nothing_is_cut(breaks, why):
    assert halves.middle_break(breaks) == halves.Cut(None, why)


def test_the_window_is_five_percent_of_the_runtime():
    # 1000 s long: the middle is 500, and 5% is 50 s either side
    assert halves.middle_break(AdBreaks((550.0,), 1000.0)).at == 550.0
    assert halves.middle_break(AdBreaks((449.9,), 1000.0)).at is None


def test_another_break_must_be_further_than_fifteen_percent_away():
    # 15% of 1000 s is 150 s from the middle at 500
    assert halves.middle_break(AdBreaks((500.0, 650.1), 1000.0)).at == 500.0
    assert halves.middle_break(AdBreaks((500.0, 650.0), 1000.0)).at is None
    assert halves.middle_break(AdBreaks((349.9, 500.0), 1000.0)).at == 500.0


def test_the_clock_reads_as_a_row_would_say_it():
    assert [halves.clock(s) for s in (0, 59.6, 676, 3600, 3723)] == ["0:00", "1:00", "11:16", "1:00:00", "1:02:03"]


# ── the cut, with ffmpeg faked ───────────────────────────────────────────


class FakeTools:
    """subprocess.run for ffprobe and ffmpeg. ffprobe answers each file's
    length from `lengths` (by name; a missing name fails), and ffmpeg writes
    the segment muxer's files, each the length `cut` gives it."""

    def __init__(self, lengths: dict, cut=None, ffmpeg_exit: int = 0, raises=None):
        self.lengths = dict(lengths)
        self.cut = cut
        self.ffmpeg_exit = ffmpeg_exit
        self.raises = raises
        self.calls: list[list[str]] = []

    def __call__(self, command, **kwargs):
        self.calls.append(list(command))
        if self.raises is not None and command[0] == "ffmpeg":
            raise self.raises
        if command[0] == "ffprobe":
            name = Path(command[-1]).name
            if name in self.lengths:
                return subprocess.CompletedProcess(command, 0, stdout=f"{self.lengths[name]}\n", stderr="")
            return subprocess.CompletedProcess(command, 1, stdout="", stderr="No such file")
        if self.ffmpeg_exit:
            return subprocess.CompletedProcess(command, self.ffmpeg_exit, stdout="", stderr="Invalid data")
        for n, length in enumerate(self.cut or (), 1):
            # the segment muxer's pattern: %d is the number, %% a "%"
            out = Path(re.sub(r"%(%|d)", lambda m: "%" if m.group(1) == "%" else str(n), command[-1]))
            out.write_bytes(b"story")
            self.lengths[out.name] = length
        return subprocess.CompletedProcess(command, 0, stdout="", stderr="")


STEM = ".tvg-tenplay-tpv260101abcde-1"
INFO = {"hls_media_playlist_data": COME_SALE_AWAY}


@pytest.fixture
def whole(tmp_path):
    path = tmp_path / f"{STEM}.mp4"
    path.write_bytes(b"the whole half-hour")
    return path


def _left(path: Path) -> list[str]:
    return sorted(p.name for p in path.parent.iterdir())


@pytest.mark.parametrize("half, kept, story", [(1, ".cut1.mp4", "the first story"),
                                               (2, ".cut2.mp4", "the second story")])
def test_each_episode_keeps_its_own_story(whole, half, kept, story):
    tools = FakeTools({whole.name: 1350.04}, cut=(676.0, 674.04))
    path, said = halves.keep_half(whole, INFO, half, run=tools)
    assert path.name == STEM + kept
    assert said == f"{story}, cut at its middle ad break, 11:16 of 22:30"
    # the half-hour and the other story are gone; only the kept one is left
    assert _left(whole) == [STEM + kept]


def test_the_cut_is_a_stream_copy_split_just_before_the_break(whole):
    tools = FakeTools({whole.name: 1350.0}, cut=(676.0, 674.0))
    halves.keep_half(whole, INFO, 1, run=tools)
    ffmpeg = next(c for c in tools.calls if c[0] == "ffmpeg")
    assert ffmpeg[ffmpeg.index("-c") + 1] == "copy"
    assert ffmpeg[ffmpeg.index("-f") + 1] == "segment"
    assert ffmpeg[ffmpeg.index("-segment_format") + 1] == "mp4"
    # a quarter of a second before 676: the segment muxer takes the first
    # keyframe at or after it, which is the one at the break
    assert ffmpeg[ffmpeg.index("-segment_times") + 1] == "675.750"
    assert ffmpeg[ffmpeg.index("-segment_start_number") + 1] == "1"
    assert ffmpeg[ffmpeg.index("-i") + 1] == str(whole)
    assert ffmpeg[-1] == str(whole.with_name(f"{STEM}.cut")) + "%d.mp4"


def test_the_shorter_class_is_cut_at_648(whole):
    tools = FakeTools({whole.name: 1296.0}, cut=(648.0, 648.0))
    path, said = halves.keep_half(whole, {"hls_media_playlist_data": SHORTER}, 2, run=tools)
    assert path.name == f"{STEM}.cut2.mp4" and said.endswith("10:48 of 21:36")


def _kept_whole(whole, tools, info=INFO, half=1):
    path, said = halves.keep_half(whole, info, half, run=tools)
    assert path == whole and path.read_bytes() == b"the whole half-hour"
    assert _left(whole) == [whole.name], "nothing the cut wrote is left behind"
    assert said.startswith("kept the whole half-hour: ")
    return said[len("kept the whole half-hour: "):]


def test_no_break_near_the_middle_keeps_it_whole_and_runs_nothing(whole):
    tools = FakeTools({whole.name: 1350.0})
    info = {"hls_media_playlist_data": "#EXTM3U\n#EXTINF:6.0,\na.ts\n#EXT-X-DISCONTINUITY\n"
                                       + "#EXTINF:6.0,\nb.ts\n" * 10}
    assert _kept_whole(whole, tools, info).startswith("no ad break is within 5% of its middle")
    assert tools.calls == []


def test_a_download_with_no_playlist_is_kept_whole(whole):
    assert _kept_whole(whole, FakeTools({}), info={"formats": []}) == \
        "its stream carried no playlist to find its ad breaks in"


def test_a_file_whose_length_isn_t_the_playlist_s_is_kept_whole(whole):
    # 40 s longer: an ad pod left in, or a gap where one was. The playlist's
    # times aren't the file's, so a cut there would land in the wrong place
    said = _kept_whole(whole, FakeTools({whole.name: 1390.0}, cut=(676.0, 714.0)))
    assert said == "the download is 23:10 long and its playlist 22:30, so the playlist's times aren't the file's"


def test_a_file_ffprobe_cannot_read_is_kept_whole(whole):
    assert _kept_whole(whole, FakeTools({})) == "ffprobe couldn't read how long the download is"


def test_ffmpeg_failing_keeps_it_whole_and_clears_what_it_wrote(whole):
    (whole.parent / f"{STEM}.cut1.mp4").write_bytes(b"half written")
    said = _kept_whole(whole, FakeTools({whole.name: 1350.0}, ffmpeg_exit=1))
    assert said == "ffmpeg couldn't cut it (exit 1)"


def test_ffmpeg_missing_keeps_it_whole(whole):
    said = _kept_whole(whole, FakeTools({whole.name: 1350.0}, raises=FileNotFoundError("ffmpeg")))
    assert said == "ffmpeg couldn't be run (FileNotFoundError)"


@pytest.mark.parametrize("cut, half", [
    # the split found the keyframe 6 s after the break's: Come Sale Away's
    # title card would end Girl Guru
    ((682.0, 668.0), 1),
    ((682.0, 668.0), 2),
    # one file and not two
    ((1350.0,), 2),
])
def test_a_story_that_comes_out_the_wrong_length_keeps_it_whole(whole, cut, half):
    said = _kept_whole(whole, FakeTools({whole.name: 1350.0}, cut=cut), half=half)
    assert said.startswith("the cut ")


def test_a_story_within_a_frame_or_two_is_kept(whole):
    path, _said = halves.keep_half(whole, INFO, 2, run=FakeTools({whole.name: 1350.5}, cut=(676.1, 673.6)))
    assert path.name == f"{STEM}.cut2.mp4"


def test_the_second_story_is_measured_against_the_file_not_the_playlist(whole):
    # the file runs 1.9 s past the playlist's sum, inside the slack, so the
    # second story is the file's length less the cut: 675.9, not 674
    path, _said = halves.keep_half(whole, INFO, 2, run=FakeTools({whole.name: 1351.9}, cut=(676.0, 675.9)))
    assert path.name == f"{STEM}.cut2.mp4"


def test_a_percent_sign_in_the_staging_directory_is_not_part_of_the_pattern(tmp_path):
    staging = tmp_path / "100% staging"
    staging.mkdir()
    whole = staging / f"{STEM}.mp4"
    whole.write_bytes(b"the whole half-hour")
    tools = FakeTools({whole.name: 1350.0}, cut=(676.0, 674.0))
    path, _said = halves.keep_half(whole, INFO, 1, run=tools)
    assert path == staging / f"{STEM}.cut1.mp4"
    ffmpeg = next(c for c in tools.calls if c[0] == "ffmpeg")
    assert ffmpeg[-1] == str(staging).replace("%", "%%") + f"/{STEM}.cut%d.mp4".replace("/", os.sep)


def test_a_container_this_does_not_know_is_kept_whole(tmp_path):
    odd = tmp_path / f"{STEM}.flv"
    odd.write_bytes(b"the whole half-hour")
    assert _kept_whole(odd, FakeTools({odd.name: 1350.0})) == "a .flv file isn't one this cuts"


@pytest.mark.parametrize("half", [0, 3, None, True, "1"])
def test_anything_but_a_first_or_second_story_is_kept_whole(whole, half):
    tools = FakeTools({whole.name: 1350.0}, cut=(676.0, 674.0))
    path, said = halves.keep_half(whole, INFO, half, run=tools)
    assert path == whole and said == "kept the whole half-hour: it isn't one story of two"
    assert tools.calls == []
