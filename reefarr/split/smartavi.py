"""A smart cut of MPEG-4 with B-frames in an AVI (Xvid, DivX), packed bitstream or not.

An AVI stores no presentation times: a chunk's place in the file is its time. With B-frames the
frames are stored out of the order they show, so smartcut.py's way (times read off packets, a seek,
B-frames dropped by their times) doesn't apply. This counts frames instead:

- what shows when is read by decoding the file from its start. A seek into such an AVI can begin
  on a frame that needs one before it, and decodes to other pictures, so nothing here seeks to
  decode;
- the re-encode has B-frames too, so a decoder reads the whole piece with one frame of delay and
  nothing is lost or shown twice at the join;
- the copy is unpacked (ffmpeg's mpeg4_unpack_bframes: one frame to a chunk), starts on the
  keyframe's own chunk, and has the B-frames that show before the keyframe taken out, with the
  chunks after them moved up to close the gap;
- the piece stays an AVI. Its audio is copied from where the original's frame before the piece's
  first would be, which is the delay the original plays with too.

A frame is one `step`. The file's frame at display position n is shown by ffmpeg at (n+1) steps,
and its chunk, for a keyframe with no B-frames showing before it, is at n steps.
"""

from __future__ import annotations

import json
import shutil
from pathlib import Path

from . import cut as cutting
from . import smart
from . import smartcut
from .rules import clock

# a chunk no larger than this is a placeholder for a dropped frame (an N-VOP), never a keyframe,
# though a packed file's index flags one as if it were
PLACEHOLDER = 16
# the most B-frames that may show before the keyframe they follow
MOST_LEADING = 4
# past the end of any file, for a read of all of it
WHOLE = 10 ** 7
# how far an audio packet may be from one frame of audio after the last, in seconds
AUDIO_WITHIN = 0.003
# samples in one audio frame: what an AVI's audio has to step by for its times to mean anything
SAMPLES = {"mp2": 1152, "ac3": 1536}


def frames(src, until: float, run) -> list:
    """(shows, picture type, interlaced) of every frame decoded from the file's start to `until`,
    on ffmpeg's own times. A decode of everything before the cut, so it has a cut's time limit."""
    done = cutting._call(run, ["ffprobe", "-v", "error", "-select_streams", "V:0",
                               "-read_intervals", f"%{until:.3f}", "-print_format", "json",
                               "-show_entries",
                               "frame=best_effort_timestamp_time,pict_type,interlaced_frame",
                               str(src)], cutting.CUT_TIMEOUT)
    try:
        got = json.loads(done.stdout or "{}")
    except ValueError:
        got = {}
    got = got if isinstance(got, dict) else {}
    out = []
    for f in got.get("frames") or []:
        shows = smartcut._time(f.get("best_effort_timestamp_time")) if isinstance(f, dict) else None
        if shows is not None:
            out.append((shows, str(f.get("pict_type") or ""), f.get("interlaced_frame") == 1))
    return out


def chunks(src, until: float, run) -> list:
    """(time, size, flagged a keyframe) of every video chunk up to `until`."""
    got = smartcut._json(run, ["ffprobe", "-v", "error", "-select_streams", "V:0",
                               "-read_intervals", f"%{until:.3f}", "-print_format", "json",
                               "-show_entries", "packet=dts_time,size,flags", str(src)])
    out = []
    for p in got.get("packets") or []:
        if not isinstance(p, dict):
            continue
        at, size = smartcut._time(p.get("dts_time")), smartcut._time(p.get("size"))
        if at is not None and size is not None:
            out.append((at, int(size), "K" in str(p.get("flags") or "")))
    return out


def audio_problem(src, lo: float, hi: float, run) -> str | None:
    """Why the audio's times can't be trusted between `lo` and `hi`, or None. An AVI times audio
    by counting: chunks where each holds whole frames, or bytes at one bit rate. A variable bit
    rate written as if it were constant (common in old files) gives times that wander from the
    sound, and a cut there would be out of step."""
    streams = smartcut._json(run, ["ffprobe", "-v", "error", "-select_streams", "a",
                                   "-print_format", "json", "-show_entries",
                                   "stream=index,codec_name,sample_rate", str(src)])
    for stream in streams.get("streams") or []:
        if not isinstance(stream, dict):
            continue
        codec = stream.get("codec_name")
        rate = smartcut._time(stream.get("sample_rate"))
        if codec == "mp3" and rate:
            samples = 1152 if rate >= 32000 else 576
        else:
            samples = SAMPLES.get(codec)
        if str(codec).startswith("pcm_"):
            # uncompressed: its bytes are its time
            continue
        if not samples or not rate:
            return f"{codec or 'unknown'} audio in an AVI"
        got = smartcut._json(run, ["ffprobe", "-v", "error", "-select_streams",
                                   str(stream.get("index")), "-read_intervals",
                                   f"{lo:.3f}%{hi:.3f}", "-print_format", "json",
                                   "-show_entries", "packet=dts_time", str(src)])
        times = [t for p in got.get("packets") or [] if isinstance(p, dict)
                 and (t := smartcut._time(p.get("dts_time"))) is not None]
        step = samples / rate
        if len(times) < 2 or any(abs((b - a) - step) > AUDIO_WITHIN
                                 for a, b in zip(times, times[1:])):
            return ("MP3 that is variable bit rate but marked constant" if codec == "mp3"
                    else f"{codec} audio with uneven times")
    return None


def plan(shown: list, found: list, target: float, step: float) -> smartcut.Plan:
    """Where the piece starts and what is re-encoded, from the decoded frames and the chunks.
    `key` is the keyframe's chunk, `leading` the B-frames after it that show before it."""
    start = next((i for i, (t, _, _) in enumerate(shown) if t >= target - step / 2), None)
    if start is None or shown[start][0] - target > step or shown[0][0] > target:
        raise cutting.CutError(f"the frames at the cut at {clock(target)} couldn't be read")
    key = next((i for i in range(start + 1, len(shown)) if shown[i][1] == "I"), None)
    if key is None:
        raise cutting.CutError(f"no keyframe after the cut at {clock(target)}")
    first, shows = shown[start][0], shown[key][0]
    if shows - first > smart.MAX_SECONDS:
        raise cutting.CutError(f"the next keyframe is {shows - first:.1f} s after the cut")
    run_ = [t for t, _, _ in shown[start:key + 1]]
    if any(abs((b - a) - step) > smartcut.SPACING * step for a, b in zip(run_, run_[1:])):
        raise cutting.CutError(f"the frames from {clock(first)} to the keyframe at {shows:.2f} s "
                               "aren't evenly spaced")
    if any(i for _, _, i in shown[start:key + 1]):
        raise cutting.CutError("a smart cut can't match interlaced MPEG-4")
    before = [t for t, size, k in found if k and size > PLACEHOLDER and t <= shows - step / 2]
    leading = round((shows - max(before)) / step) - 1 if before else -1
    if not 0 <= leading <= MOST_LEADING:
        raise cutting.CutError(f"the keyframe shown at {shows:.2f} s couldn't be found in the file")
    return smartcut.Plan(first, max(before), key - start, step, 0.0, leading)


def tail_filters(p: smartcut.Plan, key_data: bytes) -> list:
    """The copy's bitstream filters: unpacked, so that each picture has a chunk of its own (a
    packed file's decoder is told it is packed by the original's header, which the piece's isn't),
    the B-frames that show before the keyframe taken out and what follows moved up into their
    places, and the original's header in front of each keyframe that lacks one."""
    chain = ["mpeg4_unpack_bframes"]
    if p.leading:
        chain.append(f"noise=drop=between(n\\,1\\,{p.leading})")
    # counted from K: the seek is half a frame before it, and at 24000/1001 that half rounds up,
    # which left K a tick on and an empty chunk after it. The frames dropped are moved over by a
    # whole number of ticks, which their length in seconds, divided back, is not quite
    chain.append(f"setts=dts=DTS-STARTDTS-gt(N\\,0)*round({p.leading * p.step:.9f}/TB)")
    if not smart.has_header("mpeg4", key_data):
        chain.append("dump_extra=freq=keyframe")
    return ["-bsf:v", ",".join(chain)]


def piece(src: str, c, end: float, last: bool, video: dict, start_time: float, out: Path,
          ext: str, run) -> float:
    """smartcut.piece for this case: the piece written to `out`, and where it starts."""
    if ext != ".avi":
        raise cutting.CutError("a smart cut can't match MPEG-4 with B-frames unless the file's "
                               "name ends in .avi")
    if start_time:
        raise cutting.CutError("a smart cut can't match an AVI that doesn't start at 0")
    step = float(1 / smart.rate(video["fps"]))
    until = c.start + c.opens + smartcut.PAST_KEY
    # every frame the piece will hold, for the check after the join
    shown = frames(src, WHOLE if last else max(end, until), run)
    p = plan(shown, chunks(src, until, run), c.start, step)
    why = audio_problem(src, max(p.start - 2.0, 0.0), p.start + p.frames * step + 2.0, run)
    if why:
        raise cutting.CutError(f"a smart cut can't match {why}")
    # the keyframe's chunk, by dropping every chunk before it rather than seeking: ffmpeg seeks
    # an AVI with B-frames to some way before where it is told
    from_key = ["-i", src, "-ss", f"{p.key - step / 2:.6f}", "-map", "0:V:0", "-c", "copy"]
    scratch = out.parent / "smart"
    shutil.rmtree(scratch, ignore_errors=True)
    scratch.mkdir(parents=True)
    try:
        smartcut._ffmpeg(run, [*from_key, "-bsf:v", "mpeg4_unpack_bframes", "-frames:v", "1",
                               "-f", "m4v", str(scratch / "key.raw")],
                         "read the keyframe the copy starts on")
        key_data = smartcut._read(scratch / "key.raw", "keyframe")
        problem = smart.keyframe_problem("mpeg4", key_data)
        shows = p.start + p.frames * step
        if problem:
            raise cutting.CutError(f"the keyframe at {shows:.2f} s {problem}")
        original = ["-copyts", "-i", src]
        trim = smart.filters(video, p.start - smartcut.EARLY * step)
        encode = smart.encoder(video, p.frames)
        encode[encode.index("-bf") + 1] = "1"
        head = scratch / "head.avi"
        smartcut._ffmpeg(run, [*original, "-map", "0:V:0", "-an", "-sn", "-dn", "-vf", trim,
                               "-frames:v", str(p.frames), "-fps_mode", "cfr", *encode,
                               "-f", "avi", str(head)],
                         f"re-encode the {shows - p.start:.1f} s to the keyframe")
        smartcut._looks_like(run, head, original, p.start, p)
        length = [] if last else ["-t", f"{end - (p.key - step / 2):.3f}"]
        smartcut._ffmpeg(run, [*from_key, *tail_filters(p, key_data), *length,
                               "-f", "avi", str(scratch / "tail.avi")],
                         f"copy from the keyframe at {shows:.2f} s")
        first = chunks(scratch / "tail.avi", 1.0, run)
        if not first or not first[0][2] or first[0][1] <= PLACEHOLDER:
            raise cutting.CutError(f"the copy from the keyframe at {shows:.2f} s doesn't start "
                                   "on it")
        (scratch / "join.ffconcat").write_text(
            f"ffconcat version 1.0\nfile head.avi\nduration {p.frames * step:.6f}\n"
            "file tail.avi\n", encoding="utf-8")
        # the audio from one frame before the piece's first, as the original plays it
        audio_from = max(p.start - step, 0.0)
        smartcut._ffmpeg(run, smartcut.final_command(
            src, scratch / "join.ffconcat", out, audio_from,
            None if last else end - audio_from, ext, video), "join the re-encode to the copy")
        smartcut.check(out, video, p, run)
        # and past the join, to the end: nothing above sees a picture lost or out of place there.
        # Counted, then each compared: a packed bitstream that is irregular loses pictures on
        # being unpacked
        got = len(frames(out, WHOLE, run))
        want = [t for t, _, _ in shown if t >= p.start - step / 2 and (last or t < end - 2 * step)]
        if got < len(want) or (last and got > len(want)):
            raise cutting.CutError(f"{out.name} has {got} frames where the original has "
                                   f"{len(want)}")
        smartcut._looks_like(run, out, original, p.start, smartcut.Plan(
            p.start, p.key, len(want), step, 0.0, p.leading), reencoded=p.frames)
    finally:
        shutil.rmtree(scratch, ignore_errors=True)
    return p.start
