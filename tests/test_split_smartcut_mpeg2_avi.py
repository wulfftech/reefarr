"""Smart cuts of MPEG-2 (program streams, interlaced, captioned) and of MPEG-4 with B-frames in an
AVI, on synthetic clips made here by ffmpeg.

The clips are the ones of test_split_smartcut_real.py (a minute of test card and tone, black and
silence at 25 s, a short marker at 26.8 s and one at 30.2 s) with each frame's number drawn into its
top left corner as sixteen blocks, so what a piece holds is read back off its decoded pictures.
Every piece is held to: exactly the original's frames, in order, from where it starts; the markers in
step, picture against sound; a length that adds up; and a decode from end to end.
"""

from __future__ import annotations

import struct
import subprocess

import pytest

from reefarr.config import SplitRule
from reefarr.split import cut, measure, rules, smart, smartavi, smartcut

from test_split_daemon import box  # noqa: F401
from test_split_smart import TOP_WING
from test_split_smart_daemon import _old, _ready
from test_split_smartcut_real import KEYS, MARKS, _marks, _near, _needs, _probe

# how far apart picture and sound may move, against where they are in the original
AV_STEP = 0.045
NUMBER = ("geq=lum='if(lt(Y,8)*lt(X,128),255*mod(floor(N/pow(2,floor(X/8))),2),lum(X,Y))'"
          ":cb='cb(X,Y)':cr='cr(X,Y)'")
MPEG2 = ["-c:v", "mpeg2video", "-g", "1000", "-bf", "2", "-q:v", "3",
         "-sc_threshold", "1000000000"]
INTERLACED = [*MPEG2, "-flags", "+ildct+ilme"]
MPEG4 = ["-c:v", "mpeg4", "-g", "1000", "-bf", "2", "-q:v", "3", "-vtag", "DX50",
         "-sc_threshold", "1000000000"]
VBR = ["libmp3lame", "-q:a", "4"]
# as KEYS, with the copy's keyframe one frame on
LATE_KEYS = "0,10,20,22.9,28.04,35,45,55"


def _ffmpeg(*args):
    done = subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-y", *map(str, args)],
                          capture_output=True, timeout=600)
    assert done.returncode == 0, done.stderr.decode(errors="replace")


def _clip(path, venc, aenc, rate="25", scan=None, keys=KEYS, size="320x240"):
    """A minute of numbered frames. `scan` ("tff" or "bff") weaves it from twice the fields."""
    double = "50" if scan else rate
    video = f"testsrc2=size={size}:rate={double}:duration=60,drawbox=c=black:t=fill:enable='{MARKS}'"
    if scan:
        video += f",interlace=scan={scan}:lowpass=off"
    audio = f"sine=frequency=440:sample_rate=48000:duration=60,volume=volume=0:enable='{MARKS}'"
    _ffmpeg("-f", "lavfi", "-i", f"{video},{NUMBER}", "-f", "lavfi", "-i", audio, "-map", "0:v",
            "-map", "1:a", *venc, "-force_key_frames", keys, "-c:a", *aenc, "-ac", "1", path)
    return path


def _numbers(path):
    """The number drawn on each frame the decoder gives, in the order it gives them."""
    done = subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-i", str(path), "-map", "0:V:0",
                           "-vf", "crop=128:8:0:0,scale=16:1:flags=area,format=gray",
                           "-fps_mode", "passthrough", "-f", "rawvideo", "-"],
                          capture_output=True, timeout=600)
    assert done.returncode == 0
    raw = done.stdout
    return [sum(1 << bit for bit, v in enumerate(raw[i:i + 16]) if v > 127)
            for i in range(0, len(raw), 16)]


def _hashes(path):
    done = subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-i", str(path), "-map", "0:V:0",
                           "-fps_mode", "passthrough", "-f", "framemd5", "-"],
                          capture_output=True, text=True, timeout=600)
    assert done.returncode == 0
    return [line.rsplit(",", 1)[1].strip() for line in done.stdout.splitlines()
            if line and not line.startswith("#")]


def _fields(path):
    """(interlaced, top field first) of each decoded frame."""
    out = _probe(path, "-select_streams", "V:0", "-show_entries",
                 "frame=interlaced_frame,top_field_first", "-of", "csv=p=0")
    return [tuple(line.split(",")[:2]) for line in out.splitlines() if line[:1] in ("0", "1")]


def _decode_complaints(path):
    """What a decode of the piece's video and audio says, apart from the null output's own remark
    about a program stream's audio times, which the original draws too."""
    done = subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-i", str(path), "-f", "null", "-"],
                          capture_output=True, text=True, timeout=600)
    assert done.returncode == 0
    return [line for line in done.stderr.splitlines()
            if "non monotonically increasing dts to muxer in stream 1" not in line]


def _propose(src):
    m = measure.measure(str(src), 2)
    return m, rules.propose(1, m, 2, SplitRule(), 2, smart_cut=True)


def _cut_and_check(tmp_path, src, monkeypatch, same_hashes=True):
    """Cut `src` smart and hold both pieces to the original. The Plan the cut was made by."""
    m, proposal = _propose(src)
    assert proposal.proposed, proposal.reason
    (c,) = proposal.cuts
    assert c.kind == "smart"
    plans = []
    checked = smartcut.check

    def spy(path, video, p, run):
        plans.append(p)
        return checked(path, video, p, run)
    monkeypatch.setattr(smartcut, "check", spy)
    first, second = cut.cut(str(src), proposal, m, tmp_path / "pieces")
    (p,) = plans
    step = p.step

    original, one, two = _numbers(src), _numbers(first.path), _numbers(second.path)
    black = lambda n: 25.0 <= n * step <= 26.0  # noqa: E731
    # piece 1: the original's frames from its first, to the middle of the black
    assert one[0] == original[0]
    assert abs(len(one) - c.end / step) <= 3
    assert all(a == b for a, b in zip(one, original) if not black(b))
    # piece 2: from its first frame to the original's last, none lost, none twice
    start = len(original) - len(two)
    assert two == original[start:]
    assert abs(original[start] * step - c.start) <= 2.5 * step
    # together they are the original: they may share a frame or two of black, never lose one
    assert -3 <= len(one) + len(two) - len(original) <= 3
    assert second.length == pytest.approx(m["duration"] - second.start, abs=cut.LENGTH_WITHIN)
    assert second.streams == m["streams"]

    if same_hashes:
        # past the re-encode, the very pictures of the original
        assert _hashes(second.path)[p.frames:] == _hashes(src)[start + p.frames:]

    src_black, src_quiet = _marks(src)
    got_black, got_quiet = _marks(second.path)
    moved = original[start] * step
    for at in (26.8, 30.2):
        offset = _near(src_quiet, at, 0.2) - _near(src_black, at, 0.2)
        seen = _near(got_black, at - moved, 0.2)
        heard = _near(got_quiet, at - moved, 0.2)
        assert heard - seen == pytest.approx(offset, abs=AV_STEP), at

    assert _decode_complaints(second.path) == []
    assert not (tmp_path / "pieces" / "smart").exists()
    return m, p, first, second, start


@pytest.mark.parametrize("name, venc, aenc", [("ps.mpg", MPEG2, ["mp2"]),
                                              ("ps.vob", MPEG2, ["ac3"])])
def test_mpeg_2_in_a_program_stream_is_cut_smart(tmp_path, monkeypatch, name, venc, aenc):
    _needs("mpeg2video")
    src = _clip(tmp_path / name, venc, aenc)
    m, p, first, second, _ = _cut_and_check(tmp_path, src, monkeypatch)
    assert m["format"] == "mpeg"
    assert second.path.read_bytes()[:5] == b"\x00\x00\x01\xba\x44", "an MPEG-2 program stream"


@pytest.mark.parametrize("closed, leading", [(False, True), (True, False)],
                         ids=["open-gop", "closed-gop"])
def test_an_mpeg_2_gop_open_or_closed(tmp_path, monkeypatch, closed, leading):
    _needs("mpeg2video")
    venc = [*MPEG2, "-flags", "+cgop"] if closed else MPEG2
    # where the forced keyframe falls in the run of B-frames decides whether any shows before it
    src = _clip(tmp_path / "g.ts", venc, ["mp2"], keys=LATE_KEYS)
    _, p, *_ = _cut_and_check(tmp_path, src, monkeypatch)
    assert bool(p.leading) is leading


@pytest.mark.parametrize("name, scan, aenc", [("i.ts", "tff", ["mp2"]), ("i.mkv", "bff", ["ac3"]),
                                              ("i.mpg", "tff", ["mp2"])])
def test_interlaced_mpeg_2_stays_interlaced_the_same_way_up(tmp_path, monkeypatch, name, scan,
                                                          aenc):
    _needs("mpeg2video")
    src = _clip(tmp_path / name, INTERLACED, aenc, scan=scan)
    m, _, _, second, start = _cut_and_check(tmp_path, src, monkeypatch)
    assert m["video"]["field_order"] in smart.INTERLACED
    got = _fields(second.path)
    assert set(got) == {("1", "1" if scan == "tff" else "0")}
    assert got == _fields(src)[start:]


def _captioned_clip(tmp_path, block):
    """An MPEG-2 transport stream whose every picture carries `block(n)` as user data."""
    plain = _clip(tmp_path / "plain.ts", [*MPEG2, "-bf", "0"], ["mp2"])
    es = tmp_path / "plain.m2v"
    _ffmpeg("-i", plain, "-map", "0:v", "-c", "copy", "-f", "mpeg2video", es)
    data, out, n, at = es.read_bytes(), bytearray(), 0, 0
    while True:
        coding = data.find(b"\x00\x00\x01\xb5", at)
        if coding == -1:
            break
        after = data.find(b"\x00\x00\x01", coding + 4)
        if data[coding + 4] >> 4 == 8:
            out += data[at:after] + b"\x00\x00\x01\xb2" + block(n)
            n += 1
        else:
            out += data[at:after]
        at = after
    out += data[at:]
    (tmp_path / "cc.m2v").write_bytes(out)
    src = tmp_path / "cc.ts"
    _ffmpeg("-fflags", "+genpts", "-framerate", "25", "-f", "mpegvideo", "-i", tmp_path / "cc.m2v", "-i", plain,
            "-map", "0:v", "-map", "1:a", "-c", "copy", src)
    return src


def _a53(n):
    # one field 1 pair a frame, printable characters that differ frame by frame, odd parity bits
    # not needed by anything here
    return b"GA94\x03\x41\xff" + bytes([0xFC, 0x20 + n % 90, 0x20 + n // 90]) + b"\xff"


def _captions(path, tmp_path):
    es = tmp_path / "cc-out.m2v"
    _ffmpeg("-i", path, "-map", "0:v", "-c", "copy", "-f", "mpeg2video", es)
    data = es.read_bytes()
    return [data[at + 7:at + 10] for at in range(len(data)) if data[at:at + 5] == b"GA94\x03"]


def test_closed_captions_come_through_the_re_encode(tmp_path, monkeypatch):
    _needs("mpeg2video")
    src = _captioned_clip(tmp_path, _a53)
    _, p, _, second, start = _cut_and_check(tmp_path, src, monkeypatch)
    want = _captions(src, tmp_path)[start:]
    assert len(want) > p.frames > 0
    assert _captions(second.path, tmp_path) == want


def test_captions_the_encoder_cant_write_stop_the_file(tmp_path):
    _needs("mpeg2video")
    src = _captioned_clip(tmp_path, lambda n: b"CC\x01\xf8\x82\xff\x20\x20")
    m, proposal = _propose(src)
    assert proposal.proposed, proposal.reason
    with pytest.raises(cut.CutError, match="can't keep DVD closed captions"):
        cut.cut(str(src), proposal, m, tmp_path / "pieces")


@pytest.mark.parametrize("found, said", [((True, False, set()), "field pictures"),
                                         ((False, True, set()), "repeated fields")])
def test_interlaced_mpeg_2_it_cant_re_encode_stops_the_file(tmp_path, monkeypatch, found, said):
    """ffmpeg can make neither, so what the stream says is put in the reader's mouth."""
    _needs("mpeg2video")
    src = _clip(tmp_path / "i.ts", INTERLACED, ["mp2"], scan="tff")
    m, proposal = _propose(src)
    monkeypatch.setattr(smart, "mpeg2_coding", lambda data: found)
    with pytest.raises(cut.CutError, match=said):
        cut.cut(str(src), proposal, m, tmp_path / "pieces")


def _extension(structure=3, repeat=0):
    return b"\x00\x00\x01\xb5\x8f\xff" + bytes([0xF0 | structure, 0x80 | repeat << 1, 0x80])


def test_what_raw_mpeg_2_says_of_its_coding():
    user = b"\x00\x00\x01\xb2"
    assert smart.mpeg2_coding(_extension()) == (False, False, set())
    assert smart.mpeg2_coding(_extension() + _extension(structure=1)) == (True, False, set())
    assert smart.mpeg2_coding(_extension(repeat=1)) == (False, True, set())
    assert smart.mpeg2_coding(user + b"GA94\x03\x41") == (False, False, {"a53"})
    assert smart.mpeg2_coding(user + b"CC\x01\xf8\x82") == (False, False, {"dvd"})
    assert smart.mpeg2_coding(user + b"\x03\x81\x00") == (False, False, {"scte20"})
    assert smart.mpeg2_coding(user + b"DTG1\x41") == (False, False, set())


# ── MPEG-4 with B-frames in an AVI ───────────────────────────────────────────


@pytest.mark.parametrize("name, venc, aenc, rate, needs", [
    ("divx.avi", MPEG4, ["ac3"], "25", ("mpeg4",)),
    ("divx-vbr.avi", MPEG4, VBR, "25", ("mpeg4", "libmp3lame")),
    ("divx-ntsc.avi", MPEG4, ["libmp3lame", "-b:a", "128k"], "30000/1001",
     ("mpeg4", "libmp3lame"))], ids=["ac3", "vbr-mp3", "ntsc"])
def test_an_avi_with_b_frames_is_cut_smart(tmp_path, monkeypatch, name, venc, aenc, rate, needs):
    _needs(*needs)
    src = _clip(tmp_path / name, venc, aenc, rate)
    m, p, _, second, _ = _cut_and_check(tmp_path, src, monkeypatch, same_hashes=False)
    assert m["video"]["b_frames"] == 1 and m["format"] == "avi"
    assert second.path.suffix == ".avi"


def _avi_chunks(data):
    """(name, body) of each chunk in an AVI's `movi` list, in order."""
    movi = data.index(b"movi")
    at, end, out = movi + 4, movi + struct.unpack_from("<I", data, movi - 4)[0], []
    while at < end:
        size = struct.unpack_from("<I", data, at + 4)[0]
        out.append([data[at:at + 4], data[at + 8:at + 8 + size]])
        at += 8 + size + size % 2
    return out


def _packed(src, out):
    """`src`, an AVI of MPEG-4 with one B-frame at a time, packed as DivX and Xvid pack it: each
    B-frame moved into the chunk of the P or I picture stored before it, a placeholder (a few
    bytes, no picture) left where it was, and the header that says so."""
    data = src.read_bytes()
    movi = data.index(b"movi")
    index = data.index(b"idx1", movi + struct.unpack_from("<I", data, movi - 4)[0])
    flags = [struct.unpack_from("<I", data, index + 12 + 16 * i)[0]
             for i in range(struct.unpack_from("<I", data, index + 4)[0] // 16)]
    chunks = _avi_chunks(data)
    assert len(chunks) == len(flags)

    def kind(body):
        vop = body.find(b"\x00\x00\x01\xb6")
        return None if vop == -1 else body[vop + 4] >> 6

    video = [c for c in chunks if c[0] == b"00dc" and c[1]]
    for held, after in zip(video, video[1:]):
        if kind(after[1]) == 2 and kind(held[1]) in (0, 1):
            held[1] += after[1]
            after[1] = b"\x00\x00\x01\xb6\x57\x7f"
    # on every keyframe, so that a decoder started on any of them knows
    for chunk in video:
        if kind(chunk[1]) == 0:
            vop = chunk[1].index(b"\x00\x00\x01\xb6")
            chunk[1] = chunk[1][:vop] + b"\x00\x00\x01\xb2DivX503b1393p" + chunk[1][vop:]

    body, entries = bytearray(b"movi"), bytearray()
    for (name, chunk), flag in zip(chunks, flags):
        entries += name + struct.pack("<III", flag, len(body), len(chunk))
        body += name + struct.pack("<I", len(chunk)) + chunk + b"\x00" * (len(chunk) % 2)
    whole = bytearray(data[:movi - 4] + struct.pack("<I", len(body)) + bytes(body)
                      + b"idx1" + struct.pack("<I", len(entries)) + bytes(entries))
    struct.pack_into("<I", whole, 4, len(whole) - 8)
    out.write_bytes(whole)
    return out


@pytest.mark.parametrize("keys, rate", [(KEYS, "25"), (LATE_KEYS, "25"), (KEYS, "30000/1001")],
                         ids=["closed", "open", "ntsc"])
def test_a_packed_bitstream_comes_out_unpacked(tmp_path, monkeypatch, keys, rate):
    _needs("mpeg4", "libmp3lame")
    plain = _clip(tmp_path / "plain.avi", [*MPEG4[:-2], "-vtag", "XVID", "-bf", "1",
                                           "-sc_threshold", "1000000000"], VBR, rate, keys=keys)
    src = _packed(plain, tmp_path / "x.avi")
    assert _numbers(src) == _numbers(plain)

    def most_pictures(path):
        return max(body.count(b"\x00\x00\x01\xb6")
                   for name, body in _avi_chunks(path.read_bytes()) if name == b"00dc")
    assert most_pictures(src) == 2
    _, _, _, second, _ = _cut_and_check(tmp_path, src, monkeypatch, same_hashes=False)
    assert most_pictures(second.path) == 1, "unpacked: one picture to a chunk"


def test_a_picture_lost_in_the_copy_stops_the_file(tmp_path, monkeypatch):
    """What an irregular packed bitstream does on being unpacked: one of its pictures goes."""
    _needs("mpeg4")
    src = _clip(tmp_path / "d.avi", MPEG4, ["ac3"])
    m, proposal = _propose(src)
    filters = smartavi.tail_filters

    def lossy(p, key_data):
        option, chain = filters(p, key_data)
        return [option, chain + ",noise=drop=eq(n\\,200)"]
    monkeypatch.setattr(smartavi, "tail_filters", lossy)
    with pytest.raises(cut.CutError, match="frames where the original has"):
        cut.cut(str(src), proposal, m, tmp_path / "pieces")


def test_an_avi_whose_b_frames_show_before_the_keyframe(tmp_path, monkeypatch):
    """The open GOP: B-frames stored after the keyframe the copy starts on and shown before it are
    re-encoded and not copied. ffmpeg's mpeg4 closes no GOP it isn't asked to."""
    _needs("mpeg4")
    src = _clip(tmp_path / "o.avi", MPEG4, ["ac3"], keys=LATE_KEYS)
    _, p, *_ = _cut_and_check(tmp_path, src, monkeypatch, same_hashes=False)
    assert p.leading > 0


def _variable_said_constant(src, out):
    """An AVI with a variable bit rate MP3 whose header says bytes are its clock."""
    data = bytearray(src.read_bytes())
    header = data.find(b"auds")
    form = data.find(b"strf", header) + 8
    struct.pack_into("<II", data, header + 20, 1, 16000)   # scale, rate
    struct.pack_into("<I", data, header + 44, 1)           # sample size
    struct.pack_into("<IH", data, form + 8, 16000, 1)      # bytes a second, block align
    out.write_bytes(data)
    return out


def test_audio_an_avi_cant_time_stops_the_file(tmp_path):
    _needs("mpeg4", "libmp3lame")
    good = _clip(tmp_path / "good.avi", MPEG4, VBR)
    src = _variable_said_constant(good, tmp_path / "bad.avi")
    m, proposal = _propose(good)
    assert proposal.proposed, proposal.reason
    # the smart piece by itself: a stream copy of such a file, piece 1's, fails its own length check
    (tmp_path / "pieces").mkdir()
    with pytest.raises(cut.CutError, match="MP3 that is variable bit rate but marked constant"):
        smartcut.piece(str(src), proposal.cuts[0], m["duration"], True, m,
                       tmp_path / "pieces" / "piece2.avi", ".avi", cut._run)
    assert not (tmp_path / "pieces" / "smart").exists()


def test_interlaced_mpeg_4_with_b_frames_is_refused(tmp_path):
    _needs("mpeg4")
    src = _clip(tmp_path / "i.avi", [*MPEG4, "-flags", "+ildct+ilme"], ["ac3"])
    m, proposal = _propose(src)
    if not proposal.proposed:
        assert proposal.reason.endswith("a smart cut can't match interlaced MPEG-4")
        return
    with pytest.raises(cut.CutError, match="a smart cut can't match interlaced MPEG-4"):
        cut.cut(str(src), proposal, m, tmp_path / "pieces")


def test_mpeg_4_with_b_frames_outside_an_avi_is_left_out(tmp_path):
    _needs("mpeg4")
    m, proposal = _propose(_clip(tmp_path / "b.mkv", MPEG4[:-4] + MPEG4[-2:], ["ac3"]))
    assert proposal.reason == ("no keyframe within 2 s of the black at 0:25, and a smart cut "
                               "can't match MPEG-4 with B-frames")


def test_with_smart_cuts_off_none_of_these_is_proposed(tmp_path):
    _needs("mpeg2video", "mpeg4")
    for name, venc in (("ps.mpg", MPEG2), ("d.avi", MPEG4)):
        m = measure.measure(str(_clip(tmp_path / name, venc, ["mp2"])), 2)
        assert rules.propose(1, m, 2, SplitRule(), 2).reason == \
            "no keyframe within 2 s of the black at 0:25"


def test_a_file_left_out_for_what_it_is_is_logged_once(box):  # noqa: F811
    d, raw, *_ = box
    vc1 = smart.video_of({**TOP_WING, "codec_name": "vc1"})
    _ready(d, raw, True, {116547: _old(video=vc1)})
    d.propose_all()
    said = [line["line"] for line in d.store.data["log"] if "a smart cut" in line["line"]]
    assert len(said) == 1 and "116547" in said[0] and "vc1 video" in said[0]


def test_what_became_of_a_file_stays_in_the_log_when_others_are_left_out(box):  # noqa: F811
    """A finished file's own line can end with the same reason, found at the cut."""
    d, raw, *_ = box
    vc1 = smart.video_of({**TOP_WING, "codec_name": "vc1"})
    done = "Top Wing 1x01-02: left as it was, at the cut: a smart cut can't match vc1 video"
    d.store.say(done)
    _ready(d, raw, True, {116547: _old(video=vc1)})
    d.propose_all()
    d.cache[116548] = _old(video=vc1)
    d.propose_all()
    said = [line["line"] for line in d.store.data["log"] if "a smart cut" in line["line"]]
    assert len(said) == 2 and said[1] == done and said[0].startswith("2 files left out: ")
