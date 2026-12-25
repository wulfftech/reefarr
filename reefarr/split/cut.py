"""Cutting one file into its pieces by stream copy, and checking each piece.

Each piece is cut on a run of its own, from its keyframe to its end, so a piece can open a second
before the previous one ends (a lead) and nothing either episode had is lost. Every stream is
copied (`-map 0 -c copy`) but data streams, which the containers in the library can't all carry;
chapters are dropped, since the original's describe the whole file, and so is the container's
title ("A + B"). An mp4 is written without an edit list (`-use_editlist 0`): with one, the mp4
muxer hides the frames between the keyframe and the seek point, which is the start of the next
episode.

**Where a seek lands.** A later piece is cut with an input-side `-ss` just past its keyframe K,
and where that lands depends on the file. Measured with ffmpeg 8.0.1, with
the seek at K plus:

  mkv, H.264 with B-frames      under 0.2 s: the keyframe before K. 0.2 s and up: K
  mkv, a keyframe every frame   0.02 s and under: K. More: that much later, into the next episode
  mp4                           any of them: K
  mpeg-ts                       0.1 s and under: K. 0.2 s and up: the keyframe after K

So no one offset is right. Each later piece's seek is found first: a one-frame cut with the input's
own timestamps (`-copyts -frames:v 1`) says where a seek to K + d lands, for d from SEEK_TRIES in
turn, and the first that lands on K is used. One landing a frame or so later, still inside the
black, is taken too. One that lands before K, but still inside the black, is kept in reserve:
the piece then opens with a little more black. Once a seek lands past where the piece may start,
larger ones only land later, so the file stops there.

**The check**, each piece, before anything is handed to Sonarr:
- its length is within LENGTH_WITHIN of its end less where its seek landed;
- its first video packet is a keyframe;
- it has the original's video, audio and subtitle streams, codec for codec.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
from dataclasses import dataclass, field
from pathlib import Path

from .rules import KEY_SLACK

# how far past a keyframe a seek is tried, in order: see the module docstring
SEEK_TRIES = (0.01, 0.05, 0.1, 0.2, 0.3, 0.5, 1.0)
# a landing this close to the keyframe is on it: the two clocks round to the millisecond
ON_KEY = 0.01
# a piece's length against its plan: audio can run a few frames either side of the video
LENGTH_WITHIN = 0.5
CUT_TIMEOUT = 1800
PROBE_TIMEOUT = 120
_COMMON = ["-map", "0", "-dn", "-ignore_unknown", "-c", "copy", "-map_chapters", "-1",
           "-metadata", "title="]
_MP4 = (".mp4", ".m4v", ".mov")
_EXT = re.compile(r"\A\.[a-z0-9]{1,5}\Z")


def safe_ext(path: str) -> str:
    """The file's extension, lowercased, when it is one (.mkv, .mp4, .avi, .ts): the pieces and
    the held copy keep it, and nothing else of Sonarr's path goes into a name here."""
    ext = os.path.splitext(path)[1].lower()
    return ext if _EXT.match(ext) else ""


class CutError(Exception):
    """A piece that couldn't be cut, or didn't come out as planned, said for the page."""


@dataclass
class Piece:
    path: Path
    # on the original's time: where the piece starts (the keyframe its seek landed on) and ends
    start: float
    end: float
    # what came out
    length: float = 0.0
    streams: list = field(default_factory=list)


def _run(command: list, timeout: float) -> subprocess.CompletedProcess:
    return subprocess.run(command, capture_output=True, text=True, errors="replace",
                          timeout=timeout)


def _call(run, command, timeout):
    try:
        return run(command, timeout)
    except subprocess.TimeoutExpired:
        raise CutError(f"{command[0]} took too long") from None
    except OSError as exc:
        raise CutError(f"{command[0]} couldn't run ({type(exc).__name__})") from None


def _first_packet(path: Path, run) -> tuple:
    """(pts, is a keyframe) of a file's first video packet; pts None when it has none."""
    done = _call(run, ["ffprobe", "-v", "error", "-select_streams", "v:0", "-read_intervals",
                       "%+#1", "-show_entries", "packet=pts_time,flags", "-of", "csv=p=0",
                       str(path)], PROBE_TIMEOUT)
    first = (done.stdout or "").split()
    parts = first[0].split(",") if first else []
    try:
        pts = float(parts[0])
    except (IndexError, ValueError):
        pts = None
    return pts, len(parts) > 1 and "K" in parts[1]


def landing(src: str, target: float, start_time: float, scratch: Path, run=_run) -> float | None:
    """Where an input-side seek to `target` (the original's time) lands: the time of the first
    video frame a stream copy from there begins with. None when nothing came out."""
    probe = scratch / ".landing.mkv"
    done = _call(run, ["ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "error", "-y",
                       "-ss", f"{target:.3f}", "-i", src, "-map", "0:V:0", "-c", "copy",
                       "-copyts", "-frames:v", "1", "-f", "matroska", str(probe)], PROBE_TIMEOUT)
    try:
        if done.returncode:
            return None
        pts, _ = _first_packet(probe, run)
        return None if pts is None else round(pts - start_time, 3)
    finally:
        probe.unlink(missing_ok=True)


def seek_for(src: str, key: float, window: tuple, start_time: float, scratch: Path,
             run=_run) -> tuple:
    """(seek target, where it lands) for a piece that starts on the keyframe at `key` and may
    start anywhere in `window`. CutError when no seek lands in it."""
    reserve = None
    for d in SEEK_TRIES:
        target = key + d
        landed = landing(src, target, start_time, scratch, run)
        if landed is None:
            continue
        if abs(landed - key) <= ON_KEY:
            return target, landed
        if landed < key:
            if landed >= window[0]:
                reserve = (target, landed)
            continue
        if landed <= window[1]:
            return target, landed
        break
    if reserve is not None:
        return reserve
    raise CutError(f"no seek lands on the keyframe at {key:.2f} s")


def command(src: str, out: Path, target: float | None, length: float | None, ext: str) -> list:
    """One piece's ffmpeg command: from a seek to `target` (None: the file's start), for
    `length` seconds (None: to the end)."""
    cmd = ["ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "error", "-y"]
    if target is not None:
        cmd += ["-ss", f"{target:.3f}"]
    cmd += ["-i", src, *_COMMON]
    if length is not None:
        cmd += ["-t", f"{length:.3f}"]
    if ext in _MP4:
        cmd += ["-use_editlist", "0"]
    return cmd + [str(out)]


def probe_piece(path: Path, run=_run) -> dict:
    """A piece's length, its streams, and whether its first video packet is a keyframe."""
    done = _call(run, ["ffprobe", "-v", "error", "-print_format", "json", "-show_format",
                       "-show_streams", str(path)], PROBE_TIMEOUT)
    try:
        info = json.loads(done.stdout or "{}")
    except ValueError:
        info = {}
    info = info if isinstance(info, dict) else {}
    fmt = info.get("format") if isinstance(info.get("format"), dict) else {}
    streams = [s for s in info.get("streams") or [] if isinstance(s, dict)]
    try:
        length = float(fmt.get("duration"))
    except (TypeError, ValueError):
        length = 0.0
    _, keyframe = _first_packet(path, run)
    return {"length": length if length == length else 0.0,
            "streams": [[str(s.get("codec_type") or ""), str(s.get("codec_name") or "")]
                        for s in streams if s.get("codec_type") in ("video", "audio", "subtitle")
                        and not (isinstance(s.get("disposition"), dict)
                                 and s["disposition"].get("attached_pic"))],
            "keyframe": keyframe}


def check(piece: Piece, got: dict, streams: list) -> None:
    """CutError unless the piece came out as planned."""
    planned = piece.end - piece.start
    if abs(got["length"] - planned) > LENGTH_WITHIN:
        raise CutError(f"{piece.path.name} is {got['length']:.1f} s long, not {planned:.1f} s")
    if not got["keyframe"]:
        raise CutError(f"{piece.path.name} doesn't start on a keyframe")
    if got["streams"] != streams:
        raise CutError(f"{piece.path.name} hasn't the original's streams")


def window_of(c) -> tuple:
    """Where piece k+1 may start, for cut c. Anywhere in the black for a clean cut; from its
    keyframe on for a lead or a stretch (earlier would be a longer one); and a frame either side
    of the keyframe for fixed, which has no black."""
    lo = c.start - KEY_SLACK
    if c.black is None:
        return lo, c.start + KEY_SLACK
    if c.kind == "clean":
        lo = min(lo, c.black[0] - KEY_SLACK)
    return lo, c.black[1] + KEY_SLACK


def cut(src: str, proposal, measurement: dict, out: Path, run=_run) -> list:
    """Every piece of the file, cut into `out` and checked: a list of Piece. CutError at the
    first one that fails; whatever was cut stays in `out` for the caller to clear."""
    ext = safe_ext(src)
    if not ext:
        raise CutError("the file's name has no extension a piece could keep")
    out.mkdir(parents=True, exist_ok=True)
    pieces = []
    last = len(proposal.pieces) - 1
    for n, (start, end) in enumerate(proposal.pieces):
        target = None
        if n and proposal.cuts[n - 1].kind == "smart":
            # re-encoded to its first keyframe, then copied (smartcut.py). Imported here: it
            # builds on this module
            from . import smartcut
            path = out / f"piece{n + 1}{ext}"
            start = smartcut.piece(src, proposal.cuts[n - 1], end, n == last, measurement, path,
                                   ext, run)
            piece = Piece(path, start, end)
            got = probe_piece(path, run)
            check(piece, got, measurement["streams"])
            piece.length, piece.streams = got["length"], got["streams"]
            pieces.append(piece)
            continue
        if n:
            c = proposal.cuts[n - 1]
            target, start = seek_for(src, c.start, window_of(c), measurement["start_time"], out,
                                     run)
        length = None if n == last else end - (target if target is not None else 0.0)
        path = out / f"piece{n + 1}{ext}"
        done = _call(run, command(src, path, target, length, ext), CUT_TIMEOUT)
        if done.returncode:
            raise CutError(f"ffmpeg couldn't cut piece {n + 1}")
        piece = Piece(path, start, end)
        got = probe_piece(path, run)
        check(piece, got, measurement["streams"])
        piece.length, piece.streams = got["length"], got["streams"]
        pieces.append(piece)
    return pieces


def hold(src: str, folder: Path) -> Path:
    """A copy of the original in `folder`, the same size, kept until its pieces are in Sonarr:
    Sonarr recycles the original as soon as the first piece imports. CutError if it isn't.

    Named `original<ext>` whatever Sonarr called it: a name taken from the path could be "..",
    and the copy would land outside the folder."""
    folder.mkdir(parents=True, exist_ok=True)
    held = folder / f"original{safe_ext(src)}"
    try:
        shutil.copy2(src, held)
        same = held.stat().st_size == os.stat(src).st_size
    except OSError as exc:
        raise CutError(f"the original couldn't be copied to staging ({type(exc).__name__})") from None
    if not same:
        raise CutError("the copy of the original isn't the original's size")
    return held
