"""The cut with the real ffmpeg: a stream copy that splits on the keyframe at the break.

Skipped where ffmpeg isn't installed; the image the containers run has it, and so does anywhere this is run
with `docker run --entrypoint python` on that image. A clip with a keyframe
every 2 seconds stands in for 10's 6-second segments, and its playlist's
lengths are a hair over 2 s, as rounded ones can be, so the break the playlist
gives lies just past the keyframe and the split has to find it anyway.
"""

from __future__ import annotations

import shutil
import subprocess

import pytest

from reefarr import halves

pytestmark = pytest.mark.skipif(not (shutil.which("ffmpeg") and shutil.which("ffprobe")),
                                reason="needs ffmpeg and ffprobe")

STEM = ".tvg-tenplay-tpv260101abcde-1"


def _ff(*args: str) -> str:
    done = subprocess.run(["ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "error", "-y", *args],
                          capture_output=True, text=True, timeout=120, check=True)
    return done.stdout


@pytest.fixture
def clip(tmp_path):
    """24 s of numbered test card and a tone, a keyframe every 2 s and none between."""
    path = tmp_path / f"{STEM}.mp4"
    _ff("-f", "lavfi", "-i", "testsrc2=size=160x120:rate=25", "-f", "lavfi", "-i", "sine=frequency=440",
        "-t", "24", "-c:v", "libx264", "-g", "50", "-keyint_min", "50", "-sc_threshold", "0",
        "-c:a", "aac", "-shortest", str(path))
    return path


def _info(segment: float = 2.0001) -> dict:
    lines = ["#EXTM3U"]
    for n in range(12):
        if n == 6:
            lines += ["#EXT-X-DISCONTINUITY", "#EXT-X-KEY:METHOD=NONE", "#EXT-X-DISCONTINUITY"]
        lines += [f"#EXTINF:{segment},", f"seg-{n}.ts"]
    return {"hls_media_playlist_data": "\n".join(lines)}


def _first_frame(path, seek: float | None = None) -> str:
    """The first video frame's checksum, decoded: the same picture hashes the
    same in any file, whatever its timestamps."""
    out = _ff(*(["-ss", str(seek)] if seek is not None else []), "-i", str(path), "-map", "0:v",
              "-frames:v", "1", "-f", "framemd5", "-")
    return [line for line in out.splitlines() if not line.startswith("#")][0].rsplit(",", 1)[1].strip()


def _length(path) -> float:
    return float(subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of",
                                 "default=noprint_wrappers=1:nokey=1", str(path)],
                                capture_output=True, text=True, check=True).stdout)


def test_the_second_story_starts_on_the_frame_at_the_break(clip):
    at_break = _first_frame(clip, seek=12.0)
    path, said = halves.keep_half(clip, _info(), 2)
    assert path.name == f"{STEM}.cut2.mp4", said
    assert said == "the second story, cut at its middle ad break, 0:12 of 0:24"
    assert _first_frame(path) == at_break
    assert abs(_length(path) - 12.0) < 0.5
    assert not clip.exists() and not clip.with_name(f"{STEM}.cut1.mp4").exists()


def test_the_first_story_ends_at_the_break(clip):
    opening = _first_frame(clip)
    path, said = halves.keep_half(clip, _info(), 1)
    assert path.name == f"{STEM}.cut1.mp4", said
    assert _first_frame(path) == opening
    assert abs(_length(path) - 12.0) < 0.5


def test_a_playlist_that_isn_t_the_file_s_keeps_it_whole(clip):
    # a playlist 3 s longer than the file: its times can't be trusted for a cut
    path, said = halves.keep_half(clip, _info(segment=2.25), 1)
    assert path == clip and said.startswith("kept the whole half-hour: the download is 0:24 long")
