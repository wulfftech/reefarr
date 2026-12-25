"""A black just inside a join's window is found in an mpeg-ts too.

A seek in one gives no picture until the next keyframe, so a read that began at the window saw nothing of
its first seconds. ffmpeg starts LEAD_IN before the window, and what it finds there is left out.
"""

from __future__ import annotations

import json
import shutil
import subprocess

import pytest

from reefarr.split import measure
from test_split_measure import PATH, PROBE, FakeRun


def _black(start, end):
    return f"[blackdetect @ 0x1] black_start:{start} black_end:{end} black_duration:1\n"


@pytest.mark.parametrize("at, kept", [
    ((10.0, 12.0), []),                                 # before the window
    ((28.0, 30.0), []),                                 # up to its edge
    ((29.0, 31.5), [[538.998, 540.498]]),               # across it: the part inside
    ((30.2, 31.0), [[539.198, 539.998]]),
    ((369.0, 372.0), [[877.998, 879.419]]),
])
def test_only_what_is_inside_the_window_is_kept(at, kept, monkeypatch):
    run = FakeRun()
    said = _black(*at) + f"silence_start: {at[0]}\nsilence_end: {at[1]} |\n"
    real = run.__call__

    def answer(command, timeout):
        got = real(command, timeout)
        if command[0] == "ffmpeg":
            got = subprocess.CompletedProcess(command, 0, "", said)
        return got

    (b,) = measure.measure(PATH, 2, answer)["boundaries"]
    assert b["black"] == kept and b["silence"] == kept


def test_a_window_near_the_files_start_is_read_from_there():
    """`-ss` before the file's own start would be refused, and the times counted from the wrong place."""
    run = FakeRun(probe=json.loads(json.dumps(PROBE).replace("1418.417000", "60.000000")))
    measure.measure(PATH, 2, run)
    ffmpeg = next(c for c in run.commands if c[0] == "ffmpeg")
    assert ffmpeg[ffmpeg.index("-ss") + 1] == "0.000" and ffmpeg[ffmpeg.index("-t") + 1] == "37.200"


@pytest.mark.skipif(not (shutil.which("ffmpeg") and shutil.which("ffprobe")),
                    reason="needs ffmpeg and ffprobe")
def test_a_real_ts_with_a_black_before_the_windows_first_keyframe(tmp_path):
    """60 s with a keyframe every 10 s: the window opens at 22.8 s and its first keyframe is at 30,
    past the black at 24 to 26 s."""
    path = tmp_path / "clip.ts"
    subprocess.run(
        ["ffmpeg", "-nostdin", "-v", "error", "-y",
         "-f", "lavfi", "-i", "testsrc2=size=160x120:rate=25:duration=24",
         "-f", "lavfi", "-i", "color=black:size=160x120:rate=25:duration=2",
         "-f", "lavfi", "-i", "testsrc2=size=160x120:rate=25:duration=34",
         "-filter_complex", "[0:v][1:v][2:v]concat=n=3:v=1:a=0[v]", "-map", "[v]",
         "-c:v", "mpeg2video", "-g", "250", "-sc_threshold", "1000000000", str(path)],
        check=True, capture_output=True, timeout=120)
    (b,) = measure.measure(str(path), 2)["boundaries"]
    assert b["lo"] < 24 and not any(b["lo"] <= k <= 26 for k in b["keys"]), "the clip is the case"
    ((start, end),) = b["black"]
    assert abs(start - 24) < 0.1 and abs(end - 26) < 0.1
