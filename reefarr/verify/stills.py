"""What a file shows, against TVDB's stills.

TVDB's still for an episode (Sonarr's "screenshot") is a frame of the broadcast. A file holding
that episode shows that picture, or one very like it, somewhere; a file holding another episode
doesn't. So every keyframe of the file is compared with every still in its season.

- **Keyframes only.** ffmpeg is told to skip every frame that isn't one (`-skip_frame nokey`), so
  it decodes about one picture in every two to ten seconds and nothing between them. On Seinfeld
  season 3's 22-minute 1080p files that took 7.3 s a file under the container's two CPUs, about
  230 pictures each, where a frame a second took a minute a file.
- **Small and grey.** Each picture and each still is shrunk to 32×24 (4:3) or 32×18 (16:9) grey
  values, with its brightness and contrast taken out (each value less the mean, over the length),
  and two are compared by correlation: 1.0 is the same picture, 0 nothing in common.
- **In whatever framing each has.** A 4:3 show's still may be 16:9 (the middle band of the
  picture), and a 16:9 remaster's still may be 4:3 (the whole of a picture whose sides the
  remaster cut). So a 4:3 picture is also compared by its middle 16:9 band, and the best of the
  framings both sides have is kept. Shape is the display aspect, so an anamorphic DVD's 720×576 is
  16:9 here.

- **A whole look.** A file's own still the second look still doesn't find (under
  verdict.ACCUSE_RAW) may be a frame between two keyframes nowhere near the ones it looked
  around: SpongeBob 1x01's is at 3:31, between keyframes that are other scenes, and its three
  best keyframes (0.40) were elsewhere. sweep() decodes the whole file once at REFINE_RATE and
  scores its own stills on every picture (0.96 there). About twelve seconds for nine minutes of
  SD; done once a file and kept. It runs for an own still under SWEEP_BELOW, not only one under
  ACCUSE_RAW: SpongeBob 1x41's still scores 0.55 to 0.7 on most of its season's files, so its
  own file's 0.64 says nothing either way. Only a file's own stills have one, so it can lift
  its own episode and no rival: the best of every picture in a file is higher than the best of its
  keyframes whether the still is in it or not, and a misnamed file would pass as what it is named.
  So a whole look counts at SWEEP_ACCEPT or more, where the still's own picture is (0.93 to 1.0 on
  the files it found). From SWEEP_NEAR to there it counts only when it beats the still's score on
  every other file of the season by SWEEP_GAP (near()): The Loud House 4x49's still and its
  file's picture are one scene a beat apart, 0.785, and no other file passes 0.43. The score alone
  can't say so: files that are another episode reach 0.76, but on a still that does as well
  elsewhere. Of 88 such files 87 beat every other file by 0.05 at most. Any other whole look only
  says where zoom() should look.

- **A zoomed look.** TVDB's still may be a closer crop of the broadcast frame than the file has:
  SpongeBob 1x41's is the middle three quarters of the file's picture at 0:31, which the whole
  look finds at 0.64 and a crop of it at 0.98. zoom() looks again around the whole look's best
  moments, at ZOOM_SCALE the usual size, comparing middle crops (ZOOMS, at ZOOM_AT) with the
  still. Many crops of many pictures lift any still's best a little, so a zoomed score counts only
  at ZOOM_ACCEPT or more, where nothing but the still's own picture reaches (seven stills not in
  their files at all reached 0.34 to 0.54 zoomed).

- **A second look.** A still is a frame of the broadcast, rarely a keyframe. In live action the
  nearest keyframe is close enough; in animation the pose changes between keyframes and the
  correlation collapses (The Loud House 2x19: the file's best keyframe and the still are the same
  scene a beat apart and correlate 0.49, where a true match elsewhere scores 0.92 to 0.999). So
  refine() decodes short windows at a steady rate around a still's best keyframes and takes the
  best picture there.

What comes out per file is, for each still, the best correlation over its keyframes and the time
of the keyframe that gave it, and for the cells that decide a verdict the same over the pictures
around its best keyframes. Whether that is a match is verdict.py's: a still of the credits
scores well on every file and stands out on none, so each still is judged against how it scores
on the season's other files.
"""

from __future__ import annotations

import json
import math
import re
import subprocess
from operator import mul
from pathlib import Path

# the grid each shape is compared at, and the size ffmpeg shrinks to first: twice the grid, so
# each grid value is the mean of four of ffmpeg's
GRID = {"16": (32, 18), "43": (32, 24)}
DECODE = {"16": (64, 36), "43": (64, 48)}
# wider than this is 16:9 (1.78) or wider; 4:3 is 1.33
WIDE = 1.5
PROBE_TIMEOUT = 120
# a two-hour file's keyframes, decoded over CIFS under two CPUs, with room to spare
DECODE_TIMEOUT = 1800
STILL_TIMEOUT = 60
# what a still may be, fetched: TVDB's are 30 to 300 KB
STILL_BYTES = 5 * 1024 * 1024
# the picture the page shows, of a still or of the best frame
PICTURE_WIDTH = 320
# a file past this many keyframes is compared on an even spread of this many: a feature-length
# file with a keyframe every second would otherwise be 7,000 pictures against every still
MAX_FRAMES = 1500

# refine(): each window runs this many seconds either side of a keyframe, wide enough to hold the
# next keyframe in most files (one in two to ten seconds) so the pose between two is in it
REFINE_RADIUS = 3.0
# pictures a second in a window: a beat of animation is a quarter second, and a window costs
# 24 small pictures
REFINE_RATE = 4
# the best keyframes of a still that are looked around: a repeated scene (an opening, a credits
# card) scores well at several, and the still's own scene may not be the best of them
REFINE_TOP = 3
# a window is six seconds of a file, seeked to, so seconds even over CIFS
REFINE_TIMEOUT = 120
# a still another episode's file scores this on its keyframes is looked at closely too (a still
# of this file's own episode always is): an accusation needs 0.6 raw (verdict.ACCUSE_RAW), which a
# near miss of 0.45 may reach on a closer look
REFINE_FROM = 0.45
# the merged windows a file is looked at in, at most: a file with 33 stills near the threshold
# would otherwise be a hundred seeks. 24 windows of six seconds is a seek each and a few seconds
# of decoding; its own stills' windows are taken first, then the rivals' by keyframe score
REFINE_WINDOWS = 24
# the refinement a cache entry holds is this version's. A cache written before refining existed,
# or by a version that looked differently, is refined once and kept
REFINE_VERSION = 1
# the whole look a cache entry holds is this version's (sweep())
SWEEP_VERSION = 1
# an own still the keyframes and the second look scored under this has a whole look: one under
# OWN_RAW-ish that stands out on no file is as unsettled as one under ACCUSE_RAW
SWEEP_BELOW = 0.8
# the least a whole look counts at by itself: a still that is not in a file has reached 0.76 on one
SWEEP_ACCEPT = 0.8
# the least one counts at when it beats the still's score on every other file of the season by
# SWEEP_GAP, and how many other files that takes to mean anything
SWEEP_NEAR = 0.7
SWEEP_GAP = 0.25
SWEEP_OTHERS = 3
# the zoomed look (zoom()): the crops of the middle of a picture, as a share of its width and
# height, where they sit (the share of the room left over, from the left or top), the size the
# windows are decoded at (times DECODE, so a crop of 70% still has more than the grid's pixels),
# the least a zoomed score counts at, and the version a cache entry's zoomed look is
ZOOMS = (0.9, 0.85, 0.8, 0.75, 0.7)
ZOOM_AT = (0.35, 0.5, 0.65)
ZOOM_SCALE = 2
ZOOM_ACCEPT = 0.9
ZOOM_VERSION = 1

_PTS = re.compile(r"\bpts_time:\s*(-?[\d.]+)")


class StillsError(Exception):
    """A file or a still that couldn't be read, said in a few words for the page."""


def _run(command: list, timeout: float, data: bytes | None = None) -> subprocess.CompletedProcess:
    """A command with its output as bytes: a picture's raw grey values aren't text."""
    return subprocess.run(command, input=data, capture_output=True, timeout=timeout)


# ── pictures as vectors ──────────────────────────────────────────────────────


def norm(values: list) -> list:
    """Brightness and contrast out: each value less the mean, over the length. A flat picture
    (all one grey) is all zeros, and correlates with nothing."""
    mean = sum(values) / len(values)
    centred = [v - mean for v in values]
    length = math.sqrt(sum(x * x for x in centred))
    return [x / length for x in centred] if length else [0.0] * len(centred)


def shrink(px, w: int, x0: int, y0: int, cw: int, ch: int, ow: int, oh: int) -> list:
    """The cw×ch region at (x0, y0) of a w-wide grey picture, as ow×oh means."""
    out = []
    for oy in range(oh):
        ys = range(y0 + oy * ch // oh, y0 + (oy + 1) * ch // oh)
        for ox in range(ow):
            xs = range(x0 + ox * cw // ow, x0 + (ox + 1) * cw // ow)
            values = [px[y * w + x] for y in ys for x in xs]
            out.append(sum(values) / len(values))
    return out


def views(px, shape: str) -> dict:
    """{shape: vector} for one picture decoded at DECODE[shape]: a 16:9 picture whole, and a
    4:3 one whole and by its middle 16:9 band."""
    w, h = DECODE[shape]
    if shape == "16":
        return {"16": norm(shrink(px, w, 0, 0, w, h, *GRID["16"]))}
    band = round(w * 9 / 16)
    return {"43": norm(shrink(px, w, 0, 0, w, h, *GRID["43"])),
            "16": norm(shrink(px, w, 0, (h - band) // 2, w, band, *GRID["16"]))}


def correlate(still: dict, frame: dict) -> float:
    """The best correlation over the shapes both have."""
    return max((sum(map(mul, still[shape], frame[shape])) for shape in still if shape in frame),
               default=0.0)


def shape_of(width: int, height: int, sar: str | None = None) -> str:
    """"16" or "43", by the display aspect: the width times the sample aspect, over the height."""
    aspect = width / height
    if sar and re.fullmatch(r"\d+:\d+", sar):
        num, den = (int(x) for x in sar.split(":"))
        if num and den:
            aspect *= num / den
    return "16" if aspect > WIDE else "43"


# ── reading them ─────────────────────────────────────────────────────────────


def probe(path_or_data, run=_run) -> dict:
    """{shape, start}: the first video stream's shape and the file's start time. A picture is
    probed from its bytes. StillsError for one ffprobe can't read or with no video."""
    piped = isinstance(path_or_data, bytes)
    command = ["ffprobe", "-v", "error", "-print_format", "json", "-show_format",
               "-show_streams", "-select_streams", "V:0", "-i",
               "pipe:0" if piped else str(path_or_data)]
    try:
        done = run(command, PROBE_TIMEOUT, path_or_data if piped else None)
    except subprocess.TimeoutExpired:
        raise StillsError("ffprobe took too long") from None
    except OSError as exc:
        raise StillsError(f"ffprobe couldn't run ({type(exc).__name__})") from None
    try:
        info = json.loads((done.stdout or b"{}").decode("utf-8", "replace"))
    except ValueError:
        info = {}
    info = info if isinstance(info, dict) else {}
    streams = info.get("streams") if isinstance(info.get("streams"), list) else []
    video = next((s for s in streams if isinstance(s, dict)
                  and isinstance(s.get("width"), int) and isinstance(s.get("height"), int)
                  and s["width"] > 0 and s["height"] > 0), None)
    if video is None:
        raise StillsError("no picture in it" if piped else "no video stream")
    fmt = info.get("format") if isinstance(info.get("format"), dict) else {}
    try:
        start = float(fmt.get("start_time") or 0.0)
    except (TypeError, ValueError):
        start = 0.0
    start = start if math.isfinite(start) else 0.0
    sar = video.get("sample_aspect_ratio")
    return {"shape": shape_of(video["width"], video["height"], sar if isinstance(sar, str) else None),
            "start": start}


def keyframes(path: str, run=_run) -> list:
    """[(seconds from the file's start, views)] for every keyframe of the first video stream,
    spread down to MAX_FRAMES. The time is the picture's own, from showinfo, so the page can
    take that frame again."""
    shape, frames = decoded(path, run)
    return [(at, views(px, shape)) for at, px in frames]


def decoded(path: str, run=_run) -> tuple:
    """(shape, [(seconds from the file's start, grey bytes at DECODE[shape])]) for every keyframe
    of the first video stream, spread down to MAX_FRAMES: what keyframes() compares with the
    stills, and what same.py hashes, from one decode."""
    info = probe(path, run)
    shape = info["shape"]
    w, h = DECODE[shape]
    command = ["ffmpeg", "-nostdin", "-hide_banner", "-nostats", "-loglevel", "info",
               "-skip_frame", "nokey", "-i", path, "-map", "0:V:0", "-fps_mode", "passthrough",
               "-vf", f"scale={w}:{h},format=gray,showinfo", "-an", "-sn", "-f", "rawvideo", "-"]
    try:
        done = run(command, DECODE_TIMEOUT)
    except subprocess.TimeoutExpired:
        raise StillsError("decoding the keyframes took too long") from None
    except OSError as exc:
        raise StillsError(f"ffmpeg couldn't run ({type(exc).__name__})") from None
    raw = done.stdout or b""
    size = w * h
    count = len(raw) // size
    if done.returncode != 0 or count == 0:
        raise StillsError("ffmpeg couldn't decode its keyframes")
    stamps = [float(m) for m in _PTS.findall((done.stderr or b"").decode("utf-8", "replace"))]
    picks = range(count) if count <= MAX_FRAMES else sorted(
        {round(i * (count - 1) / (MAX_FRAMES - 1)) for i in range(MAX_FRAMES)})
    out = []
    for i in picks:
        at = stamps[i] - info["start"] if i < len(stamps) else None
        out.append((None if at is None else round(max(at, 0.0), 3), raw[i * size:(i + 1) * size]))
    return shape, out


def windows(times: list) -> list:
    """[(begin, end)] seconds: each time's window, REFINE_RADIUS either side (from 0 at the least),
    with those that touch or overlap made one, in order."""
    merged: list = []
    for t in sorted(times):
        begin, end = max(t - REFINE_RADIUS, 0.0), t + REFINE_RADIUS
        if merged and begin <= merged[-1][1]:
            # the times are sorted and the radius is one, so this window ends last
            merged[-1][1] = end
        else:
            merged.append([begin, end])
    return [(begin, end) for begin, end in merged]


def choose(order: list, around: dict, cap: int = REFINE_WINDOWS) -> list:
    """The episode ids of `order` (most wanted first) whose windows fit in `cap` together: each is
    taken if the merged windows of all taken so far and its own stay within the cap, or if it is
    the first (its own few windows are never the reason a file isn't looked at). One that doesn't
    fit is passed over and a later one that overlaps what is taken may still."""
    kept, times = [], []
    for eid in order:
        trial = times + list(around[eid])
        if not kept or len(windows(trial)) <= cap:
            kept.append(eid)
            times = trial
    return kept


def refine(path: str, shape: str, still_views: dict, around: dict, run=_run) -> dict:
    """{episode id: [best correlation, seconds from the file's start]} for each still in
    `still_views` ({episode id: views}) against pictures decoded at REFINE_RATE a second around
    the times in `around` ({episode id: [seconds]}). The windows of every still are merged first
    (windows()) and each merged one is decoded once, so a scene that several stills share costs one
    decode; every still is then scored on every picture. The time is in decoded()'s frame of
    reference, so picture() takes the same frame. Input-side -ss makes each window a seek, not a
    read from the start. StillsError for a window that can't be decoded."""
    if not still_views:
        return {}
    w, h = DECODE[shape]
    size = w * h
    best: dict = {}
    for begin, end in windows([t for eid in still_views for t in around[eid]]):
        command = ["ffmpeg", "-nostdin", "-hide_banner", "-nostats", "-loglevel", "error",
                   "-ss", f"{begin:.3f}", "-t", f"{end - begin:.3f}",
                   "-i", path, "-map", "0:V:0",
                   "-vf", f"fps={REFINE_RATE},scale={w}:{h},format=gray", "-an", "-sn",
                   "-f", "rawvideo", "-"]
        try:
            done = run(command, REFINE_TIMEOUT)
        except subprocess.TimeoutExpired:
            raise StillsError("looking around a keyframe took too long") from None
        except OSError as exc:
            raise StillsError(f"ffmpeg couldn't run ({type(exc).__name__})") from None
        raw = done.stdout or b""
        count = len(raw) // size
        if done.returncode != 0 or count == 0:
            raise StillsError("ffmpeg couldn't decode around a keyframe")
        for i in range(count):
            seen = views(raw[i * size:(i + 1) * size], shape)
            for eid, sv in still_views.items():
                c = correlate(sv, seen)
                if eid not in best or c > best[eid][0]:
                    best[eid] = (c, begin + i / REFINE_RATE)
    return {eid: [round(c, 4), round(at, 3)] for eid, (c, at) in best.items()}


def sweep(path: str, shape: str, still_views: dict, run=_run) -> dict:
    """{episode id: [best correlation, seconds from the file's start]} for each still in
    `still_views` against the whole file decoded at REFINE_RATE a second, in one pass: the whole
    look (the module's note). StillsError for a file that can't be decoded."""
    if not still_views:
        return {}
    w, h = DECODE[shape]
    size = w * h
    command = ["ffmpeg", "-nostdin", "-hide_banner", "-nostats", "-loglevel", "error",
               "-i", path, "-map", "0:V:0",
               "-vf", f"fps={REFINE_RATE},scale={w}:{h},format=gray", "-an", "-sn",
               "-f", "rawvideo", "-"]
    try:
        done = run(command, DECODE_TIMEOUT)
    except subprocess.TimeoutExpired:
        raise StillsError("looking through the whole file took too long") from None
    except OSError as exc:
        raise StillsError(f"ffmpeg couldn't run ({type(exc).__name__})") from None
    raw = done.stdout or b""
    count = len(raw) // size
    if done.returncode != 0 or count == 0:
        raise StillsError("ffmpeg couldn't decode the whole file")
    best: dict = {}
    for i in range(count):
        seen = views(raw[i * size:(i + 1) * size], shape)
        for eid, sv in still_views.items():
            c = correlate(sv, seen)
            if eid not in best or c > best[eid][0]:
                best[eid] = (c, i / REFINE_RATE)
    return {eid: [round(c, 4), round(at, 3)] for eid, (c, at) in best.items()}


def near(score: float, others: list) -> bool:
    """Whether a whole look under SWEEP_ACCEPT found the still's own picture all the same: at
    SWEEP_NEAR or more, and SWEEP_GAP above its score on each of the season's other files."""
    return (score >= SWEEP_NEAR and len(others) >= SWEEP_OTHERS
            and score - max(others) >= SWEEP_GAP)


def crops(px, w: int, h: int, shape: str) -> list:
    """The ZOOMS × ZOOM_AT × ZOOM_AT middle crops of a w×h grey picture, each as GRID[shape]
    values with its brightness and contrast out (norm)."""
    gw, gh = GRID[shape]
    out = []
    for scale in ZOOMS:
        cw, ch = round(w * scale), round(h * scale)
        for fy in ZOOM_AT:
            for fx in ZOOM_AT:
                x0, y0 = round((w - cw) * fx), round((h - ch) * fy)
                out.append(norm(shrink(px, w, x0, y0, cw, ch, gw, gh)))
    return out


def zoom(path: str, shape: str, still_views: dict, around: dict, run=_run) -> dict:
    """{episode id: [best correlation, seconds from the file's start]} for each still in
    `still_views` against the middle crops (crops()) of the pictures decoded at REFINE_RATE a
    second around the times in `around`, at ZOOM_SCALE times the usual size: the zoomed look (the
    module's note). A still with no view at the file's shape is left out. StillsError for a
    window that can't be decoded."""
    wanted = {eid: sv[shape] for eid, sv in still_views.items() if shape in sv}
    if not wanted:
        return {}
    w, h = (n * ZOOM_SCALE for n in DECODE[shape])
    size = w * h
    best: dict = {}
    for begin, end in windows([t for eid in wanted for t in around[eid]]):
        command = ["ffmpeg", "-nostdin", "-hide_banner", "-nostats", "-loglevel", "error",
                   "-ss", f"{begin:.3f}", "-t", f"{end - begin:.3f}",
                   "-i", path, "-map", "0:V:0",
                   "-vf", f"fps={REFINE_RATE},scale={w}:{h},format=gray", "-an", "-sn",
                   "-f", "rawvideo", "-"]
        try:
            done = run(command, REFINE_TIMEOUT)
        except subprocess.TimeoutExpired:
            raise StillsError("a zoomed look took too long") from None
        except OSError as exc:
            raise StillsError(f"ffmpeg couldn't run ({type(exc).__name__})") from None
        raw = done.stdout or b""
        count = len(raw) // size
        if done.returncode != 0 or count == 0:
            raise StillsError("ffmpeg couldn't decode a window to zoom in on")
        for i in range(count):
            seen = crops(raw[i * size:(i + 1) * size], w, h, shape)
            for eid, target in wanted.items():
                c = max(sum(map(mul, target, v)) for v in seen)
                if eid not in best or c > best[eid][0]:
                    best[eid] = (c, begin + i / REFINE_RATE)
    return {eid: [round(c, 4), round(at, 3)] for eid, (c, at) in best.items()}


def still(data: bytes, run=_run) -> dict:
    """One still's views, from its bytes. StillsError for one ffmpeg can't read."""
    shape = probe(data, run)["shape"]
    w, h = DECODE[shape]
    command = ["ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "error", "-i", "pipe:0",
               "-frames:v", "1", "-vf", f"scale={w}:{h},format=gray", "-f", "rawvideo", "-"]
    try:
        done = run(command, STILL_TIMEOUT, data)
    except (subprocess.TimeoutExpired, OSError):
        raise StillsError("ffmpeg couldn't read the still") from None
    raw = done.stdout or b""
    if done.returncode != 0 or len(raw) < w * h:
        raise StillsError("ffmpeg couldn't read the still")
    return views(raw[:w * h], shape)


def score(frames: list, stills: dict) -> dict:
    """{episode id: [best correlation, the time of the keyframe that gave it]} for each still
    against one file's keyframes."""
    return score_top(frames, stills, 1)[0]


def score_top(frames: list, stills: dict, n: int = REFINE_TOP) -> tuple:
    """(score(), {episode id: the times of its n best keyframes, best first}) in one pass: what
    refine() looks around. A keyframe with no time can't be looked around and is left out."""
    out, tops = {}, {}
    for episode_id, sv in stills.items():
        ranked = sorted(((correlate(sv, fv), t) for t, fv in frames), key=lambda ct: -ct[0])
        best, at = ranked[0] if ranked else (-1.0, None)
        out[episode_id] = [round(best, 4), at]
        tops[episode_id] = [t for _, t in ranked if t is not None][:n]
    return out, tops


# ── fetching a still, and the pictures the page shows ───────────────────────


def fetch(url, get=None) -> bytes:
    """A still's bytes from the address Sonarr gives for it (TVDB's artwork host). http or https
    only, at most STILL_BYTES, and StillsError for anything else: a still that can't be had is
    an episode with no still, never a stopped check."""
    if not isinstance(url, str) or not re.match(r"\Ahttps?://[^\s/@]+/\S*\Z", url):
        raise StillsError("no still")
    if get is None:
        import requests

        def get(address):
            with requests.get(address, timeout=30, stream=True) as answer:
                answer.raise_for_status()
                chunks, total = [], 0
                for chunk in answer.iter_content(64 * 1024):
                    chunks.append(chunk)
                    total += len(chunk)
                    if total > STILL_BYTES:
                        break
                return b"".join(chunks)
    try:
        data = get(url)
    except Exception as exc:  # noqa: BLE001 - whatever the network does, it's no still
        raise StillsError(f"couldn't fetch the still ({type(exc).__name__})") from None
    if not isinstance(data, bytes) or not data:
        raise StillsError("couldn't fetch the still")
    if len(data) > STILL_BYTES:
        raise StillsError("the still is too big to be one")
    return data


def picture(source, out: Path, at: float | None = None, run=_run) -> bool:
    """A PICTURE_WIDTH JPEG for the page: of a still's bytes, or of a file's frame at `at`
    seconds. Whether it was made."""
    out.parent.mkdir(parents=True, exist_ok=True)
    piped = isinstance(source, bytes)
    command = ["ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "error", "-y"]
    if not piped and at is not None:
        command += ["-ss", f"{max(at, 0.0):.3f}"]
    command += ["-i", "pipe:0" if piped else str(source), "-map", "0:V:0", "-frames:v", "1",
                "-vf", f"scale={PICTURE_WIDTH}:-2", "-q:v", "5", str(out)]
    try:
        done = run(command, STILL_TIMEOUT if piped else PROBE_TIMEOUT, source if piped else None)
    except (subprocess.TimeoutExpired, OSError):
        return False
    return done.returncode == 0 and out.is_file() and out.stat().st_size > 0
