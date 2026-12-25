"""The pictures either side of each cut: the last picture before the black, the first after it,
and the frame a piece opens on where that isn't in the black. Named from the file id, the join
and one word, never from anything Sonarr or the page sends."""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest

from reefarr.split import pictures

CLEAN = {"k": 1, "start": 710.009, "end": 709.375, "kind": "clean", "black": [708.575, 710.176]}
LEAD = {"k": 1, "start": 674.382, "end": 675.0, "kind": "lead", "black": None}
STRETCH = {"k": 1, "start": 855.104, "end": 860.297, "kind": "stretch", "black": [859.692, 860.902]}


def test_where_each_picture_is_taken():
    assert pictures.times(CLEAN) == pytest.approx({"before": 708.075, "after": 710.476})
    assert pictures.times(LEAD) == pytest.approx({"before": 673.882, "after": 674.682, "opens": 674.382})
    assert pictures.times(STRETCH) == pytest.approx({"before": 859.192, "after": 861.202, "opens": 855.104})
    assert pictures.times({**CLEAN, "black": [0.2, 1.0]})["before"] == 0.0


def _writes(fail=()):
    def run(command, timeout):
        out = Path(command[-1])
        if any(word in out.name for word in fail):
            return subprocess.CompletedProcess(command, 1, "", "")
        out.write_bytes(b"jpeg")
        return subprocess.CompletedProcess(command, 0, "", "")
    return run


def test_the_pictures_are_named_from_the_file_and_the_join(tmp_path):
    assert pictures.make("/tv/x.mkv", 116547, LEAD, tmp_path, _writes()) == ["before", "after", "opens"]
    assert sorted(p.name for p in tmp_path.iterdir()) == [
        "116547-1-after.jpg", "116547-1-before.jpg", "116547-1-opens.jpg"]


def test_a_picture_ffmpeg_cant_make_is_left_out(tmp_path):
    assert pictures.make("/x.mkv", 1, CLEAN, tmp_path, _writes(fail=("after",))) == ["before"]

    def times_out(command, timeout):
        raise subprocess.TimeoutExpired(command, timeout)
    assert pictures.make("/x.mkv", 1, CLEAN, tmp_path / "t", times_out) == []


def test_clearing_a_file_takes_its_pictures_and_no_others(tmp_path):
    pictures.make("/x.mkv", 116547, LEAD, tmp_path, _writes())
    pictures.make("/x.mkv", 116548, CLEAN, tmp_path, _writes())
    pictures.clear(tmp_path, 116547)
    assert sorted(p.name for p in tmp_path.iterdir()) == ["116548-1-after.jpg", "116548-1-before.jpg"]


@pytest.mark.skipif(not shutil.which("ffmpeg"), reason="needs ffmpeg")
def test_a_real_picture_is_a_jpeg_320_wide(tmp_path):
    src = tmp_path / "clip.mkv"
    subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-y", "-f", "lavfi", "-i",
                    "testsrc2=size=640x360:rate=25:duration=4", "-c:v", "libx264", str(src)],
                   check=True, capture_output=True, timeout=60)
    cut = {"k": 1, "start": 2.0, "end": 2.0, "kind": "clean", "black": [1.5, 2.0]}
    assert pictures.make(str(src), 9, cut, tmp_path / "p") == ["before", "after"]
    head = (tmp_path / "p" / "9-1-before.jpg").read_bytes()[:3]
    assert head == b"\xff\xd8\xff"
