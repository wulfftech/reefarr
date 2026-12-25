"""A whole look at a file whose own still neither its keyframes nor the second look found
(stills.sweep, and the daemon's use of it).

SpongeBob 1x01's TVDB still is at 3:31 of its file, between two keyframes of other scenes, and
the three keyframes the second look went around (best 0.40) were elsewhere: the still that would
have matched at 0.96 was never seen. ffmpeg is faked: what is pinned is what it is asked, what is
made of its answer, and which files and stills are looked at.
"""

from __future__ import annotations

import subprocess
from types import SimpleNamespace

import pytest

from reefarr.verify import state, stills
from reefarr.verify import verdict as v

from test_verify_daemon import _grey, box  # noqa: F401
from test_verify_refine import LookRun, _check, _done, _entry, cells  # noqa: F401


# ── stills.sweep ─────────────────────────────────────────────────────────────


class Whole:
    """A file decoded right through at the steady rate: 40 pictures, the still's own at the 31st
    (7.5 s), the rest nothing like it."""

    AT = 30

    def __init__(self, answer=None):
        self.asked = []
        self.answer = answer

    def __call__(self, command, timeout, data=None):
        self.asked.append(command)
        if self.answer is not None:
            if isinstance(self.answer, BaseException):
                raise self.answer
            return self.answer
        return _done(b"".join(_grey(7) if i == self.AT else _grey(100 + i) for i in range(40)))


def test_the_whole_look_finds_a_still_anywhere_in_the_file_and_its_time():
    still = stills.views(_grey(7), "16")
    film = Whole()

    got = stills.sweep("/tv/Show/ep.mkv", "16", {501: still}, film)

    assert got == {501: [pytest.approx(1.0), Whole.AT / stills.REFINE_RATE]}


def test_the_whole_look_is_one_decode_of_the_whole_file_at_the_steady_rate():
    film = Whole()
    stills.sweep("/tv/Show/ep.mkv", "16", {501: stills.views(_grey(7), "16"),
                                                 502: stills.views(_grey(8), "16")}, film)
    (command,) = film.asked
    assert command[command.index("-i") + 1] == "/tv/Show/ep.mkv"
    # all of it: no seek, no length, and every picture at the rate, not the keyframes
    assert "-ss" not in command and "-t" not in command and "-skip_frame" not in command
    assert f"fps={stills.REFINE_RATE}" in command[command.index("-vf") + 1]


def test_each_still_keeps_its_own_best_picture():
    film = Whole()
    got = stills.sweep("/f.mkv", "16", {501: stills.views(_grey(7), "16"),
                                        502: stills.views(_grey(100 + 4), "16")}, film)
    assert got[501][1] == Whole.AT / stills.REFINE_RATE
    assert got[502] == [pytest.approx(1.0), 4 / stills.REFINE_RATE]


def test_no_still_is_no_decode():
    film = Whole()
    assert stills.sweep("/f.mkv", "16", {}, film) == {} and film.asked == []


@pytest.mark.parametrize("answer", [_done(code=1), _done(b""), _done(b"x" * 10),
                                    subprocess.TimeoutExpired("ffmpeg", 1), OSError("gone")])
def test_a_file_the_whole_look_cant_decode_is_said(answer):
    with pytest.raises(stills.StillsError):
        stills.sweep("/f.mkv", "16", {501: stills.views(_grey(7), "16")}, Whole(answer))


# ── the daemon ───────────────────────────────────────────────────────────────


class SweepRun(LookRun):
    """LookRun with the own still nowhere near the keyframes (far) and not in the windows
    either: only a whole decode holds it, at 7.5 s. `found` is the files whose windows do hold it
    (as LookRun's do), `fail_sweep` a whole decode that fails."""

    def __init__(self):
        super().__init__()
        self.far = True
        self.found = set()
        self.fail_sweep = False
        self.swept = []

    def __call__(self, command, timeout, data=None):
        whole = (command[0] == "ffmpeg" and "pipe:0" not in command
                 and not command[-1].endswith(".jpg") and "-skip_frame" not in command
                 and "-ss" not in command)
        if not whole:
            if command[0] == "ffmpeg" and "-ss" in command and "pipe:0" not in command \
                    and not command[-1].endswith(".jpg"):
                path = command[command.index("-i") + 1]
                held = int(open(path, encoding="utf-8").read())
                if held not in self.found:
                    ss = float(command[command.index("-ss") + 1])
                    length = float(command[command.index("-t") + 1])
                    self.windows.append((path, ss))
                    n = int(length * stills.REFINE_RATE)
                    return _done(b"".join(_grey(5000 + round((ss + i / 4) * 4)) for i in range(n)))
            return super().__call__(command, timeout, data)
        path = command[command.index("-i") + 1]
        held = int(open(path, encoding="utf-8").read())
        self.swept.append(held)
        if self.fail_sweep:
            return _done(code=1)
        return _done(b"".join(_grey(held) if i == 30 else _grey(7000 + i) for i in range(40)))


SWEEP_BELOW = stills.SWEEP_BELOW


@pytest.fixture
def swept(cells, monkeypatch):
    box, seen = cells
    monkeypatch.setattr(stills, "SWEEP_BELOW", SWEEP_BELOW)
    box.run = SweepRun()
    box.d = box.make()
    return box, seen


def test_a_still_only_the_whole_file_holds_is_found_and_takes_that_pictures_time(swept):
    box, seen = swept
    _check(box)

    for n in range(1, 9):
        assert seen.cells[900 + n][500 + n] == [pytest.approx(1.0), 30 / stills.REFINE_RATE]
    assert sorted(box.run.swept) == list(range(1, 9))
    assert _entry(box, 3)["sweep"] == stills.SWEEP_VERSION
    assert _entry(box, 3)["swept"] == {503: [pytest.approx(1.0), 7.5]}


def test_a_file_whose_second_look_finds_its_still_is_not_looked_through(swept):
    box, seen = swept
    box.run.found = {2, 5}
    _check(box)

    assert sorted(box.run.swept) == [1, 3, 4, 6, 7, 8]
    assert seen.cells[902][502] == [pytest.approx(1.0), 299.0]
    assert "swept" not in _entry(box, 2)


def test_only_the_files_own_stills_are_looked_for(swept, monkeypatch):
    box, seen = swept
    asked = []
    real = stills.sweep

    def spy(path, shape, still_views, run=stills._run):
        asked.append((int(open(path, encoding="utf-8").read()), sorted(still_views)))
        return real(path, shape, still_views, run)

    monkeypatch.setattr(stills, "sweep", spy)
    _check(box)
    assert sorted(asked) == [(n, [500 + n]) for n in range(1, 9)]


def test_a_whole_look_is_kept_and_not_made_again(swept):
    box, seen = swept
    _check(box)
    first = dict(seen.cells)
    box.run.swept.clear()
    box.run.decoded.clear()
    box.d = box.make()

    _check(box)

    assert box.run.swept == [] and box.run.decoded == []
    assert seen.cells == first


def test_a_whole_look_that_finds_nothing_is_kept_too(swept, monkeypatch):
    box, seen = swept
    monkeypatch.setattr(stills, "sweep", lambda path, shape, sv, run=None:
                        {e: [-0.9, 1.0] for e in sv})
    _check(box)
    assert _entry(box, 3)["swept"] == {503: [-0.9, 1.0]}
    # the lower look leaves the cell as the keyframes and windows had it
    assert seen.cells[903][503][0] > -0.9 and seen.cells[903][503][1] != 1.0
    box.run.swept.clear()
    calls = []
    monkeypatch.setattr(stills, "sweep", lambda *a, **k: calls.append(a) or {})
    _check(box)
    assert calls == []


def test_a_whole_look_that_fails_leaves_the_scores_and_is_tried_next_check(swept):
    box, seen = swept
    box.run.fail_sweep = True
    _check(box)

    assert seen.cells[903][503][0] < v.ACCUSE_RAW
    assert "swept" not in _entry(box, 3)
    assert len(box.run.decoded) == 8

    box.run.fail_sweep = False
    box.run.swept.clear()
    box.run.decoded.clear()
    _check(box)

    assert sorted(box.run.swept) == list(range(1, 9)) and box.run.decoded == []
    assert seen.cells[903][503][0] == pytest.approx(1.0)


def test_a_whole_look_of_another_version_is_made_again(swept, monkeypatch):
    box, seen = swept
    _check(box)
    monkeypatch.setattr(stills, "SWEEP_VERSION", stills.SWEEP_VERSION + 1)
    box.run.swept.clear()

    _check(box)

    assert sorted(box.run.swept) == list(range(1, 9))
    assert _entry(box, 3)["sweep"] == stills.SWEEP_VERSION


# ── the cache ────────────────────────────────────────────────────────────────


def test_the_cache_keeps_the_whole_look_and_drops_only_what_is_wrong_with_it(tmp_path):
    path = tmp_path / ".verify-cache.json"
    entry = {"size": 1001, "stills": "a" * 64, "scores": {501: [0.4, 300.5]},
             "refine": 1, "refined": {501: [0.45, 299.0]}}
    state.write_cache(path, {901: {**entry, "sweep": 1, "swept": {501: [0.96, 211.75]}}})
    got = state.read_cache(path)[901]
    assert got["sweep"] == 1 and got["swept"] == {501: [0.96, 211.75]}
    assert got["refined"] == {501: [0.45, 299.0]}

    state.write_cache(path, {901: {**entry, "sweep": 1, "swept": {501: [3.0, 211.75]}}})
    got = state.read_cache(path)[901]
    assert got["swept"] == {} and got["refined"] == {501: [0.45, 299.0]}
    assert got["scores"] == {501: [0.4, 300.5]}

    state.write_cache(path, {901: {**entry, "sweep": "x", "swept": {501: [0.96, 211.75]}}})
    assert "swept" not in state.read_cache(path)[901]


def test_a_lower_whole_look_leaves_a_higher_second_look_as_it_was():
    from reefarr.verify.daemon import Daemon
    entry = {"refine": stills.REFINE_VERSION, "refined": {501: [0.55, 10.0], 502: [0.3, 4.0]},
             "sweep": stills.SWEEP_VERSION, "swept": {501: [0.5, 20.0], 502: [0.9, 8.0],
                                                      503: [0.85, 1.0]}}
    assert Daemon._looks(entry) == {501: [0.55, 10.0], 502: [0.9, 8.0], 503: [0.85, 1.0]}


@pytest.mark.parametrize("at, counted", [(0.96, True), (0.8, True), (0.79, False), (0.64, False)])
def test_a_whole_look_counts_only_at_the_accept_line(at, counted):
    """SpongeBob 1x41's still reaches 0.64 on a whole look of a file that doesn't show it as it is,
    and only a file's own stills have one: a score like that would lift its own and no rival's."""
    from reefarr.verify.daemon import Daemon
    entry = {"refine": stills.REFINE_VERSION, "refined": {501: [0.4, 10.0]},
             "sweep": stills.SWEEP_VERSION, "swept": {501: [at, 31.75]}}
    assert Daemon._looks(entry) == {501: [at, 31.75] if counted else [0.4, 10.0]}


def test_a_whole_look_that_does_not_count_is_not_owed_again_and_is_zoomed_in_around():
    from reefarr.verify.daemon import Daemon
    entry = {"scores": {501: [0.4, 10.0]}, "sweep": stills.SWEEP_VERSION, "swept": {501: [0.64, 31.75]}}
    assert Daemon._unswept(_own(), 901, entry) == []
    assert Daemon._unzoomed(_own(), 901, entry) == [501]


# ── a minute or two either side of the trigger ──────────────────────────────


def _own(eid=501, files=None):
    return SimpleNamespace(views={eid: {"16": [0.0]}}, files=files or {901: {"episodes": [eid]}})


@pytest.mark.parametrize("keyframe, refined, owed", [
    (0.64, None, True),          # SpongeBob 1x41: found at 0.64, on a still that scores 0.6 anywhere
    (0.79, 0.5, True),
    (0.5, 0.79, True),
    (0.8, None, False),
    (0.5, 0.85, False),
])
def test_an_own_still_under_the_sweep_line_is_owed_a_whole_look(keyframe, refined, owed):
    from reefarr.verify.daemon import Daemon
    entry = {"scores": {501: [keyframe, 10.0]}}
    if refined is not None:
        entry.update(refine=stills.REFINE_VERSION, refined={501: [refined, 11.0]})
    assert Daemon._unswept(_own(), 901, entry) == ([501] if owed else [])
    assert stills.SWEEP_BELOW > v.ACCUSE_RAW


# ── stills.zoom ──────────────────────────────────────────────────────────────


def _framed(seed, shape="16", scale=0.8, fx=0.5, fy=0.5):
    """A picture at ZOOM_SCALE times the usual size whose crop at (scale, fx, fy) is still
    `seed`'s picture exactly, as the grid sees it, and the rest of it something else."""
    w, h = (n * stills.ZOOM_SCALE for n in stills.DECODE[shape])
    sw, sh = stills.DECODE[shape]
    gw, gh = stills.GRID[shape]
    grid = stills.shrink(_grey(seed), sw, 0, 0, sw, sh, gw, gh)
    px = bytearray(_grey(9000 + seed) * (stills.ZOOM_SCALE ** 2))[:w * h]
    cw, ch = round(w * scale), round(h * scale)
    x0, y0 = round((w - cw) * fx), round((h - ch) * fy)
    for oy in range(gh):
        for ox in range(gw):
            for y in range(y0 + oy * ch // gh, y0 + (oy + 1) * ch // gh):
                for x in range(x0 + ox * cw // gw, x0 + (ox + 1) * cw // gw):
                    px[y * w + x] = round(grid[oy * gw + ox])
    return bytes(px)


class Zoomed:
    """ffmpeg for zoom(): each window's pictures at the steady rate, the one at 7.5 s framed with
    the still's picture as a crop (_framed), the rest nothing like it."""

    def __init__(self, answer=None, **framing):
        self.asked = []
        self.answer = answer
        self.framing = framing

    def __call__(self, command, timeout, data=None):
        self.asked.append(command)
        if self.answer is not None:
            if isinstance(self.answer, BaseException):
                raise self.answer
            return self.answer
        begin = float(command[command.index("-ss") + 1])
        length = float(command[command.index("-t") + 1])
        w, h = (n * stills.ZOOM_SCALE for n in stills.DECODE["16"])
        out = []
        for i in range(int(length * stills.REFINE_RATE)):
            tau = begin + i / stills.REFINE_RATE
            out.append(_framed(7, **self.framing) if abs(tau - 7.5) < 1e-6
                       else (_grey(300 + i) * 4)[:w * h])
        return _done(b"".join(out))


def test_a_still_that_is_a_closer_crop_of_the_files_picture_is_found_by_the_zoomed_look():
    still = stills.views(_grey(7), "16")
    picture = _framed(7)
    w, h = (n * stills.ZOOM_SCALE for n in stills.DECODE["16"])
    whole = sum(a * b for a, b in zip(still["16"], stills.norm(stills.shrink(
        picture, w, 0, 0, w, h, *stills.GRID["16"]))))

    got = stills.zoom("/f.mkv", "16", {501: still}, {501: [7.5]}, Zoomed())[501]

    assert whole < 0.5
    assert got == [pytest.approx(1.0), 7.5]


@pytest.mark.parametrize("scale, fx, fy", [(0.9, 0.35, 0.5), (0.7, 0.65, 0.35), (0.85, 0.5, 0.65)])
def test_the_zoomed_look_tries_each_crop_and_place(scale, fx, fy):
    got = stills.zoom("/f.mkv", "16", {501: stills.views(_grey(7), "16")}, {501: [7.5]},
                      Zoomed(scale=scale, fx=fx, fy=fy))[501]
    assert got[0] == pytest.approx(1.0)


def test_the_zoomed_look_is_a_window_around_each_time_at_twice_the_size():
    film = Zoomed()
    stills.zoom("/f.mkv", "16", {501: stills.views(_grey(7), "16")}, {501: [7.5, 100.0]}, film)
    assert [float(c[c.index("-ss") + 1]) for c in film.asked] == [4.5, 97.0]
    w, h = (n * stills.ZOOM_SCALE for n in stills.DECODE["16"])
    assert all(f"fps={stills.REFINE_RATE},scale={w}:{h}," in c[c.index("-vf") + 1] for c in film.asked)


def test_a_still_with_no_view_at_the_files_shape_is_left_out_and_none_is_no_decode():
    film = Zoomed()
    assert stills.zoom("/f.mkv", "43", {501: stills.views(_grey(7), "16")}, {501: [7.5]}, film) == {}
    assert stills.zoom("/f.mkv", "16", {}, {}, film) == {} and film.asked == []


@pytest.mark.parametrize("answer", [_done(code=1), _done(b""), _done(b"x" * 10),
                                    subprocess.TimeoutExpired("ffmpeg", 1), OSError("gone")])
def test_a_window_the_zoomed_look_cant_decode_is_said(answer):
    with pytest.raises(stills.StillsError):
        stills.zoom("/f.mkv", "16", {501: stills.views(_grey(7), "16")}, {501: [7.5]},
                    Zoomed(answer))


# ── the daemon's zoomed look ─────────────────────────────────────────────────


class ZoomRun(SweepRun):
    """SweepRun, but the whole file holds the own still nowhere (its best is a near miss at 7.5
    s), and a window at twice the size around 7.5 s holds it as a closer crop. `crop` is the
    files whose zoomed windows hold it; `fail_zoom` a zoomed window that fails."""

    def __init__(self):
        super().__init__()
        self.crop = set(range(1, 9))
        self.fail_zoom = False
        self.zoomed = []

    def __call__(self, command, timeout, data=None):
        w, h = (n * stills.ZOOM_SCALE for n in stills.DECODE["16"])
        vf = command[command.index("-vf") + 1] if "-vf" in command else ""
        path = command[command.index("-i") + 1] if "-i" in command else ""
        if command[0] == "ffmpeg" and f"scale={w}:{h}," in vf:
            held = int(open(path, encoding="utf-8").read())
            self.zoomed.append(held)
            if self.fail_zoom:
                return _done(code=1)
            begin = float(command[command.index("-ss") + 1])
            length = float(command[command.index("-t") + 1])
            out = []
            for i in range(int(length * stills.REFINE_RATE)):
                tau = begin + i / stills.REFINE_RATE
                hit = abs(tau - 7.5) < 1e-6 and held in self.crop
                out.append(_framed(held) if hit else (_grey(6000 + i) * 4)[:w * h])
            return _done(b"".join(out))
        whole = (command[0] == "ffmpeg" and "pipe:0" not in command and "-skip_frame" not in command
                 and "-ss" not in command and not command[-1].endswith(".jpg"))
        if whole:
            held = int(open(path, encoding="utf-8").read())
            self.swept.append(held)
            # a near miss of the own picture at 7.5 s: half it, half another
            near = bytes((a + b) // 2 for a, b in zip(_grey(held), _grey(8000 + held)))
            return _done(b"".join(near if i == 30 else _grey(7000 + i) for i in range(40)))
        return super().__call__(command, timeout, data)


@pytest.fixture
def zoomed(cells, monkeypatch):
    box, seen = cells
    monkeypatch.setattr(stills, "SWEEP_BELOW", SWEEP_BELOW)
    # the daemon's part is which files and stills are looked at and what is kept: two crops do
    # (the crops and places themselves are stills.zoom's tests above), at a twentieth the time
    monkeypatch.setattr(stills, "ZOOMS", (0.9, 0.8))
    monkeypatch.setattr(stills, "ZOOM_AT", (0.5,))
    box.run = ZoomRun()
    box.d = box.make()
    return box, seen


def test_a_still_only_a_closer_crop_finds_is_found_and_takes_that_pictures_time(zoomed):
    box, seen = zoomed
    _check(box)

    for n in range(1, 9):
        assert seen.cells[900 + n][500 + n] == [pytest.approx(1.0), 7.5]
    assert sorted(set(box.run.zoomed)) == list(range(1, 9))
    assert _entry(box, 3)["zoom"] == stills.ZOOM_VERSION


def test_a_zoomed_look_that_finds_nothing_counts_for_nothing_and_is_not_made_again(zoomed):
    box, seen = zoomed
    box.run.crop = {2}
    _check(box)

    assert seen.cells[902][502][0] == pytest.approx(1.0)
    assert seen.cells[903][503][0] < stills.ZOOM_ACCEPT
    assert 503 in _entry(box, 3)["zoomed"]
    box.run.zoomed.clear()
    box.run.swept.clear()
    box.d = box.make()
    _check(box)
    assert box.run.zoomed == [] and box.run.swept == []


def test_a_zoomed_look_that_fails_leaves_the_scores_and_is_tried_next_check(zoomed):
    box, seen = zoomed
    box.run.fail_zoom = True
    _check(box)

    assert seen.cells[903][503][0] < stills.ZOOM_ACCEPT
    assert "zoomed" not in _entry(box, 3)

    box.run.fail_zoom = False
    box.run.swept.clear()
    _check(box)

    assert box.run.swept == []
    assert seen.cells[903][503] == [pytest.approx(1.0), 7.5]


def test_a_zoomed_look_of_another_version_is_made_again(zoomed, monkeypatch):
    box, seen = zoomed
    _check(box)
    monkeypatch.setattr(stills, "ZOOM_VERSION", stills.ZOOM_VERSION + 1)
    box.run.zoomed.clear()
    _check(box)
    assert sorted(set(box.run.zoomed)) == list(range(1, 9))


def test_a_file_whose_whole_look_finds_its_still_is_not_zoomed_into(swept):
    box, seen = swept
    calls = []
    real = stills.zoom
    stills_zoom = lambda *a, **k: calls.append(a) or real(*a, **k)  # noqa: E731
    import reefarr.verify.stills as mod
    mod.zoom, saved = stills_zoom, mod.zoom
    try:
        _check(box)
    finally:
        mod.zoom = saved
    assert calls == []


@pytest.mark.parametrize("zoomed_at, counted", [(0.95, True), (0.9, True), (0.89, False), (0.7, False)])
def test_a_zoomed_score_counts_only_at_the_accept_line(zoomed_at, counted):
    from reefarr.verify.daemon import Daemon
    entry = {"sweep": stills.SWEEP_VERSION, "swept": {501: [0.64, 31.75]},
             "zoom": stills.ZOOM_VERSION, "zoomed": {501: [zoomed_at, 31.5]}}
    assert Daemon._looks(entry).get(501) == ([zoomed_at, 31.5] if counted else None)


def test_the_cache_keeps_the_zoomed_look(tmp_path):
    path = tmp_path / ".verify-cache.json"
    entry = {"size": 1001, "stills": "a" * 64, "scores": {501: [0.4, 300.5]}}
    state.write_cache(path, {901: {**entry, "zoom": 1, "zoomed": {501: [0.98, 31.5]}}})
    got = state.read_cache(path)[901]
    assert got["zoom"] == 1 and got["zoomed"] == {501: [0.98, 31.5]}
    state.write_cache(path, {901: {**entry, "zoom": 1, "zoomed": {501: [0.98, -1]}}})
    assert state.read_cache(path)[901]["zoomed"] == {}


# ── a whole look under the accept line that stands far above the other files ─


@pytest.mark.parametrize("score, others, counted", [
    (0.785, [0.43, 0.42, 0.40], True),      # The Loud House 4x49, its own still a beat off
    (0.7, [0.44, 0.3, 0.3], True),
    (0.699, [0.2, 0.2, 0.2], False),
    (0.759, [0.992, 0.848, 0.6], False),    # SpongeBob 11x26's, on a file that is 11x25
    (0.742, [0.3, 0.766, 0.3], False),      # 7x21's, on a file that is 7x01
    (0.785, [0.56, 0.3, 0.3], False),
    (0.785, [0.43, 0.42], False),           # two other files are no measure
    (0.785, [], False),
])
def test_a_near_whole_look_is_judged_by_the_other_files(score, others, counted):
    assert stills.near(score, others) is counted


def _near_box(box, monkeypatch, swept, others):
    """A checked season whose cache then says: file 3's own still at 0.35 on its keyframes and
    `swept` on its whole look, and `others` on every other file; checked again from the cache."""
    _check(box)
    path = state.cache_path(box.d.cfg.verify_file)
    cache = state.read_cache(path)
    for fid, entry in cache.items():
        entry["scores"][503] = [0.35 if fid == 903 else others, 10.0]
        entry.get("refined", {}).pop(503, None)
    cache[903].update(sweep=stills.SWEEP_VERSION, swept={503: swept},
                      zoom=stills.ZOOM_VERSION, zoomed={503: [0.71, 12.0]})
    state.write_cache(path, cache)
    monkeypatch.setattr(stills, "REFINE_FROM", 2.0)
    monkeypatch.setattr(box.d, "_owed", lambda *a: [])
    box.d.cache = cache
    _check(box)


def test_a_check_counts_a_near_whole_look_and_takes_its_time(swept, monkeypatch):
    box, seen = swept
    _near_box(box, monkeypatch, [0.785, 211.75], 0.43)
    assert seen.cells[903][503] == [0.785, 211.75]
    # no other file's score for that still moves
    assert {seen.cells[f][503][0] for f in seen.cells if f != 903} == {0.43}


def test_a_check_leaves_a_near_whole_look_the_other_files_come_close_to(swept, monkeypatch):
    box, seen = swept
    _near_box(box, monkeypatch, [0.759, 211.75], 0.6)
    assert seen.cells[903][503] == [0.35, 10.0]


def _near_season(rows, swept, claims=None):
    """What the daemon makes of a season: {file: {episode: score}} and {file: its whole looks}."""
    from reefarr.verify.daemon import Daemon
    s = SimpleNamespace(files={f: {"episodes": (claims or {}).get(f, [500 + f])} for f in rows},
                        stills_raw={f: dict(r) for f, r in rows.items()},
                        times={f: {e: 1.0 for e in r} for f, r in rows.items()})
    cache = {f: {"sweep": stills.SWEEP_VERSION, "swept": w} for f, w in swept.items()}
    Daemon._near(SimpleNamespace(cache=cache, _swept=Daemon._swept), s)
    return s


def test_two_near_whole_looks_at_one_still_are_judged_against_the_scores_as_they_were():
    rows = {1: {501: 0.3}, 2: {501: 0.3}, 3: {501: 0.2}, 4: {501: 0.2}}
    s = _near_season(rows, {1: {501: [0.75, 5.0]}, 2: {501: [0.74, 6.0]}}, {2: [501]})
    assert s.stills_raw[1][501] == 0.75 and s.stills_raw[2][501] == 0.74


def test_a_near_whole_look_never_lowers_a_score():
    rows = {1: {501: 0.79}, 2: {501: 0.3}, 3: {501: 0.2}, 4: {501: 0.2}}
    s = _near_season(rows, {1: {501: [0.75, 5.0]}})
    assert s.stills_raw[1][501] == 0.79 and s.times[1][501] == 1.0


def test_a_near_whole_look_by_a_version_that_looked_differently_is_not_counted():
    from reefarr.verify.daemon import Daemon
    s = SimpleNamespace(files={1: {"episodes": [501]}}, times={1: {501: 1.0}},
                        stills_raw={1: {501: 0.3}, 2: {501: 0.2}, 3: {501: 0.2}, 4: {501: 0.2}})
    cache = {1: {"sweep": stills.SWEEP_VERSION + 1, "swept": {501: [0.78, 5.0]}}}
    Daemon._near(SimpleNamespace(cache=cache, _swept=Daemon._swept), s)
    assert s.stills_raw[1][501] == 0.3


def test_the_files_own_score_is_not_one_the_whole_look_has_to_beat():
    rows = {1: {501: 0.6}, 2: {501: 0.3}, 3: {501: 0.2}, 4: {501: 0.2}}
    s = _near_season(rows, {1: {501: [0.75, 5.0]}})
    assert s.stills_raw[1][501] == 0.75 and s.times[1][501] == 5.0
