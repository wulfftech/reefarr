"""One story of a two-story half-hour, cut out of the half-hour at its middle ad break.

10 numbers a cartoon by the half-hour and names both its stories in the title
("S1 Ep. 35 - Girl Guru / Come Sale Away"); TVDB, and so Sonarr, numbers the
stories. sources.tenplay lists such a half-hour once per story, and each of
those episodes downloads the whole half-hour. With `split_at_break: true` on
the source, a half-hour that names exactly two stories is cut in two, and each
episode keeps its own story.

10 marks no story boundary. What its stream does mark is where the ad breaks
were (sources.base.ad_breaks), and the break between two stories is the one
nearest the middle. Measured on 2026-11-04 over all 60 of The Loud House's
half-hours on 10: the 56 with two stories have exactly two breaks inside the
programme, the nearer is 0.1 to 3.2 seconds from the middle, and the other is
at least 241 seconds from it. Frame grabs of "Girl Guru / Come Sale Away" put
Girl Guru's iris-out at 674 s and Come Sale Away's title card at 676 s, where
the break is. The four one-story specials have two breaks in the same places,
which is why a cut is only ever made where 10's title names two stories (the
source's `half`), never because there is a break near the middle.

So a cut is made only where it can be told: the break nearest the middle is
within WINDOW of it, and every other break is further than CLEAR from it.
Anything else keeps the whole half-hour, as before, and says why.

The cut is a stream copy (no re-encode, nothing lost), and each break sits on
a segment boundary, which is a keyframe. ffmpeg's segment muxer starts its
second file at the first keyframe at or after the time it is given, so it is
given a little before the break (KEYFRAME_SLACK): the playlist's times are
sums of rounded segment lengths, and asked for the break exactly, a boundary a
millisecond earlier would be passed over for the next keyframe, seconds later.
"""

from __future__ import annotations

import logging
import subprocess
from dataclasses import dataclass
from pathlib import Path

from .sources.base import AdBreaks, ad_breaks

log = logging.getLogger(__name__)

# the middle break may be this share of the programme from its middle: 5% of a
# 22-minute half-hour is 67 seconds, against the 3.2 measured
WINDOW = 0.05
# and every other break further than this share from it: 15% is 202 seconds of
# a 22-minute half-hour, against the 241 measured
CLEAR = 0.15
# how far before the break ffmpeg is told to split (see the top of this module).
# Less than any keyframe interval a stream has, so the keyframe it finds is the
# one at the break
KEYFRAME_SLACK = 0.25
# how far the downloaded file's length may be from the playlist's sum before the
# playlist's times are taken not to be the file's. A remux trims or pads a frame
# or two; an ad pod left in, or a gap where one was, is tens of seconds
LENGTH_SLACK = 2.0
# ...and a kept story from the length the cut should have given it, measured
# against the file's own length. A frame or two of remux, and well short of a
# keyframe interval, so a split that found the keyframe after the break's, and
# put seconds of one story at the other's end, keeps the half-hour whole
STORY_SLACK = 1.5
# ffmpeg's muxer for each container yt-dlp may leave a 10 download in
_MUXERS = {".mp4": "mp4", ".m4v": "mp4", ".mkv": "matroska", ".ts": "mpegts"}
# a stream copy of a 1 GB half-hour takes seconds; this is for one that hangs
_FFMPEG_SECONDS = 600
# the cut's own outputs, beside the download's temp file: "<temp stem>.cut1.mp4".
# downloader._produced_path never takes one for the download itself
CUT_SUFFIX = ".cut"

STORIES = {1: "the first story", 2: "the second story"}


def clock(seconds: float) -> str:
    """11:16, or 1:02:03 for anything an hour or longer."""
    whole = int(round(seconds))
    hours, rest = divmod(whole, 3600)
    minutes, secs = divmod(rest, 60)
    return f"{hours}:{minutes:02d}:{secs:02d}" if hours else f"{minutes}:{secs:02d}"


@dataclass(frozen=True)
class Cut:
    """Where to cut a half-hour, or why not. `why` is said either way: on the
    download queue's row, the run's row and the log."""

    at: float | None
    why: str


def middle_break(breaks: AdBreaks | None) -> Cut:
    """The break between a half-hour's two stories, where it can be told."""
    if breaks is None or breaks.length <= 0:
        return Cut(None, "its stream carried no playlist to find its ad breaks in")
    if not breaks.at:
        return Cut(None, "its stream has no ad break in it")
    middle = breaks.length / 2
    nearest = min(breaks.at, key=lambda at: abs(at - middle))
    of = clock(breaks.length)
    if abs(nearest - middle) > WINDOW * breaks.length:
        return Cut(None, f"no ad break is within {WINDOW:.0%} of its middle "
                         f"(the nearest is at {clock(nearest)} of {of})")
    rival = [at for at in breaks.at if at != nearest and abs(at - middle) <= CLEAR * breaks.length]
    if rival:
        return Cut(None, f"ad breaks at {clock(nearest)} and {clock(rival[0])} of {of} are both near its "
                         "middle, so which is between the stories can't be told")
    return Cut(nearest, f"cut at its middle ad break, {clock(nearest)} of {of}")


def _length(path: Path, run) -> float | None:
    """The file's length in seconds, as ffprobe reads its container, or None."""
    try:
        done = run(["ffprobe", "-v", "error", "-show_entries", "format=duration",
                    "-of", "default=noprint_wrappers=1:nokey=1", str(path)],
                   capture_output=True, text=True, timeout=60, check=False)
        value = float(done.stdout.strip()) if done.returncode == 0 else None
    except (OSError, subprocess.SubprocessError, ValueError):
        return None
    return value if value is not None and value > 0 else None


def _remove(*paths: Path) -> None:
    for path in paths:
        try:
            path.unlink(missing_ok=True)
        except OSError as exc:
            log.debug("couldn't remove %s: %s", path.name, exc)


def outputs(path: Path) -> tuple[Path, Path]:
    """The two files the cut of `path` writes, the first story's and the second's."""
    return tuple(path.with_name(f"{path.stem}{CUT_SUFFIX}{n}{path.suffix}") for n in (1, 2))


def keep_half(path: Path, info: dict, half: int, *, run=subprocess.run) -> tuple[Path, str]:
    """`path`, a whole half-hour yt-dlp has just finished, cut down to its
    `half` (1 or 2), and what to say about it.

    The kept story comes back as a new temp file beside `path`, and `path` is
    removed. Wherever the cut can't be made, or doesn't come out the length it
    should, `path` itself comes back whole with the reason, and nothing it
    wrote is left: the episode gets the half-hour, which is what it got before
    there was a cut. `info` is the download's own extraction, so the breaks
    are the ones in the stream that was downloaded, whatever a probe found.
    """
    # an int and not a bool, which Python takes for 1
    story = STORIES.get(half) if type(half) is int else None
    if story is None:
        return path, "kept the whole half-hour: it isn't one story of two"

    def whole(why: str) -> tuple[Path, str]:
        _remove(*outputs(path))
        return path, f"kept the whole half-hour: {why}"

    breaks = ad_breaks(info)
    cut = middle_break(breaks)
    if cut.at is None:
        return whole(cut.why)
    muxer = _MUXERS.get(path.suffix.lower())
    if muxer is None:
        return whole(f"a {path.suffix or 'nameless'} file isn't one this cuts")
    length = _length(path, run)
    if length is None:
        return whole("ffprobe couldn't read how long the download is")
    if abs(length - breaks.length) > LENGTH_SLACK:
        return whole(f"the download is {clock(length)} long and its playlist {clock(breaks.length)}, "
                     "so the playlist's times aren't the file's")

    first, second = outputs(path)
    _remove(first, second)
    # the segment muxer names its files from a pattern: "<stem>.cut1.mp4" for
    # the first, "<stem>.cut2.mp4" for the second, by its start number. Every
    # other "%" in the path is doubled, or a staging directory with one in its
    # name would be read as part of the pattern
    pattern = str(path.with_name(f"{path.stem}{CUT_SUFFIX}")).replace("%", "%%") + "%d" + path.suffix
    command = ["ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "error", "-y",
               "-i", str(path), "-map", "0", "-dn", "-ignore_unknown", "-c", "copy",
               "-f", "segment", "-segment_format", muxer,
               "-segment_times", f"{max(cut.at - KEYFRAME_SLACK, 0):.3f}",
               "-segment_start_number", "1", "-reset_timestamps", "1", pattern]
    try:
        done = run(command, capture_output=True, text=True, timeout=_FFMPEG_SECONDS, check=False)
    except (OSError, subprocess.SubprocessError) as exc:
        return whole(f"ffmpeg couldn't be run ({type(exc).__name__})")
    if done.returncode != 0:
        said = " ".join(str(done.stderr or "").split())[:200]
        log.warning("ffmpeg couldn't cut %s: %s", path.name, said or f"exit {done.returncode}")
        return whole(f"ffmpeg couldn't cut it (exit {done.returncode})")

    kept = first if half == 1 else second
    expected = cut.at if half == 1 else length - cut.at
    got = _length(kept, run) if kept.exists() else None
    if got is None:
        return whole("the cut left no file ffprobe can read for " + story)
    if abs(got - expected) > STORY_SLACK:
        return whole(f"the cut gave {story} {clock(got)} where it should have been {clock(expected)}")
    _remove(second if half == 1 else first, path)
    return kept, f"{story}, {cut.why}"
