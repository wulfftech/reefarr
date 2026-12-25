"""The same video under two numbers (reefarr/verify/same.py), on synthetic keyframes.

A "source" is a list of shots, each a picture of soft blobs that pans slowly while it is on. An
"encode" of it is the keyframes an encoder would keep, decoded to the grey pictures stills.decoded
gives: one at every cut and one every so many seconds, or one every so many seconds and none at
the cuts, each with its own brightness, contrast and noise. So two encodes of one source share
the pictures at the cuts at most, and the rest are near pictures from the same shot.

No ffmpeg here: tests/test_verify_same_ffmpeg.py makes real clips and decodes them for real.
"""

from __future__ import annotations

import functools
import math
import random

import pytest

from reefarr.verify import same
from reefarr.verify.stills import DECODE

PAN = 8


def _scene(seed: int, w: int, h: int) -> list:
    rng = random.Random(seed)
    blobs = [(rng.uniform(0, w), rng.uniform(0, h), rng.uniform(4, 12),
              rng.choice((-1, 1)) * rng.uniform(0.4, 1.0)) for _ in range(6)]
    return [[128 + sum(a * 110 * math.exp(-((x - bx) ** 2 + (y - by) ** 2) / (2 * r * r))
                       for bx, by, r, a in blobs) for x in range(w)] for y in range(h)]


@functools.lru_cache(maxsize=None)
def _full(seed: int) -> list:
    w, h = DECODE["43"]
    return _scene(seed, w + PAN, h)


def _base(seed: int, shape: str) -> list:
    """A shot's picture, wider than it is shown by PAN. A 16:9 one is the 4:3 one's middle band,
    its rows as they are, which is what a remaster cropped to 16:9 shows; at DECODE's sizes the
    band of a 4:3 picture is exactly as tall as a 16:9 picture."""
    full = _full(seed)
    if shape == "43":
        return full
    w, h = DECODE["43"]
    band = round(w * 9 / 16)
    top = (h - band) // 2
    return full[top:top + band]


def _picture(seed, shape, pan, gain, lift, noise, rng) -> bytes:
    w, _ = DECODE[shape]
    base = _base(seed, shape)
    out = bytearray()
    for row in base:
        for x in range(w):
            value = row[x + pan] * gain + lift + (rng.uniform(-noise, noise) if noise else 0.0)
            out.append(max(0, min(255, int(value))))
    return bytes(out)


def encode(shots, *, cuts=True, every=10.0, gain=1.0, lift=0.0, noise=0.0, shape="16", seed=0):
    """(shape, [(seconds, grey bytes)]): the keyframes of one encode of `shots` ([(scene seed,
    seconds)], or (scene seed, seconds, how far it pans) for a shot that pans less than PAN): one
    at each cut when `cuts`, and one every `every` seconds."""
    rng = random.Random(seed)
    starts, at = [], 0.0
    for shot in shots:
        scene, length = shot[:2]
        starts.append((at, scene, length, shot[2] if len(shot) > 2 else PAN))
        at += length
    end = at
    times = set()
    if cuts:
        times |= {round(start[0], 3) for start in starts}
    t = 0.0
    while t < end:
        times.add(round(t, 3))
        t += every
    frames = []
    for t in sorted(times):
        start, scene, length, moves = max((s for s in starts if s[0] <= t + 1e-9),
                                          key=lambda s: s[0])
        pan = min(moves, round(moves * (t - start) / length))
        frames.append((t, _picture(scene, shape, pan, gain, lift, noise, rng)))
    return shape, frames


def printed(shots, **how) -> dict:
    return same.prints(*encode(shots, **how))


OPENING = [(1, 2.0), (2, 2.0), (3, 2.0)]
CREDITS = [(8, 2.0), (9, 2.0)]


def episode(base: int, shots: int = 20, length: float = 3.0) -> list:
    return OPENING + [(base + i, length) for i in range(shots)] + CREDITS


# what one release and another make of the same source: an encoder that keys at every cut, and
# one with a fixed interval and none at the cuts, darker, flatter and noisier
FIRST = {"cuts": True, "every": 10.0}
OTHER = {"cuts": False, "every": 1.3, "gain": 0.8, "lift": 20.0, "noise": 6.0, "seed": 7}


def _found(prints: dict) -> set:
    return {(p["a"], p["b"]) for p in same.compare(prints)}


# ── a picture as a hash ──────────────────────────────────────────────────────


def test_brightness_contrast_and_noise_barely_move_a_hash_and_another_picture_is_far():
    plain = _picture(101, "16", 0, 1.0, 0.0, 0.0, random.Random(1))
    dimmed = _picture(101, "16", 0, 0.8, 20.0, 6.0, random.Random(2))
    other = _picture(102, "16", 0, 1.0, 0.0, 0.0, random.Random(3))
    h, d, o = (same.picture_hash(p, "16") for p in (plain, dimmed, other))
    assert (h ^ d).bit_count() <= 4
    assert (h ^ o).bit_count() > same.NEAR


def test_a_picture_all_one_grey_has_no_hash_and_is_left_out_of_a_print():
    w, h = DECODE["16"]
    black = bytes(w * h)
    fade = bytes([40 + (x % 3) for _ in range(h) for x in range(w)])
    real = _picture(101, "16", 0, 1.0, 0.0, 0.0, random.Random(1))
    assert same.picture_hash(black, "16") is None
    assert same.picture_hash(fade, "16") is None
    got = same.prints("16", [(0.0, black), (1.5, real), (3.0, fade)])
    assert [f[0] for f in got["frames"]] == [1.5]


def test_a_4_3_picture_is_hashed_by_its_middle_band_which_is_the_16_9_picture():
    wide = _picture(101, "16", 0, 1.0, 0.0, 0.0, random.Random(1))
    tall = _picture(101, "43", 0, 1.0, 0.0, 0.0, random.Random(1))
    other = _picture(102, "43", 0, 1.0, 0.0, 0.0, random.Random(1))
    assert same.picture_hash(tall, "43") == same.picture_hash(wide, "16") is not None
    assert same.picture_hash(other, "43") != same.picture_hash(tall, "43")


# ── two files ────────────────────────────────────────────────────────────────


def test_two_encodes_of_one_source_are_the_same_video():
    prints = {1: printed(episode(100), **FIRST), 2: printed(episode(100), **OTHER)}
    (pair,) = same.compare(prints)
    assert (pair["a"], pair["b"]) == (1, 2)
    assert pair["share"] >= same.SHARE
    # the run starts at the opening in both and ends in the credits
    assert pair["a_at"][0] == 0.0 and pair["a_at"][1] >= 66.0
    assert pair["b_at"][0] == 0.0 and pair["b_at"][1] >= 66.0


def test_two_episodes_that_share_an_opening_and_credits_are_not():
    prints = {1: printed(episode(100), **FIRST), 2: printed(episode(200), **FIRST)}
    assert same.compare(prints) == []


def test_the_same_shots_in_another_order_are_not_the_same_video():
    """Every shot of one episode, shown in the other order: each picture has its near one in the
    other file, as a set two episodes share has, but not in the order shown."""
    body = [(100 + i, 3.0) for i in range(20)]
    prints = {1: printed(OPENING + body + CREDITS, **FIRST),
              2: printed(OPENING + body[::-1] + CREDITS, **FIRST)}
    assert same.compare(prints) == []
    # nearly every picture of the one has a near one in the other: it is the order that says no
    wide = {fid: [f[1] for f in p["frames"]] for fid, p in prints.items()}
    near = [min((h ^ o).bit_count() for o in wide[1]) <= same.NEAR for h in wide[2]]
    assert sum(near) >= 0.8 * len(near)


def test_the_same_shots_in_order_at_other_distances_are_not_the_same_video(monkeypatch):
    """Every shot of one episode, in its order, with three other shots between each two: each
    picture has its near one in the other file and in order, but four times as far on there."""
    spread = []
    for i in range(20):
        spread += [(100 + i, 3.0), (500 + i, 3.0), (600 + i, 3.0), (700 + i, 3.0)]
    prints = {1: printed(episode(100), **FIRST), 2: printed(OPENING + spread + CREDITS, **FIRST)}
    assert same.compare(prints) == []
    # the run is there, in order, through the whole of the other file; what covers is only the
    # opening and the credits, whose pictures are as far apart in both
    monkeypatch.setattr(same, "SHARE", 0.0)
    (pair,) = same.compare(prints)
    assert pair["share"] < 0.4 and pair["b_at"][1] - pair["b_at"][0] > 200


def test_a_release_that_runs_4_percent_fast_is_still_the_same_video():
    """A 25 fps release of a 23.976 fps one: every shot a little shorter."""
    fast = [(scene, round(length * 0.96, 3)) for scene, length in episode(100)]
    prints = {1: printed(episode(100), **FIRST), 2: printed(fast, **OTHER)}
    assert _found(prints) == {(1, 2)}


def test_a_two_story_file_holds_a_file_of_one_of_its_halves():
    double = OPENING + [(100 + i, 3.0) for i in range(20)] + [(200 + i, 3.0) for i in range(20)] + CREDITS
    prints = {1: printed(double, **FIRST), 2: printed(episode(200), **OTHER)}
    (pair,) = same.compare(prints)
    assert pair["share"] >= same.SHARE
    # in the two-story file it runs through its second half
    assert pair["a_at"][1] - pair["a_at"][0] > 60.0 and pair["a_at"][1] >= 126.0


def test_a_4_3_file_and_a_16_9_one_are_compared_by_the_band_both_show():
    prints = {1: printed(episode(100), **FIRST, shape="43"),
              2: printed(episode(100), **OTHER, shape="16")}
    assert _found(prints) == {(1, 2)}


def test_two_4_3_files_of_one_source_are_the_same_video_and_of_two_are_not():
    prints = {1: printed(episode(100), **FIRST, shape="43"),
              2: printed(episode(100), **OTHER, shape="43"),
              3: printed(episode(200), **FIRST, shape="43")}
    assert _found(prints) == {(1, 2)}


def test_a_long_shot_that_holds_still_is_one_picture_however_often_it_is_keyed():
    """A set two episodes share, shot from one place: in one, forty seconds that hold still,
    keyed every 1.3 s; in the other, three seconds keyed once. Every picture of the long shot is
    near that one picture, but one picture is all the other file has to give."""
    first = OPENING + [(100, 40.0, 0)] + CREDITS
    second = OPENING + [(100, 3.0, 0)] + [(200 + i, 3.0) for i in range(12)] + CREDITS
    prints = {1: printed(first, **OTHER), 2: printed(second, **FIRST)}
    assert same.compare(prints) == []


def test_a_run_of_fewer_pictures_than_least_is_not_the_same_video_however_much_it_covers():
    """Eight shots: one release keyed at the cuts has ten pictures, too few to ask about; the
    other, keyed every 1.3 s, has nineteen, and the run through them has the ten at most, which
    cover nearly all nineteen between them."""
    shots = [(100 + i, 3.0) for i in range(8)]
    prints = {1: printed(shots, **FIRST), 2: printed(shots, **OTHER)}
    assert len(prints[1]["frames"]) < same.LEAST <= len(prints[2]["frames"])
    assert same.compare(prints) == []


def test_a_file_of_fewer_pictures_than_least_is_not_said_to_be_anything():
    whole = printed(episode(100), **FIRST)
    short = {"shape": "16", "frames": whole["frames"][:same.LEAST - 1]}
    assert same.compare({1: short, 2: dict(short)}) == []
    longer = {"shape": "16", "frames": whole["frames"][:same.LEAST]}
    assert _found({1: longer, 2: dict(longer)}) == {(1, 2)}


def test_files_whose_pictures_are_all_one_grey_are_left_out():
    w, h = DECODE["16"]
    black = [(float(t), bytes(w * h)) for t in range(40)]
    assert same.compare({1: same.prints("16", black), 2: same.prints("16", black)}) == []


# ── a season ─────────────────────────────────────────────────────────────────


def test_in_a_season_only_the_two_encodes_of_one_episode_are_the_same_video():
    prints = {fid: printed(episode(100 * fid), **FIRST) for fid in range(1, 6)}
    prints[6] = printed(episode(300), **OTHER)
    assert _found(prints) == {(3, 6)}


def test_three_releases_of_one_episode_in_a_season_are_each_the_others():
    """What a picture shares with a third release is not the show's: only the files other than
    the two compared, and not each other, say what the show is."""
    prints = {1: printed(episode(100), **FIRST), 2: printed(episode(100), **OTHER),
              3: printed(episode(100), **FIRST, gain=1.1, noise=3.0, seed=3)}
    prints.update({fid: printed(episode(100 * fid), **FIRST) for fid in (4, 5, 6)})
    assert _found(prints) == {(1, 2), (1, 3), (2, 3)}


def test_four_releases_of_one_episode_in_a_season_of_ten_are_each_the_others():
    """What the four share is in three of the season's other eight files, under half of them:
    it is the episode's and not the show's."""
    hows = [FIRST, OTHER, {**FIRST, "gain": 1.1, "noise": 3.0, "seed": 3},
            {**OTHER, "every": 2.1, "seed": 4}]
    prints = {fid: printed(episode(100), **how) for fid, how in enumerate(hows, 1)}
    prints.update({fid: printed(episode(100 * fid), **FIRST) for fid in range(5, 11)})
    assert _found(prints) == {(a, b) for a in range(1, 5) for b in range(a + 1, 5)}


def test_a_season_of_short_episodes_with_a_long_opening_is_not_one_video_five_times():
    """Sixteen shots of opening and ten of credits around fourteen of story: what any two files
    share is most of each, in order, and only the season's other files show that it is the
    show's and not the story's."""
    opening = [(1 + i, 2.0) for i in range(16)]
    credits = [(40 + i, 2.0) for i in range(10)]
    prints = {fid: printed(opening + [(100 * fid + i, 3.0) for i in range(14)] + credits, **FIRST)
              for fid in range(1, 6)}
    assert same.compare(prints) == []
    # two of them alone, with no season to say what is the show's, are said to be one video
    assert _found({1: prints[1], 2: prints[2]}) == {(1, 2)}


def test_in_a_season_a_two_story_file_still_holds_its_half_past_the_opening_left_out():
    double = OPENING + [(100 + i, 3.0) for i in range(20)] + [(200 + i, 3.0) for i in range(20)] + CREDITS
    prints = {1: printed(double, **FIRST), 2: printed(episode(200), **OTHER),
              3: printed(episode(300), **FIRST), 4: printed(episode(400), **FIRST),
              5: printed(episode(500), **FIRST)}
    (pair,) = same.compare(prints)
    assert (pair["a"], pair["b"]) == (1, 2)
    # the opening and the credits are the season's, so the run is the story alone
    assert pair["b_at"][0] >= 6.0 and pair["b_at"][1] <= 66.0


def test_a_season_too_big_for_every_picture_is_asked_about_an_even_spread(monkeypatch):
    prints = {1: printed(episode(100), **FIRST), 2: printed(episode(100), **OTHER),
              3: printed(episode(200), **FIRST)}
    total = sum(len(p["frames"]) for p in prints.values())
    # 25 pictures of each file asked about, each against every picture of the other files
    monkeypatch.setattr(same, "BUDGET", 3 * total * 25)
    (pair,) = same.compare(prints)
    assert (pair["a"], pair["b"]) == (1, 2)
    # an even spread of each, so the run still reaches the credits in both
    assert pair["a_at"][1] >= 66.0 and pair["b_at"][1] >= 60.0
    # and a season so big that a file is asked about fewer than LEAST finds nothing
    monkeypatch.setattr(same, "BUDGET", 3 * total * (same.LEAST - 1))
    assert same.compare(prints) == []


def test_one_file_alone_or_none_is_nothing_to_compare():
    assert same.compare({}) == []
    assert same.compare({1: printed(episode(100), **FIRST)}) == []


# ── the run in order ─────────────────────────────────────────────────────────


@pytest.mark.parametrize("t0, t1, u0, u1, held", [
    (0.0, 20.0, 100.0, 120.0, True),
    (0.0, 20.5, 100.0, 120.5, False),   # further apart than GAP, however alike
    (0.0, 10.0, 0.0, 12.0, True),
    (0.0, 10.0, 0.0, 12.5, False),      # further on there than SLACK allows
    (0.0, 10.0, 0.0, 7.9, False),
    (None, 10.0, 0.0, 10.0, False),     # no time, nothing held
    (0.0, 10.0, 0.0, None, False),
])
def test_two_pictures_of_the_run_hold_together_close_and_as_far_apart_in_both(t0, t1, u0, u1, held):
    assert same._held(t0, t1, u0, u1) is held


def test_the_run_covers_between_its_pictures_only_where_they_hold_together():
    """An opening and credits as the run, and between them a story as long in both files: more
    than GAP between the two, so the story is not covered. Closer together, it is."""
    times = [0.0, 2.0, 4.0] + [6.0 + 3 * i for i in range(20)] + [66.0, 68.0]
    run = [(0, 0), (1, 1), (2, 2), (23, 23), (24, 24)]
    assert same._covered(times, list(range(25)), run, times) == 5
    close = [0.0, 2.0, 4.0] + [4.0 + 0.5 * i for i in range(1, 21)] + [15.0, 17.0]
    assert same._covered(close, list(range(25)), run, close) == 25
    # a picture of the run held to neither neighbour covers nothing, itself included
    alone = [(0, 0), (12, 3), (24, 24)]
    assert same._covered(times, list(range(25)), alone, times) == 0


@pytest.mark.parametrize("pairs, longest", [
    ([], 0),
    ([(0, 5)], 1),
    ([(0, 1), (1, 2), (2, 3)], 3),
    ([(0, 3), (1, 2), (2, 1)], 1),
    ([(0, 1), (1, 9), (2, 2), (3, 3), (4, 3), (5, 4)], 4),
    ([(0, 2), (1, 2), (2, 2)], 1),
])
def test_the_run_is_the_longest_whose_places_in_the_other_file_increase(pairs, longest):
    run = same._increasing(pairs)
    assert len(run) == longest
    assert all(a[0] < b[0] and a[1] < b[1] for a, b in zip(run, run[1:]))
    assert all(p in pairs for p in run)


# ── a print as it is kept ────────────────────────────────────────────────────


def test_a_print_is_kept_and_read_back_as_it_was():
    got = printed(episode(100), **FIRST, shape="43")
    assert same.from_json(same.to_json(got)) == got
    assert len(got["frames"]) == len(encode(episode(100), **FIRST, shape="43")[1])


H = 0xff00ff00ff00ff


@pytest.mark.parametrize("raw", [
    None, [], {}, {"frames": {}}, {"frames": "x"},
    {"frames": [[0.0]]}, {"frames": [[0.0, H, H]]}, {"frames": ["x"]},
    {"frames": [[0.0, "00ff00ff00ff00ff"]]},
    {"frames": [[0.0, 2 ** 63]]},
    {"frames": [[0.0, -1]]},
    {"frames": [[0.0, 255.0]]},
    {"frames": [[0.0, True]]},
    {"frames": [[0.0, None]]},
    {"frames": [[-1.0, H]]},
    {"frames": [[True, H]]},
    {"frames": [["0", H]]},
    {"frames": [[0.0, H]] * (same.FRAMES_KEPT + 1)},
])
def test_a_kept_print_with_anything_wrong_in_it_is_none(raw):
    assert same.from_json(raw) is None


def test_a_kept_print_may_have_no_time_for_a_picture():
    raw = {"frames": [[None, H], [2, same.HASH_MAX]]}
    assert same.from_json(raw)["frames"] == [(None, H), (2.0, same.HASH_MAX)]


def test_a_hash_is_never_past_an_int64():
    white = bytes([255] * 32 + [0] * 32) * 36
    h = same.picture_hash(white, "16")
    assert h is not None and h <= same.HASH_MAX < 2 ** 63
