"""A file's keyframes against TVDB's stills (reefarr/verify/stills.py).

The pictures are compared as small grey vectors with brightness and contrast taken out, in each
framing both sides have, and ffmpeg and ffprobe are faked: what is pinned is what they are asked
and what is made of their answers.
"""

from __future__ import annotations

import json
import subprocess
from types import SimpleNamespace

import pytest

from reefarr.verify import stills


def _done(stdout=b"", stderr=b"", code=0):
    return SimpleNamespace(stdout=stdout, stderr=stderr, returncode=code)


def _probe(width, height, sar=None, start="0.000000"):
    stream = {"index": 0, "codec_type": "video", "width": width, "height": height}
    if sar:
        stream["sample_aspect_ratio"] = sar
    return json.dumps({"streams": [stream], "format": {"start_time": start}}).encode()


def _picture(shape, seed):
    """A raw grey picture at DECODE[shape] that differs by seed: a gradient with a block in it."""
    w, h = stills.DECODE[shape]
    out = bytearray()
    for y in range(h):
        for x in range(w):
            v = (x * 3 + y * 2) % 200
            if (x // 8 + y // 8 + seed) % 5 == 0:
                v = 250
            out.append(v)
    return bytes(out)


# ── the vectors ──────────────────────────────────────────────────────────────


def test_norm_takes_brightness_and_contrast_out():
    a = stills.norm([1, 2, 3, 4])
    b = stills.norm([10, 30, 50, 70])
    assert a == pytest.approx(b)
    assert sum(a) == pytest.approx(0)
    assert sum(x * x for x in a) == pytest.approx(1)


def test_a_flat_picture_correlates_with_nothing():
    assert stills.norm([7, 7, 7, 7]) == [0.0] * 4


def test_shrink_averages_each_cell():
    px = [0, 2, 10, 12,
          4, 6, 14, 16]
    assert stills.shrink(px, 4, 0, 0, 4, 2, 2, 1) == [3.0, 13.0]


def test_a_picture_correlates_with_itself_as_one_and_brighter_as_one():
    px = _picture("43", 1)
    brighter = bytes(min(255, v // 2 + 60) for v in px)
    a, b = stills.views(px, "43"), stills.views(brighter, "43")
    assert stills.correlate(a, a) == pytest.approx(1.0)
    assert stills.correlate(a, b) > 0.99
    assert stills.correlate(a, stills.views(_picture("43", 3), "43")) < 0.9


def test_a_4_3_picture_is_also_compared_by_its_middle_16_9_band():
    """A 16:9 still of a 4:3 show is the middle band of the picture; the band of the 4:3
    picture is what it is compared with, and a 16:9 still never meets the 4:3 whole."""
    four_three = stills.views(_picture("43", 1), "43")
    assert set(four_three) == {"43", "16"}
    assert len(four_three["43"]) == 32 * 24 and len(four_three["16"]) == 32 * 18
    sixteen = {"16": four_three["16"]}
    assert stills.correlate(sixteen, four_three) == pytest.approx(1.0)
    assert set(stills.views(_picture("16", 1), "16")) == {"16"}


def test_shapes_with_nothing_in_common_correlate_as_nothing():
    assert stills.correlate({"43": [1.0]}, {"16": [1.0]}) == 0.0


@pytest.mark.parametrize("w, h, sar, shape", [
    (1920, 1080, None, "16"), (640, 480, None, "43"), (720, 576, "64:45", "16"),
    (720, 576, "16:15", "43"), (720, 480, "0:1", "43"), (1440, 1080, "4:3", "16"),
])
def test_the_shape_is_the_display_aspect(w, h, sar, shape):
    assert stills.shape_of(w, h, sar) == shape


# ── what ffmpeg is asked, and what is made of the answer ────────────────────


def test_keyframes_decodes_only_keyframes_and_takes_each_ones_time():
    pictures = [_picture("16", s) for s in (1, 2, 3)]
    asked = []

    def run(command, timeout, data=None):
        asked.append(command)
        if command[0] == "ffprobe":
            return _done(_probe(1920, 1080, start="1.400000"))
        stderr = "".join(f"[Parsed_showinfo_2 @ 0x1] n:{i} pts:{i} pts_time:{t} duration:1\n"
                         for i, t in enumerate((1.4, 6.4, 11.9))).encode()
        return _done(b"".join(pictures), stderr)

    got = stills.keyframes("/tv/Show/S01/ep.mkv", run)

    command = asked[1]
    assert command[command.index("-skip_frame") + 1] == "nokey"
    assert command.index("-skip_frame") < command.index("-i")
    assert command[command.index("-fps_mode") + 1] == "passthrough"
    assert "scale=64:36,format=gray,showinfo" in command
    assert command[command.index("-map") + 1] == "0:V:0"
    # times from the file's start, not the stream's
    assert [t for t, _ in got] == [0.0, 5.0, 10.5]
    assert got[1][1] == stills.views(pictures[1], "16")


def test_a_file_with_more_keyframes_than_max_frames_is_spread_down(monkeypatch):
    monkeypatch.setattr(stills, "MAX_FRAMES", 3)
    pictures = [_picture("16", s) for s in range(7)]

    def run(command, timeout, data=None):
        if command[0] == "ffprobe":
            return _done(_probe(1920, 1080))
        stderr = "".join(f"pts_time:{i}\n" for i in range(7)).encode()
        return _done(b"".join(pictures), stderr)

    assert [t for t, _ in stills.keyframes("/x.mkv", run)] == [0.0, 3.0, 6.0]


@pytest.mark.parametrize("answer, said", [
    (_done(b"", code=1), "ffmpeg couldn't decode its keyframes"),
    (subprocess.TimeoutExpired("ffmpeg", 1), "decoding the keyframes took too long"),
    (FileNotFoundError(), "ffmpeg couldn't run (FileNotFoundError)"),
])
def test_a_file_ffmpeg_cant_decode_is_said_in_a_few_words(answer, said):
    def run(command, timeout, data=None):
        if command[0] == "ffprobe":
            return _done(_probe(640, 480))
        if isinstance(answer, BaseException):
            raise answer
        return answer

    with pytest.raises(stills.StillsError) as refused:
        stills.keyframes("/x.mkv", run)
    assert str(refused.value) == said


@pytest.mark.parametrize("stdout", [b"", b"not json", b"[]", json.dumps({"streams": [{}]}).encode(),
                                    json.dumps({"streams": [{"width": 0, "height": 5}]}).encode()])
def test_a_file_with_no_video_is_refused(stdout):
    with pytest.raises(stills.StillsError, match="no video stream"):
        stills.probe("/x.mkv", lambda c, t, d=None: _done(stdout))


def test_a_still_is_read_from_its_bytes_through_a_pipe():
    data = b"\xff\xd8 a jpeg"
    seen = []

    def run(command, timeout, given=None):
        seen.append((command, given))
        if command[0] == "ffprobe":
            return _done(_probe(400, 225))
        return _done(_picture("16", 4))

    got = stills.still(data, run)

    assert got == stills.views(_picture("16", 4), "16")
    assert all(given == data and "pipe:0" in command for command, given in seen)


def test_a_still_ffmpeg_cant_read_is_refused():
    def run(command, timeout, given=None):
        return _done(_probe(400, 300)) if command[0] == "ffprobe" else _done(b"short")

    with pytest.raises(stills.StillsError):
        stills.still(b"x", run)


def test_score_keeps_each_stills_best_keyframe_and_its_time():
    a, b = stills.views(_picture("16", 1), "16"), stills.views(_picture("16", 2), "16")
    frames = [(1.0, b), (2.0, a), (3.0, b)]
    got = stills.score(frames, {101: a, 102: b})
    assert got[101] == [pytest.approx(1.0), 2.0]
    assert got[102] == [pytest.approx(1.0), 1.0]


# ── fetching a still ─────────────────────────────────────────────────────────


@pytest.mark.parametrize("url", [None, "", "ftp://artworks.thetvdb.com/a.jpg", "file:///etc/passwd",
                                 "https://user@artworks.thetvdb.com/a.jpg", "https://a b/c.jpg",
                                 "javascript:alert(1)"])
def test_an_address_that_isnt_an_http_one_is_no_still(url):
    with pytest.raises(stills.StillsError):
        stills.fetch(url, get=lambda u: pytest.fail("fetched"))


def test_a_still_past_the_cap_is_refused(monkeypatch):
    monkeypatch.setattr(stills, "STILL_BYTES", 10)
    with pytest.raises(stills.StillsError, match="too big"):
        stills.fetch("https://artworks.thetvdb.com/a.jpg", get=lambda u: b"x" * 11)


def test_whatever_the_network_does_is_no_still():
    def get(url):
        raise ConnectionError("refused, by http://secret@host/")

    with pytest.raises(stills.StillsError) as said:
        stills.fetch("https://artworks.thetvdb.com/a.jpg", get=get)
    assert str(said.value) == "couldn't fetch the still (ConnectionError)"


def test_a_still_is_fetched_from_the_address_sonarr_gives():
    assert stills.fetch("https://artworks.thetvdb.com/banners/e/1.jpg",
                        get=lambda u: b"jpeg" if u.endswith("/1.jpg") else b"") == b"jpeg"


# ── the page's pictures ──────────────────────────────────────────────────────


def test_a_frame_is_taken_at_its_time_and_a_still_from_its_bytes(tmp_path):
    seen = []

    def run(command, timeout, data=None):
        seen.append((command, data))
        out = command[-1]
        open(out, "wb").write(b"jpeg")
        return _done()

    assert stills.picture("/tv/a.mkv", tmp_path / "f.jpg", 12.5, run)
    assert stills.picture(b"still", tmp_path / "s.jpg", None, run)
    frame, still = seen
    assert frame[0][frame[0].index("-ss") + 1] == "12.500" and frame[1] is None
    assert "-ss" not in still[0] and still[1] == b"still" and "pipe:0" in still[0]
    assert f"scale={stills.PICTURE_WIDTH}:-2" in frame[0]


def test_a_picture_ffmpeg_doesnt_make_is_said_as_not_made(tmp_path):
    assert not stills.picture("/a.mkv", tmp_path / "f.jpg", 1.0, lambda c, t, d=None: _done(code=1))

    def boom(command, timeout, data=None):
        raise subprocess.TimeoutExpired("ffmpeg", 1)

    assert not stills.picture("/a.mkv", tmp_path / "f.jpg", 1.0, boom)
