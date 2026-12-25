"""The pictures either side of each cut, for the page.

For each cut, a 320 px JPEG of:

  before  the earlier piece's last picture, half a second before the black (or the cut, for
          fixed, which has none)
  after   the later piece's first picture, 0.3 s after the black (or the cut)
  opens   the frame the later piece opens on, where that isn't in the black: a lead's last
          seconds of the episode before, or the end of two_cuts' stretch

They are the evidence the operator approves a series on, so they are made from the original
before anything is cut, and made again whenever a cut moves. Their names are built from the Sonarr
file id, the join and one word of PICTURES, never from anything Sonarr or the page sends
(state.picture_name), and the page serves only a name `.split.json` lists for that file.
"""

from __future__ import annotations

import subprocess
from pathlib import Path

from . import state

BEFORE = 0.5
AFTER = 0.3
WIDTH = 320
TIMEOUT = 120


def _run(command: list, timeout: float) -> subprocess.CompletedProcess:
    return subprocess.run(command, capture_output=True, text=True, errors="replace",
                          timeout=timeout)


def times(cut: dict) -> dict:
    """{which: seconds in the original} for one cut, as state.py stores a cut."""
    black = cut.get("black")
    start, end = (black[0], black[1]) if black else (cut["start"], cut["start"])
    out = {"before": max(start - BEFORE, 0.0), "after": end + AFTER}
    if cut["kind"] in ("lead", "stretch"):
        out["opens"] = cut["start"]
    return out


def make(src: str, file_id: int, cut: dict, folder: Path, run=_run) -> list:
    """The pictures for one cut, written into `folder`: which of PICTURES were made."""
    folder.mkdir(parents=True, exist_ok=True)
    made = []
    for which, at in times(cut).items():
        out = folder / state.picture_name(file_id, cut["k"], which)
        command = ["ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "error", "-y",
                   "-ss", f"{at:.3f}", "-i", src, "-map", "0:V:0", "-frames:v", "1",
                   "-vf", f"scale={WIDTH}:-2", "-q:v", "5", str(out)]
        try:
            done = run(command, TIMEOUT)
        except (subprocess.TimeoutExpired, OSError):
            continue
        if done.returncode == 0 and out.is_file() and out.stat().st_size > 0:
            made.append(which)
    return [which for which in state.PICTURES if which in made]


def clear(folder: Path, file_id: int) -> None:
    """Every picture of one file: its cuts moved, or it was split."""
    for which in state.PICTURES:
        for k in range(1, 101):
            (folder / state.picture_name(file_id, k, which)).unlink(missing_ok=True)
