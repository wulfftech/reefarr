"""Where a file is cut, worked out from its measurement by the series' rule.

Pure functions of a measurement (measure.py), the series' SplitRule and the lead allowed, so the
page can show what a rule would do the moment it's changed, and the process carries out exactly
what the page showed.

A **moment** is a black at least `min_black` long that overlaps a silence (or any black that long,
for a series whose music carries straight over its joins: `needs_silence: false`). The rules:

  middle    the moment nearest k·D/n, inside the join's window
  two_cuts  the moment nearest `at` (within AT_WITHIN), then the first moment that starts
            gap_min to gap_max after it ends: the stretch between them (Arthur's "A Word From Us
            Kids") goes with the first episode, the second, or neither
  fixed     at `at` (k·D/n without one), on a keyframe within FIXED_WITHIN of it, no moment
            needed: The Loud House goes from one story's last shot to the next one's title card
            with no black between, and its encoder puts a keyframe on that cut

For a file of more than two episodes, `at` is the first join's, and join k's is at + (k-1)·D/n.

**Where a piece starts.** A stream copy has to start a piece on a keyframe. It may end anywhere, so
piece k ends in the middle of the moment's black, where whatever loses its reference is black
anyway. Piece k+1 starts on:

1. the last keyframe inside the black. The last, because the detector counts any picture darker
   than 10% as black, so the start of a "black" can be the earlier episode fading out: on the
   trial file (Hey Arnold! 5x18-19, 2026-11-06), the first keyframe in its black opened piece 2
   on "Beaned" still fading, and the last on "Old Iron Man" fading in;
2. else the last keyframe before the black, at most `lead` seconds before it. The piece then opens
   with that much of the end of the episode before, which the page says;
3. else the file isn't proposed.

"Inside" allows KEY_SLACK either side of the black: a keyframe a frame after it is the next
episode's first frame, and the measurement's two clocks can sit a frame apart (an mkv's video is
started behind AAC's encoder delay, 23 ms).

two_cuts with its stretch on the first episode, or dropped, is the one exception to the lead.
Piece 2 starts at the second moment, and may start on any keyframe after the first moment ends:
it opens with the end of the stretch, never with the first episode's story. That is what makes
Arthur splittable without re-encoding. Its keyframes are exactly 10.43 s apart, so only 10 of
its 237 files have one inside the black, and 188 more open with the last 5.7 s (median) of the
stretch.

**A smart cut** (split.smart_cut, off by default) takes the place of 3 for middle and two_cuts:
piece k+1 starts in the middle of the black, where piece k ends, and is re-encoded from there to
the next keyframe (smart.py, smartcut.py, smartavi.py). Only where smart.py says the file's video can be
matched, and only to a keyframe at most smart.MAX_SECONDS on. A file measured before smart cuts
has nothing to say whether its video can be matched, and is measured again (Proposal.remeasure).
fixed has no black to start a piece in, so its files are left out as before.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import asdict, dataclass, field

from . import smart

# a keyframe this close outside a black counts as inside it: about a frame
KEY_SLACK = 0.05
# two_cuts' first moment is looked for this close to `at`
AT_WITHIN = 8.0
# fixed's keyframe has to be this close to `at` to be a clean cut
FIXED_WITHIN = 0.5


@dataclass
class Cut:
    k: int
    # piece k ends here and piece k+1 starts here, on a keyframe (seconds, file time)
    end: float
    start: float
    # clean: piece k+1 opens in the black (or on its own first frame). lead: it opens with
    # `opens` seconds of the episode before. stretch: with `opens` seconds of the stretch.
    # smart: it opens in the black, at `start`, which isn't a keyframe, and its first `opens`
    # seconds, to the next keyframe, are re-encoded
    kind: str
    opens: float = 0.0
    # the black cut in, and two_cuts' stretch: [start, end] each, or None
    black: list | None = None
    stretch: list | None = None
    # how far the cut is from where the rule aimed, in seconds (k·D/n for middle, `at` for the
    # others): the page puts the furthest first
    off: float = 0.0


@dataclass
class Proposal:
    file_id: int
    cuts: list = field(default_factory=list)
    # why it isn't proposed; None when it is
    reason: str | None = None
    # [start, end] of each piece, in episode order
    pieces: list = field(default_factory=list)
    # the measurement doesn't answer what is asked of it now, so the daemon makes it again: a smart
    # cut would be tried and it predates them, saying nothing of the file's video, or Sonarr has the
    # file on another number of episodes than it was measured for
    remeasure: bool = False
    # the episode ids the pieces go to, in piece order, and [episode id, file id] of every other file
    # they replace (held.py): with the cuts, what an approval is bound to
    onto: list = field(default_factory=list)
    replaces: list = field(default_factory=list)

    @property
    def proposed(self) -> bool:
        return self.reason is None


def clock(seconds: float) -> str:
    """12:37, or 1:02:03: how the page and the reasons write a time in a file."""
    whole = int(round(seconds))
    hours, rest = divmod(whole, 3600)
    return f"{hours}:{rest // 60:02d}:{rest % 60:02d}" if hours else f"{rest // 60}:{rest % 60:02d}"


def moments(boundary: dict, min_black: float = 0.10, needs_silence: bool = True) -> list:
    """The blacks of a join's window that count as moments, in order: [start, end] each."""
    out = []
    for start, end in boundary["black"]:
        if end - start < min_black:
            continue
        if needs_silence and not any(min(end, s_end) > max(start, s_start)
                                     for s_start, s_end in boundary["silence"]):
            continue
        out.append([start, end])
    return out


def _middle(span) -> float:
    return (span[0] + span[1]) / 2


def piece_start(keys: list, black: list, lead: float, floor: float | None = None):
    """(start, kind, opens) for the piece that starts at this black, or None. `floor` is
    two_cuts' first moment's end: a keyframe after it opens on the stretch, at any distance."""
    inside = [k for k in keys if black[0] - KEY_SLACK <= k <= black[1] + KEY_SLACK]
    if inside:
        return max(inside), "clean", 0.0
    before = [k for k in keys if k < black[0] - KEY_SLACK]
    if floor is not None:
        before = [k for k in before if k >= floor]
        if before:
            return max(before), "stretch", round(black[0] - max(before), 3)
        return None
    if before and black[0] - max(before) <= lead:
        return max(before), "lead", round(black[0] - max(before), 3)
    return None


def _cut_at_black(k, keys, black, lead, aim, floor=None, stretch=None, end_at=None):
    got = piece_start(keys, black, lead, floor)
    if got is None:
        return None
    start, kind, opens = got
    end = _middle(black) if end_at is None else end_at
    return Cut(k, round(end, 3), round(start, 3), kind, opens, black, stretch,
               round(abs(_middle(black) - aim), 3))


# the end of the reason a file has while it waits to be measured again for a smart cut
MEASURE_AGAIN = "measuring it again for a smart cut"


def _smart(k, keys, black, end, off, said, gate, stretch=None):
    """(Cut, None) for a smart cut at this black, the piece after it starting in its middle, or
    (None, reason). `said` is the reason the file has without one, and `gate` what propose()
    found of the file's video: (why a smart cut can't match it, or None; whether the file has to
    be measured again to know)."""
    refused, again = gate
    if again:
        return None, f"{said}; {MEASURE_AGAIN}"
    if refused:
        return None, f"{said}, and {smart.REFUSED} {refused}"
    start = round(_middle(black), 3)
    after = [key for key in keys if key > start]
    if not after or min(after) - start > smart.MAX_SECONDS:
        return None, f"{said}, nor one within {smart.MAX_SECONDS:g} s after it for a smart cut"
    return Cut(k, round(end, 3), start, "smart", round(min(after) - start, 3), black, stretch,
               round(off, 3)), None


def _join(rule, boundary: dict, duration: float, episodes: int, lead: float, gate=None):
    """(Cut, None) or (None, reason) for one join. With `gate` (smart cuts on; see _smart), a
    join that wants a keyframe at its black is cut smart."""
    k, keys = boundary["k"], boundary["keys"]
    if rule.rule == "fixed":
        aim = (rule.at + (k - 1) * duration / episodes) if rule.at is not None else boundary["expect"]
        near = [key for key in keys if abs(key - aim) <= FIXED_WITHIN]
        if near:
            start = min(near, key=lambda key: abs(key - aim))
            return Cut(k, round(start, 3), round(start, 3), "clean", 0.0,
                       off=round(abs(start - aim), 3)), None
        before = [key for key in keys if key < aim]
        if before and aim - max(before) <= lead:
            start = max(before)
            return Cut(k, round(aim, 3), round(start, 3), "lead", round(aim - start, 3),
                       off=round(aim - start, 3)), None
        return None, f"no keyframe within {lead:g} s of {clock(aim)}"
    found = moments(boundary, rule.min_black, rule.needs_silence)
    if rule.rule == "two_cuts":
        aim = rule.at + (k - 1) * duration / episodes
        first = [m for m in found if abs(m[0] - aim) <= AT_WITHIN]
        if not first:
            return None, f"no moment within {AT_WITHIN:g} s of {clock(aim)}"
        a = min(first, key=lambda m: abs(m[0] - aim))
        later = [m for m in found if a[1] + rule.gap_min <= m[0] <= a[1] + rule.gap_max]
        if not later:
            return None, (f"no second moment {rule.gap_min:g} to {rule.gap_max:g} s after "
                          f"{clock(a[1])}")
        b = later[0]
        stretch = [a[1], b[0]]
        if rule.stretch == "second":
            cut = _cut_at_black(k, keys, a, lead, aim, stretch=stretch)
            where = a
        else:
            # first: piece k runs to the second moment; dropped: it ends at the first
            cut = _cut_at_black(k, keys, b, lead, aim, floor=a[1], stretch=stretch,
                                end_at=None if rule.stretch == "first" else _middle(a))
            where = b
        if cut is None:
            said = f"no keyframe within {lead:g} s of the black at {clock(where[0])}"
            if gate is None:
                return None, said
            # where piece k ends is the rule's own: the second moment for first, the first for
            # second and dropped
            end = _middle(b if rule.stretch == "first" else a)
            return _smart(k, keys, where, end, abs(a[0] - aim), said, gate, stretch)
        cut.off = round(abs(a[0] - aim), 3)
        return cut, None
    if not found:
        return None, "no moment near the middle"
    aim = boundary["expect"]
    m = min(found, key=lambda m: abs(_middle(m) - aim))
    cut = _cut_at_black(k, keys, m, lead, aim)
    if cut is None:
        said = f"no keyframe within {lead:g} s of the black at {clock(m[0])}"
        if gate is None:
            return None, said
        return _smart(k, keys, m, _middle(m), abs(_middle(m) - aim), said, gate)
    return cut, None


def propose(file_id: int, measurement: dict, episodes: int, rule, lead: float,
            smart_cut: bool = False) -> Proposal:
    """What `rule` would cut this file into. A file is proposed only when every join is. With
    `smart_cut`, a join with no keyframe at its black is cut smart where the file's video can be
    matched."""
    if "error" in measurement:
        return Proposal(file_id, reason=measurement["error"])
    duration = measurement["duration"]
    if len(measurement["boundaries"]) != episodes - 1:
        # measured when Sonarr mapped it to a different number of episodes, so for other joins
        return Proposal(file_id, reason="measured for a different number of episodes", remeasure=True)
    gate = None
    if smart_cut:
        video = measurement.get("video")
        gate = ((None, True) if video is None
                else (smart.refusal(video, measurement.get("format")), False))
    cuts = []
    for boundary in measurement["boundaries"]:
        cut, reason = _join(rule, boundary, duration, episodes, lead, gate)
        if cut is None:
            prefix = f"join {boundary['k']}: " if episodes > 2 else ""
            return Proposal(file_id, reason=prefix + reason,
                            remeasure=gate is not None and reason.endswith(MEASURE_AGAIN))
        cuts.append(cut)
    starts = [0.0] + [c.start for c in cuts]
    ends = [c.end for c in cuts] + [duration]
    if any(s >= e for s, e in zip(starts, ends)):
        return Proposal(file_id, reason="its cuts overlap")
    return Proposal(file_id, cuts, None, [[round(s, 3), round(e, 3)] for s, e in zip(starts, ends)])


def digest(proposals: list) -> str:
    """The proposal a series' approval is bound to: every proposed file's id and cuts, the episode
    each piece goes to and the files that go for them. An approval acts only while this is still
    what would be done, so a rule changed, a file measured again or left out, two episodes'
    numbers swapped or another file on one of them in between means a new digest and no approval."""
    body = [[p.file_id, [asdict(c) for c in p.cuts], p.pieces, p.onto, p.replaces]
            for p in sorted(proposals, key=lambda p: p.file_id) if p.proposed]
    return hashlib.sha256(json.dumps(body, sort_keys=True).encode("utf-8")).hexdigest()
