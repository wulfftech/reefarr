"""The same video under two numbers: two files of one season whose pictures match, in order,
outside the opening and the credits.

A season can hold one episode twice, filed as two: a download named for 5x12 that is 5x04 again,
or a two-story file whose second half is also a file of its own. TVDB's still finds that only
where the episode has a still and the still is in the picture as framed. This needs no reference
at all: the season's files are compared with each other.

- **What a picture is.** Each keyframe the stills already decode (stills.decoded) is shrunk to
  9x8 grey values, and each of its bits says whether a value is darker than the one to its right
  (a difference hash): 63 of the 64 comparisons, so that a hash is an int that fits in 63 bits,
  as every value a state file's reader hands on does (statefile). Brightness, contrast, size and
  the encoder's noise barely move it: the same picture in two encodes is a few bits apart, two
  unrelated pictures about 32. A 16:9 picture is hashed whole and a 4:3 one by its middle 16:9
  band, as stills.views frames it, so a 4:3 release and a 16:9 remaster cut from it are compared
  by what both show; what a 4:3 picture has above and below the band is two of the hash's eight
  rows, too little to tell two 4:3 files apart by. A picture whose values span less than FLAT
  grey levels (black, a fade, a title card on one colour) says nothing and has no hash.
- **Two pictures are one** when their hashes are NEAR bits apart or less.
- **What the season shares is left out.** The opening, the credits, a stock shot of the building:
  a picture of one file with a near one in at least half of the season's other files (and in at
  least COMMON_LEAST of them) is the show's and not the episode's, and is left out of comparing
  that file with any other. Files other than the two being compared decide it, so a season of two
  or three files has nothing left out.
- **In order.** Two episodes of a sitcom share sets, and a set shot from the same place is two
  near pictures with different people in it. Those land anywhere in the other file; the same
  video's land in the order they were shown. So what counts is the longest run of one file's
  pictures whose near pictures in the other come in the same order (a longest increasing
  subsequence), not how many have one.
- **Held together.** Two pictures of the run hold together when they are at most GAP seconds
  apart in one file and as far apart in the other, within SLACK seconds.
  The same video's run is pictures a few seconds apart all the way through, the same distance
  apart in both. Two episodes' run is the opening, the credits and a few near pictures that
  happen to be in order, minutes apart or at odd distances.
- **Covered.** A picture of the run that holds together with the one before or after it covers
  itself, and the pictures between two that hold together are covered too: an encoder keyed at
  a fixed interval has pictures in the middle of a shot that one keyed at the cuts has nothing
  near, and the run either side says where in the other file they are.
- **The same video** when the run covers SHARE or more of the pictures left in one of the two
  files, and has LEAST pictures at the least. Either way round, whichever covers more: one file
  may be a two-story file holding the other as one of its halves.

Two encodes of one source don't put their keyframes on the same frames: an encoder puts one at
each cut and then one every few seconds, at its own interval. The pictures at the cuts are the
same pictures; one between them is nearest one of the other's from the same shot, which in a
shot that holds still is a few bits away, and in one that moves may be more than NEAR.

The thresholds were set on synthetic clips, not on the library (tests/test_verify_same.py, and
tests/test_verify_same_ffmpeg.py with clips ffmpeg makes and encodes): two encodes of one
source, two episodes that share an opening and credits, a season of them, shots reused out of
order, a two-story file and one of its halves, a 4:3 release and a 16:9 one cut from it. On the
ffmpeg clips, the same video was covered 0.97 to 1.0 (0.97 for a two-story file against another
release of its second half), and two episodes sharing an opening and credits 0.19 to 0.36 in a
season of two, where nothing can be left out as the show's, and 0.0 in a season of five.

Every file is compared with every other one, picture by picture. A season of 22 half-hour files
is about 25 million comparisons, about a second. A bigger season is compared on an even spread of
each file's pictures against all of the other's, so it stays within BUDGET comparisons; a season
so big that a file is asked about fewer than LEAST pictures finds nothing.
"""

from __future__ import annotations

import bisect
import math

from .. import statefile
from .stills import DECODE, shrink

# a 9x8 difference hash: 8 bits a row, each "darker than the next one to its right"
HASH_W, HASH_H = 9, 8
# a picture whose 9x8 values span less than this many grey levels of 255 has no hash
FLAT = 8
# two hashes this many bits apart or fewer, of 63, are one picture. On the ffmpeg clips, 10 let
# two episodes of a season of two cover 0.64 of each other; 8 kept them to 0.36, and 6 lost a
# little of the same video
NEAR = 8
# a picture with a near one in at least this share of the season's other files, and in at
# least COMMON_LEAST of them, is the show's (the opening, the credits, a stock shot)
COMMON = 0.5
COMMON_LEAST = 2
# the share of one file's pictures the run in order must cover, and how many pictures the run
# must have at the least
SHARE = 0.6
LEAST = 12
# two pictures of the run hold together at most GAP seconds apart, when they are as far apart in
# the other file within SLACK seconds. GAP is past x264's longest default interval between
# keyframes (250 frames, about ten seconds), so a long shot that holds still keeps the run
# together. SLACK is where in a shot an encoder put its keyframe; a 25 fps release of a 23.976 fps
# one runs 4% fast, which over GAP is under a second more
GAP = 20.0
SLACK = 2.0
# comparisons of two hashes in one season, at most: about 20 s of pure Python on a desktop CPU.
# A season of 22 files of 230 keyframes each is 24 million, about a second
BUDGET = 400_000_000
# a stored print has at most this many pictures (stills.MAX_FRAMES), each at most this many
# seconds into its file
FRAMES_KEPT = 1500
TIME_MAX = 10 ** 6

# the last comparison of the 64 is left out, so a hash is never past an int64
BITS = HASH_H * (HASH_W - 1) - 1
HASH_MAX = 2 ** BITS - 1


# ── a file's pictures as hashes ──────────────────────────────────────────────


def dhash(px, w: int, x0: int, y0: int, cw: int, ch: int) -> int | None:
    """The cw x ch region at (x0, y0) of a w-wide grey picture as a difference hash of BITS bits,
    or None for one that is all one grey (FLAT)."""
    cells = shrink(px, w, x0, y0, cw, ch, HASH_W, HASH_H)
    if max(cells) - min(cells) < FLAT:
        return None
    bits = 0
    for row in range(HASH_H):
        line = cells[row * HASH_W:(row + 1) * HASH_W]
        for col in range(HASH_W - 1):
            bits = (bits << 1) | (line[col] < line[col + 1])
    return bits >> 1


def picture_hash(px, shape: str) -> int | None:
    """The hash of one picture decoded at DECODE[shape]: of a 16:9 picture whole, and of a 4:3
    one's middle 16:9 band."""
    w, h = DECODE[shape]
    if shape == "16":
        return dhash(px, w, 0, 0, w, h)
    band = round(w * 9 / 16)
    return dhash(px, w, 0, (h - band) // 2, w, band)


def prints(shape: str, frames: list) -> dict:
    """{frames: [(seconds or None, hash)]} for a file's decoded keyframes ([(seconds, grey
    bytes)] at DECODE[shape], stills.decoded), in the order shown. A picture with no hash is left
    out."""
    out = []
    for at, px in frames[:FRAMES_KEPT]:
        h = picture_hash(px, shape)
        if h is not None:
            out.append((at, h))
    return {"frames": out}


def to_json(printed: dict) -> dict:
    """A print as it is stored: [seconds, hash] a picture."""
    return {"frames": [[at, h] for at, h in printed["frames"]]}


def from_json(raw) -> dict | None:
    """A stored print, or None for anything that isn't one: it is a cache, so a print with
    anything wrong in it costs one more decode and nothing else."""
    frames = raw.get("frames") if isinstance(raw, dict) else None
    if not isinstance(frames, list) or len(frames) > FRAMES_KEPT:
        return None
    out = []
    for item in frames:
        if not isinstance(item, list) or len(item) != 2:
            return None
        at, h = item
        if at is not None and statefile.number(at, 0, TIME_MAX) is None:
            return None
        if statefile.whole(h, 0, HASH_MAX) is None:
            return None
        out.append((None if at is None else float(at), h))
    return {"frames": out}


# ── a season's files against each other ──────────────────────────────────────


def _increasing(pairs: list) -> list:
    """The longest run of (i, j) pairs, i increasing as given, whose j strictly increase too."""
    tails: list = []      # the j ending the best run of each length
    ends: list = []       # the index into pairs of that run's last pair
    back = [-1] * len(pairs)
    for k, (_, j) in enumerate(pairs):
        n = bisect.bisect_left(tails, j)
        if n == len(tails):
            tails.append(j)
            ends.append(k)
        else:
            tails[n] = j
            ends[n] = k
        back[k] = ends[n - 1] if n else -1
    run, k = [], ends[-1] if ends else -1
    while k != -1:
        run.append(pairs[k])
        k = back[k]
    return run[::-1]


def _held(t0, t1, u0, u1) -> bool:
    """Whether two pictures of the run, at t0 and t1 in this file and u0 and u1 in the other,
    hold together: at most GAP seconds apart here, and as far apart there within SLACK."""
    if None in (t0, t1, u0, u1):
        return False
    gap = t1 - t0
    return gap <= GAP and abs((u1 - u0) - gap) <= SLACK


def _covered(times: list, kept: list, run: list, other: list) -> int:
    """How many of the `kept` pictures (indexes into `times`, this file's seconds, in order) the
    run ([(q, j)], j an index into `other`, the other file's seconds) covers: each of its pictures
    that holds together with the one before or after it (_held), and each picture between two
    that do. A picture of the run on its own, held to neither neighbour, is a near picture that
    happens to be in order, and covers nothing, itself included."""
    anchors = [q for q, _ in run]
    held = [_held(times[q0], times[q1], other[j0], other[j1])
            for (q0, j0), (q1, j1) in zip(run, run[1:])]
    covered = 0
    for q in kept:
        n = bisect.bisect_left(anchors, q)
        if n < len(anchors) and anchors[n] == q:
            covered += (n > 0 and held[n - 1]) or (n < len(held) and held[n])
        elif 0 < n < len(anchors) and held[n - 1]:
            covered += 1
    return covered


def _spread(count: int, most: int) -> list:
    """Which of `count` pictures to ask about: all of them, or an even spread of `most`."""
    if count <= most:
        return list(range(count))
    return sorted({round(i * (count - 1) / (most - 1)) for i in range(most)}) if most > 1 else [0]


def compare(printed: dict) -> list:
    """The pairs of a season's files that are the same video: [{a, b, share, a_at, b_at}] for
    {file id: print}, a before b by id. `share` is how much of one file's pictures left the run
    covers, in whichever file it covers more of; `a_at` and `b_at` are the seconds, in each
    file, of the run's first and last picture (None where ffmpeg gave no time)."""
    seqs = {fid: list(p["frames"]) for fid, p in printed.items() if p["frames"]}
    files = sorted(seqs)
    if len(files) < 2:
        return []
    total = sum(len(s) for s in seqs.values())
    most = max(1, BUDGET // (len(files) * total))
    asked = {fid: _spread(len(seqs[fid]), most) for fid in files}
    others = len(files) - 2
    common_at = max(COMMON_LEAST, math.ceil(COMMON * others)) if others >= COMMON_LEAST else None

    # for each picture asked about, the files it has a near picture in, and where in each
    near: dict = {fid: [set() for _ in asked[fid]] for fid in files}
    nearest: dict = {fid: {} for fid in files}
    for a in files:
        mine = seqs[a]
        for b in files:
            if b == a:
                continue
            theirs = [h for _, h in seqs[b]]
            found = nearest[a].setdefault(b, {})
            for q, i in enumerate(asked[a]):
                apart = list(map(int.bit_count, map(mine[i][1].__xor__, theirs)))
                least = min(apart)
                if least <= NEAR:
                    near[a][q].add(b)
                    found[q] = apart.index(least)

    out = []
    for x, a in enumerate(files):
        for b in files[x + 1:]:
            best = None
            for mine, theirs in ((a, b), (b, a)):
                kept = [q for q in range(len(asked[mine]))
                        if common_at is None or len(near[mine][q] - {theirs}) < common_at]
                if len(kept) < LEAST:
                    continue
                found = nearest[mine][theirs]
                run = _increasing([(q, found[q]) for q in kept if q in found])
                times = [seqs[mine][i][0] for i in asked[mine]]
                share = _covered(times, kept, run, [t for t, _ in seqs[theirs]]) / len(kept)
                if run and len(run) >= LEAST and share >= SHARE \
                        and (best is None or share > best[0]):
                    best = (share, mine, theirs, run)
            if best is None:
                continue
            share, mine, theirs, run = best
            at = {mine: (seqs[mine][asked[mine][run[0][0]]][0],
                         seqs[mine][asked[mine][run[-1][0]]][0]),
                  theirs: (seqs[theirs][run[0][1]][0], seqs[theirs][run[-1][1]][0])}
            out.append({"a": a, "b": b, "share": round(share, 3), "a_at": at[a], "b_at": at[b]})
    return out
