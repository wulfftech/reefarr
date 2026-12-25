"""A second look around a still's best keyframes (stills.refine, and the daemon's use of it).

A TVDB still is a frame of the broadcast, rarely a keyframe. On animation the nearest keyframe is
a beat away and the score collapses, so the cells that decide verdicts are looked at again in short
windows around their best keyframes. ffmpeg is faked: what is pinned is what it is asked and what
is made of its answer, and which cells are asked about.
"""

from __future__ import annotations

import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest

from reefarr.verify import daemon, state, stills
from reefarr.verify import verdict as v  # noqa: F401  (the daemon's own import, for the spy)

from test_verify_daemon import FakeRun, _ask, _grey, _until_idle, box  # noqa: F401


def _done(stdout=b"", stderr=b"", code=0):
    return SimpleNamespace(stdout=stdout, stderr=stderr, returncode=code)


def _picture(seed):
    return _grey(seed)


# ── stills.refine ────────────────────────────────────────────────────────────


class Animation:
    """A file of a cartoon: keyframes at 0, 10 and 20 s, the still's scene half way between the
    last two, at 12.5 s. ffmpeg answers a window with the pictures at its steady rate."""

    BEAT = 12.5

    def __init__(self, fail=False):
        self.asked = []
        self.fail = fail
        # {time: seed of the picture there}: what the stills look like
        self.beats = {self.BEAT: 7}

    def at(self, tau):
        for t, seed in self.beats.items():
            if abs(tau - t) < 1e-6:
                return _picture(seed)
        return _picture(100 + round(tau * 4))

    def __call__(self, command, timeout, data=None):
        self.asked.append(command)
        if self.fail:
            return _done(code=1)
        begin = float(command[command.index("-ss") + 1])
        length = float(command[command.index("-t") + 1])
        n = int(length * stills.REFINE_RATE)
        return _done(b"".join(self.at(begin + i / stills.REFINE_RATE) for i in range(n)))


def test_a_still_that_is_no_keyframe_but_a_frame_between_two_is_found_by_the_second_look():
    still = stills.views(_picture(7), "16")
    keyframes = [(t, stills.views(_picture(100 + round(t * 4)), "16")) for t in (0.0, 10.0, 20.0)]
    cell = stills.score(keyframes, {501: still})[501]
    film = Animation()

    got = stills.refine("/tv/Show/ep.mkv", "16", {501: still}, {501: [10.0]}, film)[501]

    assert cell[0] < 0.5
    assert got == [pytest.approx(1.0), 12.5]
    assert got[0] > cell[0] + 0.4


def test_a_window_is_a_seek_to_three_seconds_before_for_six_at_a_steady_rate():
    film = Animation()
    stills.refine("/tv/Show/ep.mkv", "16", {501: stills.views(_picture(7), "16")},
                  {501: [10.0, 100.0]}, film)

    assert len(film.asked) == 2
    command = film.asked[0]
    # input-side -ss: before -i, so ffmpeg seeks instead of decoding up to it
    assert command.index("-ss") < command.index("-i")
    assert float(command[command.index("-ss") + 1]) == 7.0
    assert float(command[command.index("-t") + 1]) == 6.0
    assert command[command.index("-vf") + 1] == "fps=4,scale=64:36,format=gray"
    assert command[command.index("-map") + 1] == "0:V:0"
    assert command[command.index("-i") + 1] == "/tv/Show/ep.mkv"
    assert float(film.asked[1][film.asked[1].index("-ss") + 1]) == 100.0 - stills.REFINE_RADIUS


def test_a_window_at_the_start_of_the_file_starts_at_zero_and_ends_where_it_would_have():
    film = Animation()
    stills.refine("/x.mkv", "16", {501: stills.views(_picture(7), "16")}, {501: [1.0]}, film)
    command = film.asked[0]
    assert float(command[command.index("-ss") + 1]) == 0.0
    assert float(command[command.index("-t") + 1]) == 4.0


def test_the_best_window_wins_and_its_time_is_that_pictures_from_the_files_start():
    film = Animation()
    # the scene is in the second window only
    got = stills.refine("/x.mkv", "16", {501: stills.views(_picture(7), "16")},
                        {501: [100.0, 12.0]}, film)
    assert got == {501: [pytest.approx(1.0), 12.5]}


@pytest.mark.parametrize("answer", [_done(code=1), _done(b"", code=0), _done(b"x" * 10),
                                    _done(_picture(1), code=1)])
def test_a_window_that_cant_be_decoded_is_said(answer):
    with pytest.raises(stills.StillsError, match="decode"):
        stills.refine("/x.mkv", "16", {501: stills.views(_picture(7), "16")}, {501: [10.0]},
                      lambda command, timeout, data=None: answer)


@pytest.mark.parametrize("fault, said", [
    (subprocess.TimeoutExpired("ffmpeg", 1), "too long"),
    (FileNotFoundError(), "FileNotFoundError"),
])
def test_a_window_that_times_out_or_cannot_start_is_said(fault, said):
    def run(command, timeout, data=None):
        raise fault

    with pytest.raises(stills.StillsError, match=said):
        stills.refine("/x.mkv", "16", {501: stills.views(_picture(7), "16")}, {501: [10.0]}, run)


def test_score_keeps_its_shape_and_score_top_names_the_best_keyframes():
    a, b, c = (stills.views(_picture(s), "16") for s in (1, 2, 3))
    frames = [(1.0, b), (2.0, a), (3.0, c), (4.0, a), (None, a)]
    got = stills.score(frames, {101: a, 102: b})
    assert got == {101: [pytest.approx(1.0), 2.0], 102: [pytest.approx(1.0), 1.0]}
    scores, tops = stills.score_top(frames, {101: a, 102: b}, 3)
    assert scores == got
    # a keyframe with no time can't be looked around: left out, not counted among the best
    assert tops[101][:2] == [2.0, 4.0] and len(tops[101]) == 3 and None not in tops[101]
    assert tops[102][0] == 1.0
    assert stills.score_top(frames, {101: a}, 1)[1] == {101: [2.0]}


def test_one_window_two_stills_share_is_decoded_once_and_each_is_scored_on_it():
    film = Animation()
    film.beats = {12.5: 7, 14.0: 8}
    got = stills.refine("/x.mkv", "16",
                        {501: stills.views(_picture(7), "16"), 502: stills.views(_picture(8), "16")},
                        {501: [10.0], 502: [12.0]}, film)

    # 7 to 13 and 9 to 15 are one window, 7 to 15
    assert len(film.asked) == 1
    command = film.asked[0]
    assert float(command[command.index("-ss") + 1]) == 7.0
    assert float(command[command.index("-t") + 1]) == 8.0
    assert got == {501: [pytest.approx(1.0), 12.5], 502: [pytest.approx(1.0), 14.0]}


def test_windows_that_touch_are_one_and_windows_that_do_not_are_two():
    assert stills.windows([10.0, 16.0]) == [(7.0, 19.0)]
    assert stills.windows([10.0, 16.5]) == [(7.0, 13.0), (13.5, 19.5)]
    assert stills.windows([16.0, 10.0, 12.0]) == [(7.0, 19.0)]
    assert stills.windows([1.0, 40.0]) == [(0.0, 4.0), (37.0, 43.0)]


def test_a_file_is_looked_at_in_no_more_windows_than_the_cap_and_the_first_still_always():
    around = {1: [10.0, 100.0, 200.0], 2: [11.0], 3: [300.0, 400.0], 4: [102.0], 5: [500.0]}
    # 1 takes three windows, 2 lies inside one of them, 3 would make five, 4 lies inside another,
    # 5 would make four
    assert stills.choose([1, 2, 3, 4, 5], around, 3) == [1, 2, 4]
    assert stills.choose([1, 2, 3, 4, 5], around, 5) == [1, 2, 3, 4]
    # the order is the one given: 3 first leaves room for 2 only
    assert stills.choose([3, 1, 2], around, 3) == [3, 2]
    assert stills.choose([5, 1], around, 3) == [5]
    # the first is taken however many windows it has
    assert stills.choose([1], {1: [10.0, 100.0, 200.0]}, 2) == [1]


# ── the daemon ───────────────────────────────────────────────────────────────


class LookRun(FakeRun):
    """FakeRun, but a file's best keyframe, at 300.5 s, is a beat away from its own episode's still
    (about 0.7 against it), and a window decode holds the still's own picture at 299.0 s."""

    def __init__(self):
        super().__init__()
        self.fail_windows = False
        # a file number -> a keyframe that is half another file's picture, for a middling score
        self.blend = {}
        # the best keyframe is the still's own picture exactly, and the windows hold nothing like it
        self.exact = False
        # the keyframes carry no time
        self.untimed = False
        # the best keyframe is nothing like the still: the still is only in the windows
        self.far = False
        # ffprobe can't read the file
        self.fail_probe = False

    def __call__(self, command, timeout, data=None):
        if command[0] == "ffprobe" and self.fail_probe and "pipe:0" not in command:
            return _done(b"{}")
        if command[0] != "ffmpeg" or "pipe:0" in command or command[-1].endswith(".jpg"):
            return super().__call__(command, timeout, data)
        path = command[command.index("-i") + 1]
        held = int(open(path, encoding="utf-8").read())
        if "-skip_frame" in command:
            self.decoded.append(path)
            first = _grey(1000)
            if held in self.blend:
                other = _grey(self.blend[held])
                first = bytes((a + b) // 2 for a, b in zip(_grey(held), other))
            beat = bytes((a + b) // 2 for a, b in zip(_grey(held), _grey(900 + held)))
            frames = [first, _grey(held) if self.exact else _grey(900 + held) if self.far else beat,
                      _grey(2000)]
            stderr = b"" if self.untimed else "".join(
                f"pts_time:{t}\n" for t in (5.0, 300.5, 1300.0)).encode()
            return _done(b"".join(frames), stderr)
        ss = float(command[command.index("-ss") + 1])
        length = float(command[command.index("-t") + 1])
        self.windows.append((Path(path).name, ss))
        if self.fail_windows:
            return _done(code=1)
        out = []
        for i in range(int(length * stills.REFINE_RATE)):
            tau = ss + i / stills.REFINE_RATE
            at_beat = abs(tau - 299.0) < 1e-6 and not self.exact
            out.append(_grey(held) if at_beat else _grey(5000 + round(tau * 4)))
        return _done(b"".join(out))


@pytest.fixture
def cells(box, monkeypatch):
    """The box with LookRun, and what the verdict was handed: {file id: {episode id: [raw, time]}}
    of the last season judged, and each cell refine was asked for as (file number, episode number)."""
    box.run = LookRun()
    box.d = box.make()
    # these are the second look's tests: LookRun's windows hold the own still or nothing, and a
    # whole look (test_verify_sweep) is left to stills nothing found as far as a match needs
    monkeypatch.setattr(stills, "SWEEP_BELOW", v.ACCUSE_RAW)
    seen = SimpleNamespace(cells={}, asked=[], calls=[])
    original = daemon.Daemon._verdict

    def spy(self, s):
        seen.cells = {fid: {eid: [c, s.times[fid][eid]] for eid, c in row.items()}
                      for fid, row in s.stills_raw.items()}
        return original(self, s)

    monkeypatch.setattr(daemon.Daemon, "_verdict", spy)
    refine = stills.refine
    by_still = {n: stills.views(_grey(n), "16") for n in range(1, 9)}

    def asking(path, shape, still_views, around, run=stills._run):
        seen.calls.append(Path(path).name)
        for eid, sv in still_views.items():
            seen.asked.append((int(Path(path).name[5]),
                               next(n for n, v in by_still.items() if v == sv), list(around[eid])))
        return refine(path, shape, still_views, around, run)

    monkeypatch.setattr(stills, "refine", asking)
    return box, seen


def _check(box):
    _ask(box, "77:1")
    _until_idle(box.d)


def _entry(box, file_number):
    return state.read_cache(state.cache_path(box.d.cfg.verify_file))[900 + file_number]


def test_a_second_look_raises_a_cell_the_keyframes_missed_and_takes_that_pictures_time(cells):
    box, seen = cells
    _check(box)

    for n in range(1, 9):
        raw, at = seen.cells[900 + n][500 + n]
        assert raw == pytest.approx(1.0) and at == 299.0
        # a cell nobody looked at again is what the keyframes gave
        assert seen.cells[900 + n][500 + (n % 8) + 1][0] < 0.5
    # one decode of the keyframes a file, and the windows besides: around the best three keyframes
    assert len(box.run.decoded) == 8
    assert sorted(w for name, w in box.run.windows if name == "S01E03.mkv") == [2.0, 297.5, 1297.0]


def test_the_second_look_is_asked_for_the_files_own_stills_and_for_no_other_unless_it_scored(cells):
    box, seen = cells
    # file 3's first keyframe is half still 5's picture: about 0.7 against it, 0.7 against its own
    box.run.blend = {3: 5}
    _check(box)

    own = {(n, n) for n in range(1, 9)}
    assert {(f, e) for f, e, _ in seen.asked} == own | {(3, 5)}
    # each around its best three keyframes' times, best first: the blend's at 5 s leads for file 3
    assert [a for f, e, a in seen.asked if (f, e) == (3, 5)][0][0] == 5.0


def test_a_cached_second_look_is_reused_with_no_decode_and_no_window(cells):
    box, seen = cells
    _check(box)
    first = dict(seen.cells)
    box.run.decoded.clear()
    box.run.windows.clear()
    seen.asked.clear()

    _check(box)

    assert box.run.decoded == [] and box.run.windows == [] and seen.asked == []
    assert seen.cells == first
    assert _entry(box, 3)["refine"] == stills.REFINE_VERSION
    assert _entry(box, 3)["refined"][503] == [pytest.approx(1.0), 299.0]


def test_a_second_look_survives_a_restart(cells):
    box, seen = cells
    _check(box)
    box.d = box.make()
    box.run.windows.clear()
    box.run.decoded.clear()

    _check(box)

    assert box.run.windows == [] and box.run.decoded == []
    assert seen.cells[903][503][0] == pytest.approx(1.0)


def test_a_cache_from_before_the_second_look_is_refined_once_without_a_new_decode(cells):
    box, seen = cells
    _check(box)
    for fid, entry in box.d.cache.items():
        for part in ("near", "refine", "refined"):
            entry.pop(part)
    state.write_cache(state.cache_path(box.d.cfg.verify_file), box.d.cache)
    box.d = box.make()
    box.run.decoded.clear()
    box.run.windows.clear()
    seen.asked.clear()

    _check(box)

    # the keyframes are not decoded again: they scored right. The windows are looked at once, around
    # the one time the old entry kept (a better look needs a decode, which is not worth it)
    assert box.run.decoded == []
    assert len(seen.asked) == 8 and all(len(a) == 1 for _, _, a in seen.asked)
    assert seen.cells[903][503][0] == pytest.approx(1.0)
    assert _entry(box, 3)["refine"] == stills.REFINE_VERSION

    box.run.windows.clear()
    _check(box)
    assert box.run.windows == []


def test_a_cache_entry_of_another_version_of_the_look_is_looked_at_again(cells, monkeypatch):
    box, seen = cells
    _check(box)
    monkeypatch.setattr(stills, "REFINE_VERSION", stills.REFINE_VERSION + 1)
    box.run.windows.clear()

    _check(box)

    assert len(box.run.windows) == 8 * 3
    assert _entry(box, 3)["refine"] == stills.REFINE_VERSION


def test_a_window_that_cant_be_decoded_leaves_the_keyframe_score_and_is_tried_next_check(cells):
    box, seen = cells
    box.run.fail_windows = True

    _check(box)

    before = dict(seen.cells)
    for n in range(1, 9):
        raw, at = before[900 + n][500 + n]
        assert 0.6 < raw < 0.8 and at == 300.5
    # the keyframes' scores are cached as they were, with no second look to hold
    entry = _entry(box, 3)
    assert 0.6 < entry["scores"][503][0] < 0.8 and not entry.get("refined")
    # a check is still checked: one decode a file, and the file's first window is the only one tried
    assert len(box.run.decoded) == 8 and len(box.run.windows) == 8

    box.run.fail_windows = False
    box.run.decoded.clear()
    _check(box)

    assert box.run.decoded == []
    assert seen.cells[903][503][0] == pytest.approx(1.0)


def test_a_second_look_that_is_lower_than_the_keyframe_leaves_the_cell_as_it_was(cells):
    box, seen = cells
    box.run.exact = True

    _check(box)

    for n in range(1, 9):
        assert seen.cells[900 + n][500 + n] == [pytest.approx(1.0), 300.5]
    # it was looked at (and what was seen is kept, so it isn't looked at again)
    assert len(seen.asked) == 8
    assert _entry(box, 3)["refined"][503][0] < 0.5


def test_an_own_still_is_looked_at_again_however_low_the_keyframes_scored(cells):
    box, seen = cells
    box.run.far = True

    _check(box)

    assert {(f, e) for f, e, _ in seen.asked} == {(n, n) for n in range(1, 9)}
    for n in range(1, 9):
        assert seen.cells[900 + n][500 + n] == [pytest.approx(1.0), 299.0]


def test_a_file_ffprobe_cant_open_for_its_second_look_keeps_its_scores_and_the_check_ends(cells):
    box, seen = cells
    _check(box)
    for entry in box.d.cache.values():
        for part in ("near", "refine", "refined"):
            entry.pop(part)
    state.write_cache(state.cache_path(box.d.cfg.verify_file), box.d.cache)
    box.d = box.make()
    box.run.fail_probe = True
    box.run.windows.clear()

    _check(box)

    assert box.run.windows == []
    assert 0.6 < seen.cells[903][503][0] < 0.8 and seen.cells[903][503][1] == 300.5


def test_a_window_that_fails_ends_the_look_at_that_file_and_the_next_file_is_still_tried(cells):
    box, seen = cells
    box.run.blend = {3: 5}
    box.run.fail_windows = True

    _check(box)

    # file 3 owes two cells, looked at in one pass, and the first failure ends it: one window
    assert [name for name, _ in box.run.windows].count("S01E03.mkv") == 1
    assert [name for name, _ in box.run.windows].count("S01E04.mkv") == 1


def test_a_file_whose_keyframes_have_no_time_is_not_looked_around_and_not_owed_again(cells):
    box, seen = cells
    box.run.untimed = True

    _check(box)

    assert box.run.windows == []
    assert set(_entry(box, 3)["refined"]) == {503}
    box.run.decoded.clear()
    _check(box)
    assert box.run.decoded == [] and box.run.windows == []


def test_stills_of_one_file_that_share_a_window_decode_it_once_in_one_pass(cells):
    box, seen = cells
    # file 3 owes its own still and still 5, and both look around the same three keyframes
    box.run.blend = {3: 5}

    _check(box)

    assert seen.calls.count("S01E03.mkv") == 1
    assert sorted(w for name, w in box.run.windows if name == "S01E03.mkv") == [2.0, 297.5, 1297.0]
    assert seen.cells[903][503] == [pytest.approx(1.0), 299.0]


def _owing_rivals(box, monkeypatch, cap, rivals):
    """After a check, file 3's cache entry as if it had never been looked at, with these rival
    stills ({episode id: (keyframe score, three times far from the file's own)}) scoring on it."""
    for entry in box.d.cache.values():
        for part in ("refine", "refined"):
            entry.pop(part, None)
    entry = box.d.cache[903]
    for eid, (score, times) in rivals.items():
        entry["scores"][eid] = [score, times[0]]
        entry["near"][eid] = times
    state.write_cache(state.cache_path(box.d.cfg.verify_file), box.d.cache)
    box.d = box.make()
    monkeypatch.setattr(stills, "REFINE_WINDOWS", cap)
    box.run.windows.clear()


def _windows_of(box, name):
    return {w for n, w in box.run.windows if n == name}


def test_a_file_is_looked_at_in_at_most_the_cap_of_windows_its_own_stills_first(cells, monkeypatch):
    box, seen = cells
    _check(box)
    # a rival that scored better on the keyframes than the file's own still did
    _owing_rivals(box, monkeypatch, 3, {505: (0.9, [2000.0, 3000.0, 4000.0])})

    _check(box)

    # three windows fit: they are the own still's, though the rival scored higher
    assert _windows_of(box, "S01E03.mkv") == {2.0, 297.5, 1297.0}
    assert seen.cells[903][503] == [pytest.approx(1.0), 299.0]
    # the rival is kept as the keyframes scored it, and is not owed again
    assert seen.cells[903][505] == [0.9, 2000.0]
    assert _entry(box, 3)["refined"][505] == [0.9, 0.0]


def test_rivals_past_the_cap_are_passed_over_lowest_keyframe_score_first(cells, monkeypatch):
    box, seen = cells
    _check(box)
    _owing_rivals(box, monkeypatch, 6, {505: (0.8, [2000.0, 3000.0, 4000.0]),
                                        506: (0.5, [5000.0, 6000.0, 7000.0])})

    _check(box)

    assert _windows_of(box, "S01E03.mkv") == {2.0, 297.5, 1297.0, 1997.0, 2997.0, 3997.0}
    assert 506 in _entry(box, 3)["refined"] and _entry(box, 3)["refined"][506] == [0.5, 0.0]


def test_a_file_that_needs_only_its_second_look_is_one_turn(cells):
    box, seen = cells
    _check(box)
    for entry in box.d.cache.values():
        for part in ("near", "refine", "refined"):
            entry.pop(part)
    state.write_cache(state.cache_path(box.d.cfg.verify_file), box.d.cache)
    box.d = box.make()
    box.run.windows.clear()

    # the check's turns: each is one step, and none opens two files for their windows
    _ask(box, "77:1")
    names_per_turn = []
    for _ in range(60):
        before = len(box.run.windows)
        said = box.d.step()
        names_per_turn.append({n for n, _ in box.run.windows[before:]})
        if said == "idle":
            break
    assert all(len(names) <= 1 for names in names_per_turn)
    assert sum(1 for names in names_per_turn if names) == 8


# ── the cache's new parts ────────────────────────────────────────────────────


def test_the_cache_keeps_the_second_look_and_drops_only_what_is_wrong_with_it(tmp_path):
    path = tmp_path / ".verify-cache.json"
    key = "a" * 64
    entry = {"size": 1001, "stills": key, "scores": {501: [0.4, 300.5]}}
    state.write_cache(path, {901: {**entry, "near": {501: [300.5, 5.0]}, "refine": 1,
                                  "refined": {501: [0.99, 299.0]}}})
    got = state.read_cache(path)[901]
    assert got["near"] == {501: [300.5, 5.0]} and got["refine"] == 1
    assert got["refined"] == {501: [0.99, 299.0]}

    state.write_cache(path, {901: {**entry, "near": {501: ["x"]}, "refine": 1,
                                  "refined": {501: [3.0, 299.0]}}})
    got = state.read_cache(path)[901]
    # the scores were worth a decode and stay; the look is what costs one more
    assert got["scores"] == {501: [0.4, 300.5]}
    assert got["near"] == {} and got["refined"] == {}

    state.write_cache(path, {901: {**entry, "near": {501: [float(i) for i in range(11)]}}})
    assert state.read_cache(path)[901]["near"] == {}

    state.write_cache(path, {901: entry})
    got = state.read_cache(path)[901]
    assert got["scores"] == {501: [0.4, 300.5]}
    assert "refine" not in got and "refined" not in got
