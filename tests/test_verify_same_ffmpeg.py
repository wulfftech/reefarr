"""The same video under two numbers, on real clips: made and encoded by ffmpeg, decoded by
stills.decoded (the same ffmpeg command the check runs), hashed and compared by same.py.

A clip is a run of shots, each a picture of soft blobs (made here, as a PGM) that ffmpeg pans
slowly across while it is on. One source is encoded three ways, as three releases might be:
x264 keyed at every cut, x264 at another size keyed every 1.2 s and never at a cut, and MPEG-4
part 2 at a third size. Episodes of one "show" share an opening and credits and are encoded alike.

Skipped where ffmpeg or its x264 encoder isn't installed.
"""

from __future__ import annotations

import functools
import itertools
import math
import random
import shutil
import subprocess

import pytest

from reefarr.verify import same, stills

pytestmark = pytest.mark.skipif(not (shutil.which("ffmpeg") and shutil.which("ffprobe")),
                                reason="needs ffmpeg and ffprobe")

# the picture each shot pans across: 8 px of its 96 while the shot is on
W, H, PAN = 96, 72, 8
WIDE = (96, 54, 9)    # a 16:9 view of it: width, height, top
TALL = (96, 72, 0)    # its whole 4:3 view, whose middle band is WIDE

ENCODES = {
    "cuts": (["-c:v", "libx264", "-preset", "veryfast", "-crf", "18"], "320:180"),
    "every": (["-c:v", "libx264", "-preset", "veryfast", "-crf", "32", "-g", "30",
               "-keyint_min", "30", "-sc_threshold", "0"], "256:144"),
    "mpeg4": (["-c:v", "mpeg4", "-q:v", "10", "-g", "45"], "192:108"),
    "tall": (["-c:v", "libx264", "-preset", "veryfast", "-crf", "18"], "320:240"),
}

OPENING = [(1, 2), (2, 2), (3, 2)]
CREDITS = [(8, 2), (9, 2)]


def story(base: int, shots: int = 20) -> list:
    return [(base + i, 3) for i in range(shots)]


def episode(base: int) -> list:
    return OPENING + story(base) + CREDITS


@pytest.fixture(scope="module")
def encoders():
    listed = subprocess.run(["ffmpeg", "-hide_banner", "-encoders"], capture_output=True,
                            text=True, timeout=60).stdout
    if "libx264" not in listed or " mpeg4 " not in listed:
        pytest.skip("needs ffmpeg's libx264 and mpeg4 encoders")


@pytest.fixture(scope="module")
def make(tmp_path_factory, encoders):
    folder = tmp_path_factory.mktemp("same-clips")
    names = itertools.count()

    def scene(seed: int):
        path = folder / f"s{seed}.pgm"
        if not path.exists():
            rng = random.Random(seed)
            blobs = [(rng.uniform(0, W + PAN), rng.uniform(0, H), rng.uniform(6, 20),
                      rng.choice((-1, 1)) * rng.uniform(0.4, 1.0)) for _ in range(6)]
            px = bytearray()
            for y in range(H):
                for x in range(W + PAN):
                    v = 128 + sum(a * 110 * math.exp(-((x - bx) ** 2 + (y - by) ** 2) / (2 * r * r))
                                  for bx, by, r, a in blobs)
                    px.append(max(0, min(255, int(v))))
            path.write_bytes(b"P5\n%d %d\n255\n" % (W + PAN, H) + bytes(px))
        return path

    @functools.lru_cache(maxsize=None)
    def clip(shots: tuple, how: str) -> dict:
        """The print of `shots` encoded `how`, decoded and hashed as the check does."""
        enc, size = ENCODES[how]
        cw, ch, top = TALL if how == "tall" else WIDE
        command = ["ffmpeg", "-nostdin", "-v", "error", "-y"]
        chains = []
        for k, (seed, length) in enumerate(shots):
            command += ["-loop", "1", "-framerate", "25", "-t", str(length), "-i", str(scene(seed))]
            chains.append(f"[{k}:v]crop={cw}:{ch}:'{PAN}*t/{length}':{top},scale={size},setsar=1,"
                          f"format=yuv420p[v{k}]")
        chains.append("".join(f"[v{k}]" for k in range(len(shots)))
                      + f"concat=n={len(shots)}:v=1:a=0[v]")
        out = folder / f"clip-{next(names)}.mkv"
        command += ["-filter_complex", ";".join(chains), "-map", "[v]", *enc, str(out)]
        subprocess.run(command, check=True, capture_output=True, timeout=300)
        return same.prints(*stills.decoded(str(out)))

    return lambda shots, how: clip(tuple(shots), how)


def _found(prints: dict) -> set:
    return {(p["a"], p["b"]) for p in same.compare(prints)}


def test_three_encodes_of_one_source_are_each_the_same_video_as_the_others(make):
    prints = {1: make(episode(100), "cuts"), 2: make(episode(100), "every"),
              3: make(episode(100), "mpeg4")}
    assert _found(prints) == {(1, 2), (1, 3), (2, 3)}
    # the encodes keyed their pictures differently: this is not one file three times
    times = [[f[0] for f in p["frames"]] for p in prints.values()]
    assert times[0] != times[1] and times[0] != times[2]


def test_two_episodes_that_share_an_opening_and_credits_are_not(make):
    assert same.compare({1: make(episode(100), "cuts"), 2: make(episode(200), "cuts")}) == []


def test_in_a_season_only_the_two_releases_of_one_episode_are_the_same_video(make):
    prints = {fid: make(episode(100 * fid), "cuts") for fid in range(1, 5)}
    prints[5] = make(episode(200), "every")
    assert _found(prints) == {(2, 5)}


def test_a_two_story_file_holds_another_release_of_its_second_half(make):
    double = OPENING + story(100) + story(200) + CREDITS
    prints = {1: make(double, "cuts"), 2: make(episode(200), "every")}
    (pair,) = same.compare(prints)
    assert pair["share"] >= same.SHARE
    assert pair["a_at"][1] - pair["a_at"][0] > 50


def test_a_4_3_release_and_a_16_9_remaster_cut_from_it_are_the_same_video(make):
    prints = {1: make(episode(100), "tall"), 2: make(episode(100), "every"), 3: make(episode(200), "tall")}
    assert _found(prints) == {(1, 2)}
