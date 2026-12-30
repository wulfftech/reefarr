"""Where a smart piece starts and what it holds, frame for frame, at many cut points: the clips of
test_split_smartcut_mpeg2_avi.py, with each frame's number drawn into it."""

from __future__ import annotations

import struct
import subprocess

import pytest

from reefarr.split import cut, measure, rules, smart, smartcut

from test_split_smart import TOP_WING
from test_split_smartcut_mpeg2_avi import (INTERLACED, LATE_KEYS, MPEG2, MPEG4, _a53, _captioned_clip,
                                          _clip, _numbers,
                                          _propose)
from test_split_smartcut_real import KEYS, _needs, _probe

FILM = "24000/1001"
# cut points, none half way between two frames: ten of them are where a frame's start, written to
# six places, falls either side of the frame's own time
CUTS = (9.0, 12.3, 13.7, 16.04, 16.6, 17.9, 20.2, 21.5, 23.92, 30.5, 33.3, 41.9, 48.8)


def _sweep(tmp_path, src, cuts=CUTS):
    """The last piece cut at each of `cuts`: held to be the original's frames from the first at
    the cut to its end, every one, once."""
    m = measure.measure(str(src), 2)
    original = _numbers(src)
    step = float(1 / smart.rate(m["video"]["fps"]))
    # an AVI with B-frames plays a frame late: the frame at place n shows at n + 1
    delay = 1 if m["video"]["b_frames"] and src.suffix == ".avi" else 0
    out = tmp_path / "swept"
    out.mkdir(exist_ok=True)
    for at in cuts:
        c = rules.Cut(1, at, at, "smart", 14.0, [at - 0.5, at + 0.5], None, 0.0)
        path = out / f"piece2{src.suffix}"
        smartcut.piece(str(src), c, m["duration"], True, m, path, src.suffix, cut._run)
        first = next(i for i in range(len(original)) if (i + delay) * step >= at - step / 2)
        assert _numbers(path) == original[first:], at
    return m


def _unpacked(tmp_path):
    """MPEG-4 with no B-frames, a keyframe every 50 frames."""
    return _clip(tmp_path / "n.avi", [*MPEG4[:2], "-g", "50", "-bf", "0", "-q:v", "3",
                                      "-vtag", "XVID"], ["ac3"], FILM, keys="0,2")


def test_film_rate_mpeg_4_without_b_frames_starts_on_its_own_frame(tmp_path):
    _needs("mpeg4")
    _sweep(tmp_path, _unpacked(tmp_path))


def test_a_re_encode_a_frame_early_is_not_compared_with_itself(tmp_path, monkeypatch):
    """The original's frames are picked for the comparison by their own times, so a trim that
    starts a frame early is seen."""
    _needs("mpeg4")
    src = _unpacked(tmp_path)
    filters = smart.filters
    step = 1001 / 24000
    monkeypatch.setattr(smart, "filters", lambda video, start: filters(video, start - step))
    with pytest.raises(cut.CutError, match="the re-encode isn't the original's frames"):
        _sweep(tmp_path, src, (13.7,))


@pytest.mark.parametrize("keys", [KEYS, LATE_KEYS], ids=["closed", "open"])
def test_film_rate_mpeg_4_with_b_frames_is_cut_exact(tmp_path, keys):
    _needs("mpeg4")
    m = _sweep(tmp_path, _clip(tmp_path / "b.avi", MPEG4, ["ac3"], FILM, keys=keys))
    assert m["video"]["b_frames"] == 1


@pytest.mark.parametrize("fps", ["2997/125", "2997/100", "15/1"])
def test_an_avi_with_b_frames_at_a_rate_not_proved_isnt_offered(fps):
    video = smart.video_of({**TOP_WING, "codec_name": "mpeg4", "has_b_frames": 1,
                            "profile": "Advanced Simple Profile", "r_frame_rate": fps,
                            "pix_fmt": "yuv420p", "field_order": "progressive"})
    assert smart.refusal(video, "avi") == f"MPEG-4 with B-frames at {fps} fps"
    assert smart.refusal({**video, "fps": "24000/1001"}, "avi") is None


def _plain_avi(tick, fps, b_frames=0):
    return smart.video_of({**TOP_WING, "codec_name": "mpeg4", "has_b_frames": b_frames,
                           "profile": "Simple Profile", "r_frame_rate": fps, "time_base": tick,
                           "pix_fmt": "yuv420p", "field_order": None})


@pytest.mark.parametrize("tick, fps, said", [
    ("125/2997", "24000/1001", "2997/125"),       # as ffmpeg 6.1 has it, and the next as 8.0 does
    ("125/2997", "2997/125", "2997/125"),
    ("50/1199", "24000/1001", "1199/50"),
    ("100/2997", "30000/1001", "2997/100"),
    ("41708/1000000", "24000/1001", "250000/10427"),
])
def test_an_avi_at_an_ntsc_rate_written_as_a_decimal_isnt_offered(tick, fps, said):
    """Every cut of one was refused, after its approval: the re-encode is at the fraction."""
    assert smart.refusal(_plain_avi(tick, fps), "avi") == f"MPEG-4 at {said} fps"
    assert smart.refusal(_plain_avi(tick, fps, b_frames=1), "avi") == f"MPEG-4 with B-frames at {said} fps"
    # Matroska gives a frame its time in milliseconds, whatever the rate
    assert smart.refusal(_plain_avi("1/1000", fps), "matroska,webm") is None


@pytest.mark.parametrize("fps", ["24000/1001", "30000/1001", "15000/1001", "10/1", "12/1", "25/2", "18/1",
                                 "20/1", "24/1", "25/1", "30/1", "48/1", "50/1", "60/1"])
def test_an_avi_without_b_frames_at_any_other_rate_is_still_offered(fps):
    tick = smart.rate(fps)
    assert smart.refusal(_plain_avi(f"{tick.denominator}/{tick.numerator}", fps), "avi") is None


def test_an_avi_whose_time_base_is_no_frame_goes_by_the_rate_ffprobe_names():
    assert smart.refusal(_plain_avi("1/1000", "25/1"), "avi") is None
    assert smart.refusal(_plain_avi("1/1000", "2997/125"), "avi") == "MPEG-4 at 2997/125 fps"


@pytest.mark.parametrize("fps", ["12", "25/2", "20"])
def test_mpeg_4_without_b_frames_at_a_slow_rate_is_cut_exact(tmp_path, fps):
    _needs("mpeg4")
    src = _clip(tmp_path / "n.avi", [*MPEG4[:2], "-g", "50", "-bf", "0", "-q:v", "3", "-vtag", "XVID"],
                ["ac3"], fps, keys="0,2")
    _sweep(tmp_path, src, (12.3, 16.63, 33.33))


# ── MPEG-2's own flags ───────────────────────────────────────────────────────


def _patch(src, extension, byte, keep, after=0):
    """`src` with `keep` applied to one byte of every MPEG-2 extension of the kind `extension`
    past the first `after` of them: a coding ffmpeg's encoder won't write."""
    data = bytearray(src.read_bytes())
    at, seen = data.find(b"\x00\x00\x01\xb5"), 0
    while at != -1:
        if data[at + 4] >> 4 == extension:
            if seen >= after:
                data[at + byte] &= keep
            seen += 1
        at = data.find(b"\x00\x00\x01\xb5", at + 4)
    assert seen > after
    src.write_bytes(data)
    return src


def _film(path, size="320x240"):
    """Film as a disc or a broadcast carries it: progressive frames in a sequence that says it
    isn't progressive. At 240 lines that is a row of macroblocks more for the decoder than a
    progressive sequence has, which is what makes it start again at a join between the two."""
    return _patch(_clip(path, MPEG2, ["ac3"], size=size), 1, 5, 0xF7)


def _cut(tmp_path, src):
    m, proposal = _propose(src)
    assert proposal.proposed, proposal.reason
    return cut.cut(str(src), proposal, m, tmp_path / "pieces")


@pytest.mark.parametrize("name", ["film.ts", "film.mkv", "film.mpg"])
def test_mpeg_2_film_in_an_interlaced_sequence_stops_the_file(tmp_path, name):
    _needs("mpeg2video")
    src = _film(tmp_path / name)
    with pytest.raises(cut.CutError, match="progressive frames in an interlaced stream"):
        _cut(tmp_path, src)


@pytest.mark.parametrize("name", ["film.ts", "film.mkv", "film.mpg"])
def test_mpeg_2_film_of_an_even_number_of_rows_is_cut_exact(tmp_path, name):
    """256 lines are 16 rows either way the sequence is flagged, as 480, 576 and 1080 are an even
    number: the decoder carries on over the join, and every frame is there once."""
    _needs("mpeg2video")
    src = _film(tmp_path / name, "320x256")
    assert smart.interlaced_sequence(src.read_bytes()), "the flag is what is being tested"
    _sweep(tmp_path, src, (12.31, 16.05, 30.49))


@pytest.mark.parametrize("height, cut_", [(240, False), (256, True), (480, True), (576, True),
                                          (720, False), (1080, True), (1088, True)])
def test_film_is_cut_by_the_number_of_rows_its_picture_has(tmp_path, monkeypatch, height, cut_):
    monkeypatch.setattr(smartcut, "_ffmpeg", lambda *a, **k: None)
    monkeypatch.setattr(smartcut, "_read", lambda *a: b"")
    monkeypatch.setattr(smart, "mpeg2_coding", lambda data: (False, False, set()))
    monkeypatch.setattr(smart, "interlaced_sequence", lambda data: True)
    p = smartcut.Plan(1.0, 2.0, 2, 0.04, 0.0, 0)

    def stretch(*woven):
        return smartcut.mpeg2_stretch("a.ts", p, [(w, True) for w in woven], b"", height, tmp_path, None)
    if cut_:
        assert stretch(False, False) == (set(), None), "and re-encoded as the progressive frames they are"
    else:
        with pytest.raises(cut.CutError, match="progressive frames"):
            stretch(False, False)
    # interlaced frames among them are another matter at any height
    with pytest.raises(cut.CutError, match="progressive frames"):
        stretch(False, True)


def test_a_frame_the_join_drops_is_seen_in_the_decoded_frames(tmp_path, monkeypatch):
    """With the sequence's flag not read, the film is re-encoded as a progressive sequence: the
    decoder starts again at the join and drops a frame, with every packet of it there."""
    _needs("mpeg2video")
    src = _film(tmp_path / "film.ts")
    monkeypatch.setattr(smart, "interlaced_sequence", lambda data: False)
    with pytest.raises(cut.CutError, match="decoded frames aren't evenly spaced"):
        _cut(tmp_path, src)


@pytest.mark.parametrize("found, said", [((True, False, set()), "field pictures"),
                                         ((False, True, set()), "repeated fields")])
def test_fields_are_refused_whatever_the_file_is_labelled(tmp_path, monkeypatch, found, said):
    """Film flagged up to video's rate is labelled progressive."""
    _needs("mpeg2video")
    src = _clip(tmp_path / "p.ts", MPEG2, ["mp2"])
    monkeypatch.setattr(smart, "mpeg2_coding", lambda data: found)
    with pytest.raises(cut.CutError, match=said):
        _cut(tmp_path, src)


def test_a_field_order_that_changes_in_the_stretch_stops_the_file(tmp_path):
    """From the middle of the re-encoded stretch on, bottom field first. The frames read for the
    check are those of the stretch, not the ones after the keyframe before it."""
    _needs("mpeg2video")
    src = _clip(tmp_path / "f.mkv", INTERLACED, ["ac3"], scan="tff")
    # the stretch is frames 638 to 700; Top Field First is the top bit of the fourth byte
    _patch(src, 8, 7, 0x7F, after=665)
    with pytest.raises(cut.CutError, match="a field order that changes"):
        _cut(tmp_path, src)


def test_interlaced_frames_in_a_progressive_sequence_stop_the_file(tmp_path, monkeypatch):
    _needs("mpeg2video")
    src = _clip(tmp_path / "i.ts", INTERLACED, ["mp2"], scan="tff")
    monkeypatch.setattr(smart, "interlaced_sequence", lambda data: False)
    with pytest.raises(cut.CutError, match="interlacing changes"):
        _cut(tmp_path, src)


# ── the times of a program stream's frames ──────────────────────────────────


def test_no_two_of_a_program_streams_small_re_encoded_frames_share_a_time(tmp_path):
    """Read as a player reads it, without ffmpeg working the times out. The cuts start in the
    black, whose frames are a few hundred bytes."""
    _needs("mpeg2video")
    src = _clip(tmp_path / "v.vob", MPEG2, ["ac3"], keys=LATE_KEYS)
    m = measure.measure(str(src), 2)
    for at in (25.5, 25.9, 26.1):
        c = rules.Cut(1, at, at, "smart", 14.0, [at - 0.5, at + 0.5], None, 0.0)
        path = tmp_path / "piece2.vob"
        smartcut.piece(str(src), c, m["duration"], True, m, path, ".vob", cut._run)
        times = [int(line.split(",")[0]) for line in _probe(
            path, "-select_streams", "V:0", "-show_entries", "frame=best_effort_timestamp",
            "-of", "csv=p=0").split() if line.split(",")[0].isdigit()]
        assert [(a, b) for a, b in zip(times, times[1:]) if b <= a] == [], at


def test_a_small_picture_is_stuffed_to_fill_a_packet():
    header, picture = b"\x00\x00\x01\xb3\x14", b"\x00\x00\x01\x00\x00\x0f"
    big = picture + b"\x55" * smart.PS_FRAME
    got = smart.stuffed(header + picture + big + picture)
    assert got == (header + picture + bytes(smart.PS_FRAME - len(picture)) + big
                   + picture + bytes(smart.PS_FRAME - len(picture)))
    assert smart.stuffed(header) == header


# ── the comparison, and the captions ─────────────────────────────────────────


@pytest.mark.parametrize("copied, said", [("60.0", None), ("inf", None),
                                          ("40.0", r"the copy isn't the original's frames \(40 dB\)")])
def test_a_copied_frame_has_to_be_nearer_than_a_re_encoded_one(tmp_path, copied, said):
    lines = "".join(f"n:{i} psnr_avg:{v}\n" for i, v in enumerate(["40.0"] * 3 + [copied] * 2, 1))

    def run(command, timeout):
        return subprocess.CompletedProcess(command, 0, lines, "")
    p = smartcut.Plan(1.0, 2.0, 5, 0.04, 0.0, 0)
    args = (run, tmp_path / "p.avi", ["-i", "a.avi"], 1.0, p)
    if said is None:
        smartcut._looks_like(*args, reencoded=3)
    else:
        with pytest.raises(cut.CutError, match=said):
            smartcut._looks_like(*args, reencoded=3)


def test_the_whole_of_an_avis_piece_is_held_to_the_copys_nearness(tmp_path, monkeypatch):
    """The last comparison of an AVI with B-frames is told how many frames are the re-encode's, so
    every one after them is held to a copy's nearness."""
    _needs("mpeg4")
    src = _clip(tmp_path / "h.avi", MPEG4, ["ac3"])
    compared, looks_like = [], smartcut._looks_like

    def spy(run, path, original, start, p, reencoded=None):
        compared.append((path.name, p.frames, reencoded))
        return looks_like(run, path, original, start, p, reencoded=reencoded)
    monkeypatch.setattr(smartcut, "_looks_like", spy)
    _cut(tmp_path, src)
    (head, stretch, whole_head), (piece, frames, reencoded) = compared
    assert (head, whole_head, piece) == ("head.avi", None, "piece2.avi")
    assert reencoded == stretch < frames


def test_a_picture_changed_past_the_join_stops_the_file(tmp_path, monkeypatch):
    """Far past what the other checks read: one copied B-frame's chunk overwritten with an earlier
    one's, the number of frames as it was."""
    _needs("mpeg4")
    src = _clip(tmp_path / "d.avi", MPEG4, ["ac3"])
    checked = smartcut.check

    def damage(path, video, p, run):
        checked(path, video, p, run)
        data = bytearray(path.read_bytes())
        b_frames, at = [], data.find(b"movi") + 4
        while data[at:at + 4] in (b"00dc", b"01wb", b"JUNK"):
            size = struct.unpack_from("<I", data, at + 4)[0]
            body = data[at + 8:at + 8 + size]
            if data[at:at + 4] == b"00dc" and body[:4] == b"\x00\x00\x01\xb6" and body[4] >> 6 == 2:
                b_frames.append((at + 8, bytes(body)))
            at += 8 + size + size % 2
        where, body = next((w, b) for w, b in b_frames[300:] if len(b) >= len(b_frames[100][1]))
        other = b_frames[100][1]
        data[where:where + len(body)] = other + bytes(len(body) - len(other))
        path.write_bytes(data)
    monkeypatch.setattr(smartcut, "check", damage)
    with pytest.raises(cut.CutError, match="isn't the original's frames"):
        _cut(tmp_path, src)


def test_captions_ffmpeg_words_another_way_stop_the_file(tmp_path, monkeypatch):
    _needs("mpeg2video")
    src = _captioned_clip(tmp_path, _a53)
    monkeypatch.setattr(smartcut, "captioned", lambda path, trim, run: 0)
    with pytest.raises(cut.CutError, match="couldn't read the closed captions"):
        _cut(tmp_path, src)


def test_captions_the_re_encode_lacks_stop_the_file(tmp_path, monkeypatch):
    _needs("mpeg2video")
    src = _captioned_clip(tmp_path, _a53)
    encoder = smart.encoder
    monkeypatch.setattr(smart, "encoder", lambda *a: [*encoder(*a), "-a53cc", "0"])
    with pytest.raises(cut.CutError, match="the re-encode lost closed captions"):
        _cut(tmp_path, src)
