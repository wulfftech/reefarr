"""A smart cut, carried out: the one piece of a file that starts where the original has no
keyframe. smart.py says what is matched and how the parts join; docs/splitting.md says when a cut
is smart. Every other piece is cut as cut.py cuts it.

The steps, each one ffmpeg or ffprobe run, in a folder of their own beside the pieces:

1. the original's video stream described again, and refused as smart.py refuses it;
2. its packets from before the cut to past the next keyframe: where the piece starts (the first
   frame at or after the cut), the keyframe K the copy starts on (the first after that), how many
   frames lie between, that they are evenly spaced, K's decode delay (how long before it shows
   it is decoded) and whether any frame after K in the file shows before it (an open GOP);
3. the frames to be re-encoded decoded, and refused if any is interlaced, but for MPEG-2: an
   MPEG-4 stream says nothing about its fields until its frames are decoded;
4. K's access unit, raw: refused unless a copy can start on it, and, for H.264, where the
   original's SPS and PPS come from;
5. the re-encode, of exactly those frames, raw;
6. its headers put right (smart.head) and its timestamps given back, as MPEG-TS (as an AVI for an
   AVI), with its decode times set back by K's decode delay: the copy's first decode time is that
   much before K shows, and decode times must keep rising across the join;
7. the copy, from K to the piece's end, as MPEG-TS (AVI), without the frames that show before K
   (the re-encode has them) and with the original's header in front of each keyframe where the
   codec needs it there;
8. the two joined by ffmpeg's concat demuxer, the re-encode's length given, so the copy's first
   frame is the one after the re-encode's last; and muxed into the piece with the original's
   audio and subtitles, copied in one run from the piece's first frame, so the sound is never cut
   but at the piece's own ends;
9. the piece checked: its video is the original's (codec, profile, level, pixel format, size,
   sample aspect ratio, frame rate, field order, time base), its frames are evenly spaced across
   the join with a keyframe on it and decode in order with no errors, and its audio starts with
   its video.

An MP4 piece keeps its edit list here. The stream copy in cut.py writes none, because one hides the
frames between the keyframe and the seek; a smart piece has no frames before its first, and its
edit list is what keeps its audio in step with video whose decode times start before it shows.
"""

from __future__ import annotations

import json
import logging
import re
import shutil
from dataclasses import dataclass
from pathlib import Path

from . import cut as cutting
from . import smart
from .rules import clock

log = logging.getLogger(__name__)

# a frame may sit this much of a frame from where an even spacing puts it: Matroska keeps
# milliseconds, so a 23.976 fps frame lands 41 or 42 ms after the one before
SPACING = 0.25
# a piece's audio has to start this close to its video, in seconds: a stream copy starts the
# sound on a whole audio frame, and the longest the library has (AC-3, 32 ms) fits well inside
AV_WITHIN = 0.1
# how far past the keyframe the packets are read, for the frames of an open GOP that show before it
PAST_KEY = 2.0
# the least each re-encoded frame may be like the original's, as PSNR: at CRF 16 or qscale 2 a
# frame comes out at 35 dB or more, and a frame next to the one it should be, on anything that
# moves, well under 25
MIN_PSNR = 25.0
# and each copied frame, where a whole piece is compared: it is the original's own picture, and
# in a still scene the frame next to it passes MIN_PSNR
MIN_COPIED = 45.0
# how far before its first frame's time the re-encode's trim starts, in frames. Under half: an
# AVI's time base is one frame, and half a frame before is then a tie that rounds either way
EARLY = 0.3
PSNR = re.compile(r"psnr_avg:(\S+)")
# the fields a piece's video has to have as the original's
MATCHED = ("codec", "profile", "level", "pix_fmt", "width", "height", "sar", "fps", "field_order",
           "time_base")


@dataclass
class Plan:
    # on the original's time
    start: float   # the piece's first frame
    key: float     # the keyframe the copy starts on
    frames: int    # how many frames from start up to key are re-encoded
    step: float    # one frame, in seconds
    delay: float   # how long before K shows it is decoded
    leading: int   # frames after K in the file that show before it
    # where the re-encode's decoding is sought to: a second before the last keyframe before the
    # start. An MPEG-TS seek lands on the first keyframe after where it is aimed, so it is aimed
    # before the one decoding has to start from, and the frames up to the start are trimmed
    # off by their own timestamps
    seek: float = 0.0


def with_timestamps(paths: tuple, run):
    """`run` for an MPEG-PS original: every read of it, and of the piece made from it, has ffmpeg
    work out the presentation times that are lacking. A program stream stamps only some of its
    frames (a DVD's, often only the keyframes), and a frame without a time would be taken to show
    when it is decoded."""
    def stamped(command: list, timeout: float):
        out = []
        for i, arg in enumerate(command):
            if arg == "-i" and i + 1 < len(command) and command[i + 1] in paths:
                out += ["-fflags", "+genpts"]
            elif arg in paths and command[0] == "ffprobe":
                out += ["-fflags", "+genpts"]
            out.append(arg)
        return run(out, timeout)
    return stamped


def _json(run, command) -> dict:
    done = cutting._call(run, command, cutting.PROBE_TIMEOUT)
    try:
        got = json.loads(done.stdout or "{}")
    except ValueError:
        got = {}
    return got if isinstance(got, dict) else {}


def describe(path, run) -> dict:
    """The file's video stream, as a measurement keeps it (smart.video_of), with its start."""
    got = _json(run, ["ffprobe", "-v", "error", "-print_format", "json", "-show_streams",
                      "-select_streams", "V:0", str(path)])
    streams = [s for s in got.get("streams") or [] if isinstance(s, dict)]
    return smart.video_of(streams[0] if streams else None)


def _time(value) -> float | None:
    try:
        got = float(value)
    except (TypeError, ValueError):
        return None
    return got if got == got else None


def packets(path, interval: str, start_time: float, run) -> list:
    """(shows, decoded, keyframe) of each video packet ffprobe reads in `interval` (its
    -read_intervals), in file order, on the file's own time. A packet with no presentation time
    is placed by its decode time."""
    done = cutting._call(run, ["ffprobe", "-v", "error", "-select_streams", "V:0",
                               "-read_intervals", interval,
                               "-show_entries", "packet=pts_time,dts_time,flags", "-of", "csv=p=0",
                               str(path)], cutting.PROBE_TIMEOUT)
    out = []
    for line in (done.stdout or "").splitlines():
        parts = line.strip().split(",")
        if len(parts) < 3:
            continue
        pts, dts = _time(parts[0]), _time(parts[1])
        shows = pts if pts is not None else dts
        if shows is None:
            continue
        out.append((round(shows - start_time, 6),
                    None if dts is None else round(dts - start_time, 6), "K" in parts[2]))
    return out


def plan(found: list, target: float, step: float) -> Plan:
    """Where the piece starts and what is re-encoded, from the packets around the cut. CutError
    when the frames can't be re-encoded as they stand."""
    shown = sorted(p for p, _, _ in found)
    start = next((p for p in shown if p >= target - step / 2), None)
    if start is None or start - target > step or shown[0] > target:
        raise cutting.CutError(f"the frames at the cut at {clock(target)} couldn't be read")
    keys = sorted(p for p, _, k in found if k and p > start + step / 2)
    if not keys:
        raise cutting.CutError(f"no keyframe after the cut at {clock(target)}")
    at = keys[0]
    if at - start > smart.MAX_SECONDS:
        raise cutting.CutError(f"the next keyframe is {at - start:.1f} s after the cut")
    index = next(i for i, (p, _, k) in enumerate(found) if k and p == at)
    between = [p for p in shown if start - step / 2 <= p < at - step / 2]
    run_ = between + [at]
    if any(abs((b - a) - step) > SPACING * step for a, b in zip(run_, run_[1:])):
        raise cutting.CutError(f"the frames from {clock(start)} to the keyframe at {at:.2f} s "
                               "aren't evenly spaced")
    dts = found[index][1]
    delay = max(at - dts, 0.0) if dts is not None else 0.0
    leading = sum(1 for p, _, _ in found[index + 1:] if p < at - step / 2)
    before = [p for p, _, k in found if k and p <= start + step / 2]
    seek = max((max(before) if before else start - smart.MAX_SECONDS) - 1.0, 0.0)
    return Plan(start, at, len(between), step, round(delay, 6), leading, round(seek, 3))


def stretch_frames(src, p: Plan, start_time: float, run) -> list:
    """(interlaced, top field first) of each decoded frame to be re-encoded, picked by its time:
    a read from a given time starts at the keyframe before it, so counting frames from there
    would be of others."""
    done = cutting._call(run, ["ffprobe", "-v", "error", "-select_streams", "V:0",
                               "-read_intervals",
                               f"{p.seek + start_time:.3f}%{p.key + start_time + PAST_KEY:.3f}",
                               "-print_format", "json", "-show_entries",
                               "frame=best_effort_timestamp_time,interlaced_frame,top_field_first",
                               str(src)], cutting.CUT_TIMEOUT)
    try:
        got = json.loads(done.stdout or "{}")
    except ValueError:
        got = {}
    frames = got.get("frames") if isinstance(got, dict) else None
    lo, hi = p.start + start_time - p.step / 2, p.key + start_time - p.step / 2
    out = [(f.get("interlaced_frame") == 1, f.get("top_field_first") == 1)
           for f in frames or [] if isinstance(f, dict)
           and (at := _time(f.get("best_effort_timestamp_time"))) is not None and lo <= at < hi]
    if len(out) != p.frames:
        raise cutting.CutError(f"the frames at the cut at {clock(p.start)} couldn't be read")
    return out


def mpeg2_stretch(src, p: Plan, shown: list, key_data: bytes, height: int, scratch: Path,
                  run) -> tuple:
    """(the kinds of closed captions, the field order to re-encode interlaced in: "tff", "bff"
    or None for progressive) of the stretch to be re-encoded, `shown` its frames as
    stretch_frames gives them. Refuses what the re-encode can't be matched to: field pictures,
    repeated fields, captions in a form the encoder doesn't write, and frames that don't go with
    the sequence's own progressive flag, but for film: progressive frames alone, in a sequence
    flagged interlaced. The encoder unsets the flag only for frames it codes as interlaced, so
    film's re-encode has it set and the copy doesn't. That matters where the picture is an odd
    number of macroblock rows: an interlaced sequence is coded a row taller, and a decoder starts
    again at the join and drops the frame it holds. Of an even number (480, 576 and 1080 lines) the two
    are coded the same size and it carries on; check() reads the decoded frames in any case."""
    _ffmpeg(run, ["-ss", f"{p.seek:.3f}", "-i", src, "-map", "0:V:0", "-c", "copy",
                  "-t", f"{p.key - p.seek + 0.5:.3f}", "-f", "mpeg2video",
                  str(scratch / "stretch.m2v")], "read the stretch to be re-encoded")
    data = _read(scratch / "stretch.m2v", "stretch")
    fields, repeats, captions = smart.mpeg2_coding(data)
    if fields:
        raise cutting.CutError("a smart cut can't match MPEG-2 coded as field pictures")
    if repeats:
        raise cutting.CutError("a smart cut can't match MPEG-2 with repeated fields")
    for kind, name in (("dvd", "DVD"), ("scte20", "SCTE-20")):
        if kind in captions:
            raise cutting.CutError(f"a smart cut can't keep {name} closed captions")
    if not (smart.interlaced_sequence(data) or smart.interlaced_sequence(key_data)):
        if any(woven for woven, _ in shown):
            raise cutting.CutError("a smart cut can't match MPEG-2 whose interlacing changes")
        return captions, None
    if not any(woven for woven, _ in shown) and (height + 15) // 16 % 2 == 0:
        return captions, None
    if not all(woven for woven, _ in shown):
        raise cutting.CutError("a smart cut can't match MPEG-2 with progressive frames in an "
                               "interlaced stream")
    orders = {first for _, first in shown}
    if len(orders) > 1:
        raise cutting.CutError("a smart cut can't match a field order that changes")
    return captions, "tff" if orders.pop() else "bff"


def captioned(path: list, trim: str | None, run) -> int:
    """How many decoded frames carry closed captions: of the input `path` gives, cut by `trim`."""
    chain = f"{trim},showinfo" if trim else "showinfo"
    done = cutting._call(run, ["ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "info", *path,
                               "-map", "0:V:0", "-vf", chain, "-f", "null", "-"],
                         cutting.CUT_TIMEOUT)
    if done.returncode:
        raise cutting.CutError("ffmpeg couldn't read the closed captions")
    return (done.stderr or "").count("A53 Part 4 Closed Captions")


def _ffmpeg(run, command: list, what: str) -> None:
    done = cutting._call(run, ["ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "error", "-y",
                               *command], cutting.CUT_TIMEOUT)
    if done.returncode:
        # the page says which step; ffmpeg's own words go to the container's log alone
        log.warning("ffmpeg couldn't %s: %s", what, (done.stderr or "").strip()[-300:])
        raise cutting.CutError(f"ffmpeg couldn't {what}")


def _read(path: Path, what: str) -> bytes:
    try:
        data = path.read_bytes()
    except OSError:
        data = b""
    if not data:
        raise cutting.CutError(f"ffmpeg wrote no {what}")
    return data


def tail_filters(codec: str, p: Plan, target: float, key_data: bytes) -> list:
    """The copy's bitstream filters: the frames that show before K dropped (their time is the
    re-encode's), and the original's header in front of every keyframe where the codec keeps it
    nowhere else. `target` is where the copy's seek is aimed: ffmpeg counts the copy's times
    from it. The drop is written without commas, which a filter chain splits on: floor() of a
    time before K over a million seconds is -1, and of one after it 0."""
    chain = []
    if p.leading and codec == "mpeg2video":
        # counted from the copy's own first packet, K: ffmpeg 6.1 doesn't take an MPEG-TS
        # original's start time off the copy's times, so where K falls can't be worked out
        chain.append(f"noise=drop=floor(((pts-startpts)*tb+{p.step / 2:.6f})/1000000)")
    elif p.leading:
        before = (p.key - target) - p.step / 2
        chain.append(f"noise=drop=floor((pts*tb-({before:.6f}))/1000000)")
    if not smart.has_header(codec, key_data):
        chain.append("dump_extra=freq=keyframe")
    return ["-bsf:v", ",".join(chain)] if chain else []


def piece(src: str, c, end: float, last: bool, measurement: dict, out: Path, ext: str,
          run) -> float:
    """Piece k+1 of the cut `c`, written to `out`, from the first frame at the cut to `end` (the
    file's end when `last`): where it starts. CutError when any step fails or the piece doesn't
    come out as the original's."""
    start_time = measurement["start_time"]
    if measurement["format"] == "mpeg":
        run = with_timestamps((src, str(out)), run)
    video = describe(src, run)
    why = smart.refusal(video, measurement["format"])
    if why:
        raise cutting.CutError(f"a smart cut can't match {why}")
    codec = video["codec"]
    step = float(1 / smart.rate(video["fps"]))
    target = c.start
    if smart.reordered(video, measurement["format"]):
        from . import smartavi
        return smartavi.piece(src, c, end, last, video, start_time, out, ext, run)
    found = packets(src, f"{target - 1.0 + start_time:.3f}%"
                         f"{target + c.opens + PAST_KEY + start_time:.3f}", start_time, run)
    p = plan(found, target, step)
    shown = stretch_frames(src, p, start_time, run)
    if codec != "mpeg2video" and any(woven for woven, _ in shown):
        raise cutting.CutError(f"a smart cut can't match interlaced {smart.CODECS[codec]}")
    scratch = out.parent / "smart"
    shutil.rmtree(scratch, ignore_errors=True)
    scratch.mkdir(parents=True)
    joined = "avi" if ext == ".avi" else "mpegts"
    part = ".avi" if ext == ".avi" else ".ts"
    try:
        # 4. K's access unit, on the seek that lands on it
        seek, _ = cutting.seek_for(src, p.key, (p.key, p.key), start_time, scratch, run)
        raw = smart.RAW[codec]
        _ffmpeg(run, ["-ss", f"{seek:.3f}", "-i", src, "-map", "0:V:0", "-c", "copy",
                      "-frames:v", "1", "-f", raw, str(scratch / "key.raw")],
                "read the keyframe the copy starts on")
        key_data = _read(scratch / "key.raw", "keyframe")
        problem = smart.keyframe_problem(codec, key_data)
        if problem:
            raise cutting.CutError(f"the keyframe at {p.key:.2f} s {problem}")
        captions = set()
        if codec == "mpeg2video":
            # what the stream and its frames say, whatever the container's label
            captions, parity = mpeg2_stretch(src, p, shown, key_data, video["height"],
                                             scratch, run)
            video = {**video, "parity": parity}
        ps_id = 0
        if codec == "h264":
            used = smart.h264_ids(smart.units(key_data))
            ps_id = smart.free_id(used)
            if ps_id is None:
                raise cutting.CutError("the original uses every SPS id")
        # 5. the re-encode, decoded from before the last keyframe ahead of the start and trimmed
        # to it by the original's own timestamps (-copyts), so where a seek lands doesn't matter
        original = ["-noaccurate_seek", "-ss", f"{p.seek:.3f}", "-copyts", "-i", src]
        trim = smart.filters(video, p.start + start_time - EARLY * step)
        encode = [*original, "-map", "0:V:0", "-an", "-sn", "-dn", "-vf", trim,
                  "-frames:v", str(p.frames), "-fps_mode", "cfr",
                  *smart.encoder(video, p.frames, ps_id)]
        head = scratch / f"head{part}"
        if codec == "mpeg4":
            # nothing in an MPEG-4 stream needs putting right, and its frames have no reordering
            # to time: straight into the part it is joined from, with its own time base
            _ffmpeg(run, [*encode, "-f", joined, str(head)],
                    f"re-encode the {p.key - p.start:.1f} s to the keyframe")
        else:
            _ffmpeg(run, [*encode, "-f", raw, str(scratch / "head.raw")],
                    f"re-encode the {p.key - p.start:.1f} s to the keyframe")
            encoded = _read(scratch / "head.raw", "re-encode")
            if codec == "h264" and smart.h264_ids(smart.units(encoded)) != {ps_id}:
                raise cutting.CutError("the re-encode didn't take an SPS id of its own")
            if measurement["format"] == "mpeg":
                encoded = smart.stuffed(encoded)
            (scratch / "head.es").write_bytes(smart.head(codec, encoded, key_data))
            # 6. its timestamps
            setts = ["-bsf:v", f"setts=dts=DTS-{p.delay:.6f}/TB"] if p.delay else []
            _ffmpeg(run, ["-f", smart.RAW_IN[codec], "-framerate", video["fps"].replace(":", "/"),
                          "-i", str(scratch / "head.es"), "-map", "0:v:0", "-c", "copy", *setts,
                          "-f", joined, str(head)],
                    "give the re-encode its timestamps")
        _looks_like(run, head, original, p.start + start_time, p)
        if captions:
            # they are counted by what ffmpeg's log calls them: none found where the stream has
            # them means it calls them something else, and two counts of 0 would pass
            if not captioned(["-i", str(scratch / "stretch.m2v")], None, run):
                raise cutting.CutError("ffmpeg couldn't read the closed captions")
            if captioned(["-i", str(head)], None, run) < min(
                    p.frames, captioned(original, trim + f",trim=end_frame={p.frames}", run)):
                raise cutting.CutError("the re-encode lost closed captions")
        # 7. the copy
        length = [] if last else ["-t", f"{end - seek:.3f}"]
        _ffmpeg(run, ["-ss", f"{seek:.3f}", "-i", src, "-map", "0:V:0", "-c", "copy",
                      *tail_filters(codec, p, seek, key_data), *length,
                      "-f", joined, str(scratch / f"tail{part}")],
                f"copy from the keyframe at {p.key:.2f} s")
        _copied_from_its_keyframe(packets(scratch / f"tail{part}", "%+#64", 0.0, run), p)
        # 8. the join, and the piece
        (scratch / "join.ffconcat").write_text(
            f"ffconcat version 1.0\nfile head{part}\nduration {p.frames * step:.6f}\n"
            f"file tail{part}\n", encoding="utf-8")
        _ffmpeg(run, final_command(src, scratch / "join.ffconcat", out, p.start,
                                   None if last else end - p.start, ext, video, key_data,
                                   measurement["format"]),
                "join the re-encode to the copy")
        # 9. the checks
        check(out, video, p, run)
    finally:
        shutil.rmtree(scratch, ignore_errors=True)
    return p.start


def _looks_like(run, head: Path, original: list, first: float, p: Plan,
                reencoded: int | None = None) -> None:
    """CutError unless every frame of the re-encode is the original's frame it stands for, to
    within MIN_PSNR (and, with `reencoded`, every frame after that many is copied and within
    MIN_COPIED): a re-encode that started a frame early or late is a different picture on
    every frame with movement in it, and nothing else would notice. `original` is how the
    re-encode read the original; the original's frames are picked here by `first`, the first
    one's own time, and not by the re-encode's trim, or a trim a frame out would be compared
    with itself. The filter pairs each re-encoded frame with the last
    original frame at or before its time, and the two clocks round differently (the re-encode's
    90 kHz, an original's milliseconds put a 23.976 fps frame up to half a millisecond either
    side), so the re-encode is timed half a frame late: each of its frames then falls between
    the original frame it stands for and the next, whichever way either clock rounded."""
    half = f"setpts=PTS-STARTPTS+{p.step / 2:.9f}/TB"
    # `t` is the frame's time in seconds, not rounded to the time base
    wanted = f"select='gte(t\\,{first - p.step / 2:.6f})',setpts=PTS-STARTPTS"
    done = cutting._call(run, [
        "ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "error", "-i", str(head), *original,
        "-filter_complex", f"[1:V:0]{wanted}[ref];[0:v:0]{half}[got];"
                           "[got][ref]psnr=stats_file=-",
        "-frames:v", str(p.frames), "-f", "null", "-"], cutting.CUT_TIMEOUT)
    # the filter has compared one frame more by the time -frames:v stops the run
    got = [float(v) for v in PSNR.findall(done.stdout or "")][:p.frames]
    if done.returncode or len(got) != p.frames:
        raise cutting.CutError("ffmpeg couldn't compare the re-encode with the original")
    head_ = got if reencoded is None else got[:reencoded]
    if min(head_) < MIN_PSNR:
        raise cutting.CutError(f"the re-encode isn't the original's frames ({min(head_):.0f} dB)")
    copied = got[len(head_):]
    if copied and min(copied) < MIN_COPIED:
        raise cutting.CutError(f"the copy isn't the original's frames ({min(copied):.0f} dB)")


def _copied_from_its_keyframe(first: list, p: Plan) -> None:
    """The copy has to open on K, a keyframe, with nothing showing before it."""
    if not first or not first[0][2] or min(q for q, _, _ in first) < first[0][0] - p.step / 2:
        raise cutting.CutError(f"the copy from the keyframe at {p.key:.2f} s doesn't start on it")


def final_command(src: str, joined: Path, out: Path, start: float, length: float | None,
                  ext: str, video: dict, key_data: bytes = b"", fmt: str = "") -> list:
    """The piece: its video from the join, everything else the original has (but data streams
    and its own video) copied from the piece's first frame, its global and video tags kept, its
    chapters and title dropped as every piece's are."""
    cmd = ["-f", "concat", "-i", str(joined), "-ss", f"{start:.6f}", "-i", src,
           "-map", "0:v:0", "-map", "1", "-map", "-1:V", "-dn", "-ignore_unknown",
           "-c", "copy", "-copypriorss", "0",
           "-map_metadata", "1", "-map_metadata:s:v:0", "1:s:V:0",
           "-map_chapters", "-1", "-metadata", "title=", *smart.tag(video, ext),
           *smart.without_delimiters(video["codec"], key_data, ext)]
    if video.get("field_order"):
        # HEVC says nothing of its fields in its own stream: the container does, from what the
        # original's says, and a join through MPEG-TS has nothing to say it from
        cmd += ["-field_order:v", video["field_order"]]
    if ext in (".mp4", ".m4v", ".mov"):
        base = smart.rate(video.get("time_base"))
        if base is not None and base.numerator == 1:
            cmd += ["-video_track_timescale", str(base.denominator)]
    if length is not None:
        cmd += ["-t", f"{length:.3f}"]
    if fmt == "mpeg":
        # an MPEG-2 program stream, whatever the name: for .mpg ffmpeg would write MPEG-1's
        # system stream, which puts some of the joined frames' times on their neighbours
        cmd += ["-f", "vob"]
    return cmd + [str(out)]


def check(path: Path, video: dict, p: Plan, run) -> None:
    """CutError unless the piece's video is the original's, evenly spaced across the join with a
    keyframe on it, and its audio starts with it."""
    got = describe(path, run)
    for key in MATCHED:
        if got.get(key) != video.get(key):
            raise cutting.CutError(f"{path.name}'s video isn't the original's: its {key} is "
                                   f"{got.get(key)}, not {video.get(key)}")
    starts = _json(run, ["ffprobe", "-v", "error", "-print_format", "json",
                         "-show_entries", "stream=codec_type,start_time", str(path)])
    times = {}
    for s in starts.get("streams") or []:
        if isinstance(s, dict) and s.get("codec_type") in ("video", "audio"):
            times.setdefault(s["codec_type"], _time(s.get("start_time")))
    v0 = times.get("video")
    if v0 is None:
        raise cutting.CutError(f"{path.name} has no start time")
    a0 = times.get("audio")
    if a0 is not None and abs(a0 - v0) > AV_WITHIN:
        raise cutting.CutError(f"{path.name}'s audio starts {a0 - v0:+.2f} s from its video")
    join = p.frames * p.step
    found = packets(path, f"%{v0 + join + 1.0:.3f}", 0.0, run)
    shown = sorted(q for q, _, _ in found)
    if not shown:
        raise cutting.CutError(f"{path.name} has no video")
    if any(abs((b - a) - p.step) > SPACING * p.step for a, b in zip(shown, shown[1:])):
        raise cutting.CutError(f"{path.name}'s frames aren't evenly spaced across the join")
    if not any(k and abs(q - (shown[0] + join)) <= p.step / 2 for q, _, k in found):
        raise cutting.CutError(f"{path.name} has no keyframe where the copy starts")
    # and decoded: the packets can be right and the frames still wrong, when the copy is decoded
    # with the re-encode's parameter sets. Its frames then come out in the order they are
    # decoded, not shown
    done = cutting._call(run, ["ffprobe", "-v", "error", "-select_streams", "V:0",
                               "-read_intervals", f"%{v0 + join + 1.0:.3f}",
                               "-show_entries", "frame=best_effort_timestamp_time",
                               "-of", "csv=p=0", str(path)], cutting.CUT_TIMEOUT)
    decoded = [_time(line.split(",")[0]) for line in (done.stdout or "").splitlines() if line.strip()]
    if video.get("codec") == "mpeg4" and video.get("b_frames") and decoded[-1:] == [None]:
        # the frame a decoder with B-frames still holds when the reading stops has no time in an AVI
        decoded.pop()
    if (done.returncode or (done.stderr or "").strip() or None in decoded
            or any(b <= a for a, b in zip(decoded, decoded[1:]))
            or not any(abs(t - (shown[0] + join)) <= p.step / 2 for t in decoded)):
        raise cutting.CutError(f"{path.name} doesn't decode in order across the join")
    # a decoder that starts again at the join drops the frame it holds, with every packet there
    if any(abs((b - a) - p.step) > SPACING * p.step for a, b in zip(decoded, decoded[1:])):
        raise cutting.CutError(f"{path.name}'s decoded frames aren't evenly spaced across the "
                               "join")
