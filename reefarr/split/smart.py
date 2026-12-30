"""What a smart cut can match, and how: the codec knowledge behind smartcut.py, kept pure.

A **smart cut** is how a piece starts where the original has no keyframe: from the cut to the
next keyframe is re-encoded, and from that keyframe on the original is stream-copied. It is for
the files the splitter would otherwise refuse with "no keyframe within 2 s of the black", and
only with `split.smart_cut` on (docs/splitting.md). Everything here is a pure function of what
ffprobe said, so the page can say before an approval which files a smart cut can't match, and the
cut holds the encoder to the same answer.

**Matching.** The re-encoded stretch is set up from the original's own video stream: codec,
profile, level, pixel format, size (nothing is scaled), sample aspect ratio, frame rate, colour
signalling, and progressive frames. What can't be matched safely is refused rather than guessed:

  H.264   Constrained Baseline, Main, High (8-bit 4:2:0) and High 10 (10-bit 4:2:0), by libx264
  HEVC    Main and Main 10, by libx265
  MPEG-2  Main and Simple, 4:2:0, by ffmpeg's mpeg2video
  MPEG-4  Simple and Advanced Simple, by ffmpeg's mpeg4

and in every codec: no HDR (its mastering metadata isn't carried over) and a frame rate ffprobe
can give. Interlaced video is matched in MPEG-2 alone, as frame pictures with the fields the same
way up (not field pictures or repeated fields, which the encoder can't make, nor progressive frames
in a sequence flagged interlaced). MPEG-4 with B-frames
is matched in an AVI alone, where its frames have no presentation times of their own and are cut
by counting them (smartavi.py). The container has to be one the piece can be joined in: Matroska
for all four, MP4 for H.264 and HEVC, MPEG-TS for H.264, HEVC and MPEG-2, MPEG-PS for MPEG-2, AVI
for MPEG-4; and HEVC in an MP4 only tagged hev1, since an hvc1 track keeps its parameter sets in
the sample entry alone and ffmpeg's muxer takes the copied part's own out of its frames.

**Joining.** The re-encoded stretch carries its own parameter sets (H.264's SPS and PPS, HEVC's
VPS, SPS and PPS, MPEG-2's sequence header, MPEG-4's VOL), and the copied part has the original's
again at its first keyframe and every keyframe after, so a player that starts anywhere in a piece
has the headers it needs. Per codec:

  H.264   the re-encode takes an SPS and PPS id the original doesn't use, and the original's are
          put in front of it, so the piece's codec header holds both and nothing is replaced
          mid-stream. The copied part has to start on an IDR picture: a keyframe that only
          recovers (an open GOP) can't take a new SPS, and the file is refused at the cut
  HEVC    x265 can't number its parameter sets, so the original's replace the re-encode's at the
          copied part's first keyframe, and an end-of-sequence NAL is put after the re-encode so
          that keyframe starts a new coded sequence: a CRA may then take the new SPS, and the
          pictures that lean on frames before it (RASL) are dropped
  MPEG-2  a sequence end code after the re-encode; an open GOP's leading B-frames are dropped
  MPEG-4  the original's VOL is put in front of each copied keyframe that lacks one

The re-encode has no B-frames, so its frames are written in the order they show. The one exception
is the AVI with B-frames, whose re-encode has them too (smartavi.py).
"""

from __future__ import annotations

import re
from fractions import Fraction

# the longest stretch a smart cut re-encodes, from the cut to the next keyframe. Arthur's
# keyframes are 10.43 s apart and most of the library's under 4 s; past this the next keyframe
# is a scene into the episode, and the file is left out as it is today
MAX_SECONDS = 15.0
# how the re-encoded stretch is coded: near transparent for the few seconds it lasts
CRF = 16
QSCALE = 2
PRESET = "medium"

CODECS = {"h264": "H.264", "hevc": "HEVC", "mpeg2video": "MPEG-2", "mpeg4": "MPEG-4"}
# the profiles a smart cut matches, as ffprobe names them, with what each encoder is told and the
# pixel formats it is matched in
PROFILES = {
    "h264": {"Constrained Baseline": ("baseline", ("yuv420p", "yuvj420p")),
             "Main": ("main", ("yuv420p", "yuvj420p")),
             "High": ("high", ("yuv420p", "yuvj420p")),
             "High 10": ("high10", ("yuv420p10le",))},
    "hevc": {"Main": ("main", ("yuv420p", "yuvj420p")),
             "Main 10": ("main10", ("yuv420p10le",))},
    "mpeg2video": {"Main": ("4", ("yuv420p",)), "Simple": ("5", ("yuv420p",))},
    "mpeg4": {"Simple Profile": ("0", ("yuv420p",)),
              "Advanced Simple Profile": ("15", ("yuv420p",))},
}
# the containers a piece of each codec can be joined in, by ffprobe's format name
CONTAINERS = {
    "matroska,webm": ("Matroska", ("h264", "hevc", "mpeg2video", "mpeg4")),
    "mov,mp4,m4a,3gp,3g2,mj2": ("MP4", ("h264", "hevc")),
    "mpegts": ("MPEG-TS", ("h264", "hevc", "mpeg2video")),
    "mpeg": ("MPEG-PS", ("mpeg2video",)),
    "avi": ("AVI", ("mpeg4",)),
}
# the frame rates at which an AVI with B-frames has been cut exact at every point tried. At
# 2997/125 and 2997/100 the re-encode doesn't line up with the original, so those aren't offered
AVI_RATES = frozenset(Fraction(n, d) for n, d in (
    (24000, 1001), (24, 1), (25, 1), (30000, 1001), (30, 1), (50, 1), (60000, 1001), (60, 1)))
INTERLACED = ("tt", "bb", "tb", "bt")
HDR = ("smpte2084", "arib-std-b67")
# ffmpeg's raw formats, written and read: the re-encode is written raw, its headers put right,
# and then given its timestamps again
RAW = {"h264": "h264", "hevc": "hevc", "mpeg2video": "mpeg2video", "mpeg4": "m4v"}
RAW_IN = {"h264": "h264", "hevc": "hevc", "mpeg2video": "mpegvideo", "mpeg4": "m4v"}

# what is kept of the video stream ffprobe describes, under the name it is kept as: text...
_WORDS = {"codec": "codec_name", "profile": "profile", "pix_fmt": "pix_fmt",
          "sar": "sample_aspect_ratio", "fps": "r_frame_rate", "avg_fps": "avg_frame_rate",
          "field_order": "field_order", "time_base": "time_base", "tag": "codec_tag_string",
          "color_range": "color_range", "color_space": "color_space",
          "color_transfer": "color_transfer", "color_primaries": "color_primaries"}
# ...and whole numbers, with the largest each can be
_COUNTS = {"level": ("level", 1000), "width": ("width", 16384), "height": ("height", 16384),
           "b_frames": ("has_b_frames", 16)}
_WORD = re.compile(r"\A[\x20-\x7e]{1,64}\Z")
_RATE = re.compile(r"\A(\d{1,9})[/:](\d{1,9})\Z")
_TAG = re.compile(r"\A[0-9A-Za-z]{4}\Z")


def _word(value) -> str | None:
    """A word ffprobe wrote, or None: printable ASCII, short, and not "unknown" or "N/A",
    which say there is no value."""
    if not isinstance(value, str) or not _WORD.match(value) or value in ("unknown", "N/A"):
        return None
    return value


def _count(value, hi: int) -> int | None:
    if isinstance(value, bool) or not isinstance(value, int) or not 0 <= value <= hi:
        return None
    return value


def video_of(stream) -> dict:
    """What a measurement keeps of the original's video stream, from ffprobe's description of
    it: every key, each None where ffprobe gave nothing usable. Also how the cache reads it back,
    so a hand edit gives a value of the right shape or none."""
    stream = stream if isinstance(stream, dict) else {}
    out = {key: _word(stream.get(name)) for key, name in _WORDS.items()}
    out.update({key: _count(stream.get(name), hi) for key, (name, hi) in _COUNTS.items()})
    return out


def read_video(raw) -> dict | None:
    """A cached `video`, read back: None when it isn't a block at all, else every key, a value of
    the wrong shape as None. Keys are the cache's own names."""
    if not isinstance(raw, dict):
        return None
    out = {key: _word(raw.get(key)) for key in _WORDS}
    out.update({key: _count(raw.get(key), hi) for key, (_, hi) in _COUNTS.items()})
    return out


def rate(text) -> Fraction | None:
    """"24000/1001" as the fraction it is; None for 0/0, a nonsense or a rate past 300 fps."""
    m = _RATE.match(text) if isinstance(text, str) else None
    if m is None or int(m.group(2)) == 0:
        return None
    got = Fraction(int(m.group(1)), int(m.group(2)))
    return got if 0 < got <= 300 else None


def avi_rate(video: dict) -> Fraction | None:
    """The rate an AVI's own header gives, which is its time base turned over. Not always the frame
    rate ffprobe names: ffmpeg 6.1 says 24000/1001 of a file that is 2997/125."""
    tick = rate(video.get("time_base"))
    return 1 / tick if tick and tick >= Fraction(1, 300) else rate(video.get("fps"))


def decimal_ntsc(fps: Fraction) -> bool:
    """Whether a rate is 23.976, 29.97 or another of NTSC's written as a decimal (2997/125, 2997/100,
    1199/50) and not as the fraction it stands for (24000/1001, 30000/1001). ffmpeg writes the
    re-encode at the fraction, so its frames drift off such a file's: refused at every cut point
    tried on ffmpeg 6.1. The rates that aren't near one of NTSC's, 10 to 48 fps, came out exact."""
    exact = round(fps * 1001 / 1000) * Fraction(1000, 1001)
    return fps != exact and abs(fps - exact) < fps / 2000


# the audio an AVI can time, besides PCM (smartavi.audio_problem holds its packets to it)
AVI_AUDIO = ("mp3", "mp2", "ac3")


def refusal_of(measurement: dict) -> str | None:
    """refusal() of a measured file, and what else its measurement already says of an AVI with
    B-frames: refused before an approval rather than at the cut."""
    video, fmt = measurement.get("video"), measurement.get("format")
    why = refusal(video, fmt)
    if why or not reordered(video, fmt):
        return why
    if measurement.get("start_time"):
        return "an AVI that doesn't start at 0"
    for kind, codec in measurement.get("streams") or []:
        if kind == "audio" and codec not in AVI_AUDIO and not codec.startswith("pcm_"):
            return f"{codec or 'unknown'} audio in an AVI"
    return None


def refusal(video, fmt) -> str | None:
    """Why a smart cut can't match this video, said as what it is ("interlaced MPEG-2"), or None
    when it can. `video` as video_of gives it, `fmt` ffprobe's format name for the file."""
    if not isinstance(video, dict):
        return "a video stream it has no description of"
    codec = video.get("codec")
    if codec not in CODECS:
        return f"{codec or 'this'} video"
    name = CODECS[codec]
    container, codecs = CONTAINERS.get(fmt, (None, ()))
    if container is None:
        return f"{name} in this container"
    if codec not in codecs:
        return f"{name} in {container}"
    if codec == "hevc" and container == "MP4" and video.get("tag") == "hvc1":
        # hvc1 says every parameter set is in the sample entry, and ffmpeg's MP4 muxer takes
        # the copy's own out of its frames: they would be decoded with the re-encode's. hev1
        # keeps them, and Matroska always does
        return "HEVC in an MP4 tagged hvc1"
    # MPEG-2's interlaced frames are re-encoded interlaced. Which field comes first is read off the
    # decoded frames at the cut: the container's label ("tt", "tb"...) isn't written one way
    if video.get("field_order") in INTERLACED and codec != "mpeg2video":
        return f"interlaced {name}"
    if video.get("color_transfer") in HDR:
        return f"HDR {name}"
    profile = video.get("profile")
    if profile not in PROFILES[codec]:
        return f"{name} {profile or 'of no known profile'}"
    if video.get("pix_fmt") not in PROFILES[codec][profile][1]:
        return f"{name} {profile} in {video.get('pix_fmt') or 'no known pixel format'}"
    if codec in ("h264", "hevc", "mpeg2video") and video.get("level") is None:
        return f"{name} of no known level"
    if codec == "mpeg4" and video.get("b_frames") != 0 and not reordered(video, fmt):
        return "MPEG-4 with B-frames"
    if video.get("width") is None or video.get("height") is None:
        return f"{name} of no known size"
    if rate(video.get("fps")) is None:
        return f"{name} with no frame rate"
    if fmt == "avi":
        fps = avi_rate(video)
        if reordered(video, fmt) and fps not in AVI_RATES:
            return f"{name} with B-frames at {fps.numerator}/{fps.denominator} fps"
        if decimal_ntsc(fps):
            return f"{name} at {fps.numerator}/{fps.denominator} fps"
    return None


# how a reason says a smart cut was wanted and refused
REFUSED = "a smart cut can't match"


def reordered(video: dict, fmt) -> bool:
    """Whether this is MPEG-4 with B-frames in an AVI, which is cut by counting frames (smartavi.py)
    because an AVI gives its frames no times of their own."""
    return video.get("codec") == "mpeg4" and video.get("b_frames") == 1 and fmt == "avi"


# ── the encoder ──────────────────────────────────────────────────────────────


def _level(codec: str, level: int) -> str:
    """The level as each encoder is told it. ffprobe gives H.264's as 31 for 3.1, HEVC's as
    general_level_idc (93 for 3.1, thirty times the level), MPEG-2's and MPEG-4's as the code."""
    if codec == "h264":
        return f"{level / 10:g}"
    if codec == "hevc":
        return f"{level / 30:g}"
    return str(level)


def encoder(video: dict, frames: int, ps_id: int = 0) -> list:
    """The ffmpeg output options that re-encode `frames` frames of this video as the original
    has it. `ps_id` is the SPS and PPS id an H.264 re-encode takes (one the original doesn't
    use). Only called for video refusal() passes."""
    codec = video["codec"]
    profile, _ = PROFILES[codec][video["profile"]]
    level = video.get("level")
    # one keyframe, the first: the stretch is one GOP, and ends where the original's next starts
    keyint = frames + 1
    if codec == "h264":
        out = ["-c:v", "libx264", "-preset", PRESET, "-crf", str(CRF), "-profile:v", profile,
               "-level:v", _level(codec, level),
               "-x264-params", f"bframes=0:keyint={keyint}:min-keyint=1:scenecut=0:open-gop=0:"
                               f"sps-id={ps_id}:repeat-headers=1"]
    elif codec == "hevc":
        out = ["-c:v", "libx265", "-preset", PRESET, "-crf", str(CRF), "-profile:v", profile,
               "-x265-params", f"level-idc={_level(codec, level)}:bframes=0:keyint={keyint}:"
                               "min-keyint=1:scenecut=0:open-gop=0:repeat-headers=1:info=0:"
                               "log-level=error"]
    else:
        out = ["-c:v", "mpeg2video" if codec == "mpeg2video" else "mpeg4", "-q:v", str(QSCALE),
               "-bf", "0", "-g", str(keyint), "-profile:v", profile]
        if level is not None:
            out += ["-level:v", str(level)]
    if video.get("parity"):
        # frame pictures with field DCT and field motion, the sequence flagged as not progressive
        out += ["-flags", "+ildct+ilme"]
    out += ["-pix_fmt", video["pix_fmt"], "-r", video["fps"].replace(":", "/")]
    for key, option in (("color_range", "-color_range"), ("color_space", "-colorspace"),
                        ("color_transfer", "-color_trc"), ("color_primaries", "-color_primaries")):
        if video.get(key):
            out += [option, video[key]]
    return out


def filters(video: dict, start: float) -> str:
    """The re-encode's filter chain: the frames before `start` (the original's own timestamps,
    in seconds) left out, the rest counted from the first, and the original's sample aspect
    ratio, which the encoder writes into its headers."""
    chain = [f"trim=start={start:.6f}", "setpts=PTS-STARTPTS"]
    sar = rate(video.get("sar"))
    if sar is not None:
        chain.append(f"setsar={sar.numerator}/{sar.denominator}")
    if video.get("parity"):
        # "tff" or "bff": every frame the same way up, one the original flags progressive among them
        chain.append(f"setfield={video['parity']}")
    return ",".join(chain)


def tag(video: dict, ext: str) -> list:
    """The original's codec tag for an MP4 (avc1, hvc1, hev1) or an AVI (XVID, DX50): what a
    player decides how to play it by, and which ffmpeg would otherwise choose for itself."""
    t = video.get("tag")
    if ext in (".mp4", ".m4v", ".mov", ".avi") and t and _TAG.match(t):
        return ["-tag:v", t]
    return []


def without_delimiters(codec: str, key_data: bytes, ext: str) -> list:
    """The bitstream filter that takes out the access unit delimiters the MPEG-TS join puts in
    front of every H.264 and HEVC frame (6 and 7 bytes each), so the copied frames are the
    original's byte for byte. Not for an MPEG-TS piece, whose muxer puts them back, nor for an
    original that has them itself (its keyframe, `key_data`, says)."""
    kinds = {"h264": (h264_type, H264_AUD), "hevc": (hevc_type, HEVC_AUD)}
    if codec not in kinds or ext == ".ts":
        return []
    of, aud = kinds[codec]
    if any(of(u) == aud for u in units(key_data)):
        return []
    return ["-bsf:v", f"filter_units=remove_types={aud}"]


# ── the bitstreams ───────────────────────────────────────────────────────────

H264_IDR, H264_SPS, H264_PPS, H264_AUD = 5, 7, 8, 9
HEVC_IRAP = range(16, 22)
HEVC_AUD = 35
HEVC_EOS = b"\x00\x00\x01\x48\x01"
MPEG2_SEQ, MPEG2_PICTURE, MPEG2_SEQ_END = b"\x00\x00\x01\xb3", b"\x00\x00\x01\x00", b"\x00\x00\x01\xb7"
MPEG4_VOP = b"\x00\x00\x01\xb6"
START = b"\x00\x00\x00\x01"


def units(data: bytes) -> list:
    """An Annex B stream's NAL units, start codes and the zeros before them taken off."""
    out = []
    at = data.find(b"\x00\x00\x01")
    while at != -1:
        nxt = data.find(b"\x00\x00\x01", at + 3)
        unit = data[at + 3:len(data) if nxt == -1 else nxt]
        # a NAL unit never ends in a zero byte: those are the next start code's
        unit = unit.rstrip(b"\x00") if nxt != -1 else unit
        if unit:
            out.append(unit)
        at = nxt
    return out


def h264_type(unit: bytes) -> int:
    return unit[0] & 0x1F


def hevc_type(unit: bytes) -> int:
    return (unit[0] >> 1) & 0x3F


class _Bits:
    """Exp-Golomb reading over a NAL unit's payload, emulation prevention bytes taken out."""

    def __init__(self, payload: bytes):
        self.data = re.sub(b"\x00\x00\x03", b"\x00\x00", payload)
        self.at = 0

    def bit(self) -> int:
        byte, bit = divmod(self.at, 8)
        if byte >= len(self.data):
            raise ValueError("past the end")
        self.at += 1
        return (self.data[byte] >> (7 - bit)) & 1

    def bits(self, n: int) -> int:
        out = 0
        for _ in range(n):
            out = out << 1 | self.bit()
        return out

    def ue(self) -> int:
        zeros = 0
        while self.bit() == 0:
            zeros += 1
            if zeros > 31:
                raise ValueError("not Exp-Golomb")
        return (1 << zeros) - 1 + self.bits(zeros)


def h264_ids(nals: list) -> set:
    """Every SPS and PPS id the H.264 units use: the ids a re-encode must keep clear of."""
    used = set()
    for unit in nals:
        try:
            if h264_type(unit) == H264_SPS:
                bits = _Bits(unit[1:])
                bits.bits(24)  # profile_idc, the constraint flags, level_idc
                used.add(bits.ue())
            elif h264_type(unit) == H264_PPS:
                bits = _Bits(unit[1:])
                used.add(bits.ue())
                used.add(bits.ue())
        except ValueError:
            continue
    return used


def free_id(used: set) -> int | None:
    """The smallest SPS and PPS id above 0 that the original uses for neither: x264 numbers both
    with the one id. 31 is the most an SPS may have."""
    return next((i for i in range(1, 32) if i not in used), None)


def keyframe_problem(codec: str, data: bytes) -> str | None:
    """Why the copied part can't start on this access unit (the original's keyframe, as raw
    stream), or None. H.264 needs an IDR, HEVC an IRAP picture, MPEG-2 an I picture, MPEG-4 an
    I-VOP."""
    if codec == "h264":
        if not any(h264_type(u) == H264_IDR for u in units(data)):
            return "isn't an IDR picture (an open GOP)"
    elif codec == "hevc":
        vcl = [hevc_type(u) for u in units(data) if hevc_type(u) < 32]
        if not vcl or vcl[0] not in HEVC_IRAP:
            return "isn't an IRAP picture"
    elif codec == "mpeg2video":
        at = data.find(MPEG2_PICTURE)
        if at == -1 or len(data) < at + 6 or (data[at + 5] >> 3) & 7 != 1:
            return "isn't an I picture"
    elif codec == "mpeg4":
        at = data.find(MPEG4_VOP)
        if at == -1 or len(data) < at + 5 or data[at + 4] >> 6 != 0:
            return "isn't an I-VOP"
    return None


def has_header(codec: str, data: bytes) -> bool:
    """Whether a copied keyframe carries its own sequence header (MPEG-2) or VOL (MPEG-4), or the
    original's has to be put in front of it."""
    if codec == "mpeg2video":
        return MPEG2_SEQ in data
    if codec == "mpeg4":
        return any(data[i + 3] & 0xF0 == 0x20 for i in _starts(data))
    return True


def mpeg2_coding(data: bytes) -> tuple:
    """What a stretch of raw MPEG-2 says about how it is coded: (field pictures, repeated fields,
    kinds of closed captions). A field picture holds half a frame; a repeated field is how film is
    flagged up to video's rate (soft telecine), so frames don't each last as long. The captions are
    "a53" (ATSC's GA94 user data), "dvd" and "scte20"."""
    fields = repeats = False
    captions = set()
    for at in _starts(data):
        code, rest = data[at + 3], data[at + 4:at + 9]
        if code == 0xB5 and len(rest) == 5 and rest[0] >> 4 == 8:
            fields = fields or rest[2] & 3 != 3
            repeats = repeats or bool(rest[3] & 2)
        elif code == 0xB2:
            if rest[:4] == b"GA94" and rest[4:5] == b"\x03":
                captions.add("a53")
            elif rest[:4] == b"CC\x01\xf8":
                captions.add("dvd")
            elif rest[:1] == b"\x03":
                captions.add("scte20")
    return fields, repeats, captions


def interlaced_sequence(data: bytes) -> bool:
    """Whether any sequence extension in raw MPEG-2 has progressive_sequence unset: the stream
    of interlaced video, and of film on a disc or a broadcast, whose frames are progressive."""
    return any(data[at + 3] == 0xB5 and at + 5 < len(data) and data[at + 4] >> 4 == 1
               and not data[at + 5] & 0x08 for at in _starts(data))


# more than a program stream's packet holds (2048 bytes, headers and all)
PS_FRAME = 2048


def stuffed(es: bytes, least: int = PS_FRAME) -> bytes:
    """Raw MPEG-2 with every picture at least `least` bytes long, by zero bytes before the next
    start code, which a decoder skips. A program stream gives a time to the first picture that
    starts in a packet alone: a still or black picture of a few hundred bytes would share one
    and have none, and a player then times it by guesswork. Not every picture gets a time even so:
    the muxer also gives none to one that starts in a packet's last few bytes."""
    marks = [at for at in _starts(es) if es[at + 3] == 0]
    if not marks:
        return es
    out = bytearray(es[:marks[0]])
    for at, after in zip(marks, marks[1:] + [len(es)]):
        out += es[at:after]
        out += bytes(max(0, least - (after - at)))
    return bytes(out)


def _starts(data: bytes):
    at = data.find(b"\x00\x00\x01")
    while at != -1 and at + 3 < len(data):
        yield at
        at = data.find(b"\x00\x00\x01", at + 3)


def head(codec: str, encoded: bytes, original_key: bytes) -> bytes:
    """The re-encoded stretch as it goes in front of the copied part.

    H.264: the original's SPS and PPS (from its keyframe) in front, so the first access unit, and
    the piece's codec header made from it, holds both sets. HEVC: an end-of-sequence NAL after it.
    MPEG-2: a sequence end code after it. MPEG-4: as it is."""
    if codec == "h264":
        sets = [u for u in units(original_key) if h264_type(u) in (H264_SPS, H264_PPS)]
        return b"".join(START + u for u in sets) + encoded
    if codec == "hevc":
        nals = units(encoded)
        return encoded if nals and hevc_type(nals[-1]) == 36 else encoded + HEVC_EOS
    if codec == "mpeg2video":
        return encoded if encoded.endswith(MPEG2_SEQ_END) else encoded + MPEG2_SEQ_END
    return encoded
