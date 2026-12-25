"""Which two stories a file of two holds, whatever episode Sonarr has it on.

verdict.py sets a whole file against one episode at a time, which suits a file of one story. A
file of two that is on the wrong episode has no evidence of its own to start from, so it came out
as "looks like" one of its two, or as can't tell where its halves named one each (SpongeBob's
"3x02 - Doing Time" is 24 minutes of 3x21 and 3x22). This asks the file's halves instead.

**The halves.** The transcript is cut in two by its words and each half scored against the
season's descriptions, on the season's own centres (verdict.centres). A half is as long as the
one-story files those centres come from, so its z means what theirs does. A still at
verdict.OWN_RAW or more on the file says its story is there, and a pair without it is no answer.
A picture another file shows as well (shown) says nothing of this one, unless it is the still of
an episode this file is on: a shot of the opening titles is in every file.

**Two stories, not one long one.** A special runs as long as a double, and a double-length file
may be one story filed under a wrong number (SpongeBob's Lost Episode, on 3x29), or one story and
its credits (1x17). So length is never enough. Each story has to be the one of the two that its
own half is (_apart), and the pair has to be one of these:

- both stills are in the file, one in each half;
- one still is, and the other story is its neighbour by number and the best of the rest on its
  half, STRONG there;
- they follow each other by number, at WEAK or more each, PAIR together, and each within NEAR of
  whatever its half scores best. A release of two stories is nearly always two that follow each
  other, which is evidence a lone half doesn't have.

Anything else names nothing. docs/verification.md has what the numbers were measured on.
"""

from __future__ import annotations

from .verdict import DIALOGUE_STRONG, LOOKS_LIKE, MATCHES, OWN_RAW, SUBTITLES_ARE

WEAK = 3.0
PAIR = 9.0
NEAR = 2.0


def halves(text: str) -> list:
    said = text.split()
    middle = len(said) // 2
    return [" ".join(said[:middle]), " ".join(said[middle:])]


def shown(episode, rows: list) -> bool:
    """Whether any of `rows`, other files' {episode: its still's raw score}, has an episode's still."""
    return any(row.get(episode, -1.0) >= OWN_RAW for row in rows)


def pair(numbers: dict, seconds: float | None, z: list | None, stills: dict) -> dict | None:
    """The two stories a file holds, in the order they run: {"episodes": [first, second], "basis":
    ["still", "audio"]}, or None. `numbers` is {episode: its number} for the season, `z` each
    half's {episode: z} (None with no transcript to judge), and `stills` {episode: (its still's
    raw score on the file, where in seconds)}."""
    if not seconds:
        return None
    # {episode: the half its still is in}
    seen = {e: int(at >= seconds / 2) for e, (raw, at) in stills.items()
            if e in numbers and raw >= OWN_RAW and at is not None}
    z = z if z and all(z) else None
    if sorted(seen.values()) == [0, 1]:
        first, second = sorted(seen, key=seen.get)
        return {"episodes": [first, second], "basis": ["still"]}
    if z is None:
        return None
    found = []
    for a in z[0]:
        for b in z[1]:
            if a == b or a not in numbers or b not in numbers or seen and not {a, b} & set(seen):
                continue
            if _apart(a, b, z, seen) and (by := _named(numbers, z, seen, a, b)):
                found.append((z[0][a] + z[1].get(b, 0.0), -numbers[a], [a, b], by))
    if not found:
        return None
    _, _, episodes, by = max(found, key=lambda f: f[:2])
    return {"episodes": episodes, "basis": by}


def _apart(a, b, z: list, seen: dict) -> bool:
    """Whether each story outscores the other on its own half, or its still is in that half."""
    return ((seen.get(a) == 0 or z[0].get(a, 0.0) > z[0].get(b, 0.0))
            and (seen.get(b) == 1 or z[1].get(b, 0.0) > z[1].get(a, 0.0)))


def _named(numbers: dict, z: list, seen: dict, a, b) -> list | None:
    """What names `a` then `b` as the file's two stories, or None (the module's note)."""
    one, two = z[0][a], z[1][b]
    step = numbers[b] - numbers[a]
    if len(seen) == 1 and abs(step) == 1:
        half, other, score = (1, b, two) if a in seen else (0, a, one)
        rest = max((s for e, s in z[half].items() if e != other and e not in seen), default=0.0)
        if score >= DIALOGUE_STRONG and score >= rest:
            return ["still", "audio"]
    if (step == 1 and min(one, two) >= WEAK and one + two >= PAIR
            and one >= max(z[0].values()) - NEAR and two >= max(z[1].values()) - NEAR):
        return ["audio"]
    return None


def settle(judged: dict, files: dict, pairs: dict, numbers: dict) -> None:
    """Makes each file's episodes what its pair says, in verdict.judge_season's answer. `pairs` is
    {file id: pair()'s answer} and `numbers` {episode: its number}. Every episode of such a file
    gets `stories`, the two in the order they run.

    A file on one of its two matches and holds the other. A file on both matches. Any other is on
    the wrong episodes: in number order, its first episode looks like the first story and its
    second like the second, so a file linked one episode along (11x32 and 11x33 for 11x31 and
    11x32) is sent back whole. One linked to a single episode that is neither looks like the
    first, and `stories` has both.

    A pair without an episode whose own still matches is wrong, and changes nothing."""
    for fid, found in pairs.items():
        stories = sorted(found["episodes"], key=numbers.get)
        own = sorted(files[fid], key=numbers.get)
        linked = [e for e in own if e in stories]
        if any(judged[e]["still"]["verdict"] == MATCHES for e in own if e not in linked):
            continue
        for rank, e in enumerate(own):
            r = judged[e]
            r["stories"] = list(found["episodes"])
            r["holds"] = []
            # where the file is on every episode it can be, or the one it is on is one of the two
            right = len(linked) == len(own)
            target = e if right else stories[rank]
            if target != e:
                r["overall"] = {"verdict": LOOKS_LIKE, "other": target, "basis": found["basis"]}
            elif r["overall"]["verdict"] not in (MATCHES, SUBTITLES_ARE):
                r["overall"] = {"verdict": MATCHES, "other": None, "basis": found["basis"]}
            if right and len(own) == 1:
                r["holds"] = [s for s in stories if s != e]
