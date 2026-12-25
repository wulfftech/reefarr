"""Where the episodes in a file meet: black, silence and keyframes around each join, kept raw.

For a file of length D holding n episodes, join k (k = 1..n-1) is looked for around k·D/n, within
min(12% of D, 35% of D/n) either side: wide enough for Octonauts: Above & Beyond's break, 43 s
before the middle in every file, and for Arthur's interstitial, which starts 38 s before it and
runs 104 s, and never so wide that two joins' windows of a three-episode file meet.

Each window costs one ffmpeg pass (blackdetect and silencedetect together, decoding only that
stretch and the LEAD_IN before it) and one ffprobe of its video packets. Everything found is kept: every black down to
0.04 s at pix_th 0.10, every silence of 0.25 s under -45 dB, every keyframe. The rules
(rules.py) are pure functions of that, so changing a series' rule proposes it again at once,
with no file read twice. Under this container's 2-CPU cap, three at a
time, a network share gets through about two files a minute.

All times are seconds from the file's own start: ffmpeg's filters count from the seek, and
ffprobe's packets from the stream's start_time, and both are moved onto that.

The cache, `.split-measure.json` beside `.split.json`, keeps a measurement per Sonarr file id
with the file's size when it was measured. A file whose size has changed is measured again, and so
is any entry with anything wrong in it: it is a cache, so a bad entry costs one more measurement
and nothing else. A file that couldn't be measured is kept as its error, and tried again after
ERROR_RETRY_DAYS, so an unreadable file isn't read again every cycle.
"""

from __future__ import annotations

import datetime as dt
import json
import re
import subprocess
from pathlib import Path

from .. import statefile
from . import smart

BLACK_FILTER = "blackdetect=d=0.04:pix_th=0.10"
SILENCE_FILTER = "silencedetect=noise=-45dB:d=0.25"
# a window's share of the file, and of one episode's share: the smaller is used
WINDOW_OF_FILE = 0.12
WINDOW_OF_EPISODE = 0.35
# how far before a window ffmpeg starts reading. A seek in an mpeg-ts gives no picture until the next
# keyframe, and one that began at the window lost any black before it. Past the longest keyframe
# distance seen in the library (10.43 s)
LEAD_IN = 30.0
PROBE_TIMEOUT = 120
# one window of a two-hour file, decoded at two CPUs over CIFS, with room to spare
WINDOW_TIMEOUT = 1800
ERROR_RETRY_DAYS = 7
# what a time, a length or a count may be in the cache: a day of video is far past any file
_TIME_MAX = 10 ** 6

_BLACK = re.compile(r"black_start:\s*(-?[\d.]+)\s+black_end:\s*(-?[\d.]+)")
_SIL_START = re.compile(r"silence_start:\s*(-?[\d.]+)")
_SIL_END = re.compile(r"silence_end:\s*(-?[\d.]+)")


class MeasureError(Exception):
    """A file that couldn't be measured, said in a few words for the page."""


def _run(command: list, timeout: float) -> subprocess.CompletedProcess:
    return subprocess.run(command, capture_output=True, text=True, errors="replace",
                          timeout=timeout)


def _listed(value) -> list:
    return value if isinstance(value, list) else []


def _float(value) -> float | None:
    try:
        out = float(value)
    except (TypeError, ValueError):
        return None
    return out if out == out and abs(out) != float("inf") else None


def windows(duration: float, episodes: int) -> list[dict]:
    """The window each join is looked for in: k, where it would be (expect), lo and hi."""
    half = min(WINDOW_OF_FILE * duration, WINDOW_OF_EPISODE * duration / episodes)
    out = []
    for k in range(1, episodes):
        expect = k * duration / episodes
        lo = max(expect - half, 0.0)
        out.append({"k": k, "expect": round(expect, 3), "lo": round(lo, 3),
                    "hi": round(min(expect + half, duration), 3)})
    return out


def parse_black(stderr: str, start: float) -> list:
    """blackdetect's intervals, moved from the seek onto the file's own time."""
    return [[round(start + float(a), 3), round(start + float(b), 3)]
            for a, b in _BLACK.findall(stderr)]


def parse_silence(stderr: str, start: float, length: float) -> list:
    """silencedetect's intervals on the file's own time. A silence still open when the window
    ends is closed there: it ran at least that long, and the window's end is all that's known."""
    out, opened = [], None
    for line in stderr.splitlines():
        m = _SIL_START.search(line)
        if m:
            opened = start + max(float(m.group(1)), 0.0)
        m = _SIL_END.search(line)
        if m and opened is not None:
            out.append([round(opened, 3), round(start + float(m.group(1)), 3)])
            opened = None
    if opened is not None:
        out.append([round(opened, 3), round(start + length, 3)])
    return out


def within(spans: list, lo: float, hi: float) -> list:
    """The parts of the intervals inside [lo, hi]."""
    return [[max(a, lo), min(b, hi)] for a, b in spans if min(b, hi) > max(a, lo)]


def parse_keys(stdout: str, start_time: float) -> list:
    """The keyframes in ffprobe's packet lines (pts_time,dts_time,flags), on the file's own time.
    A packet with no pts is placed by its dts.

    The flags are the third field, not the last: for an mpeg-ts ffprobe writes an empty field
    after them ("13.440000,13.400000,K__,"), and read from the end every keyframe of a .ts file
    was missed."""
    found = set()
    for line in stdout.splitlines():
        parts = line.strip().split(",")
        if len(parts) < 3 or "K" not in parts[2]:
            continue
        at = _float(parts[0])
        if at is None:
            at = _float(parts[1])
        if at is not None:
            found.add(round(at - start_time, 3))
    return sorted(found)


def _attached(stream: dict) -> bool:
    """A cover picture muxed in as a video stream: not a stream a player plays."""
    disposition = stream.get("disposition")
    return isinstance(disposition, dict) and bool(disposition.get("attached_pic"))


def probe(path: str, run=_run) -> dict:
    """The file's length, start, container, streams and chapters. MeasureError for a file
    ffprobe can't read, or one with no length or no video."""
    try:
        done = run(["ffprobe", "-v", "error", "-print_format", "json", "-show_format",
                    "-show_streams", "-show_chapters", path], PROBE_TIMEOUT)
    except subprocess.TimeoutExpired:
        raise MeasureError("ffprobe took too long") from None
    except OSError as exc:
        raise MeasureError(f"ffprobe couldn't run ({type(exc).__name__})") from None
    try:
        info = json.loads(done.stdout or "{}")
    except ValueError:
        info = {}
    if not isinstance(info, dict):
        info = {}
    fmt = info.get("format") if isinstance(info.get("format"), dict) else {}
    streams = [s for s in _listed(info.get("streams")) if isinstance(s, dict)]
    video = next((s for s in streams if s.get("codec_type") == "video" and not _attached(s)),
                 None)
    duration = _float(fmt.get("duration"))
    if not duration or duration <= 0:
        raise MeasureError("ffprobe can't read the file" if done.returncode else "no length")
    if video is None or not isinstance(video.get("index"), int):
        raise MeasureError("no video stream")
    start_time = _float(fmt.get("start_time")) or 0.0
    return {
        "duration": round(duration, 3),
        "start_time": round(start_time, 3),
        "format": str(fmt.get("format_name") or ""),
        "vindex": video["index"],
        "vcodec": str(video.get("codec_name") or ""),
        "audio": sum(1 for s in streams if s.get("codec_type") == "audio"),
        # what a piece has to come out with (cut.py checks it). Data streams aren't kept by
        # the cut, and an attached picture isn't a stream a player plays
        "streams": [[str(s.get("codec_type") or ""), str(s.get("codec_name") or "")]
                    for s in streams if s.get("codec_type") in ("video", "audio", "subtitle")
                    and not _attached(s)],
        "chapters": sorted(round(at - start_time, 3) for c in _listed(info.get("chapters"))
                           if isinstance(c, dict)
                           and (at := _float(c.get("start_time"))) is not None),
        # what a smart cut matches its re-encode to, and refuses a file on (smart.py): read
        # from the same ffprobe run, so it costs nothing
        "video": smart.video_of(video),
    }


def window(path: str, info: dict, lo: float, hi: float, run=_run) -> dict:
    """Black, silence and keyframes in [lo, hi) of the file's own time."""
    length = hi - lo
    start = max(lo - LEAD_IN, 0.0)
    command = ["ffmpeg", "-nostdin", "-hide_banner", "-ss", f"{start:.3f}", "-t", f"{hi - start:.3f}",
               "-i", path, "-map", f"0:{info['vindex']}", "-vf", BLACK_FILTER, "-an", "-sn",
               "-dn", "-f", "null", "-"]
    if info["audio"]:
        command += ["-map", "0:a:0", "-af", SILENCE_FILTER, "-vn", "-sn", "-dn", "-f", "null",
                    "-"]
    try:
        done = run(command, WINDOW_TIMEOUT)
        packets = run(["ffprobe", "-v", "error", "-select_streams", str(info["vindex"]),
                       "-read_intervals", f"{lo + info['start_time']:.3f}%+{length:.3f}",
                       "-show_entries", "packet=pts_time,dts_time,flags", "-of", "csv=p=0",
                       path], WINDOW_TIMEOUT)
    except subprocess.TimeoutExpired:
        raise MeasureError("reading the file took too long") from None
    except OSError as exc:
        raise MeasureError(f"ffmpeg couldn't run ({type(exc).__name__})") from None
    if done.returncode or packets.returncode:
        raise MeasureError("ffmpeg couldn't read the file around the join")
    return {"black": within(parse_black(done.stderr, start), lo, hi),
            "silence": within(parse_silence(done.stderr, start, hi - start), lo, hi),
            "keys": parse_keys(packets.stdout, info["start_time"])}


def measure(path: str, episodes: int, run=_run) -> dict:
    """The whole measurement of one file: what probe() gives (less the video index), and a
    boundary per join with what window() found. MeasureError when any of it fails."""
    info = probe(path, run)
    boundaries = []
    for w in windows(info["duration"], episodes):
        boundaries.append({**w, **window(path, info, w["lo"], w["hi"], run)})
    return {**{k: v for k, v in info.items() if k != "vindex"}, "boundaries": boundaries}


# ── the cache ────────────────────────────────────────────────────────────────


def cache_path(split_file: str | Path) -> Path:
    """`.split-measure.json`, named from `.split.json` the way the fallback's asks are."""
    split_file = Path(split_file)
    return split_file.with_name(split_file.stem + "-measure" + split_file.suffix)


def _time(value) -> float | None:
    got = statefile.number(value, 0, _TIME_MAX)
    return None if got is None else float(got)


def _times(value) -> list | None:
    if not isinstance(value, list):
        return None
    out = [_time(v) for v in value]
    return None if None in out else out


def _spans(value) -> list | None:
    if not isinstance(value, list):
        return None
    out = []
    for item in value:
        pair = _times(item)
        if pair is None or len(pair) != 2 or pair[0] > pair[1]:
            return None
        out.append(pair)
    return out


def _boundary(raw) -> dict | None:
    if not isinstance(raw, dict):
        return None
    got = {"k": statefile.whole(raw.get("k"), 1, 10_000),
           **{key: _time(raw.get(key)) for key in ("expect", "lo", "hi")},
           "black": _spans(raw.get("black")), "silence": _spans(raw.get("silence")),
           "keys": _times(raw.get("keys"))}
    if None in got.values() or not got["lo"] <= got["expect"] <= got["hi"]:
        return None
    return got


def _entry(raw) -> dict | None:
    """One cached measurement, whole, or None when anything in it is wrong."""
    if not isinstance(raw, dict):
        return None
    size = statefile.whole(raw.get("size"), 1)
    measured = statefile.stamp(raw.get("measured"), aware=True)
    if size is None or measured is None:
        return None
    if "error" in raw:
        error = statefile.text(raw.get("error"), 200)
        return None if not error else {"size": size, "measured": measured, "error": error}
    got = {"size": size, "measured": measured,
           "duration": _time(raw.get("duration")), "start_time": _time(raw.get("start_time")),
           "format": statefile.text(raw.get("format"), 200),
           "vcodec": statefile.text(raw.get("vcodec"), 200),
           "audio": statefile.whole(raw.get("audio"), 0, 1000),
           "chapters": _times(raw.get("chapters"))}
    streams = raw.get("streams")
    if not isinstance(streams, list) or not all(
            isinstance(s, list) and len(s) == 2 and all(isinstance(x, str) and len(x) <= 200
                                                         for x in s) for s in streams):
        return None
    got["streams"] = [list(s) for s in streams]
    boundaries = raw.get("boundaries")
    if not isinstance(boundaries, list) or not boundaries:
        return None
    got["boundaries"] = [_boundary(b) for b in boundaries]
    if None in got.values() or None in got["boundaries"] or not got["duration"]:
        return None
    if [b["k"] for b in got["boundaries"]] != list(range(1, len(got["boundaries"]) + 1)):
        return None
    if "video" in raw:
        # a measurement made before smart cuts has none, and is good for everything else; one
        # that isn't a block is dropped, and a value in it of the wrong shape is no value
        video = smart.read_video(raw["video"])
        if video is None:
            return None
        got["video"] = video
    return got


def read_cache(path: str | Path) -> dict:
    """{Sonarr file id: measurement}, with every entry that has anything wrong in it left out.
    Never raises, and never rewrites the file."""
    raw = statefile.load(path)
    if not isinstance(raw, dict):
        return {}
    out = {}
    for key, value in raw.items():
        if statefile.id_key(key) and (entry := _entry(value)) is not None:
            out[int(key)] = entry
    return out


def write_cache(path: str | Path, entries: dict) -> None:
    statefile.replace(path, json.dumps({str(k): v for k, v in sorted(entries.items())},
                                       ensure_ascii=False).encode("utf-8"))


def wanted(entry: dict | None, size: int | None, now: dt.datetime) -> bool:
    """Whether a file has to be measured (again): nothing cached, a different size, or an error
    older than ERROR_RETRY_DAYS. A file Sonarr gives no size for is measured each time it's
    asked: there is nothing to tell a changed file by."""
    if entry is None or size is None or entry["size"] != size:
        return True
    if "error" in entry:
        when = dt.datetime.fromisoformat(entry["measured"])
        return now - when >= dt.timedelta(days=ERROR_RETRY_DAYS)
    return False


def measured(path: str, episodes: int, size: int, now: dt.datetime, run=_run) -> dict:
    """One file measured, as the cache keeps it: the measurement, or its error."""
    stamp = now.astimezone(dt.timezone.utc).isoformat()
    try:
        got = measure(path, episodes, run)
    except MeasureError as exc:
        return {"size": size, "measured": stamp, "error": str(exc)}
    return {"size": size, "measured": stamp, **got}
