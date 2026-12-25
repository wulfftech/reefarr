"""What a file's title cards say, against TVDB's episode titles.

Some shows put the episode's own name on screen: a title card at the head of each story, and on
some a "CAST - <title>" line in the credits. Read off the picture, it is the most direct thing a
video can say about which episode it is. The trial that set the rules below ran Tesseract over
every frame of Tish Tash season 1 and The Loud House season 3. It
read a plain card well and a stylised one badly, and every wrong read it made was outside the places the cards were.

- **A slot is where a card is.** A season's cards sit at the same places in every file: Tish
  Tash's 16 s in, The Loud House's at the head of each story and in the credits. So a few of a
  season's files are read right through (the survey), and the places where files read their own
  title (a slot, as a share of the file's length) are kept. The rest are read inside the slots
  only. A line read anywhere else counts for nothing: a sign in a scene, a teaser, a recap.
- **A title is a line.** Each line a frame reads, and each pair of adjacent lines, is compared
  with each episode's title after both are put in lower case with no punctuation. A long line
  that holds the title (the credits' "CAST - the mad scientist") is looked into. What comes out
  is a similarity from 0 to 1, absolute: a bounded string ratio means the same thing in every
  season, which a correlation does not, so it is not set against the season's other files.
- **A title is all its words.** A string ratio forgives a word read wrong, and so forgives a
  word that is not there: "City of Bikini Bottom", a sign in a scene, reads 0.86 as "Hello Bikini
  Bottom!". So a read scores no more than the share of the title's words it holds, a word held
  when WORD_FOUND of its letters are matched in order. The title's spaces are left out of that
  count, so a card that runs words together ("Mermaidman") still holds them.
- **A short or common title does not speak.** One of fewer than MIN_LETTERS letters needs the
  whole line, and two episodes with one normalised title say nothing for each other.
- **Text that most of a season shows is the show's.** A line read in a slot on more than
  COMMON_SHARE of the files (the series' name, the network) is dropped, once there are
  COMMON_LEAST files to tell by.

Absence is not evidence: a file with no slot, or whose slot reads nothing, has no card verdict.

Read by a vision model (vision.py), two rules more, from the SpongeBob season 2 trial:

- **The opening is always read.** Every file's first OPENING seconds are a slot of their own,
  read every OPENING_EVERY seconds. A season's cards are not always at one share of its files:
  most of SpongeBob's are 2 s in, but a file that opens with the theme song has its card at 44 s,
  and four surveyed files that all had theme-less openings learned only the first.
- **A title is read twice.** A model asked about a frame with no card sometimes makes a title up
  from what it sees (the show's logo as "Sponge's Big Brawl"). That is one frame; a card is on
  screen for seconds. So a line counts only when a frame within AGREE_WITHIN seconds reads the
  same, and the seconds either side of a frame that reads anything are read to see.
"""

from __future__ import annotations

import difflib
import functools
import re

# a title read to this is the file's own episode; to this, another's (accusing is dearer than
# passing, so it asks for more)
OWN = 0.80
ACCUSE = 0.85
# an own title this low or lower is not there at all
ABSENT = 0.60
# the margins: an own match over every other episode, and an accusation over the own title
OWN_MARGIN = 0.15
ACCUSE_MARGIN = 0.25
MIN_LETTERS = 5
# a title's word is in a read when this share of its letters is; words shorter than WORD_LEAST
# letters ("of", "a", "iv") are left out of the count unless the title has no other
WORD_FOUND = 0.6
WORD_LEAST = 3
COMMON_SHARE = 0.4
COMMON_LEAST = 5
# a line below this confidence is noise
MIN_CONFIDENCE = 30
# a file that holds more stories than this is not a file of stories: its mapping is wrong
MAX_STORIES = 4

# the survey: how many files of a season are read right through, and how often. A card can be on
# screen for two seconds (Tish Tash's is), so the survey takes a frame every two, and the places
# the cards are then read every second
SURVEY_FILES = 4
SURVEY_EVERY = 2.0
# a slot's reach either side of where files read their title, as a share of a file, and the
# least it reaches in seconds; frames in it are read every SLOT_EVERY seconds
SLOT_SPREAD = 0.015
SLOT_LEAST = 8.0
SLOT_EVERY = 1.0
# files that must read their title at one place before it is a slot, and the widest a slot may be
# (as a share of a file): reads that chain from file to file are not one place
SLOT_SUPPORT = 2
SLOT_WIDEST = 0.06
# the frames read in one turn. A turn is held to the container's QUIET (45 minutes), and a frame
# is two Tesseract runs on a CPU shared with Plex: a long file is read a piece a turn
CHUNK_FRAMES = 240
# a vision model's rules (above): the opening read, how often, and how near a second read must be.
# Two seconds apart, a card on screen for three is caught at least once
OPENING = 120.0
OPENING_EVERY = 2.0
AGREE_WITHIN = 1.5
# the most second reads a file is given: a model that answers something on every frame, or reads a
# channel's mark in the corner, would otherwise have twice the file's frames read
SECOND_READS = 120
# a second read is the same line when it is this like the first
AGREE = 0.8

_NON_WORD = re.compile(r"[^a-z0-9]+")


def normalise(text: str) -> str:
    """Lower case, '&' as 'and', everything but letters and digits a single space."""
    return _NON_WORD.sub(" ", text.lower().replace("&", " and ")).strip()


def letters(text: str) -> int:
    return sum(c.isalpha() for c in text)


def title_forms(titles: dict) -> dict:
    """{episode id: normalised title} for the titles that can speak: long enough, and not one of
    two episodes' with the same words."""
    forms = {eid: normalise(t) for eid, t in titles.items()}
    counts: dict = {}
    for form in forms.values():
        counts[form] = counts.get(form, 0) + 1
    return {eid: form for eid, form in forms.items()
            if form and counts[form] == 1 and letters(form) >= 1}


def words_held(candidate: str, title: str) -> float:
    """The share of a normalised title's words that a normalised candidate holds: a word is held
    when WORD_FOUND of its letters match, in order. The title's spaces are left out, so words
    the candidate runs together are matched as well as words it keeps apart."""
    words = title.split(" ")
    owner = [i for i, w in enumerate(words) for _ in w]
    got = [0] * len(words)
    matcher = difflib.SequenceMatcher(None, candidate, "".join(words), autojunk=False)
    for block in matcher.get_matching_blocks():
        for j in range(block.b, block.b + block.size):
            got[owner[j]] += 1
    counted = [i for i, w in enumerate(words) if len(w) >= WORD_LEAST] or range(len(words))
    return sum(got[i] >= WORD_FOUND * len(words[i]) for i in counted) / len(counted)


def _ratio(candidate: str, title: str) -> float:
    """A string ratio, held to the share of the title's words the candidate holds."""
    return min(difflib.SequenceMatcher(None, candidate, title).ratio(), words_held(candidate, title))


@functools.lru_cache(maxsize=200_000)
def similarity(candidate: str, title: str) -> float:
    """How well one normalised candidate string reads as a normalised title. A candidate longer
    than the title is looked into for it, a run of whole words at a time, so a title is never
    found inside another word ("race day" in "embrace daylight"). Cached: credits hold the same
    lines frame after frame."""
    if not candidate or not title:
        return 0.0
    best = _ratio(candidate, title)
    words = candidate.split(" ")
    wanted = len(title.split(" "))
    if len(words) > wanted:
        for width in {max(wanted - 1, 1), wanted, wanted + 1}:
            for i in range(0, len(words) - width + 1):
                window = " ".join(words[i:i + width])
                # a run of words much longer or shorter than the title is another phrase: "tea
                # treatman" is not "tea treat" because the word it ends in starts the same way
                if not 0.75 * len(title) <= len(window) <= 1.25 * len(title):
                    continue
                best = max(best, _ratio(window, title))
    return best


def _pairs(lines: list) -> list:
    """[(normalised, as read)] for each line of enough confidence and each pair of lines next to
    each other in reading order. `lines` is [[text, confidence, x, y], ...]."""
    good = sorted((l for l in lines if l[1] >= MIN_CONFIDENCE), key=lambda l: (l[3], l[2]))
    kept = [(normalise(l[0]), l[0].strip()) for l in good]
    kept = [k for k in kept if len(k[0]) >= 3]
    return kept + [(f"{kept[i][0]} {kept[i + 1][0]}", f"{kept[i][1]} {kept[i + 1][1]}")
                   for i in range(len(kept) - 1)]


def candidates(lines: list) -> list:
    """The normalised strings one frame can say a title with."""
    return [norm for norm, _ in _pairs(lines)]


def reads(frames: list, forms: dict) -> dict:
    """{episode id: [similarity, seconds, text]} for the best read of each title over `frames`
    ([{t, lines}]); the text is the line as the picture gave it, for the page to show. A title
    that cannot speak by its length is read only as a whole line."""
    out = {eid: [0.0, None, ""] for eid in forms}
    for frame in frames:
        for text, raw in _pairs(frame["lines"]):
            for eid, form in forms.items():
                if letters(form) < MIN_LETTERS:
                    score = 1.0 if text == form else 0.0
                else:
                    score = similarity(text, form)
                if score > out[eid][0]:
                    out[eid] = [round(score, 3), frame["t"], raw]
    return out


# ── the slots ────────────────────────────────────────────────────────────────


def slots(surveyed: dict, forms: dict, claimed: dict) -> list:
    """[(from share, to share)] where the surveyed files read their own titles. `surveyed` is
    {file id: (length in seconds, frames)}; `claimed` is {file id: [episode ids]}. A place is a
    slot when SLOT_SUPPORT files read one of their own titles there, to OWN or better."""
    places = []
    for fid, (length, frames) in surveyed.items():
        if not length:
            continue
        mine = {eid: forms[eid] for eid in claimed.get(fid, []) if eid in forms}
        for frame in frames:
            # every frame that reads an own title, not the best: a title is on a card and again
            # in the credits, and each place is a slot
            if any(score >= OWN for score, _, _ in reads([frame], mine).values()):
                places.append((frame["t"] / length, fid))
    places.sort()
    found, group = [], []
    for share, fid in places:
        if group and (share - group[-1][0] > 2 * SLOT_SPREAD or share - group[0][0] > SLOT_WIDEST):
            found.append(group)
            group = []
        group.append((share, fid))
    if group:
        found.append(group)
    out = []
    for group in found:
        if len({fid for _, fid in group}) >= SLOT_SUPPORT:
            out.append((max(group[0][0] - SLOT_SPREAD, 0.0), min(group[-1][0] + SLOT_SPREAD, 1.0)))
    return out


def window(slot: tuple, length: float) -> tuple:
    """A slot as seconds in a file of `length`: its shares, and no less than SLOT_LEAST wide."""
    a, b = slot[0] * length, slot[1] * length
    if b - a < SLOT_LEAST:
        middle = (a + b) / 2
        a, b = middle - SLOT_LEAST / 2, middle + SLOT_LEAST / 2
    # a frame is never asked for at the very end of a file, where ffmpeg has none to give
    return max(a, 0.0), min(b, max(length - 1.0, 0.0))


def wanted(slot_list: list, length: float, have: set, opening: float = 0.0) -> list:
    """The seconds to read in a file of `length`, every SLOT_EVERY seconds inside each slot, and
    every OPENING_EVERY in its first `opening` seconds, leaving out those already in `have`."""
    out = set(t for t in opening_times(length, opening) if t not in have)
    for slot in slot_list:
        a, b = window(slot, length)
        t = round(a / SLOT_EVERY) * SLOT_EVERY
        while t <= b:
            if t not in have:
                out.add(t)
            t += SLOT_EVERY
    return sorted(out)


def in_slots(frames: list, slot_list: list, length: float, opening: float = 0.0) -> list:
    """The frames inside a slot, or in the first `opening` seconds."""
    wins = [window(s, length) for s in slot_list]
    return [f for f in frames if f["t"] <= opening or any(a <= f["t"] <= b for a, b in wins)]


def opening_times(length: float, opening: float) -> list:
    """The seconds of a file's opening to read: every OPENING_EVERY of its first `opening`, none
    at its very end."""
    out, t = [], 0.0
    last = min(opening, max(length - 1.0, 0.0))
    while opening and t <= last:
        out.append(t)
        t += OPENING_EVERY
    return out


def neighbours(frames: list, length: float, have: set) -> list:
    """The seconds either side of each frame that reads anything, not yet read: where a second
    read would agree with the first."""
    out = set()
    for f in frames:
        if f["lines"]:
            for t in (f["t"] - 1.0, f["t"] + 1.0):
                if 0.0 <= t <= max(length - 1.0, 0.0) and t not in have:
                    out.add(t)
    return sorted(out)


def agreed(frames: list) -> list:
    """The frames with only the lines that a frame within AGREE_WITHIN seconds reads alike."""
    timed = sorted(frames, key=lambda f: f["t"])
    out = []
    for f in timed:
        near = [g for g in timed if g is not f and abs(g["t"] - f["t"]) <= AGREE_WITHIN]
        kept = [l for l in f["lines"]
                if any(difflib.SequenceMatcher(None, normalise(l[0]), normalise(m[0])).ratio() >= AGREE
                       for g in near for m in g["lines"])]
        out.append({**f, "lines": kept})
    return out


def survey_times(length: float) -> list:
    """The seconds to read right through a file, every SURVEY_EVERY seconds."""
    out, t = [], 0.0
    while t < length:
        out.append(round(t, 3))
        t += SURVEY_EVERY
    return out


# ── common text ──────────────────────────────────────────────────────────────


def common(frames_by_file: dict) -> set:
    """The strings a season shows on more than COMMON_SHARE of its files, once there are
    COMMON_LEAST of them: the show's, not an episode's."""
    if len(frames_by_file) < COMMON_LEAST:
        return set()
    seen: dict = {}
    for frames in frames_by_file.values():
        for text in {t for f in frames for t in candidates(f["lines"])}:
            seen[text] = seen.get(text, 0) + 1
    return {t for t, n in seen.items() if n > COMMON_SHARE * len(frames_by_file)}


def without(frames: list, drop: set) -> list:
    """The frames with each line whose normalised text is in `drop` taken out."""
    if not drop:
        return frames
    return [{**f, "lines": [l for l in f["lines"] if normalise(l[0]) not in drop]} for f in frames]


# ── the verdict ──────────────────────────────────────────────────────────────


def judge(scores: dict, own, also=()) -> dict | None:
    """One episode's card verdict from {episode id: [similarity, seconds, text]} (reads) for its
    file: {verdict, other, own, best, text, at} or None when no title was read well enough to say
    anything. `also` is the file's other episodes: neither the own title nor a rival. Matches, or
    looks like X, or can't tell; the caller turns a read of nothing into no card at all."""
    from . import verdict as v

    if own not in scores:
        return None
    mine = scores[own]
    rivals = [(s[0], e) for e, s in scores.items() if e != own and e not in also]
    best, other = max(rivals, key=lambda r: (r[0], -(r[1] if isinstance(r[1], int) else 0)),
                      default=(0.0, None))
    verdict, accused = v.CANT_TELL, None
    if mine[0] >= OWN and mine[0] - best >= OWN_MARGIN:
        verdict = v.MATCHES
    elif best >= ACCUSE and mine[0] <= ABSENT and best - mine[0] >= ACCUSE_MARGIN:
        verdict, accused = v.LOOKS_LIKE, other
    if verdict == v.CANT_TELL and mine[0] < ABSENT and best < OWN:
        return None
    shown = scores[accused] if accused is not None else mine
    return {"verdict": verdict, "other": accused, "own": round(mine[0], 3), "best": round(best, 3),
            "text": shown[2], "at": shown[1]}
